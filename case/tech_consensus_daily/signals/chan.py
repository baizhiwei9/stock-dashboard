# -*- coding: utf-8 -*-
"""缠论分型（B1/B2/B3 · S1/S2/S3）信号 —— 日线级别判定
按「行号升序取最近一个信号」+「买点/卖点有效性校验」：
  最近信号为买点 且 现价未跌破买点价 -> 多（买点有效）
  最近信号为卖点 且 现价未上破卖点价 -> 空（卖点有效）
  买点被跌破 / 卖点被上破 / 信号距当前过远 -> 震荡（信号失效）
  无任何信号 -> 震荡
"""
import sys
import os

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from chanlib import chan_fractal as cf  # noqa: E402

from config import CHAN_VALID_BARS  # noqa: E402

METHOD_NAME = "缠论分型"


def _confirm_row(o):
    """信号确认行（新口径 确认行号/行号 均为确认行；兼容旧实现仅 行号）。"""
    return int(o.get("确认行号", o.get("行号", 0)))


def _end_row(o):
    """分型端点行（结构匹配用 端点行号；兼容旧实现 行号=端点行）。"""
    return int(o.get("端点行号", o.get("行号", 0)))


def signal(df):
    """df: 标准日线 DataFrame；返回 (view, detail)"""
    d = df.copy()
    d.rename(columns={"date": "time"}, inplace=True)
    try:
        res = cf.analyze(d, level="day", backtest=False)
    except Exception as e:  # noqa: BLE001
        return "震荡", f"分析失败: {type(e).__name__}"
    opps = res.get("交易机会") or []
    if not opps:
        return "震荡", "无买卖点"
    # 去重（同一 确认行+端点行+方向+类型 只留一个）并按确认行升序
    seen = set()
    uniq = []
    for o in opps:
        k = (_confirm_row(o), _end_row(o), o["方向"], o["类型"])
        if k not in seen:
            seen.add(k)
            uniq.append(o)
    uniq.sort(key=lambda x: (_confirm_row(x), _end_row(x)))
    last_sig = uniq[-1]
    # 新鲜度按确认行计算（确认行号/行号），端点行只用于结构匹配
    gap = max(0, len(d) - 1 - _confirm_row(last_sig))
    if gap > CHAN_VALID_BARS:
        return "震荡", f"最近{last_sig['方向']}点({last_sig['类型']})已失效{gap}根"
    price_now = float(d["close"].iloc[-1])
    sig_px = float(last_sig["价格"])          # 端点行收盘价（结构买/卖点价），非确认价
    if last_sig["方向"] == "买入":
        if price_now < sig_px:
            return "震荡", f"{last_sig['类型']}买点@{sig_px:.4f}已跌破(现价{price_now:.4f})"
        return "多", f"{last_sig['类型']}买点@{sig_px:.4f}({last_sig['时间']})"
    if price_now > sig_px:
        return "震荡", f"{last_sig['类型']}卖点@{sig_px:.4f}已上破(现价{price_now:.4f})"
    return "空", f"{last_sig['类型']}卖点@{sig_px:.4f}({last_sig['时间']})"