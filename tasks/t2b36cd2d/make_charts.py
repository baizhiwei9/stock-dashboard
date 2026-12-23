#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""make_charts —— 给两份日报各自出一张图（邮件内联 + 报告正文引用）。

背景：栏目四的 MACD 合并大图依赖独立工程 etf_macd_monitor/run_chain.py，本机该目录缺失，
导致邮件长期「无图」。这里不再依赖它，直接从本工程已有的落盘数据画两张图：

  两融专项      chart_margin.png：融资余额（沪深合计）走势 + 每日融资净买入柱
  资金流与宽度  chart_other.png ：宽基 ETF 净申赎（5 日累计）+ 两市成交额走势

口径：融资余额=SSE+SZSE 的 rzye 合计；净买入=rzmre-rzche（亿元）。
ETF 净申赎=份额变化(fd_share, 万份)×当日收盘价（万元），只做趋势参考，不重算报告结论。
"""
from __future__ import annotations

import json
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib import font_manager

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, "data")

# 中文字体：Noto Sans CJK 有完整 ASCII；DroidSansFallback 缺 ASCII（数字会变方框），不能用
_CJK = ["Noto Sans CJK SC", "Noto Sans CJK HK", "Noto Sans CJK JP", "DejaVu Sans"]
_avail = {f.name for f in font_manager.fontManager.ttflist}
FAMILY = [f for f in _CJK if f in _avail] or ["DejaVu Sans"]
plt.rcParams["font.family"] = FAMILY
plt.rcParams["axes.unicode_minus"] = False


def _fmt_axes(ax):
    ax.grid(alpha=0.25, linestyle="--")
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)


def chart_margin(win=120):
    m = pd.read_csv(os.path.join(D, "margin_summary.csv"))
    m = m.groupby("trade_date").agg(rzye=("rzye", "sum"), rzmre=("rzmre", "sum"),
                                    rzche=("rzche", "sum")).reset_index().sort_values("trade_date")
    m = m.tail(win)
    x = pd.to_datetime(m.trade_date.astype(str))
    net = (m.rzmre - m.rzche) / 1e8                      # 亿元

    fig, (a1, a2) = plt.subplots(2, 1, figsize=(9.2, 4.6), sharex=True,
                                 gridspec_kw={"height_ratios": [1.5, 1], "hspace": 0.12})
    a1.plot(x, m.rzye / 1e12, color="#1f4e79", lw=1.6, label="融资余额（沪深合计，万亿元）")
    a1.fill_between(x, m.rzye / 1e12, m.rzye.min() / 1e12, color="#1f4e79", alpha=0.08)
    a1.set_ylabel("融资余额（万亿元）")
    a1.legend(loc="upper left", fontsize=8, frameon=False)
    a1.set_title(f"两融余额与每日融资净买入（近 {len(m)} 个交易日，截至 {m.trade_date.iloc[-1]}）",
                 fontsize=10)
    _fmt_axes(a1)

    colors = ["#c0392b" if v > 0 else "#2e8b57" for v in net]
    a2.bar(x, net, color=colors, width=1.0, alpha=0.85)
    a2.axhline(0, color="#666", lw=0.8)
    a2.set_ylabel("融资净买入（亿元）")
    a2.set_xlabel("交易日")
    a2.legend([f"净买入 最新 {net.iloc[-1]:+.0f} 亿元"], loc="upper left", fontsize=8, frameon=False)
    _fmt_axes(a2)
    fig.autofmt_xdate(rotation=0)
    out = os.path.join(D, "chart_margin.png")
    fig.savefig(out, dpi=130, bbox_inches="tight")
    plt.close(fig)
    return out


def chart_other(win=120):
    sh = pd.read_csv(os.path.join(D, "etf_share.csv"))
    px = pd.read_csv(os.path.join(D, "etf_price.csv"))[["ts_code", "trade_date", "close"]]
    j = sh.merge(px, on=["ts_code", "trade_date"], how="left")
    j["fd_share"] = pd.to_numeric(j.fd_share, errors="coerce")
    j["net"] = j.groupby("ts_code").fd_share.diff() * j.close / 1e4   # 万份×元 → 亿元
    flow = j.groupby("trade_date").net.sum().rolling(5).sum()          # 已是亿元，不要再除
    flow = flow.dropna()

    amt = pd.read_csv(os.path.join(D, "index_amount.csv"))
    amt = amt.groupby("trade_date").amount.sum() / 1e5                # 千元 → 亿元

    idx = sorted(set(flow.index) & set(amt.index))[-win:]
    fx = pd.to_datetime([str(i) for i in idx])
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(9.2, 4.6), sharex=True,
                                 gridspec_kw={"height_ratios": [1, 1.4], "hspace": 0.12})
    colors = ["#c0392b" if flow[i] > 0 else "#2e8b57" for i in idx]
    a1.bar(fx, [flow[i] for i in idx], color=colors, width=1.0, alpha=0.85)
    a1.axhline(0, color="#666", lw=0.8)
    a1.set_ylabel("ETF 净申赎（亿元·5日累计）")
    a1.set_title(f"宽基 ETF 净申赎 与 两市成交额（近 {len(idx)} 个交易日，截至 {idx[-1]}）", fontsize=10)
    a1.legend([f"最新 5 日 {flow[idx[-1]]:+.0f} 亿元"], loc="upper left", fontsize=8, frameon=False)
    _fmt_axes(a1)

    a2.plot(fx, [amt[i] for i in idx], color="#8e44ad", lw=1.5)
    a2.set_ylabel("两市成交额（亿元）")
    a2.set_xlabel("交易日")
    a2.legend([f"最新 {amt[idx[-1]]:,.0f} 亿元"], loc="upper left", fontsize=8, frameon=False)
    _fmt_axes(a2)
    fig.autofmt_xdate(rotation=0)
    out = os.path.join(D, "chart_other.png")
    fig.savefig(out, dpi=130, bbox_inches="tight")
    plt.close(fig)
    return out


def main():
    paths = {"margin": chart_margin(), "other": chart_other()}
    json.dump(paths, open(os.path.join(D, "chart_paths.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    for k, v in paths.items():
        print(f"[chart] {k} -> {v}（{os.path.getsize(v)} B）")


if __name__ == "__main__":
    main()