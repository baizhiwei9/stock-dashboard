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
# tushare 同一 token 不允许并发多进程/IP：取数要经 DataHub EDB 刷新（含 tushare 通道），
# 整段串到统一锁上，别和别的任务同时打 tushare。
TUSHARE_LOCK = "/tmp/dumate-tushare.lock"


def fetch(ctx):
    ctx.sh("flock -w 7200 %s -c '%s'" % (TUSHARE_LOCK, CMD_FETCH),
           timeout=TIMEOUT, check=True)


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


def _pmi_inputs(ctx):
    """读 data/pmi.json 与 data/pmi_analysis.json → (pmi, analysis, obs)。"""
    import json
    import os
    d_dir = os.path.join(ctx.dir, "data")
    fp = os.path.join(d_dir, "pmi.json")
    if not os.path.exists(fp):
        return None, {}, ""
    d = json.load(open(fp, encoding="utf-8")) or {}
    s = str(d.get("month") or "").replace("-", "")
    obs = "%s-%s-01" % (s[:4], s[4:6]) if (len(s) >= 6 and s[:6].isdigit()) else ""
    fa = os.path.join(d_dir, "pmi_analysis.json")
    a = json.load(open(fa, encoding="utf-8")) or {} if os.path.exists(fa) else {}
    return d, a, obs


def _fill_missing(points, keys, obs, analysis):
    """本月没数（或库里只剩上月旧值）的键，补一条 quality=missing + 原因的行。

    两个坑都在这里收掉：
      · 算不出来就整键不写 → 库里这个 key 0 行，面板那格永远空白，也看不出
        是「缺数据」还是「口径不适用」（macro.pmi.contrib_pct 就这么空了整月）；
      · read_latest 取的是「该键最新一行」，本月缺数时会端出**上月旧值**当本月值
        （旧值顶替，CONTRACT 明令禁止）—— 所以观测日对不上本月的一律换掉。
    缺就是缺：写 missing + 原因，不填 0、不拿旧值顶上。
    """
    if not obs:
        return points
    by = {p.get("key"): p for p in points}
    reason_of = {
        "macro.pmi.contrib_pct": (analysis.get("contrib_reason")
                                  or "本月贡献占比无定义（ΔPMI 或分项权重缺）"),
        "macro.pmi.max_mom": "本月分项环比缺值，最大变动无定义",
    }
    out = list(points)
    for key in keys:
        cur = by.get(key) or {}
        if cur.get("obs_date") == obs and cur.get("value_num") is not None:
            continue
        out = [p for p in out if p.get("key") != key]
        out.append({"key": key, "obs_date": obs, "quality": "missing",
                    "meta_json": {"reason": reason_of.get(key)
                                  or "本月该分项在 pmi.json 里为空（EDB 未登记），不用上月值硬凑"}})
    return out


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
    _d, _a, _obs = _pmi_inputs(ctx)
    points = _fill_missing(points, KEYS, _obs, _a)
    n_miss = sum(1 for p in points if (p.get("quality") or "ok") != "ok")
    if n_miss:
        ctx.log("本月缺数 %d 个键按 quality=missing 落库（不填 0、不用旧值顶替）" % n_miss)
    if not points:
        ctx.warn("没有抽到可展示的指标", [
            "out/ 下没有可解析的 json 产物",
            "任务还在跑的话，面板这一格会是空的"], "warn")
    return points


def dispatch(ctx):
    ctx.sh(CMD_SEND, timeout=TIMEOUT, check=False)
