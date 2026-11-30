# -*- coding: utf-8 -*-
"""cn_us_inventory 的框架适配（自动生成，可直接改）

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

CMD_FETCH = 'PYTHONPATH="${PYLIBS_DIR:+$PYLIBS_DIR:}${PYTHONPATH:+$PYTHONPATH:}." python3 -u inventory_monthly.py --no-feishu --no-email'
CMD_SEND = 'PYTHONPATH="${PYLIBS_DIR:+$PYLIBS_DIR:}${PYTHONPATH:+$PYTHONPATH:}." python3 -u inventory_monthly.py'
CMD_ARCHIVE = 'PYTHONPATH="${PYLIBS_DIR:+$PYLIBS_DIR:}${PYTHONPATH:+$PYTHONPATH:}." python3 -u weekly/archive_macro.py'
SEC = 'CN.MACRO'
TIMEOUT = 1800


def fetch(ctx):
    ctx.sh(CMD_FETCH, timeout=TIMEOUT, check=True)
    # 数据刷新后立刻落一年期归档库（独立 SQLite，日频+月频全量 upsert）；
    # 归档失败不阻断主报告，只告警 —— 不要因为归档把月度报告也拖挂。
    try:
        ctx.sh(CMD_ARCHIVE, timeout=900, check=True)
    except Exception as e:  # noqa: BLE001
        ctx.warn("归档失败，月度报告继续", [str(e)[:200]])


def _points_from_forecast():
    """2026-12-01：本任务只在 data/ 落 forecast2.json，out/ 没有报告 json，
    auto_extract 恒返回空 → 页面无格。这里直接把已算好的库存周期数值交出去。"""
    import calendar
    import json
    import os
    f = os.path.join(ctx_data_dir(), "forecast2.json")
    if not os.path.exists(f):
        return []
    d = json.load(open(f, encoding="utf-8"))

    def _obs(m):
        s = str(m or "").replace("-", "")
        if len(s) < 6 or not s[:6].isdigit():
            return ""
        y, mm = int(s[:4]), int(s[4:6])
        return "%04d-%02d-%02d" % (y, mm, calendar.monthrange(y, mm)[1]) if 1 <= mm <= 12 else ""

    out = []
    for region, tag in (("china", "cn"), ("us", "us")):
        base = ((d.get(region) or {}).get("base") or {})
        obs = _obs(base.get("current_month"))
        if not obs:
            continue
        for src, key in (("current_g", "g"), ("slope_demand", "slope_demand"), ("slope_inv", "slope_inv")):
            v = base.get(src)
            if isinstance(v, (int, float)) and v == v:
                out.append({"key": "inv.%s.%s" % (tag, key), "value_num": float(v), "obs_date": obs})
    return out


def ctx_data_dir():
    import os
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def emit(ctx):
    from extract import auto_extract
    points = auto_extract(ctx, sec=SEC) or _points_from_forecast()
    if not points:
        ctx.warn("没有抽到可展示的指标", [
            "out/ 下没有可解析的 json 产物",
            "任务还在跑的话，面板这一格会是空的"], "warn")
    return points


def dispatch(ctx):
    ctx.sh(CMD_SEND, timeout=TIMEOUT, check=False)
