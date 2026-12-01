#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""liquidity_monitor · StandAlone（一天跑多次）

为什么不在 case/ 里
==================
大佬 2026-12-01 定的规矩：**一天执行好几次的任务放 StandAlone，不放 case/ 调度**。
货币流动性的关键数据是分时段到齐的：

    09:20 左右  央行 OMO 公告
    11:00 前后  SHIBOR 当日定盘
    16:30 之后  DR007 / FR007 收盘定型

所以这条要跑两次以上（默认 11:10 / 17:10），属于高频监控 → StandAlone：
由 crontab 直接调，不进 scheduler。

但仍然**落 DataHub 指标仓**，看板 05 流动性板块照常显示。

用法
====
    python3 standalone/liquidity_monitor/run.py                # 算 + 落库（默认不推送）
    python3 standalone/liquidity_monitor/run.py --push         # 额外推送（data_hub.notify）
    python3 standalone/liquidity_monitor/run.py --no-write     # 只算，不落库（调试）
    LIQ_PUSH=1 python3 standalone/liquidity_monitor/run.py     # 环境变量方式开推送

crontab（工作日两次）：
    10 11 * * 1-5 cd /root/ghwork/stock-dashboard && python3 standalone/liquidity_monitor/run.py >> .cache/liquidity_monitor.log 2>&1
    10 17 * * 1-5 cd /root/ghwork/stock-dashboard && python3 standalone/liquidity_monitor/run.py >> .cache/liquidity_monitor.log 2>&1
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))          # stock-dashboard 根
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# 2026-12-02：不再写死「workspace/optstack」——DataHub 要么 pip 装过，
# 要么由 DATAHUB_WS / config.env 指路，统一交给 _shared 处理（可迁移）。
sys.path.insert(0, os.path.dirname(HERE))          # stock-dashboard/standalone
import _shared as _S                                # noqa: E402

WS = _S.workspace()
# liq_core 的 WORKSPACE 也读 env；这里统一成 _shared 解析出的结果（换机部署不漂移）
os.environ.setdefault("OPENCLAW_WORKSPACE", WS)
try:
    _S.datahub_import()                             # 装了就挂好 sys.path
except ImportError as _e:
    print("[liquidity_monitor] ⚠️ %s" % _e)
HUB = os.environ.get("DATAHUB_WS") or os.path.join(WS, "optstack")
if os.path.isdir(HUB) and HUB not in sys.path:
    sys.path.insert(0, HUB)

SEC = "CN.LIQ"
POLICY_RATE = 1.50          # 7 天逆回购政策利率（%）


# ── 一、取数 + 出报告 ─────────────────────────────────────────────────────
def build():
    import liq_core
    report, data = liq_core.build_report()
    clean = {k: v for k, v in (data or {}).items()
             if v is None or isinstance(v, (int, float, str))}
    return report, clean


def render_md(as_of, d):
    j = d.get("judgment") or "待观察"
    emoji = {"宽松延续": "🟢", "边际收紧": "🔴"}.get(j, "🟡")
    rows = [("dr", "DR001（银行间加权）", "%.3f%%"),
            ("r7d", "DR007（7天）", "%.3f%%"),
            ("fr007", "FR007（质押式）", "%.3f%%"),
            ("on", "SHIBOR O/N", "%.3f%%"),
            ("r3m", "SHIBOR 3M", "%.3f%%"),
            ("r1y", "SHIBOR 1Y", "%.3f%%"),
            ("lpr1y", "LPR 1Y", "%.2f%%"),
            ("lpr5y", "LPR 5Y", "%.2f%%")]
    out = ["## 💧 货币流动性 · %s %s %s" % (as_of, emoji, j), ""]
    omo = d.get("omo_net")
    if isinstance(omo, (int, float)):
        out.append("· **近5日逆回购** %+.0f 亿元" % omo)
    for key, label, fmt in rows:
        v = d.get(key)
        if not isinstance(v, (int, float)):
            continue
        tail = ""
        if key == "r7d":
            tail = "（偏离政策利率 %+.0fbp）" % ((v - POLICY_RATE) * 100)
        out.append("· **%s** %s%s" % (label, fmt % v, tail))
    out += ["", "> 央行官网（OMO/MLF）/ tushare pro（SHIBOR·回购·LPR）"]
    return "\n".join(out)


# ── 二、指标点 ───────────────────────────────────────────────────────────
def points_of(as_of, d):
    pts = []

    def num(src, key, name, dec=3, unit=""):
        v = d.get(src)
        p = {"key": key, "sec": SEC, "obs_date": as_of, "name": name, "dec": dec}
        if unit:
            p["unit"] = unit
        if isinstance(v, (int, float)):
            p.update(value=float(v), quality="ok")
        else:
            p.update(quality="missing")
        pts.append(p)

    num("omo_net", "liq.cash.omo_5d_net", "近5日逆回购净投放", 0, "亿元")
    num("r7d", "liq.cash.dr007", "DR007", 3, "%")
    num("fr007", "liq.cash.fr007", "FR007", 3, "%")
    num("on", "liq.cash.shibor_on", "SHIBOR隔夜", 3, "%")

    r7d = d.get("r7d")
    if isinstance(r7d, (int, float)):
        pts.append({"key": "liq.cash.deviation_bp", "sec": SEC, "obs_date": as_of,
                    "value": round((r7d - POLICY_RATE) * 100, 1), "dec": 1,
                    "quality": "ok", "unit": "bp", "name": "DR007 偏离政策利率"})
    else:
        pts.append({"key": "liq.cash.deviation_bp", "sec": SEC, "obs_date": as_of,
                    "quality": "missing", "name": "DR007 偏离政策利率"})

    j = d.get("judgment")
    note = ("DR007 %.3f%%｜政策利率 %.2f%%｜偏离 %+.0fbp"
            % (r7d, POLICY_RATE, (r7d - POLICY_RATE) * 100)) if isinstance(r7d, (int, float)) else ""
    pts.append({"key": "liq.cash.judgment", "sec": SEC, "obs_date": as_of,
                "value_text": j or "", "quality": "ok" if j else "missing",
                "name": "货币流动性综合判断",
                "risk_level": "risk" if j == "边际收紧" else "none",
                "risk_note": note})
    return pts


# ── 三、落库（DataHub tech 指标仓）───────────────────────────────────────
def write_metrics(as_of, pts):
    try:
        from data_hub import tech
    except Exception as e:                                        # noqa: BLE001
        print("[write] data_hub 不可用，跳落库: %s" % str(e)[:100])
        return None
    rows = []
    for p in pts:
        r = {"metric_key": p["key"], "security_id": p["sec"],
             "obs_date": p.get("obs_date") or as_of,
             "quality": p.get("quality") or "ok"}
        if "value" in p:
            r["value_num"] = p["value"]
        if p.get("value_text"):
            r["value_text"] = p["value_text"]
        meta = {k: p[k] for k in ("name", "unit", "dec", "risk_level", "risk_note")
                if p.get(k) not in (None, "")}
        if meta:
            r["meta_json"] = meta
        if p.get("risk_level"):
            r["risk_level"] = p["risk_level"]
        if p.get("risk_note"):
            r["risk_note"] = p["risk_note"]
        rows.append(r)
    try:
        n_ok, n_missing = tech.write_points(rows, producer="standalone/liquidity_monitor")
        print("[write] 指标仓：ok %s / 缺失 %s" % (n_ok, n_missing))
        return n_ok
    except Exception as e:                                        # noqa: BLE001
        print("[write] 落库失败: %s" % str(e)[:160])
        return None


# ── 四、推送（默认关）────────────────────────────────────────────────────
def push(md, d, force=False):
    j = d.get("judgment")
    r7d = d.get("r7d")
    dev = (r7d - POLICY_RATE) * 100 if isinstance(r7d, (int, float)) else None
    risky = (j == "边际收紧") or (dev is not None and dev > 30)
    want = os.environ.get("LIQ_PUSH", "").strip() in ("1", "true", "yes")
    if not (force or want or risky):
        print("[push] 跳过：未传 --push、未设 LIQ_PUSH=1，且资金面未转紧")
        return True
    try:
        from data_hub import notify
        try:
            # data_hub.notify 带 machine/task 参数（#215）时，标题自动带【机器名·货币流动性】
            res = notify.send("💧 货币流动性", md, task="货币流动性")
        except TypeError:               # 旧版 notify 没有 task 参数：退回普通 send
            res = notify.send("💧 货币流动性", md)
        chs = {k: (v or {}).get("ok") for k, v in (res.get("channels") or {}).items()}
        print("[push] %s" % chs)
        return any(chs.values())
    except Exception as e:                                        # noqa: BLE001
        print("[push] 失败: %s" % str(e)[:160])
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true", help="推送（默认只在资金面转紧时推）")
    ap.add_argument("--no-write", action="store_true", help="不落指标仓")
    ap.add_argument("--json", action="store_true", help="额外打印结构化结果")
    a = ap.parse_args()

    as_of = dt.date.today().isoformat()
    report, d = build()
    md = render_md(as_of, d)
    print(md)

    # 归档：standalone/<task>/out/<date>_<hhmm>.md
    outdir = os.path.join(HERE, "out")
    os.makedirs(outdir, exist_ok=True)
    stamp = dt.datetime.now().strftime("%H%M")
    open(os.path.join(outdir, "%s_%s.md" % (as_of, stamp)), "w",
         encoding="utf-8").write(md + "\n")

    pts = points_of(as_of, d)
    if not a.no_write:
        write_metrics(as_of, pts)
    if a.json:
        print(json.dumps({"as_of": as_of, "data": d, "points": pts},
                         ensure_ascii=False, indent=2))
    ok = push(md, d, force=a.push)   # 资金面转紧 / LIQ_PUSH=1 / --push 三种任一生效
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
