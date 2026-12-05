# -*- coding: utf-8 -*-
"""futures_xsec_hedge 的框架适配（自动生成，可直接改）

由 case/_tools/make_pipeline.py 按入口参数生成：
  · 取数阶段不带 --no-push，发送单独放 dispatch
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

CMD_FETCH = 'PYTHONPATH="${PYLIBS_DIR:+$PYLIBS_DIR:}${PYTHONPATH:+$PYTHONPATH:}." python3 -u run_sim_daily.py --no-push'
CMD_SEND = 'PYTHONPATH="${PYLIBS_DIR:+$PYLIBS_DIR:}${PYTHONPATH:+$PYTHONPATH:}." python3 -u run_sim_daily.py'
SEC = 'CN.FUT.XSEC'
TIMEOUT = 1800

# 组合层指标：last_run.json 字段 → (指标键, 展示名, 单位, 小数位)
METRIC_MAP = [
    ("xsec.nav", "组合净值", "元", 2, "nav_total"),
    ("xsec.pnl_day", "当日盈亏", "元", 2, "pnl_day"),
    ("xsec.open", "开仓笔数", "笔", 0, "open"),
    ("xsec.close", "平仓笔数", "笔", 0, "close"),
    ("xsec.reduce", "减仓笔数", "笔", 0, "reduce"),
    ("xsec.oi_nav", "持仓量单元净值", "元", 2, "oi_nav_total"),
    ("xsec.oi_pnl_day", "持仓量单元当日盈亏", "元", 2, "oi_pnl_day"),
    ("xsec.risk_nav", "风控对照净值", "元", 2, "risk_nav"),
    ("xsec.risk_pnl_day", "风控对照当日盈亏", "元", 2, "risk_pnl_day"),
    ("xsec.crowd_green", "拥挤度绿灯数", "个", 0, "crowd_green"),
    ("xsec.crowd_yellow", "拥挤度黄灯数", "个", 0, "crowd_yellow"),
    ("xsec.crowd_red", "拥挤度红灯数", "个", 0, "crowd_red"),
]


def fetch(ctx):
    ctx.sh(CMD_FETCH, timeout=TIMEOUT, check=True)


def emit(ctx):
    """从 run_sim_daily 落盘的组合层结果取指标（不再扫 out/ 的临时文件）。"""
    import json

    path = os.path.join(HERE, "sim_trade", "state", "last_run.json")
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError) as e:
        ctx.warn("读不到模拟盘结果，跳过 emit", [path, repr(e)[:120]], "warn")
        return []

    as_of = d.get("date")
    if not as_of:
        ctx.warn("结果文件没有交易日，跳过 emit", [path], "warn")
        return []

    points = []
    for key, name, unit, dec, field in METRIC_MAP:
        v = d.get(field)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        points.append({
            "key": key, "sec": SEC, "obs_date": as_of, "name": name,
            "value": float(v), "dec": dec, "quality": "ok",
            "meta_json": {"unit": unit, "source": "sim_trade/state/last_run.json"},
        })
    if not points:
        ctx.warn("last_run.json 里没有可写指标", [path], "warn")
    return points


def dispatch(ctx):
    ctx.sh(CMD_SEND, timeout=TIMEOUT, check=False)
