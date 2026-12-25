#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""publish.py — 把 case 任务的产出写入 DataHub tech 指标仓

数据链路：
    case/<key>/out/latest.json  →  publish.py  →  data_hub.tech 指标仓  →  build.py 渲染

写入契约以 DataHub `data_hub/tech/CONTRACT.md` 为准（v1.0）：

    from data_hub.tech import write_points, start_run, finish_run
    rows = [{"metric_key": "chanlun.bull_score", "security_id": "000300.SH",
             "obs_date": "2026-11-23", "value_num": 62.0,
             "quality": "ok", "meta_json": {...}}]
    n_ok, n_missing = write_points(rows, producer="case/<key>")

quality 只允许 ok / missing / stale / estimated；不传时 DataHub 按值自动推断。
算不出来写 missing，**不补零、不用旧值顶替**。

risk_level / risk_note 原样透传给 DataHub（标签由任务自己判断，publish 不重算）：
    risk_level 只允许 none / opportunity / risk / alert，兼容 warning→risk、严重→alert、
    机会→opportunity 等旧写法；未知档位直接报错，避免标签被静默丢掉。

任务侧 out/latest.json 允许简写（publish 负责转成上面的原生字段）：

    {"as_of": "2026-11-23",
     "points": [{"key": "chanlun.bull_score", "sec": "000300.SH",
                 "value": 62.0, "obs_date": "2026-11-23",
                 "quality": "ok", "name": "缠论评分", "dec": 0}]}

也接受原生写法（metric_key / security_id / value_num / value_text）。

用法：
    python3 case/_lib/publish.py --task tech_consensus
    python3 case/_lib/publish.py --all
    python3 case/_lib/publish.py --all --dry-run
    python3 case/_lib/publish.py --all --snapshot     # 写完后推云盘快照
"""
from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import sys
from typing import Dict, List, Optional, Tuple

# 落库成功后把同一批行推一份到「总服务器」/api（多机汇总）。
# 默认开启、零配置；云主机自己识别为总服务器后跳过。任何异常都不影响本地落库。
try:
    from ingest_forward import forward as _forward_to_hub
except ImportError:                                           # 被当包导入时
    try:
        from .ingest_forward import forward as _forward_to_hub
    except ImportError:
        def _forward_to_hub(key: str, rows: List[Dict]) -> Dict:   # 模块缺失不影响主流程
            return {"skipped": "no module"}

HERE = os.path.dirname(os.path.abspath(__file__))
CASE_DIR = os.path.dirname(HERE)
ROOT = os.path.dirname(CASE_DIR)

QUALITIES = ("ok", "missing", "stale", "estimated")
# DataHub metric_points.risk_level 口径；标签由任务侧判断，这里只做档位翻译
RISK_LEVELS = ("none", "opportunity", "risk", "alert")
RISK_ALIASES = {
    "warn": "risk", "warning": "risk", "预警": "risk", "风险": "risk",
    "severe": "alert", "严重": "alert", "告警": "alert",
    "机会": "opportunity", "中性": "none", "": "none",
}
# DataHub 里的写入口（顶层导出优先，其次是 store 模块）
WRITER_NAMES = (
    "write_points", "upsert_points", "write_point", "put_points",
    "write_metrics", "upsert_metrics", "append_points",
)


def _read_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write_json(path: str, obj) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def task_dir(key: str) -> str:
    """任务目录：与 runner.load_task 走同一个 resolve_task_dir。

    2026-12-01：原先只拼 CASE_DIR → 私有任务（CASE_EXTRA_DIRS 挂进来）永远
    「缺少 case/<key>/out/latest.json」，指标一行都落不了库，页面全空白。
    2026-12-11：迁移遗留副本与 runner 的选目录规则必须一致，否则 emit 写新
    目录、publish 读旧目录，退出 0 但落的是旧数据。
    """
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import case_registry as CR
        d = CR.resolve_task_dir(key)
        if d:
            return d
    except Exception:
        pass
    return os.path.join(CASE_DIR, key)


def normalize(points: List[Dict], default_obs: str = "") -> Tuple[List[Dict], List[str]]:
    """把关卡的简写字段转成 DataHub 原生字段，并做校验。"""
    rows: List[Dict] = []
    errs: List[str] = []
    for i, it in enumerate(points):
        if not isinstance(it, dict):
            errs.append("points[%d] 不是对象" % i)
            continue
        mk = it.get("metric_key") or it.get("key")
        sid = it.get("security_id")
        if sid is None:
            sid = it.get("sec") or ""
        obs = str(it.get("obs_date") or default_obs or "")
        if not mk:
            errs.append("points[%d] 缺 metric_key/key" % i)
            continue
        if not obs:
            errs.append("points[%d] 缺 obs_date（且 as_of 也没给）" % i)
            continue
        q = it.get("quality") or ""
        if q and q not in QUALITIES:
            errs.append("points[%d] quality=%r 不在 %s" % (i, q, "/".join(QUALITIES)))
            continue
        vnum = it.get("value_num", it.get("value"))
        vtext = it.get("value_text")
        if vnum is not None and not isinstance(vnum, (int, float)):
            errs.append("points[%d] value_num 不是数字" % i)
            continue
        if isinstance(vnum, float) and not math.isfinite(vnum):
            errs.append("points[%d] value_num 不是有限数（NaN/Inf）" % i)
            continue
        if vnum is None and vtext is None and q == "ok":
            errs.append("points[%d] quality=ok 但没有 value_num/value_text" % i)
            continue
        if vnum is None and vtext is None and not q:
            q = "missing"
        raw_lv = it.get("risk_level")
        lv = ""
        if raw_lv is not None:
            lv = str(raw_lv).strip().lower()
            lv = RISK_ALIASES.get(lv, lv)
            if lv not in RISK_LEVELS:
                errs.append("points[%d] risk_level=%r 不在 %s"
                            % (i, raw_lv, "/".join(RISK_LEVELS)))
                continue
        row: Dict = {"metric_key": mk, "security_id": sid, "obs_date": obs}
        if vnum is not None:
            row["value_num"] = float(vnum)
        if vtext is not None:
            row["value_text"] = str(vtext)
        if q:
            row["quality"] = q
        if lv:
            row["risk_level"] = lv
        note = it.get("risk_note")
        if note not in (None, ""):
            row["risk_note"] = str(note)
        if isinstance(it.get("meta_json"), dict):
            row["meta_json"] = it["meta_json"]
        rows.append(row)
    return rows, errs


def load_out(key: str) -> Tuple[Optional[Dict], List[Dict], List[str]]:
    """读 out/latest.json，返回 (payload, rows, errors)。"""
    p = os.path.join(task_dir(key), "out", "latest.json")
    if not os.path.isfile(p):
        return None, [], ["缺少 %s（任务还没产出）" % os.path.relpath(p, ROOT)]
    d = _read_json(p, None)
    if not isinstance(d, dict):
        return None, [], ["out/latest.json 不是 JSON 对象"]
    pts = d.get("points")
    if not isinstance(pts, list) or not pts:
        return None, [], ["out/latest.json 的 points 为空或不是数组"]
    rows, errs = normalize(pts, str(d.get("as_of") or ""))
    return d, rows, errs


def resolve_writer(spec: Optional[str] = None):
    """返回 (writer, 说明)。优先 data_hub.tech 顶层导出的 write_points。"""
    try:
        mod = importlib.import_module("data_hub.tech")
    except Exception as e:                                      # noqa: BLE001
        return None, ("导入 data_hub.tech 失败：%s。把 DataHub 根目录加进 PYTHONPATH"
                      % e), None
    start = getattr(mod, "start_run", None)
    finish = getattr(mod, "finish_run", None)
    snap = getattr(mod, "snapshot", None)
    if spec:
        name = spec
    else:
        name = ""
        for holder in (mod, getattr(mod, "store", None)):
            if holder is None:
                continue
            for nm in WRITER_NAMES:
                if callable(getattr(holder, nm, None)):
                    name = nm
                    break
            if name:
                break
    if not name:
        return None, ("data_hub.tech 没找到写入口（试过 %s）。按 CONTRACT.md 应为 "
                      "write_points(rows, producer=...)" % "/".join(WRITER_NAMES)), None
    fn = getattr(mod, name, None)
    if not callable(fn):
        return None, "data_hub.tech 没有 %s" % name, None
    return fn, "data_hub.tech.%s" % name, (start, finish, snap)


def split_rows_by_domain(rows: List[Dict]) -> Dict[str, List[Dict]]:
    """按 metric_key 判域拆批。

    data_hub 的 ``upsert_points`` 规定「一批只能落一个域库」，混域直接
    ``ValueError``；而一个 case 的指标天然可能跨域（realestate_daily 的
    ``re.*`` 属 house、``macro.tsf.*`` 属 edb，社融章节取数恢复后就是 14 行）。
    这里先分域再逐批写；单域时仍是一批，与原来行为一致。data_hub 不可用时
    整体作一批交给 writer（保持旧语义）。
    """
    try:
        from data_hub.storage.router import domain_of_metric_key
    except Exception:                                           # noqa: BLE001
        return {"": rows}
    groups: Dict[str, List[Dict]] = {}
    for r in rows:
        try:
            dom = domain_of_metric_key(r.get("metric_key") or "", strict=False) or ""
        except Exception:                                       # noqa: BLE001
            dom = ""
        groups.setdefault(dom, []).append(r)
    return groups


def call_writer(fn, rows: List[Dict], producer: str) -> Tuple[Optional[int], Optional[int]]:
    """按 CONTRACT 调用 write_points(rows, producer=...) -> (n_ok, n_missing)。"""
    try:
        ret = fn(rows, producer=producer)
    except TypeError:
        ret = fn(rows)
    if isinstance(ret, tuple) and len(ret) == 2:
        return ret[0], ret[1]
    return None, None


def backfill_metrics(key: str, rows: List[Dict], pts: List[Dict]) -> int:
    """把写进去的 (metric_key, security_id) 回填 task.json 的 metrics，面板据此渲染。"""
    tj = os.path.join(task_dir(key), "task.json")
    t = _read_json(tj, None)
    if not isinstance(t, dict):
        return 0
    name_of = {}
    for p in pts:
        mk = p.get("metric_key") or p.get("key")
        if mk and p.get("name"):
            name_of[mk] = p["name"]
    cur = t.get("metrics") or []
    seen = {(m.get("key"), m.get("sec")) for m in cur if isinstance(m, dict)}
    added = 0
    for r in rows:
        pair = (r["metric_key"], r.get("security_id") or "")
        if pair in seen:
            continue
        # 2026-12-01 修：task.json 里已按分组声明过（如 sec="CYCLE.PHASE"），回填却拿
        # (key, "") 比对，永远不命中 → 同一个 key 被追加成裸条目（sec 空、name 就是 key），
        # metrics 成倍膨胀（cycle_monitor 23 个变 47 个，页面出现重复格）。
        # 空 sec 只是「不知道分组」的兜底，已有同 key 声明时不该再追加。
        if not r.get("security_id") and any(k == r["metric_key"] for k, _ in seen):
            continue
        m = {"key": r["metric_key"], "sec": r.get("security_id") or "",
             "name": name_of.get(r["metric_key"]) or r["metric_key"]}
        for src, dst in (("unit", "unit"), ("dec", "dec"), ("color", "color")):
            pass
        cur.append(m)
        seen.add(pair)
        added += 1
    if added:
        t["metrics"] = cur
        _write_json(tj, t)
    return added


def publish_one(key: str, dry: bool, writer_spec: Optional[str],
                do_snapshot: bool = False) -> Dict:
    payload, rows, errs = load_out(key)
    if errs:
        return {"key": key, "ok": False, "msg": "；".join(errs[:3])}
    n_ok = sum(1 for r in rows if (r.get("quality") or "ok") == "ok")
    n_missing = len(rows) - n_ok
    if dry:
        return {"key": key, "ok": True,
                "msg": "dry-run：%d 行（ok %d / 非 ok %d），未落库"
                       % (len(rows), n_ok, n_missing)}
    fn, label, extras = resolve_writer(writer_spec)
    if fn is None:
        return {"key": key, "ok": False, "msg": label}
    start, finish, snap = extras or (None, None, None)
    producer = "case/%s" % key
    run_id = None
    if callable(start):
        try:
            run_id = start(producer)
        except Exception:                                       # noqa: BLE001
            run_id = None
    groups = split_rows_by_domain(rows)
    got_ok = got_missing = 0
    _unknown = False
    for _dom, _part in groups.items():
        try:
            _ok, _miss = call_writer(fn, _part, producer)
        except Exception as e:                                  # noqa: BLE001
            return {"key": key, "ok": False,
                    "msg": "写入失败（%s%s）：%s"
                           % (label, "" if not _dom else "，域 %s" % _dom, e)}
        if _ok is None:
            _unknown = True
            continue
        got_ok += _ok
        got_missing += _miss or 0
    if _unknown:                    # writer 不回计数时保持旧语义：以准备行数为准
        got_ok, got_missing = None, None
    if callable(finish) and run_id is not None:
        try:
            finish(run_id, str(payload.get("as_of") or rows[0]["obs_date"]),
                   got_ok if got_ok is not None else n_ok,
                   got_missing if got_missing is not None else n_missing, "ok", "case publish")
        except Exception:                                       # noqa: BLE001
            pass
    if do_snapshot and callable(snap):
        try:
            snap()
        except Exception:                                       # noqa: BLE001
            pass
    added = backfill_metrics(key, rows, payload.get("points") or [])
    if not getattr(publish_one, "_synced", False):
        _sync_out_template(key)
        publish_one._synced = True
    # 真实落库行数：writer 返回 (n_ok, n_missing) 时以它为准，不能拿「准备写的行数」充数。
    # 一行都没写进去还报 ok=True，下游 runner/scheduler 会把 rc=0 记成成功，
    # health 连败清零、看板永远全绿 —— 失败静默的反面就是假成功。
    written = got_ok if got_ok is not None else n_ok
    # 2026-12-01：失败判定改成「真的一行都没写」。原先 got_ok<=0 就算失败，把
    # 「整批都是 quality=missing 的合法 NA 行」也判成失败（xq_watch 9 条 missing
    # 被拒写就是这个原因，不是 DataHub 拒绝）。missing 行按契约为有效写入，
    # 只统计 ok 会把「写了 NA」误报成「什么都没写」。
    got_total = n_ok + n_missing if got_ok is None else got_ok + (got_missing or 0)
    if got_ok is not None and len(rows) > 0 and got_total <= 0:
        return {"key": key, "ok": False,
                "msg": "写入 0 行（准备 %d 行，ok %s / missing %s）via %s，回填 metrics +%d"
                       % (len(rows), got_ok, got_missing, label, added)}
    # 本地已落定 → 优先写 Async Dashboard（配了 ASYNC_DASHBOARD_URL/STATE 才生效）；
    # 没配/框架没装 → 保持 PR237 的总服务器转发，两条链路不重复推同一批行。
    fwd: Optional[Dict] = None
    fw_res: Dict = {}
    try:
        import async_dashboard_adapter as _adh
        fw_res = _adh.forward_after_publish(key, rows)
    except Exception:                                          # noqa: BLE001
        fw_res = {}
    if not fw_res or fw_res.get("skipped"):
        try:
            fwd = _forward_to_hub(key, rows)
        except Exception:                                      # noqa: BLE001
            fwd = None
    msg = ("写入 %d 行（ok %s）via %s，回填 metrics +%d"
           % (len(rows), written, label, added))
    if fw_res.get("ok"):
        n_fw = (fw_res.get("written")
                or (fw_res.get("resp") or {}).get("written") or len(rows))
        if fw_res.get("synced"):
            msg += "，已写 Async Dashboard %s 行（已同步）" % n_fw
        else:
            msg += "，已写 Async Dashboard %s 行（待同步 %s）" % (
                n_fw, fw_res.get("pending", "?"))
    elif fw_res.get("error"):
        msg += "（Async Dashboard 失败：%s）" % str(fw_res.get("error"))[:80]
    if fwd and fwd.get("ok"):
        msg += "，已推送总服务器 %s 行" % fwd.get("rows")
    # 落盘/同步回执留档：任务脚本与看板据此在页面上标出「进了库、也同步到了主站」，
    # 不再只活在日志里（2026-12-07 用户要求在当前页面可见）。
    try:
        _p = os.path.join(task_dir(key), "out", "sync.json")
        os.makedirs(os.path.dirname(_p), exist_ok=True)
        _write_json(_p, {
            "key": key, "rows": len(rows), "written": written,
            "async_dashboard": {k: fw_res.get(k) for k in
                                ("ok", "via", "synced", "pending", "error")},
            "hub": ({k: (fwd or {}).get(k) for k in ("ok", "written", "rows")}
                    if fwd else {}),
            "msg": msg})
    except Exception:                                           # noqa: BLE001
        pass
    return {"key": key, "ok": True, "msg": msg,
            "forwarded": (fwd or {}).get("rows")}


def _sync_out_template(key: str) -> None:
    """把标准输出模板放到任务目录，供任务脚本照着写 out/latest.json。"""
    tdir = task_dir(key)
    if not os.path.isdir(tdir):
        return
    sample = {
        "as_of": "YYYY-MM-DD",
        "points": [
            {"key": "chanlun.bull_score", "sec": "000300.SH", "value": 62.0,
             "obs_date": "YYYY-MM-DD", "quality": "ok", "name": "缠论评分", "dec": 0},
            {"key": "chanlun.signal", "sec": "000300.SH", "value_text": "B2",
             "obs_date": "YYYY-MM-DD", "quality": "ok", "name": "最近买卖点"},
            {"key": "rmt.ar5", "sec": "000300.SH", "obs_date": "YYYY-MM-DD",
             "quality": "missing", "meta_json": {"reason": "样本不足"}},
        ],
    }
    p = os.path.join(tdir, "out", "latest.sample.json")
    if os.path.isfile(p):
        return
    os.makedirs(os.path.dirname(p), exist_ok=True)
    _write_json(p, sample)


def all_keys() -> List[str]:
    """所有任务 key：case/ + CASE_EXTRA_DIRS（与 task_dir 同一套找法）。

    2026-12-02：原先只 listdir(CASE_DIR) → `--all` 永远发不到 CASE_EXTRA_DIRS
    挂进来的私有任务（task_dir 认得出，all_keys 认不出，私有页指标一行都落不了库）。
    """
    out: List[str] = []
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import case_registry as CR
        seen = set()
        for key, _d, _src in CR.iter_task_candidates(None):
            if key not in seen:
                seen.add(key)
                out.append(key)
        return out
    except Exception:
        pass
    roots = [CASE_DIR]
    extra = (os.environ.get("CASE_EXTRA_DIRS") or "").replace(";", ":")
    for p in extra.split(":"):
        p = p.strip()
        if p and os.path.isdir(p) and p not in roots:
            roots.append(p)
    seen = set()
    for root in roots:
        try:
            names = sorted(os.listdir(root))
        except OSError:
            continue
        for n in names:
            if n.startswith("_") or n.startswith(".") or n in seen:
                continue
            if os.path.isfile(os.path.join(root, n, "task.json")):
                out.append(n)
                seen.add(n)
    return out


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", default="")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--snapshot", action="store_true", help="写完推云盘快照")
    ap.add_argument("--writer", default="", help="写入口函数名（默认 write_points）")
    args = ap.parse_args(argv)

    keys = all_keys() if args.all else ([args.task] if args.task else [])
    if not keys:
        print("用法：publish.py --task <key> | --all  [--dry-run] [--snapshot]")
        return 1

    res = [publish_one(k, args.dry_run, args.writer or None, args.snapshot) for k in keys]
    bad = [r for r in res if not r["ok"]]
    for r in res:
        print("  %-24s %s  %s" % (r["key"], "OK  " if r["ok"] else "FAIL", r["msg"]))
    print("共 %d 个，成功 %d，失败 %d" % (len(res), len(res) - len(bad), len(bad)))
    if bad and not args.dry_run:
        only_missing = all("缺少" in r["msg"] for r in bad)
        only_writer = all(("写入口" in r["msg"] or "导入 data_hub.tech" in r["msg"]) for r in bad)
        return 1 if only_missing else 2 if only_writer else 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))