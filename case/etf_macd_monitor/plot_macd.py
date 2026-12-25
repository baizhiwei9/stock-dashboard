# -*- coding: utf-8 -*-
"""ETF存量资金 MACD 双面板图
============================
上子图：近100个交易日「该宽基对应ETF总市值」曲线 + 信号日标注
下子图：DIF线 / DEA线 / 零轴虚线 / MACD柱（红正绿负）+ 信号点箭头标注
MACD 参数 (10,20,5)；中文字体 Noto Sans SC / Droid Sans Fallback。
"""
import os, sys, json, argparse

import _paths
_paths.bootstrap()                 # 依赖库目录（pylibs 等）自举，不写死机器路径
WS = _paths.workspace() or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import markers                                    # 统一「机会 / 风险」重点突出标记
from markers import MK_OPP, MK_RISK, MK_NEU       # noqa: F401  （文本载体口径）
SER = os.path.join(HERE, "data", "series")
MACD = os.path.join(HERE, "data", "macd")
CHART = os.path.join(HERE, "data", "charts")
ALERTS = os.path.join(HERE, "data", "alerts.json")

_ALERTS_BASES = None


def _alerts_bases():
    """机会 / 风险判定来源：alerts.json 的 bases 段（缺失时按空处理）。"""
    global _ALERTS_BASES
    if _ALERTS_BASES is None:
        _ALERTS_BASES = (json.load(open(ALERTS, encoding="utf-8")).get("bases", {})
                         if os.path.exists(ALERTS) else {})
    return _ALERTS_BASES

# 中文字体：显式注册 Noto Sans SC（同时覆盖 CJK 与拉丁/数字，避免 Droid Sans Fallback 缺拉丁字形）
_FONT_FILES = _paths.font_files()
_FONT_FAMS = []
for _f in _FONT_FILES:
    if os.path.exists(_f):
        try:
            font_manager.fontManager.addfont(_f)
            _n = font_manager.FontProperties(fname=_f).get_name()
            if _n not in _FONT_FAMS:
                _FONT_FAMS.append(_n)
        except Exception:
            pass
plt.rcParams["font.sans-serif"] = _FONT_FAMS + list(_paths.FONT_FAMILIES) + ["DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False

RED, GREEN, BLUE, ORANGE = "#d62728", "#2ca02c", "#1f77b4", "#ff7f0e"
GRAY = "#888888"
PURPLE = "#9467bd"

# 有效信号：零轴上的金叉 / 零轴下的死叉 / 上穿零轴 / 跌破零轴
SIG_COLOR = {"金叉": RED, "死叉": GREEN, "上穿零轴": PURPLE, "跌破零轴": ORANGE}
SIG_MARK = {"金叉": "^", "死叉": "v", "上穿零轴": "o", "跌破零轴": "o"}
SIG_SHORT = {"金叉": "金", "死叉": "死", "上穿零轴": "上", "跌破零轴": "零"}
ZERO_SIGS = ("上穿零轴", "跌破零轴")


def _dates_str(dates):
    return [f"{str(d)[4:6]}-{str(d)[6:8]}" for d in dates]


def plot_one(name, title_extra=""):
    df = pd.read_csv(os.path.join(SER, f"{name}.csv"))
    j = json.load(open(os.path.join(MACD, f"{name}.json"), encoding="utf-8"))
    ds = [int(x) for x in df["trade_date"]]
    mv = np.array(df["mktcap"], dtype=float) / 1e8          # 亿元
    dif = np.array(j["dif"], dtype=float) / 1e8
    dea = np.array(j["dea"], dtype=float) / 1e8
    bar = np.array(j["bar"], dtype=float) / 1e8
    x = np.arange(len(ds))

    # 信号日
    sigs = []
    for d, flag in zip(ds, j["signal_flags"]):
        for s in str(flag).split("、"):
            if s:
                sigs.append((d, s))

    # 机会 / 风险判定（统一标记口径：风险＝红色星★、机会＝绿色月）
    it = _alerts_bases().get(name, {})
    v_label, v_color, v_kind = markers.verdict_of(
        it.get("opportunity_reasons"), it.get("risk_reasons"))

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13, 8.6), dpi=130,
                                   sharex=True, gridspec_kw={"height_ratios": [1.15, 1], "hspace": 0.08})

    # ---------- 上：总市值 ----------
    ax1.plot(x, mv, color=BLUE, lw=1.6, label="ETF总市值(亿元)", zorder=3)
    ax1.fill_between(x, mv.min(), mv, color=BLUE, alpha=0.06, zorder=1)
    for d, s in sigs:
        i = ds.index(d)
        ax1.scatter(i, mv[i], marker=SIG_MARK[s], s=58, color=SIG_COLOR[s],
                    edgecolor="white", linewidth=0.7, zorder=5)
    ax1.scatter([], [], marker="^", color=RED, label="零轴上金叉")
    ax1.scatter([], [], marker="v", color=GREEN, label="零轴下死叉")
    ax1.scatter([], [], marker="o", color=PURPLE, label="上穿零轴")
    ax1.scatter([], [], marker="o", color=ORANGE, label="跌破零轴")
    ax1.scatter([], [], marker=markers.crescent_marker(), color=markers.OPP_COLOR, s=90,
                label="机会（绿月）")
    ax1.scatter([], [], marker="*", color=markers.RISK_COLOR, s=90, label="风险（红星★）")
    ax1.set_title(f"{name} · ETF存量资金 MACD(10,20,5) 突破监控　|　基准日 {ds[-1]}"
                  + (f"　{title_extra}" if title_extra else "")
                  + f"　▏重点：{v_label}",
                  fontsize=13, pad=10, color=v_color)
    ax1.set_ylabel("总市值（亿元）", fontsize=11)
    ax1.legend(loc="upper left", fontsize=7.6, framealpha=0.85, ncol=7)
    ax1.grid(alpha=0.25, ls="--")
    if len(ds) >= 2:
        chg = mv[-1] - mv[0]
        ax1.annotate(f"区间 {mv[0]:,.0f} → {mv[-1]:,.0f} 亿元（{chg:+,.0f}）",
                     xy=(0.99, 0.04), xycoords="axes fraction", ha="right",
                     fontsize=9, color="#333333")

    # 重点突出：左右两面板的区间末点加「风险红星 / 机会绿月」标记
    _mk_, _msz_ = markers.emphasis_marker(v_kind)
    ax1.scatter([x[-1]], [mv[-1]], marker=_mk_, s=_msz_, color=v_color,
                edgecolor="white", linewidth=0.7, zorder=7)
    ax2.scatter([x[-1]], [bar[-1]], marker=_mk_, s=_msz_, color=v_color,
                edgecolor="white", linewidth=0.7, zorder=8)

    # ---------- 下：MACD ----------
    colors = [RED if b >= 0 else GREEN for b in bar]
    ax2.bar(x, bar, color=colors, width=0.72, alpha=0.75, zorder=2, label="MACD柱")
    ax2.plot(x, dif, color=BLUE, lw=1.5, label="DIF", zorder=4)
    ax2.plot(x, dea, color=ORANGE, lw=1.5, label="DEA", zorder=4)
    ax2.axhline(0, color=GRAY, ls="--", lw=1.0, zorder=3)
    # 信号点箭头标注
    for d, s in sigs:
        i = ds.index(d)
        yv = 0.0 if s in ZERO_SIGS else dif[i]
        ax2.annotate(SIG_SHORT[s], xy=(i, yv),
                     xytext=(i, yv + (0.10 * (bar.max() - bar.min() + 1e-9))),
                     ha="center", fontsize=8, color=SIG_COLOR[s], fontweight="bold",
                     arrowprops=dict(arrowstyle="->", color=SIG_COLOR[s], lw=0.9, alpha=0.9),
                     zorder=6)
        ax2.scatter(i, yv, s=34, color=SIG_COLOR[s], edgecolor="white", linewidth=0.6, zorder=6)
    ax2.set_ylabel("DIF / DEA / MACD柱（亿元）", fontsize=11)
    ax2.set_xlabel(f"交易日（近{len(ds)}个交易日）", fontsize=11)
    ax2.legend(loc="upper left", fontsize=9, framealpha=0.85, ncol=3)
    ax2.grid(alpha=0.25, ls="--")

    # x 轴刻度
    step = max(1, len(ds) // 10)
    ticks = list(range(0, len(ds), step))
    if ticks[-1] != len(ds) - 1:
        ticks.append(len(ds) - 1)
    ax2.set_xticks(ticks)
    ax2.set_xticklabels([_dates_str(ds)[t] for t in ticks], fontsize=9, rotation=0)

    fig.text(0.01, 0.004,
             f"数据：{name}对应ETF份额×收盘价合计（DataHub EDB：CN.MARKET.ETF.SHARE / ETF.PRICE）　"
             f"区间 {ds[0]}~{ds[-1]}　MACD(10,20,5)　柱=2×(DIF−DEA)　红正绿负　"
             f"触发口径：零轴上金叉／零轴下死叉／上穿零轴／跌破零轴（零轴下金叉与零轴上死叉不触发）\n"
             f"重点突出标记：风险＝红色星★，机会＝绿色月，两者均标注于左右两面板区间末点且与标题着色同义",
             fontsize=8, color="#666666")
    fig.subplots_adjust(left=0.07, right=0.985, top=0.925, bottom=0.105)

    os.makedirs(CHART, exist_ok=True)
    out = os.path.join(CHART, f"{name}_macd.png")
    fig.savefig(out, facecolor="white")
    plt.close(fig)
    return out, len(sigs)


def main(all_bases=False):
    names = [f[:-4] for f in sorted(os.listdir(SER))]
    summary = json.load(open(os.path.join(HERE, "data", "macd_summary.json"), encoding="utf-8"))
    made = []
    for n in names:
        if not all_bases and not summary.get(n, {}).get("triggered"):
            continue
        sig = summary.get(n, {}).get("signals_today") or []
        extra = "当日信号：" + ("、".join(sig) if sig else "无")
        out, nsig = plot_one(n, extra)
        made.append(out)
        print(f"[chart] {n} -> {out}  信号标记数={nsig}")
    json.dump(made, open(os.path.join(HERE, "data", "charts_list.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)

    # ---- 合并大图：把「全部宽基的全部子图」合并为单张（供飞书图文卡片 / 报告单图配图）----
    try:
        import plot_macd_all
        comb = plot_macd_all.plot_combined(names=names)
        if comb:
            print(f"[chart] 合并大图 -> {comb}")
    except Exception as e:
        print(f"[chart] 合并大图生成失败：{type(e).__name__}: {e}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="为全部五宽基出图（默认仅触发宽基）")
    a = ap.parse_args()
    main(all_bases=a.all)