# -*- coding: utf-8 -*-
"""统一「机会 / 风险」重点突出标记（图表侧）。

matplotlib 3.11.1 **不做逐字形字体回退**：`font.sans-serif` 列表里追加
`DejaVu Sans` 也不会为 `Noto Sans SC` 补缺 ☾/☽/🌙 等字形，因此图表内
不使用「月亮字形」，改用几何图形 + 中文文字：
    风险 → `marker="*"`（红色实心五角星）＋ 文字「风险」
    机会 → 自绘**月牙 Path**（绿色）＋ 文字「机会」

文本载体（.md 报告、飞书 lark_md 卡片）仍可安全使用 emoji 🔴⭐ / 🟢🌙。
"""
import math

import numpy as np
from matplotlib.path import Path

# 语义色（与 plot_macd*.py 一致：红=风险，绿=机会）
RISK_COLOR = "#d62728"
OPP_COLOR = "#2ca02c"
NEU_COLOR = "#7f7f7f"

# 文本载体标记（emoji，Markdown / lark_md 均可渲染）
MK_RISK = "🔴⭐"      # 风险：红 + 星
MK_OPP = "🟢🌙"       # 机会：绿 + 月
MK_NEU = "➖"          # 中性

_CRE = None


def crescent_marker(n=56):
    """左开口（向右开口）的月牙 Path，可用作 scatter / plot 的 marker。"""
    global _CRE
    if _CRE is not None:
        return _CRE
    R, c, r = 1.0, 0.55, 1.0                       # 外圆 R@原点、内圆 r@(c,0)
    x0 = (R * R - r * r + c * c) / (2 * c)
    y0 = math.sqrt(max(R * R - x0 * x0, 0.0))
    a1, a2 = math.atan2(y0, x0), 2 * math.pi - math.atan2(y0, x0)
    ts = np.linspace(a1, a2, n)                    # 外圆弧（经 180°，左半月）
    ox, oy = R * np.cos(ts), R * np.sin(ts)
    b1, b2 = math.atan2(-y0, x0 - c), math.atan2(y0, x0 - c)
    t2 = np.linspace(2 * math.pi + b1, b2, n)      # 内圆弧（经 180°，向右开口）
    ix, iy = c + r * np.cos(t2), r * np.sin(t2)
    verts = [(float(x), float(y)) for x, y in
             zip(np.concatenate([ox, ix]), np.concatenate([oy, iy]))]
    verts.append(verts[0])
    codes = [Path.MOVETO] + [Path.LINETO] * (len(verts) - 2) + [Path.CLOSEPOLY]
    _CRE = Path(verts, codes)
    return _CRE


def verdict_of(opp_reasons, risk_reasons):
    """按机会 / 风险理由判定标签与配色：risk 优先（风险需突出）。"""
    has_opp = bool(opp_reasons)
    has_risk = bool(risk_reasons)
    if has_risk and has_opp:
        return "机会+风险", RISK_COLOR, "risk"
    if has_risk:
        return "风险", RISK_COLOR, "risk"
    if has_opp:
        return "机会", OPP_COLOR, "opp"
    return "中性", NEU_COLOR, "neu"


def emphasis_marker(kind):
    """kind: opp/risk/neu -> (marker, size)"""
    if kind == "risk":
        return "*", 260
    if kind == "opp":
        return crescent_marker(), 340
    return "o", 42