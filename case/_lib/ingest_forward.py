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

import json
import os
import re
import socket
import time
import urllib.error
import urllib.request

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


def forward(key: str, rows: list, timeout: float = 5.0) -> dict:
    """落库成功后调用。永不抛异常。"""
    try:
        if _cfg("DASH_INGEST_OFF") in ("1", "true", "yes"):
            return {"skipped": "off"}
        if str(_hub_conf().get("enabled", True)).lower() in ("0", "false", "no", "off"):
            return {"skipped": "disabled"}
        if not _cfg("DASH_INGEST_FORCE") and hub_is_self():
            return {"skipped": "self"}
        url = _cfg("DASH_INGEST_URL") or DEFAULT_URL
        payload = build_payload(key, rows)
        if not payload:
            return {"skipped": "no rows"}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        tok = _cfg("DASH_INGEST_TOKEN") or DEFAULT_TOKEN
        if not tok:
            _log("%s 未配置 token（config/ingest.json 或 DASH_INGEST_TOKEN），跳过转发" % key)
            return {"skipped": "no token"}
        req.add_header("X-Ingest-Token", tok)
        # 机器名：中心按 X-Dashboard-Server 归属数据；缺省由中心记成 center
        srv = (_cfg("DASH_INGEST_SERVER") or os.environ.get("ASYNC_DASHBOARD_SERVER") or "").strip()
        if srv:
            req.add_header("X-Dashboard-Server", srv)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
        _log("%s → %s 行 %s" % (key, len(payload["rows"]), body[:160]))
        return {"ok": True, "rows": len(payload["rows"]), "resp": body[:200]}
    except urllib.error.HTTPError as e:
        try:
            detail = e.read()[:200].decode("utf-8", "replace")
        except Exception:                                        # noqa: BLE001
            detail = ""
        _log("%s 转发失败 HTTP %s %s" % (key, e.code, detail))
        return {"ok": False, "error": "HTTP %s" % e.code}
    except (socket.timeout, TimeoutError):
        _log("%s 转发超时（%.0fs），本地已落库，忽略" % (key, timeout))
        return {"ok": False, "error": "timeout"}
    except Exception as e:                                       # noqa: BLE001
        _log("%s 转发异常（本地已落库，忽略）: %s" % (key, str(e)[:160]))
        return {"ok": False, "error": str(e)[:160]}
