# -*- coding: utf-8 -*-
"""credit_spread_weekly 的 emit 钩子：把 monitor.db 里最新一批告警搬成指标点。

2026-12-01：原 metrics 为空；这里读 alerts 表每个 indicator_key 的最新一行，
把 "1318.0bp" / "0.99%" / "2.96T" / "0B" 这类字符串里的数值取出来当 value_num，
单位在 task.json 的 metrics 定义里声明；单位换算（T/B/%/bp）在这里做，
不改变原值量级：% 与 bp 直接取数值，T/B 只去后缀。
"""
import os
import re
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, "data")

# indicator_key -> 指标 key（与 task.json 的 metrics 对齐）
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


def emit(ctx):
    db = os.path.join(D, "monitor.db")
    if not os.path.exists(db):
        ctx.log("缺 data/monitor.db，无点可交")
        return []
    conn = sqlite3.connect(db)
    try:
        rows = conn.execute(
            "SELECT indicator_key, current_value, alert_date FROM alerts "
            "ORDER BY id DESC").fetchall()
    except sqlite3.Error as e:
        ctx.log("读 alerts 失败：%s" % e)
        return []
    finally:
        conn.close()
    seen, pts = set(), []
    for key, val, d in rows:
        mk = MAP.get(key)
        if not mk or mk in seen:
            continue
        v = _num(val)
        obs = str(d or "")[:10]
        if v is None or not obs:
            continue
        seen.add(mk)
        pts.append({"key": mk, "value_num": v, "obs_date": obs})
    ctx.log("信用利差/流动性 %d 条" % len(pts))
    return pts
