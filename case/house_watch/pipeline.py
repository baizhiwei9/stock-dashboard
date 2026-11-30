# -*- coding: utf-8 -*-
"""house_watch 的 emit 钩子（2026-12-01 统一标准：只读 SQLite）。

fetch 阶段落的 data/market.json 是「源」，这里按日期写进 data/house_watch.db
（points 存当期指标；series 存各城市跌幅序列），emit 再从库里读最新一日。
"""
import json
import os

import casedb   # case/_lib 已在 sys.path

KEYS = ["house.cities.n", "house.alerts.n", "house.threshold"]


def _ingest(ctx, conn):
    f = os.path.join(ctx.dir, "data", "market.json")
    if not os.path.exists(f):
        return 0
    d = json.load(open(f, encoding="utf-8"))
    obs = str(d.get("asof") or "")[:10]
    if len(obs) != 10:
        return 0
    alerts = d.get("alerts") or []
    cities = d.get("cities") or {}
    rows = [
        {"key": "house.cities.n", "value_num": float(len(cities)), "obs_date": obs},
        {"key": "house.alerts.n", "value_num": float(len(alerts)), "obs_date": obs},
    ]
    thr = d.get("threshold")
    if isinstance(thr, (int, float)) and thr == thr:
        rows.append({"key": "house.threshold", "value_num": float(thr), "obs_date": obs})
    # 各城市当期涨跌幅进 series（日期来自 asof）
    if isinstance(cities, dict):
        for name, info in cities.items():
            v = info.get("chg") if isinstance(info, dict) else None
            if isinstance(v, (int, float)) and v == v:
                casedb.upsert_series(conn, "house.city.%s" % name, [(obs, float(v))])
    return casedb.upsert_points(conn, rows, source="market.json")


def emit(ctx):
    conn = casedb.connect(ctx.dir, ctx.key)
    try:
        n = _ingest(ctx, conn)
        pts = casedb.read_latest(conn, KEYS)
        ctx.log("入库 %d 行，读库输出 %d 条指标" % (n, len(pts)))
        return pts
    finally:
        conn.close()
