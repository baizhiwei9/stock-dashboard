# -*- coding: utf-8 -*-
"""pmi_export 的框架适配（自动生成，可直接改）

由 case/_tools/make_pipeline.py 按入口参数生成：
  · 取数阶段不带 --no-feishu/--no-email，发送单独放 dispatch
  · 指标用 case/_lib/extract.py 扫 out/*.json 自动抽取，需要更细就改下面的 emit()

阶段：fetch → check → emit → dispatch（顺序见 task.json 的 pipeline）
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.normpath(os.path.join(HERE, "..", "_lib"))
for _p in (HERE, LIB):
    if _p not in sys.path:
        sys.path.insert(0, _p)

CMD_FETCH = 'python3 -u run_monthly.py --no-feishu --no-email'
CMD_SEND = 'python3 -u run_monthly.py'
SEC = 'CN.MACRO'
TIMEOUT = 1800


def fetch(ctx):
    ctx.sh(CMD_FETCH, timeout=TIMEOUT, check=True)


def _ingest(ctx, conn):
    """data/pmi.json + data/pmi_analysis.json → SQLite points（月频，观测日=月初一日）。"""
    import json
    import os
    import casedb
    d_dir = os.path.join(ctx.dir, "data")
    f = os.path.join(d_dir, "pmi.json")
    if not os.path.exists(f):
        return 0
    d = json.load(open(f, encoding="utf-8"))
    s = str(d.get("month") or "").replace("-", "")
    if len(s) < 6 or not s[:6].isdigit():
        return 0
    obs = "%s-%s-01" % (s[:4], s[4:6])
    rows = []

    def put_(key, v):
        if isinstance(v, (int, float)) and v == v:
            rows.append({"key": key, "value_num": float(v), "obs_date": obs})

    manu = d.get("manu") or {}
    for src, key in (("PMI", "macro.pmi.manu"), ("production", "macro.pmi.production"),
                     ("new_orders", "macro.pmi.new_orders"), ("new_export", "macro.pmi.new_export"),
                     ("input_price", "macro.pmi.input_price"), ("output_price", "macro.pmi.output_price")):
        put_(key, manu.get(src))
    for name, key in (("services", "macro.pmi.svc_new_orders"), ("construction", "macro.pmi.cons_new_orders")):
        put_(key, (d.get(name) or {}).get("new_orders"))
    fa = os.path.join(d_dir, "pmi_analysis.json")
    if os.path.exists(fa):
        a = json.load(open(fa, encoding="utf-8")) or {}
        put_("macro.pmi.contrib_pct", a.get("contrib_pct"))
        put_("macro.pmi.max_mom", a.get("max_mom"))
    return casedb.upsert_points(conn, rows, source="pmi.json")


def _points_from_pmi():
    """2026-12-01：out/ 无报告 json，改从 data/pmi.json + pmi_analysis.json 直接交分项。"""
    import json
    import os
    d_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    f = os.path.join(d_dir, "pmi.json")
    if not os.path.exists(f):
        return []
    d = json.load(open(f, encoding="utf-8"))
    s = str(d.get("month") or "").replace("-", "")
    if len(s) < 6 or not s[:6].isdigit():
        return []
    obs = "%s-%s-01" % (s[:4], s[4:6])
    pts = []

    def put(key, v):
        if isinstance(v, (int, float)) and v == v:
            pts.append({"key": key, "value_num": float(v), "obs_date": obs})

    manu = d.get("manu") or {}
    for src, key in (("PMI", "macro.pmi.manu"), ("production", "macro.pmi.production"),
                     ("new_orders", "macro.pmi.new_orders"), ("new_export", "macro.pmi.new_export"),
                     ("input_price", "macro.pmi.input_price"), ("output_price", "macro.pmi.output_price")):
        put(key, manu.get(src))
    for name, key in (("services", "macro.pmi.svc_new_orders"), ("construction", "macro.pmi.cons_new_orders")):
        put(key, (d.get(name) or {}).get("new_orders"))
    fa = os.path.join(d_dir, "pmi_analysis.json")
    if os.path.exists(fa):
        a = json.load(open(fa, encoding="utf-8")) or {}
        put("macro.pmi.contrib_pct", a.get("contrib_pct"))
        put("macro.pmi.max_mom", a.get("max_mom"))
    return pts


def emit(ctx):
    from extract import auto_extract
    import casedb
    KEYS = ["macro.pmi.manu", "macro.pmi.production", "macro.pmi.new_orders", "macro.pmi.new_export",
            "macro.pmi.input_price", "macro.pmi.output_price", "macro.pmi.svc_new_orders",
            "macro.pmi.cons_new_orders", "macro.pmi.contrib_pct", "macro.pmi.max_mom"]
    conn = casedb.connect(ctx.dir, ctx.key)
    try:
        n = _ingest(ctx, conn)
        points = casedb.read_latest(conn, KEYS)
        ctx.log("入库 %d 行，读库输出 %d 条指标" % (n, len(points)))
    finally:
        conn.close()
    if not points:
        points = auto_extract(ctx, sec=SEC) or []
    if not points:
        ctx.warn("没有抽到可展示的指标", [
            "out/ 下没有可解析的 json 产物",
            "任务还在跑的话，面板这一格会是空的"], "warn")
    return points


def dispatch(ctx):
    ctx.sh(CMD_SEND, timeout=TIMEOUT, check=False)
