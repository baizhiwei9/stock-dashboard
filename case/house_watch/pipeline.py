# -*- coding: utf-8 -*-
"""house_watch 的 emit 钩子：房价监测的规模与阈值搬成指标点。

2026-12-01：原 metrics 为空、points 空；这里交监测城市数、告警城市数、跌幅阈值。
data/market.json 由 fetch 阶段落盘（含 asof / threshold / cities / alerts）。
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, "data")


def emit(ctx):
    f = os.path.join(D, "market.json")
    if not os.path.exists(f):
        ctx.log("缺 data/market.json，无点可交")
        return []
    d = json.load(open(f, encoding="utf-8"))
    obs = str(d.get("asof") or "")[:10]
    if not obs:
        ctx.log("market.json 缺 asof")
        return []
    alerts = d.get("alerts") or []
    cities = d.get("cities") or {}
    n_alert = len(alerts) if isinstance(alerts, (list, dict)) else 0
    pts = [
        {"key": "house.cities.n", "value_num": float(len(cities)), "obs_date": obs},
        {"key": "house.alerts.n", "value_num": float(n_alert), "obs_date": obs},
    ]
    thr = d.get("threshold")
    if isinstance(thr, (int, float)) and thr == thr:
        pts.append({"key": "house.threshold", "value_num": float(thr), "obs_date": obs})
    ctx.log("房价监测 %d 条（城市 %d / 告警 %d）" % (len(pts), len(cities), n_alert))
    return pts
