#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""liquidity_monitor —— 货币流动性日报 · 框架适配层（hook 版）

原实现
======
`/root/.openclaw/workspace/scripts/ops/liquidity_monitor.py`（手工跑，无 cron）：
央行官网 OMO/MLF + tushare（SHIBOR / 回购 / LPR）→ 文字日报 + 飞书推送。

迁移后
======
五阶段钩子（task.json 里 `"hook": true`）：

    fetch     liq_core.build_report() → data/stage_fetch.json
    render    结构化 → out/report.md（框架统一卡片用）
    emit      → 指标点（liq.cash.*），由框架落 DataHub 指标仓
    dispatch  有风险才报警；推送默认关（LIQ_PUSH=1 才发，走 data_hub.notify）

指标口径（可复核）
==================
    liq.cash.omo_5d_net    近 5 交易日逆回购净投放（亿元，正=净投放）
    liq.cash.dr007         7 天回购（%）
    liq.cash.fr007         质押式回购 7 天（%）
    liq.cash.shibor_on     SHIBOR 隔夜（%）
    liq.cash.deviation_bp  7天回购相对政策利率偏离（bp，正=偏紧）
    liq.cash.judgment      综合判断（宽松延续 / 待观察 / 边际收紧）
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

SEC = "CN.LIQ"
POLICY_RATE = 1.50          # 7 天逆回购政策利率（%）


def _state(ctx, name):
    p = os.path.join(ctx.data_dir, "stage_%s.json" % name)
    if not os.path.exists(p):
        return None
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return None


def _save(ctx, name, obj):
    os.makedirs(ctx.data_dir, exist_ok=True)
    p = os.path.join(ctx.data_dir, "stage_%s.json" % name)
    json.dump(obj, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return p


# ── fetch ────────────────────────────────────────────────────────────────
def fetch(ctx):
    import datetime as dt
    import liq_core

    report, data = liq_core.build_report()
    clean = {k: (v if isinstance(v, (int, float, str)) or v is None else None)
             for k, v in (data or {}).items()}
    payload = {"as_of": dt.date.today().isoformat(),
               "report_text": report,
               "data": clean}
    _save(ctx, "fetch", payload)
    os.makedirs(ctx.out_dir, exist_ok=True)
    open(os.path.join(ctx.out_dir, "report_raw.txt"), "w",
         encoding="utf-8").write(report)
    ctx.log("取数完成：%d 个字段，正文 %d 行" % (len(clean), len(report.splitlines())))
    return 0


# ── render ───────────────────────────────────────────────────────────────
def render(ctx):
    sf = _state(ctx, "fetch")
    if not sf:
        raise RuntimeError("缺 data/stage_fetch.json，fetch 阶段没跑成功")
    d = sf.get("data") or {}
    j = d.get("judgment") or "待观察"
    emoji = {"宽松延续": "🟢", "边际收紧": "🔴"}.get(j, "🟡")

    rows = [
        ("dr", "DR001（银行间加权）", "%.3f%%", None),
        ("r7d", "DR007（7天）", "%.3f%%", "dev"),
        ("fr007", "FR007（质押式）", "%.3f%%", None),
        ("on", "SHIBOR O/N", "%.3f%%", None),
        ("r3m", "SHIBOR 3M", "%.3f%%", None),
        ("r1y", "SHIBOR 1Y", "%.3f%%", None),
        ("lpr1y", "LPR 1Y", "%.2f%%", None),
        ("lpr5y", "LPR 5Y", "%.2f%%", None),
    ]
    lines = ["## 💧 货币流动性日报 · %s %s %s" % (sf.get("as_of"), emoji, j), ""]
    omo = d.get("omo_net")
    if isinstance(omo, (int, float)):
        lines.append("· **近5日逆回购** %+.0f 亿元" % omo)
    for key, label, fmt, extra in rows:
        v = d.get(key)
        if not isinstance(v, (int, float)):
            continue
        tail = ""
        if extra == "dev":
            tail = "（偏离政策利率 %+.0fbp）" % ((v - POLICY_RATE) * 100)
        lines.append("· **%s** %s%s" % (label, fmt % v, tail))
    lines += ["", "> 数据源：央行官网（OMO/MLF）/ tushare pro（SHIBOR·回购·LPR）"]

    os.makedirs(ctx.out_dir, exist_ok=True)
    p = os.path.join(ctx.out_dir, "report.md")
    open(p, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    _save(ctx, "render", {"as_of": sf.get("as_of"), "judgment": j,
                          "n_lines": len(lines)})
    ctx.log("报告已出：%s（判断 %s）" % (p, j))
    return 0


# ── emit ─────────────────────────────────────────────────────────────────
def emit(ctx):
    sf = _state(ctx, "fetch")
    if not sf:
        raise RuntimeError("emit 拿不到 fetch 结果")
    as_of = sf.get("as_of")
    d = sf.get("data") or {}
    points = []

    def num(src, key, name, dec=3, unit=""):
        v = d.get(src)
        p = {"key": key, "sec": SEC, "obs_date": as_of, "name": name, "dec": dec}
        if unit:
            p["unit"] = unit
        if isinstance(v, (int, float)):
            p.update(value=float(v), quality="ok")
        else:
            p.update(quality="missing")
        points.append(p)

    # ⚠️ liq_core 返回键：on / r7d / fr007 / dr / omo_net（dr≈DR001 代理）
    num("omo_net", "liq.cash.omo_5d_net", "近5日逆回购净投放", 0, "亿元")
    num("r7d", "liq.cash.dr007", "DR007", 3, "%")
    num("fr007", "liq.cash.fr007", "FR007", 3, "%")
    num("on", "liq.cash.shibor_on", "SHIBOR隔夜", 3, "%")

    r7d = d.get("r7d")
    if isinstance(r7d, (int, float)):
        points.append({"key": "liq.cash.deviation_bp", "sec": SEC, "obs_date": as_of,
                       "value": round((r7d - POLICY_RATE) * 100, 1), "dec": 1,
                       "quality": "ok", "name": "DR007 偏离政策利率", "unit": "bp"})
    else:
        points.append({"key": "liq.cash.deviation_bp", "sec": SEC, "obs_date": as_of,
                       "quality": "missing", "name": "DR007 偏离政策利率"})

    j = d.get("judgment")
    risk = {"边际收紧": "risk", "宽松延续": "none", "待观察": "none"}.get(j or "", "none")
    note = ""
    if isinstance(r7d, (int, float)):
        note = "DR007 %.3f%%｜政策利率 %.2f%%｜偏离 %+.0fbp" % (
            r7d, POLICY_RATE, (r7d - POLICY_RATE) * 100)
    points.append({"key": "liq.cash.judgment", "sec": SEC, "obs_date": as_of,
                   "value_text": j or "", "quality": "ok" if j else "missing",
                   "name": "货币流动性综合判断", "risk_level": risk,
                   "risk_note": note})

    n_ok = sum(1 for p in points if p.get("quality") == "ok")
    ctx.log("指标 %d 条（ok %d）" % (len(points), n_ok))
    return points


# ── dispatch ─────────────────────────────────────────────────────────────
def dispatch(ctx):
    """风险才报警；推送默认关（LIQ_PUSH=1 才发，走 data_hub.notify）。"""
    sf = _state(ctx, "fetch") or {}
    d = sf.get("data") or {}
    j = d.get("judgment") or ""
    r7d = d.get("r7d")
    dev_bp = (r7d - POLICY_RATE) * 100 if isinstance(r7d, (int, float)) else None

    if j == "边际收紧" or (dev_bp is not None and dev_bp > 30):
        try:
            import alert
            alert.send(ctx.key, "货币流动性转紧：%s" % (j or "偏离超阈值"),
                       ["DR007 %s｜偏离 %+.0fbp（阈值 +30bp）"
                        % ("%.3f%%" % r7d if isinstance(r7d, (int, float)) else "-",
                           dev_bp if dev_bp is not None else 0)],
                       level="error")
            ctx.log("已记录报警（资金面转紧）")
        except Exception as e:                                    # noqa: BLE001
            ctx.log("报警未记录（alert 不可用）: %s" % str(e)[:80])

    if os.environ.get("LIQ_PUSH", "").strip() not in ("1", "true", "yes"):
        ctx.log("跳过推送：未设 LIQ_PUSH=1")
        return 0
    try:
        rp = os.path.join(ctx.out_dir, "report.md")
        body = open(rp, encoding="utf-8").read() if os.path.exists(rp) else ""
        from data_hub import notify
        res = notify.send("💧 货币流动性日报", body, task="货币流动性")
        chs = {k: (v or {}).get("ok") for k, v in (res.get("channels") or {}).items()}
        ctx.log("推送结果：%s" % chs)
        if not any(chs.values()):
            ctx.warn("推送失败", ["数据层接口无通道成功"], "error")
    except Exception as e:                                        # noqa: BLE001
        ctx.warn("推送异常", [str(e)[:200]], "error")
    return 0
