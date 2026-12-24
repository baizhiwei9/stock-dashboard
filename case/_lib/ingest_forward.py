#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把落库成功的行转发到「总服务器」的 /api。

设计约束（都是踩过的坑，别改）：
1. **绝不影响本地落库**：所有异常吞掉，只记日志；转发失败不等于任务失败。
2. **超时要短**：默认 5 秒，不拖慢任务。
3. **默认开启**：URL/token 内置默认值，装好代码即生效，无需逐机配置；
   云主机（自己就是总服务器）设 `DASH_INGEST_OFF=1` 或由 `hub_is_self()` 自动识别后跳过。
4. **幂等靠对端**：总服务器主键 (date, domain, entity, metric)，重发覆盖。

配置（环境变量优先，其次 case/_lib/ingest.conf）：
    DASH_INGEST_URL    例 https://stock-dashboard.coze.site/api
    DASH_INGEST_TOKEN  总服务器发放的 token
    DASH_INGEST_DOMAIN 覆盖 domain，默认用任务 key
    DASH_INGEST_OFF=1  临时关掉
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request

try:                                # POSIX 跨进程锁；非 POSIX 环境降级为进程内
    import fcntl
except ImportError:                 # pragma: no cover
    fcntl = None

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(HERE, "ingest.conf")
LOG = os.environ.get("DASH_INGEST_LOG") or ""

# 总服务器默认地址。token 绝不写进代码（本仓库是 public）：
# 真实值放 config/ingest.json（已 gitignore）或环境变量 DASH_INGEST_TOKEN。
DEFAULT_URL = "https://stock-dashboard.coze.site/api"
DEFAULT_TOKEN = ""

_METRIC_OK = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
_DOMAIN_OK = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_DATE_OK = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _conf() -> dict:
    try:
        with open(CONF, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _hub_conf() -> dict:
    """Dashboard 仓库的统一配置 config/ingest.json（API 地址/token 放这儿改）。"""
    root = os.environ.get("DASHBOARD_ROOT") or "/root/work/stock-dashboard"
    for p in (os.environ.get("SD_INGEST_CONF") or "",
              os.path.join(root, "config", "ingest.json")):
        if not p:
            continue
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                return d
        except (OSError, ValueError):
            continue
    return {}


def _secrets_center() -> dict:
    """仓外 secrets.json 的 center 段（与飞书凭据同一份，值不进仓库）。"""
    try:
        import app_secrets
        sec = app_secrets.section("center")
        return sec if isinstance(sec, dict) else {}
    except Exception:                                          # noqa: BLE001
        return {}


def _cfg(key: str, default: str = "") -> str:
    """取值优先级：环境变量 > ingest.conf > secrets.center > config/ingest.json > 默认。"""
    v = os.environ.get(key)
    if v:
        return v.strip()
    short = key.replace("DASH_INGEST_", "").lower()
    v = _conf().get(short)
    if v not in (None, ""):
        return str(v).strip()
    v = _secrets_center().get(short)
    if v not in (None, ""):
        return str(v).strip()
    v = _hub_conf().get(short)
    if v not in (None, ""):
        return str(v).strip()
    return default


def _log(msg: str) -> None:
    line = "[%s] ingest_forward %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    if LOG:
        try:
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def _clean_metric(mk: str) -> str:
    """规范化 metric 名；纯中文/纯符号会被清洗成一片下划线，这种直接丢掉。"""
    m = re.sub(r"[^A-Za-z0-9_.\-]", "_", str(mk or ""))[:64]
    if not _METRIC_OK.match(m):
        return ""
    if not re.search(r"[A-Za-z0-9]", m):
        return ""
    return m


def _task_freq(key: str) -> str:
    """这个任务是日更还是分钟级。

    daily   = 日更，总服务器每天最多收 2 次成功（超了回「超出次数限制，每天最多两次」）
    intraday= 分钟级，不限次，但**不进看板「外部推送」栏目**，只在服务端 stats 里看得到

    判据：case/<key>/task.json 的 sched.at。一天多个时间点（>2 次）视为分钟级，
    其余（单点、月更、周更）一律日更。读不到配置按日更处理（保守）。
    """
    root = (os.environ.get("DASHBOARD_ROOT")
            or os.path.dirname(os.path.dirname(HERE)))
    try:
        with open(os.path.join(root, "case", key, "task.json"), encoding="utf-8") as f:
            sc = (json.load(f) or {}).get("sched") or {}
    except (OSError, ValueError):
        return "daily"
    at = sc.get("at")
    if isinstance(at, list) and len(at) > 2:
        return "intraday"
    return "daily"


def build_payload(key: str, rows: list) -> dict:
    """把 case publish 的 rows 转成 /api 的 IngestReq。"""
    domain = _cfg("DASH_INGEST_DOMAIN") or key
    domain = re.sub(r"[^a-z0-9_]", "_", str(domain).lower())[:32]
    if not _DOMAIN_OK.match(domain):
        domain = "task_" + re.sub(r"[^a-z0-9_]", "", str(domain).lower())[:27]

    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if (r.get("quality") or "ok") != "ok":
            continue                      # 非 ok 的行本机也是缺值，不往总服务器污染
        mk = _clean_metric(r.get("metric_key"))
        date = str(r.get("obs_date") or "")
        if not (mk and _DATE_OK.match(date)):
            continue
        ent = str(r.get("security_id") or "").strip()[:64] or "_"
        vn, vt = r.get("value_num"), r.get("value_text")
        if vn is None and not vt:
            continue
        item = {"date": date, "metric": mk, "entity": ent}
        if vn is not None:
            try:
                item["value_num"] = float(vn)
            except (TypeError, ValueError):
                pass
        if vt not in (None, ""):
            item["value_text"] = str(vt)[:512]
        if "value_num" not in item and "value_text" not in item:
            continue
        out.append(item)
    if not out:
        return {}
    return {"domain": domain, "source": "case/%s" % key,
            "freq": _task_freq(key), "rows": out}


def hub_is_self() -> bool:
    """本机就是总服务器（部署了 ingest_api）→ 不用推给自己。"""
    return os.path.exists("/root/work/ingest_api/server.py")


# ── 本地待发队列（outbox）：转发失败先存下来，下次任务运行补发 ──────────
# 为什么不直接重试：总服务器对日更 domain 每天只收 2 次成功（写到 stock_facts
# 才计次，写库失败不计次）。任务本身一天只跑一次，失败当场没必要撞墙，把
# payload 落到本机、下一次运行时先补更早的那条，比原地重试稳。
OUTBOX_KEEP_DAYS = 14


def outbox_file() -> str:
    """待发队列路径：DASH_INGEST_OUTBOX > <dashboard 根>/var/ingest_outbox.jsonl。

    不放在 case/_lib/ 里：那儿是要入库的代码目录，运行时状态落在里面容易被打包、
    也容易被其它用例顺手读到。
    """
    root = (os.environ.get("DASHBOARD_ROOT")
            or os.path.dirname(os.path.dirname(HERE)))
    return (_cfg("DASH_INGEST_OUTBOX")
            or os.path.join(root, "var", "ingest_outbox.jsonl"))


def _payload_key(payload: dict) -> str:
    """同任务（source/freq）+ domain + 日期只留一条；不同任务共域不能互相覆盖。"""
    domain = str(payload.get("domain") or "")
    source = str(payload.get("source") or "")
    freq = str(payload.get("freq") or "")
    dates = [str(r.get("date") or "") for r in payload.get("rows") or []
             if isinstance(r, dict)]
    dates = [d for d in dates if _DATE_OK.match(d)]
    return "%s|%s|%s|%s" % (domain, source, freq, max(dates) if dates else "")


@contextlib.contextmanager
def _outbox_lock():
    """跨进程串行化 outbox 的读-改-写/补发，避免并发丢条目或重复发送。"""
    path = outbox_file() + ".lock"
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fh = open(path, "a+")
    except OSError:
        yield
        return
    try:
        if fcntl is not None:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()


def _outbox_load(keep_days: int = OUTBOX_KEEP_DAYS) -> dict:
    """读待发队列；顺带丢掉过期/损坏条目（不删文件，下次写入时落盘）。"""
    path = outbox_file()
    try:
        with open(path, encoding="utf-8") as f:
            raw = [ln for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return {}
    out, dropped = {}, 0
    cutoff = time.time() - keep_days * 86400
    for ln in raw:
        try:
            e = json.loads(ln)
        except ValueError:
            dropped += 1
            continue
        if not isinstance(e, dict) or not isinstance(e.get("payload"), dict):
            dropped += 1
            continue
        try:
            ts = float(e.get("queued_ts") or 0)
        except (TypeError, ValueError):
            ts = 0
        if ts < cutoff:
            dropped += 1
            continue
        out[_payload_key(e["payload"])] = e
    if dropped:
        _log("待发队列丢弃 %d 条过期/损坏条目（保留 %d 天）" % (dropped, keep_days))
    return out


def _outbox_save(entries: dict) -> bool:
    path = outbox_file()
    try:
        d = os.path.dirname(path) or "."
        os.makedirs(d, exist_ok=True)
        tmp = path + ".tmp.%d.%d" % (os.getpid(), time.time_ns())
        with open(tmp, "w", encoding="utf-8") as f:
            for e in entries.values():
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
        return True
    except OSError as e:
        _log("待发队列写盘失败（本次转发结果不受影响）: %s" % str(e)[:120])
        return False


def _outbox_put(entries: dict, payload: dict, err: str) -> None:
    k = _payload_key(payload)
    old = entries.get(k) or {}
    entries[k] = {
        "payload": payload,
        "queued_at": old.get("queued_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
        "queued_ts": old.get("queued_ts") or time.time(),
        "attempts": int(old.get("attempts") or 0) + 1,
        "last_error": str(err)[:200],
    }
    _log("已存本地待发队列 %s（第 %d 次失败：%s）"
         % (k, entries[k]["attempts"], entries[k]["last_error"]))


def _post(payload: dict, url: str, tok: str, srv: str,
          timeout: float):
    """发一次。返回 (ok, 说明, 是否被配额挡住)。永不抛异常。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Ingest-Token", tok)
    # 机器名：中心按 X-Dashboard-Server 归属数据；缺省由中心记成 center
    if srv:
        req.add_header("X-Dashboard-Server", srv)
    dom = str(payload.get("domain") or "")
    nrows = len(payload.get("rows") or [])
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
        _log("%s → %s 行 %s" % (dom, nrows, body[:160]))
        return True, body[:200], False
    except urllib.error.HTTPError as e:
        try:
            detail = e.read()[:200].decode("utf-8", "replace")
        except Exception:                                    # noqa: BLE001
            detail = ""
        _log("%s 转发失败 HTTP %s %s" % (dom, e.code, detail))
        return False, ("HTTP %s %s" % (e.code, detail)).strip()[:200], e.code == 429
    except (socket.timeout, TimeoutError):
        _log("%s 转发超时（%.0fs），已留待下次补发" % (dom, timeout))
        return False, "timeout", False
    except Exception as e:                                   # noqa: BLE001
        _log("%s 转发异常（已留待下次补发）: %s" % (dom, str(e)[:160]))
        return False, str(e)[:200], False


def _flush_pending(entries: dict, send) -> dict:
    """补发队列里的旧条目（按入队时间先到先发）。

    配额按 domain 判：被 429 挡住只跳过该 domain 其余条目，不阻塞其他 domain。
    返回 {"sent":, "failed":}，"_last_err" 及 "_blocked_domains" 供调用方复用。
    """
    stats = {"sent": 0, "failed": 0, "skipped": 0}
    last_err = ""
    blocked_domains = set()
    for k in sorted(entries, key=lambda x: (entries[x].get("queued_ts") or 0)):
        ent = entries[k]
        dom = str((ent.get("payload") or {}).get("domain") or "")
        if dom in blocked_domains:
            stats["skipped"] += 1
            continue
        ok, info, blocked = send(ent["payload"])
        if ok:
            entries.pop(k, None)
            stats["sent"] += 1
            continue
        last_err = str(info)
        ent["attempts"] = int(ent.get("attempts") or 0) + 1
        ent["last_error"] = last_err[:200]
        stats["failed"] += 1
        if blocked:
            blocked_domains.add(dom)
    stats["_last_err"] = last_err
    stats["_blocked_domains"] = blocked_domains
    return stats


def forward(key: str, rows: list, timeout: float = 5.0) -> dict:
    """落库成功后调用。永不抛异常；持有 outbox 跨进程锁。"""
    try:
        with _outbox_lock():
            return _forward_locked(key, rows, timeout)
    except Exception as e:                                   # noqa: BLE001
        _log("%s 转发异常（本地已落库，忽略）: %s" % (key, str(e)[:160]))
        return {"ok": False, "error": str(e)[:160]}


def _forward_locked(key: str, rows: list, timeout: float = 5.0) -> dict:
    """forward 的实际实现（调用方已持有 outbox 锁）。永不抛异常。

    失败（429 / 超时 / 连接异常）时把 payload 存进本机待发队列（outbox），
    下次任务运行先补发队列里的旧条目、再发本次；同一天同一 domain 只留一条，
    补发用最新 payload 覆盖，不会重复发同一天的两份。

    总服务器**不豁免重复推送**：只有真正写进 stock_facts 才计次，写库失败
    （落盘为空）不计次。所以补发仍会正常占用当天额度，队列只在失败时才增长。
    """
    try:
        if _cfg("DASH_INGEST_OFF") in ("1", "true", "yes"):
            return {"skipped": "off"}
        if str(_hub_conf().get("enabled", True)).lower() in ("0", "false", "no", "off"):
            return {"skipped": "disabled"}
        if not _cfg("DASH_INGEST_FORCE") and hub_is_self():
            return {"skipped": "self"}
        url = _cfg("DASH_INGEST_URL") or DEFAULT_URL
        tok = _cfg("DASH_INGEST_TOKEN") or DEFAULT_TOKEN
        srv = (_cfg("DASH_INGEST_SERVER")
               or os.environ.get("ASYNC_DASHBOARD_SERVER") or "").strip()

        payload = build_payload(key, rows)
        pending = _outbox_load()
        if not payload:
            # 本次没有可发布的行（全是 missing / 没数据）：队列里欠的在有 token 时
            # 照旧补发，但对外口径保持历史的 skipped=no rows，调用方不用改判断。
            stats = {"sent": 0, "failed": 0, "skipped": 0, "pending": len(pending)}
            if tok and pending:
                stats = _flush_pending(
                    pending, lambda pl: _post(pl, url, tok, srv, timeout))
                stats.pop("_last_err", "")
                stats.pop("_blocked_domains", None)
                saved = _outbox_save(pending)
                if not saved:
                    stats["outbox_save_error"] = True
                stats["pending"] = len(pending)
            return {"skipped": "no rows", "outbox": stats}
        if not tok:
            _log("%s 未配置 token（config/ingest.json 或 DASH_INGEST_TOKEN），跳过转发" % key)
            return {"skipped": "no token"}
        cur_key = _payload_key(payload)
        fresh = payload
        if payload and cur_key in pending:
            # 同一天同 domain 已在队列里：用本次 payload 刷新后一起补发，
            # 只发一次（不多发一份同日期数据）。
            pending[cur_key]["payload"] = payload
            fresh = {}

        stats = _flush_pending(pending, lambda pl: _post(pl, url, tok, srv, timeout))
        last_err = stats.pop("_last_err", "")
        blocked_domains = stats.pop("_blocked_domains", set())
        last_resp = ""

        fresh_ok = None
        if fresh:
            dom = str(fresh.get("domain") or "")
            if dom in blocked_domains:
                last_err = "HTTP 429（同 domain 本轮已被限流）"
                _outbox_put(pending, fresh, last_err)
                fresh_ok = False
            else:
                ok, info, blocked = _post(fresh, url, tok, srv, timeout)
                if ok:
                    stats["sent"] += 1
                    fresh_ok = True
                    last_resp = str(info)
                else:
                    last_err = str(info)
                    _outbox_put(pending, fresh, last_err)
                    fresh_ok = False

        saved = _outbox_save(pending)
        if not saved:
            stats["outbox_save_error"] = True
        stats["pending"] = len(pending)
        if fresh_ok is False or (not fresh and cur_key in pending):
            return {"ok": False, "error": last_err[:120], "outbox": stats}
        return {"ok": True, "rows": len((fresh or {}).get("rows") or []),
                "resp": last_resp[:200], "outbox": stats}
    except Exception as e:                                   # noqa: BLE001
        _log("%s 转发异常（本地已落库，忽略）: %s" % (key, str(e)[:160]))
        return {"ok": False, "error": str(e)[:160]}
