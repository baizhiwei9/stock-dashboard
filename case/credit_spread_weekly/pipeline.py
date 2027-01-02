# -*- coding: utf-8 -*-
"""credit_spread_weekly 的 emit 钩子（2026-12-01 统一标准：SQLite）。

本任务原本已有 SQLite（data/monitor.db 的 alerts 表，含 alert_date）。
这里在同一库里建 points/series 标准表：把 alerts 的字符串值（"1318.0bp"）解析成
数值、按 alert_date 写进 points，emit 只读 points。原 alerts 表保留不动。
"""
import os
import re
import sqlite3

import casedb   # case/_lib 已在 sys.path
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

MAP = {
    "us_credit_l2_ig_oas": "credit.us.ig_oas",
    "us_credit_l2_hy_oas": "credit.us.hy_oas",
    "us_credit_l2_ccc_oas": "credit.us.ccc_oas",
    "us_credit_l2_hy_ig_spread": "credit.us.hy_ig_spread",
    "us_credit_l2_ccc_ig_spread": "credit.us.ccc_ig_spread",
    "us_usd_rrp": "credit.rrp",
    "us_usd_reserves": "credit.reserves",
}


def _num(s):
    m = re.search(r"-?\d+(?:\.\d+)?", str(s or ""))
    return float(m.group()) if m else None


def _ingest(ctx, conn):
    db = os.path.join(ctx.dir, "data", "monitor.db")
    if not os.path.exists(db):
        return 0
    src = akdb.connect(db)
    try:
        rows = src.execute(
            "SELECT indicator_key, current_value, alert_date FROM alerts ORDER BY id DESC").fetchall()
    finally:
        src.close()
    pts, seen = [], set()
    for key, val, d in rows:
        mk = MAP.get(key)
        obs = str(d or "")[:10]
        v = _num(val)
        if not mk or mk in seen or v is None or len(obs) != 10:
            continue
        seen.add(mk)
        pts.append({"key": mk, "value_num": v, "obs_date": obs})
    n = casedb.upsert_points(conn, pts, source="monitor.db/alerts")
    for p in pts:
        casedb.upsert_series(conn, "credit.series.%s" % p["key"], [(p["obs_date"], p["value_num"])])
    return n


def emit(ctx):
    conn = casedb.connect(ctx.dir, ctx.key, path=os.path.join(ctx.dir, "data", "monitor.db"))
    try:
        n = _ingest(ctx, conn)
        pts = casedb.read_latest(conn, list(MAP.values()))
        ctx.log("入库 %d 行，读库输出 %d 条指标" % (n, len(pts)))
        return pts
    finally:
        conn.close()
