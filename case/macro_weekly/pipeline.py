# -*- coding: utf-8 -*-
"""macro_weekly 的框架适配（周频跟踪）

取数与推送分开两步：
  · fetch   —— 只取数出报（--no-feishu），保证产物落在 out/ 供管理端展示；
  · dispatch —— 只推送（--push-only），读 fetch 阶段留下的 data/key_numbers.json，
                不重复取数（EDB 是 force_refresh 全量拉，重跑没必要）。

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

PY = 'PYTHONPATH="${PYLIBS_DIR:+$PYLIBS_DIR:}${PYTHONPATH:+$PYTHONPATH:}." python3 -u '
CMD_FETCH = PY + "weekly_track.py --no-feishu --no-email"
CMD_SEND = PY + "weekly_track.py --push-only"
SEC = "CN.MACRO"
TIMEOUT = 1800


def fetch(ctx):
    ctx.sh(CMD_FETCH, timeout=TIMEOUT, check=True)


_KEY_NUMBERS = [
    ("inv_yoy", "macro.inv.yoy"), ("real_inv", "macro.inv.real"), ("ppi", "macro.ppi"),
    ("rev_yoy", "macro.rev.yoy"), ("inv_days", "macro.inv.days"), ("ar_days", "macro.ar.days"),
    ("opm", "macro.opm"), ("pmi", "macro.pmi"), ("m1", "macro.m1"),
]


def _points_from_key_numbers():
    """2026-12-01：本任务写的是 data/key_numbers.json（含 NaN 权重类字段），
    out/latest.json 里的 NaN 会被 publish 以「不是有限数」拒写。这里只交有限值。"""
    import calendar
    import json
    import os
    f = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "key_numbers.json")
    if not os.path.exists(f):
        return []
    d = json.load(open(f, encoding="utf-8"))
    s = str(d.get("last") or "").replace("-", "")
    if len(s) < 6 or not s[:6].isdigit():
        return []
    y, mm = int(s[:4]), int(s[4:6])
    if not 1 <= mm <= 12:
        return []
    obs = "%04d-%02d-%02d" % (y, mm, calendar.monthrange(y, mm)[1])
    out = []
    for src, key in _KEY_NUMBERS:
        v = d.get(src)
        if isinstance(v, (int, float)) and v == v:
            out.append({"key": key, "value_num": float(v), "obs_date": obs})
    return out


def _finite(points):
    """丢掉 NaN/Inf —— publish.normalize 会以「不是有限数」整批拒写。"""
    import math
    out = []
    for p in points or []:
        v = p.get("value_num", p.get("value"))
        if isinstance(v, float) and not math.isfinite(v):
            continue
        out.append(p)
    return out


def emit(ctx):
    from extract import auto_extract

    # 2026-12-01：优先用 key_numbers 里已定义指标（9 个）且全为有限值；
    # auto_extract 那份 40 点里含 w_out_in/w_ppi_cpi 等 NaN 权重字段，会被整批拒写。
    points = _points_from_key_numbers()
    if not points:
        points = _finite(auto_extract(ctx, sec=SEC))
    if not points:
        ctx.warn("没有抽到可展示的指标", [
            "out/ 下没有可解析的 json 产物",
            "任务还在跑的话，面板这一格会是空的"], "warn")
    return points


def dispatch(ctx):
    ctx.sh(CMD_SEND, timeout=600, check=False)