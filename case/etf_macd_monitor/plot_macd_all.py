# -*- coding: utf-8 -*-
"""ETF存量资金 MACD · 全部子图合并大图
==========================================
把五个宽基的「全部子图」合并为**一张大图**（不限于当日触发者、不遗漏任一子图）：
    5 行 × 2 列 = 10 个子图（每个宽基一行）
      左列：该宽基对应 ETF 组合总市值（亿元）曲线 + 信号日标注
      右列：DIF / DEA / MACD柱（亿元）+ 零轴虚线 + 信号点标注
配色、口径与 plot_macd.py 完全一致（MACD(10,20,5)，柱=2×(DIF−DEA)，红正绿负）。
文件落在 data/charts/all_bases_macd.png。

用途：作为「市场融资风险扫描日报」栏目四的唯一配图，替代逐标的分散图；
同时供飞书图文卡片与 .md 报告引用。
有效信号：零轴上金叉／零轴下死叉／上穿零轴／跌破零轴。
"""
import os
import sys
import json

import _paths
_paths.bootstrap()                 # 依赖库目录（pylibs 等）自举，不写死机器路径
WS = _paths.workspace() or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import markers                                  # 统一「机会 / 风险」重点突出标记
from markers import MK_RISK, MK_OPP             # noqa: F401  （文本载体用；此处留作统一口径）
SER = os.path.join(HERE, "data", "series")
IDX = os.path.join(HERE, "data", "index")          # 五宽基指数行情序列（fetch_index.py 落盘）
MACD = os.path.join(HERE, "data", "macd")
CHART = os.path.join(HERE, "data", "charts")
ALERTS = os.path.join(HERE, "data", "alerts.json")

COMBINED_NAME = "all_bases_macd.png"

# 稳定展示顺序（大盘 → 中小盘 → 成长 → 科创）
DISPLAY_ORDER = ["沪深300", "中证500", "中证1000", "创业板", "科创50"]

RED, GREEN, BLUE, ORANGE = "#d62728", "#2ca02c", "#1f77b4", "#ff7f0e"
GRAY, PURPLE = "#888888", "#9467bd"

SIG_COLOR = {"金叉": RED, "死叉": GREEN, "上穿零轴": PURPLE, "跌破零轴": ORANGE}
SIG_SHORT = {"金叉": "金", "死叉": "死", "上穿零轴": "上", "跌破零轴": "零"}
SIG_MARK = {"金叉": "^", "死叉": "v", "上穿零轴": "o", "跌破零轴": "o"}
ZERO_SIGS = ("上穿零轴", "跌破零轴")


def _register_fonts():
    files = _paths.font_files()
    fams = []
    for f in files:
        if os.path.exists(f):
            try:
                font_manager.fontManager.addfont(f)
                n = font_manager.FontProperties(fname=f).get_name()
                if n not in fams:
                    fams.append(n)
            except Exception:
                pass
    plt.rcParams["font.sans-serif"] = fams + list(_paths.FONT_FAMILIES) + ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    return fams


_register_fonts()


def _load(name):
    df = pd.read_csv(os.path.join(SER, f"{name}.csv"))
    j = json.load(open(os.path.join(MACD, f"{name}.json"), encoding="utf-8"))
    ds = [int(x) for x in df["trade_date"]]
    mv = np.array(df["mktcap"], dtype=float) / 1e8            # 亿元
    dif = np.array(j["dif"], dtype=float) / 1e8
    dea = np.array(j["dea"], dtype=float) / 1e8
    bar = np.array(j["bar"], dtype=float) / 1e8
    return ds, mv, dif, dea, bar, j


def _index_code(name):
    """从 config/etfs.json 取该宽基对应的指数代码（如 000688.SH）。"""
    try:
        cfg = json.load(open(os.path.join(HERE, "config", "etfs.json"), encoding="utf-8"))
        return (cfg.get("indices", {}).get(name, {}) or {}).get("index_code")
    except Exception:
        return None


def _load_index(name, dates):
    """读取该宽基指数收盘点位序列，并对齐到 series 交易日网格。
    缺文件/缺列时返回 None（调用方回退为「仅总市值」单轴口径，不因指数缺失中断出图）。"""
    p = os.path.join(IDX, f"{name}.csv")
    if not os.path.exists(p):
        return None
    try:
        d = pd.read_csv(p)
        ser = d.set_index(d["trade_date"].astype(int))["close"].astype(float)
        ser = ser.reindex(dates).ffill()
        if ser.notna().sum() < max(3, len(dates) // 3):
            return None
        return ser.values
    except Exception:
        return None


def _mmdd(ds):
    return [f"{str(d)[4:6]}-{str(d)[6:8]}" for d in ds]


def _all_names():
    """现有序列文件对应的全部宽基，按 DISPLAY_ORDER 排序（默认即全部 5 个）。"""
    have = [n for n in DISPLAY_ORDER if os.path.exists(os.path.join(SER, f"{n}.csv"))]
    have += [f[:-4] for f in sorted(os.listdir(SER))
             if f.endswith(".csv") and f[:-4] not in DISPLAY_ORDER]
    return have


def _sig_list(ds, j):
    out = []
    for d, flag in zip(ds, j["signal_flags"]):
        for s in str(flag).split("、"):
            if s:
                out.append((d, s))
    return out


def plot_combined(names=None, out_name=COMBINED_NAME, title_extra=""):
    """把全部宽基的全部子图合并为一张大图（5 行 × 2 列）。names 为空时取全部宽基。"""
    names = names if names else _all_names()
    names = sorted([n for n in names if os.path.exists(os.path.join(SER, f"{n}.csv"))],
                   key=lambda n: DISPLAY_ORDER.index(n) if n in DISPLAY_ORDER else 99)
    if not names:
        return None
    alerts = (json.load(open(ALERTS, encoding="utf-8")) if os.path.exists(ALERTS) else {"bases": {}})

    nrow, ncol = len(names), 2                      # 每个宽基一行：左=总市值，右=MACD
    fig, axes = plt.subplots(nrow, ncol, figsize=(13.8, 2.42 * nrow), dpi=118, squeeze=False)

    base_date = None
    for k, name in enumerate(names):
        axL, axR = axes[k][0], axes[k][1]
        ds, mv, dif, dea, bar, j = _load(name)
        base_date = ds[-1]
        x = np.arange(len(ds))
        sigs = _sig_list(ds, j)
        it = alerts.get("bases", {}).get(name, {})

        # ---------------- 左列：指数行情（主轴）＋ ETF 组合总市值（副轴） ----------------
        idxv = _load_index(name, ds)                 # 指数收盘点位；None 时退回「仅总市值」口径
        if idxv is not None:
            axL.plot(x, idxv, color=BLUE, lw=1.8, zorder=3)
            axL.fill_between(x, np.nanmin(idxv), idxv, color=BLUE, alpha=0.06, zorder=1)
            axL2 = axL.twinx()
            axL2.plot(x, mv, color=GRAY, lw=1.25, ls="--", zorder=2)
            axL2.tick_params(axis="y", labelsize=6.6, colors=GRAY)
            axL2.spines["right"].set_color(GRAY)
            axL2.set_ylim(min(mv.min() * 0.92, mv.min()), max(mv.max() * 1.04, mv.max()))
            for d, s in sigs:
                i = ds.index(d)
                if not np.isnan(idxv[i]):
                    axL.scatter(i, idxv[i], marker=SIG_MARK[s], s=48, color=SIG_COLOR[s],
                                edgecolor="white", linewidth=0.7, zorder=5)
            axL.set_ylabel("指数收盘点位", fontsize=8.4, color="#20426b")
            # 顶部留白：给「区间涨跌」角标与线尾数值标签腾空间
            axL.set_ylim(np.nanmin(idxv) * 0.97, np.nanmax(idxv) * 1.14)
            axL2.set_ylim(mv.min() * 0.94, mv.max() * 1.20)
            _pct_i = (idxv[-1] / idxv[0] - 1) * 100
            _pct_m = (mv[-1] / mv[0] - 1) * 100
            axL.text(0.985, 0.975, f"指数 {_pct_i:+.1f}%　｜　总市值 {_pct_m:+.0f}%",
                     transform=axL.transAxes, ha="right", va="top", fontsize=7.8,
                     color="#333333", zorder=8,
                     bbox=dict(boxstyle="round,pad=0.22", fc="white", ec="#e0e0e0", alpha=0.75))
        else:
            axL.plot(x, mv, color=BLUE, lw=1.6, zorder=3)
            axL.fill_between(x, mv.min(), mv, color=BLUE, alpha=0.06, zorder=1)
            for d, s in sigs:
                i = ds.index(d)
                axL.scatter(i, mv[i], marker=SIG_MARK[s], s=48, color=SIG_COLOR[s],
                            edgecolor="white", linewidth=0.7, zorder=5)
            axL.set_ylabel("ETF组合总市值（亿元）", fontsize=8.5, color="#20426b")
            chg = mv[-1] - mv[0]
            axL.annotate(f"{mv[0]:,.0f} → {mv[-1]:,.0f}（{chg:+,.0f}）",
                         xy=(0.99, 0.05), xycoords="axes fraction", ha="right",
                         fontsize=7.0, color="#333333",
                         bbox=dict(boxstyle="round,pad=0.22", fc="white", ec="#d9d9d9", alpha=0.8))
        axL.grid(alpha=0.22, ls="--")

        # ---------------- 右列：DIF / DEA / MACD柱 ----------------
        colors = [RED if b >= 0 else GREEN for b in bar]
        axR.bar(x, bar, color=colors, width=0.72, alpha=0.72, zorder=2)
        axR.plot(x, dif, color=BLUE, lw=1.4, zorder=4)
        axR.plot(x, dea, color=ORANGE, lw=1.4, zorder=4)
        axR.axhline(0, color=GRAY, ls="--", lw=0.9, zorder=3)
        rng = float(bar.max() - bar.min() + 1e-9)
        for d, s in sigs:
            i = ds.index(d)
            yv = 0.0 if s in ZERO_SIGS else dif[i]
            axR.scatter(i, yv, s=26, color=SIG_COLOR[s], edgecolor="white",
                        linewidth=0.5, zorder=6)
            axR.annotate(SIG_SHORT[s], xy=(i, yv),
                         xytext=(i, yv + 0.16 * rng), ha="center", fontsize=7.2,
                         color=SIG_COLOR[s], fontweight="bold", zorder=6)
        axR.set_ylabel("存量资金MACD\nDIF/DEA/柱（亿元）", fontsize=8.5, color="#20426b")
        axR.grid(alpha=0.22, ls="--")

        # 行标题（每个宽基一行，标题置于左列顶部）+ 当日信号 + 机会/风险判定（红=风险，绿=机会）
        sig_today = it.get("signals_today") or j.get("signals_today") or []
        sig_txt = "、".join(sig_today) if sig_today else "无（本次由净申赎共振触发）"
        trig_txt = "触发" if it.get("triggered") else "未触发"
        v_label, v_color, v_kind = markers.verdict_of(
            it.get("opportunity_reasons"), it.get("risk_reasons"))
        _code = _index_code(name)
        _ttl_tag = f"{name}（{_code}）" if (_code and idxv is not None) else f"{name} ETF"
        _sig_short = "、".join(sig_today) if sig_today else "无"
        axL.set_title(f"{_ttl_tag}　MACD信号：{_sig_short}　▏{trig_txt}　▏{v_label}",
                      fontsize=10.2, pad=5, loc="left", color=v_color)

        # 重点突出：行末数据点加「风险红星 / 机会绿月」标记（红=风险，绿=机会）
        mk, msz = markers.emphasis_marker(v_kind)
        _yv_end = idxv[-1] if (idxv is not None and not np.isnan(idxv[-1])) else mv[-1]
        axL.scatter([x[-1]], [_yv_end], marker=mk, s=msz, color=v_color,
                    edgecolor="white", linewidth=0.7, zorder=7)
        axR.scatter([x[-1]], [bar[-1]], marker=mk, s=msz, color=v_color,
                    edgecolor="white", linewidth=0.7, zorder=7)

        # 数值注释
        dif_now = it.get("dif_now_yi", dif[-1])
        dea_now = it.get("dea_now_yi", dea[-1])
        bar_now = it.get("bar_now_yi", bar[-1])
        net_now = it.get("net_sub_now_yi")
        p85 = it.get("net_sub_p85_yi")
        txt = (f"DIF {dif_now:+.2f}　DEA {dea_now:+.2f}　柱 {bar_now:+.2f}（亿元）\n"
               f"净申赎 {net_now:+.1f} 亿（85%分位 {p85:+.1f} 亿）")
        axR.text(0.012, 0.03, txt, transform=axR.transAxes, fontsize=7.2, color="#333333",
                 va="bottom", ha="left",
                 bbox=dict(boxstyle="round,pad=0.28", fc="white", ec="#d9d9d9", alpha=0.82))

        # x 轴刻度（每行左右两列同窗口；末点过近时替换而非追加，避免标签重叠）
        step = max(1, len(ds) // 6)
        ticks = list(range(0, len(ds), step))
        if ticks[-1] != len(ds) - 1:
            if len(ds) - 1 - ticks[-1] < step * 0.6:
                ticks[-1] = len(ds) - 1
            else:
                ticks.append(len(ds) - 1)
        lab = [_mmdd(ds)[t] for t in ticks]
        for ax in (axL, axR):
            ax.set_xlim(-1, len(ds) + 8)           # 右侧留白给线尾数值标签
            ax.set_xticks(ticks)
            ax.set_xticklabels(lab, fontsize=6.6, rotation=30)
            ax.tick_params(axis="y", labelsize=7.0)
        # 线尾数值标签：指数末点（蓝）与 ETF 组合总市值末点（灰），避免遮挡曲线
        if idxv is not None and not np.isnan(idxv[-1]):
            axL.annotate(f"{idxv[-1]:,.0f}", xy=(len(ds) - 1, idxv[-1]),
                         xytext=(len(ds) - 1 + 1.4, idxv[-1]), va="center", ha="left",
                         fontsize=7.4, color="#1f4f86", zorder=9)
            axL2.annotate(f"{mv[-1]:,.0f}亿", xy=(len(ds) - 1, mv[-1]),
                          xytext=(len(ds) - 1 + 1.4, mv[-1]), va="center", ha="left",
                          fontsize=7.2, color="#777777", zorder=9)

    # 共享图例
    handles = [
        Line2D([], [], color=BLUE, lw=1.8, label="宽基指数收盘点位（左列主轴）"),
        Line2D([], [], color=GRAY, lw=1.25, ls="--", label="ETF组合总市值（左列副轴·亿元）"),
        Line2D([], [], color=BLUE, lw=1.4, label="DIF（右列）"),
        Line2D([], [], color=ORANGE, lw=1.4, label="DEA"),
        Patch(facecolor=RED, alpha=0.72, label="MACD柱>0"),
        Patch(facecolor=GREEN, alpha=0.72, label="MACD柱<0"),
        Line2D([], [], color=RED, marker="^", ls="", ms=6, label="零轴上金叉"),
        Line2D([], [], color=GREEN, marker="v", ls="", ms=6, label="零轴下死叉"),
        Line2D([], [], color=PURPLE, marker="o", ls="", ms=6, label="上穿零轴"),
        Line2D([], [], color=ORANGE, marker="o", ls="", ms=6, label="跌破零轴"),
        Line2D([], [], color=markers.OPP_COLOR, marker=markers.crescent_marker(), ls="",
               ms=9, label="机会（绿月）"),
        Line2D([], [], color=markers.RISK_COLOR, marker="*", ls="", ms=9, label="风险（红星★）"),
    ]
    fig.legend(handles=handles, loc="upper center", bbox_to_anchor=(0.5, 0.960),
               ncol=12, fontsize=7.5, frameon=False, columnspacing=0.9, handletextpad=0.45)

    fig.suptitle(
        f"市场融资风险扫描日报 · ETF存量资金 MACD(10,20,5) 合并大图"
        f"（{nrow} 宽基 × 2 面板 = {nrow * 2} 子图；左列＝宽基指数行情＋ETF组合总市值对比）"
        f"　|　基准日 {base_date}"
        + (f"　{title_extra}" if title_extra else ""),
        fontsize=13.5, x=0.5, y=0.992)

    fig.text(0.5, 0.043,
             "左列＝该宽基【对应指数收盘点位】（蓝实线，主轴）＋该宽基【ETF 组合总市值】（灰虚线，右副轴，亿元）同图对比："
             "总市值＝份额×净值，持续净申购会把总市值推高，指数下跌并不改变这一点——两者背离越大，说明增量资金越靠 ETF 承接、指数价格却在走弱",
             ha="center", fontsize=8.0, color="#444444")
    fig.text(0.5, 0.028,
             "右列＝该 ETF 组合存量资金 MACD（DIF/DEA/柱，柱=2×(DIF−DEA)，红正绿负）"
             "　｜　近100个交易日　｜　指数取 DataHub EDB CN.MARKET.INDEX.DAILY，ETF 数据经 DataHub EDB 统一取得、代码采集",
             ha="center", fontsize=8.0, color="#444444")
    fig.text(0.5, 0.011,
             "触发口径：零轴上金叉／零轴下死叉／上穿零轴／跌破零轴"
             "（零轴下金叉与零轴上死叉不触发）　｜　重点突出标记：风险＝红色星★，机会＝绿色月",
             ha="center", fontsize=8, color="#666666")

    fig.subplots_adjust(left=0.072, right=0.938, top=0.900, bottom=0.072,
                        hspace=0.62, wspace=0.34)

    # 列名标注：明确每列是什么图，避免读图歧义
    _pl, _pr = axes[0][0].get_position(), axes[0][1].get_position()
    _box = dict(boxstyle="round,pad=0.30", fc="#eef3fa", ec="#c8d4e4", lw=0.8)
    fig.text((_pl.x0 + _pl.x1) / 2, 0.932, "左列 ▏宽基指数行情（主轴·点）＋ ETF 组合总市值（副轴·亿元）",
             ha="center", va="center", fontsize=10.2, color="#153a63", bbox=_box)
    fig.text((_pr.x0 + _pr.x1) / 2, 0.932, "右列 ▏ETF 存量资金 MACD：DIF / DEA / MACD柱（亿元）",
             ha="center", va="center", fontsize=10.2, color="#8f3f00", bbox=_box)
    os.makedirs(CHART, exist_ok=True)
    out = os.path.join(CHART, out_name)
    fig.savefig(out, facecolor="white")
    plt.close(fig)
    return out


def main():
    out = plot_combined()
    print(f"[combined] {out}" if out else "[combined] 无宽基序列，未出图")


if __name__ == "__main__":
    main()