# -*- coding: utf-8 -*-
"""规上工业企业利润增长 × 上下游中游利润分配 × PMI 新订单 —— 合并分析 + 出图

数据全部来自 DataHub EDB（经 edb_bridge 只读，不直连统计局）：
  利润增长：CN.PROFIT.CUM.YOY（累计同比）、CN.PROFIT.MONTH.YOY（当月同比）、
            CN.PROFIT.OPM（营业收入利润率）
  利润分配：CN.PROFIT.SHARE.UP/MID/DOWN/UTIL（采矿+原料 / 装备制造 / 消费制造 / 电热气水）
            CN.PROFIT.AMT.UP/MID/DOWN（分环节利润总额，亿元）
  需求端：  CN.PMI.NEW.ORDER（制造业新订单）、CN.PMI.PROD、CN.PMI.NEW.EXPORT

输出：
  output/profit_mix_{YYYYMM}.png   四面板图（报告与邮件共用）
  data/profit_outlook.json         结构化读数（供卡片/摘要复用）
  Markdown 章节文本（report_builder 直接插入）

口径与边界（硬规则）：
  - 累计同比是「1—N 月份」口径：每年 1 月不发布、12 月为年度稿，月度序列天然缺这两月，
    不做插值；报告里按「数据截至 N 月」表述。
  - 当月同比只在发布稿正文明确给出时才取；缺失标「原文未公布」，不推算、不用累计值倒算。
  - 新订单与利润的关系只做同步/滞后描述并给出相关系数，不做因果断言。
"""
import datetime
import json
import os
import shutil
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import DATA_DIR, OUT_DIR

import edb_bridge as edb

GROUPS = [
    ("up", "上游（采矿+原料）", "#b23b00"),
    ("mid", "中游（装备制造）", "#1f4e79"),
    ("down", "下游（消费制造）", "#2e8b57"),
    ("util", "公用（电热气水）", "#8c8c8c"),
]
WINDOW = 36  # 图与相关性统计的月度窗口


def _map(code, limit=WINDOW):
    """EDB 月频序列 -> {YYYY-MM: value}（只保留 limit 窗口内）。"""
    return dict(edb.month_series(code, limit=limit))


def _prev_month(m):
    """上一个自然月标签（'2026-03' -> '2026-02'）。"""
    y, mo = int(m[:4]), int(m[5:7])
    mo -= 1
    if mo == 0:
        y, mo = y - 1, 12
    return f"{y}-{mo:02d}"


def _same_month_last_year(m):
    return f"{int(m[:4]) - 1}{m[4:]}"


def _d(v, nd=1):
    if v is None:
        return None
    return round(float(v), nd)


def load():
    """读全部输入序列，返回原始映射。"""
    return {
        "cum": _map("CN.PROFIT.CUM.YOY"),
        "month_yoy": _map("CN.PROFIT.MONTH.YOY"),
        "opm": _map("CN.PROFIT.OPM"),
        "share": {g: _map(f"CN.PROFIT.SHARE.{g.upper()}") for g, _, _ in GROUPS},
        "amt": {g: _map(f"CN.PROFIT.AMT.{g.upper()}") for g in ("up", "mid", "down")},
        "new_order": _map("CN.PMI.NEW.ORDER"),
        "prod": _map("CN.PMI.PROD"),
        "new_export": _map("CN.PMI.NEW.EXPORT"),
    }


def _corr(a: dict, b: dict, lag: int = 0) -> dict:
    """两条月度序列的相关系数；lag>0 表示 b 领先 a lag 个月。

    返回 {"r": 相关系数, "n": 样本数, "lag": lag}；样本不足 12 个月返回 r=None。
    """
    months = sorted(set(a) & set(b))
    pairs = []
    for m in months:
        am = a.get(m)
        # b 领先 lag 个月：a 的 t 月对应 b 的 t-lag 月
        bm = b.get(_month_shift(m, -lag)) if lag else b.get(m)
        if am is not None and bm is not None:
            pairs.append((am, bm))
    if len(pairs) < 12:
        return {"r": None, "n": len(pairs), "lag": lag}
    df = pd.DataFrame(pairs, columns=["a", "b"])
    r = df["a"].corr(df["b"])
    return {"r": None if pd.isna(r) else round(float(r), 2), "n": len(pairs), "lag": lag}


def _month_shift(m, n):
    """月份标签平移 n 个月（n>0 向后）。"""
    y, mo = int(m[:4]), int(m[5:7])
    idx = y * 12 + (mo - 1) + n
    return f"{idx // 12}-{idx % 12 + 1:02d}"


def compute(d=None):
    """把序列折算成报告需要的读数。"""
    d = d or load()
    cum, my, opm = d["cum"], d["month_yoy"], d["opm"]
    share, amt = d["share"], d["amt"]
    no, prod, ne = d["new_order"], d["prod"], d["new_export"]

    if not cum:
        return {"missing": True, "reason": "CN.PROFIT.CUM.YOY 无数据"}

    latest = max(cum)
    prev = _prev_month(latest)
    yoy_month = _same_month_last_year(latest)
    opm_vals = [v for k, v in opm.items() if v is not None]
    opm_ma = sum(opm_vals[-12:]) / len(opm_vals[-12:]) if opm_vals else None

    sh = {}
    for g, label, _ in GROUPS:
        cur = share[g].get(latest)
        pv = share[g].get(prev)
        ly = share[g].get(yoy_month)
        sh[g] = {
            "label": label,
            "cur": _d(cur, 2),
            "pp_mom": _d(cur - pv, 2) if (cur is not None and pv is not None) else None,
            "pp_yoy": _d(cur - ly, 2) if (cur is not None and ly is not None) else None,
        }

    # 新订单：优先与利润同月（利润发布早于 PMI 时可能缺该月，退到最近可得月并标注）
    no_month = latest if no.get(latest) is not None else (max(no) if no else None)
    no_cur = no.get(no_month) if no_month else None
    no_prev = no.get(_prev_month(no_month)) if no_month else None
    no_recent = [v for k, v in sorted(no.items())[-3:] if v is not None]

    corr = {
        "sync": _corr(cum, no, lag=0),
        "lead1": _corr(cum, no, lag=1),
        "lead2": _corr(cum, no, lag=2),
        "lead3": _corr(cum, no, lag=3),
    }

    return {
        "missing": False,
        "month": latest,
        "prev_month": prev,
        "cum_yoy": _d(cum.get(latest)),
        "cum_yoy_prev": _d(cum.get(prev)),
        "cum_yoy_last_year": _d(cum.get(yoy_month)),
        "month_yoy": _d(my.get(latest)),
        "month_yoy_note": None if my.get(latest) is not None else "原文未公布当月同比",
        "opm": _d(opm.get(latest), 2),
        "opm_prev": _d(opm.get(prev), 2),
        "opm_ma12": _d(opm_ma, 2),
        "share": sh,
        "amt": {g: _d(amt[g].get(latest), 1) for g in amt},
        "new_order_month": no_month,
        "new_order": _d(no_cur),
        "new_order_delta": _d(no_cur - no_prev) if (no_cur is not None and no_prev is not None) else None,
        "new_order_ma3": _d(sum(no_recent) / len(no_recent)) if no_recent else None,
        "prod": _d(prod.get(no_month)) if (prod and no_month) else None,
        "new_export": _d(ne.get(no_month)) if (ne and no_month) else None,
        "corr": corr,
        "series": {
            "cum": cum, "month_yoy": my, "opm": opm,
            "share": share, "amt": amt, "new_order": no,
        },
    }


def _readings(c):
    """三条规则化判读：利润增长定性 / 利润分配方向 / 需求端位置。

    全部由读数按固定规则生成，阈值在正文注明，不引入外部判断。
    """
    cum = c["cum_yoy"]
    if cum is None:
        growth = "累计同比数据缺失"
    elif cum >= 10:
        growth = "两位数增长（高位）"
    elif cum >= 3:
        growth = "中低速正增长"
    elif cum >= 0:
        growth = "低速增长、接近盈亏平衡"
    else:
        growth = "负增长（利润承压）"

    sh = c["share"]
    up_pp = sh["up"]["pp_mom"]
    mid_pp = sh["mid"]["pp_mom"]
    down_pp = sh["down"]["pp_mom"]
    moves = []
    if up_pp is not None and mid_pp is not None and down_pp is not None:
        if up_pp >= 1.0:
            moves.append(f"上游占比环比抬升 {up_pp:+.2f}pp，利润继续向上游集中")
        elif up_pp <= -1.0:
            moves.append(f"上游占比环比回落 {up_pp:+.2f}pp，利润向上游以外让渡")
        else:
            moves.append(f"上游占比环比变化 {up_pp:+.2f}pp，分配格局基本稳定")
        if mid_pp >= 1.0:
            moves.append(f"中游（装备制造）占比抬升 {mid_pp:+.2f}pp，制造环节议价改善")
        if down_pp <= -0.5:
            moves.append(f"下游占比回落 {down_pp:+.2f}pp，消费制造端继续承压")

    no = c["new_order"]
    if no is None:
        demand = "新订单数据缺失"
    elif no >= 51:
        demand = f"制造业新订单 {no:.1f}，处于扩张区间且偏强"
    elif no >= 50:
        demand = f"制造业新订单 {no:.1f}，刚过荣枯线"
    elif no >= 48:
        demand = f"制造业新订单 {no:.1f}，收缩但未失速"
    else:
        demand = f"制造业新订单 {no:.1f}，需求收缩明显"
    if c["new_order_delta"] is not None:
        demand += f"（环比 {c['new_order_delta']:+.1f}pt）"

    return {"growth": growth, "allocation": moves, "demand": demand}


def build_chart(c, path):
    """四面板图：利润增长 / 利润分配 / 新订单对利润 / 分环节利润额。"""
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    # 中文字体实测（2026-12-02）：本机只有 Noto Sans SC 同时覆盖中文与拉丁/数字字形；
    # Droid Sans Fallback 仅有中文字形（数字会变成方框），DejaVu Sans 无中文。
    # Noto 只注册了 Thin 字重的 normal 映射，matplotlib 会提示 weight normal→100，但字形完整、可读。
    plt.rcParams["font.sans-serif"] = ["Noto Sans SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    s = c["series"]
    months = sorted(s["cum"])[-WINDOW:]
    fig, axes = plt.subplots(2, 2, figsize=(13.2, 8.4))
    fig.suptitle(f"规上工业企业利润：增长、分配与需求（截至 {c['month']}）",
                 fontsize=14, fontweight="bold")

    # A 利润增长：累计同比线 + 当月同比柱
    ax = axes[0][0]
    cum_y = [s["cum"].get(m) for m in months]
    ax.plot(months, cum_y, color="#b23b00", lw=2.0, label="利润累计同比（%）")
    ax.axhline(0, color="#888", lw=0.8, ls="--")
    my_months = [m for m in months if s["month_yoy"].get(m) is not None]
    if my_months:
        ax.bar(my_months, [s["month_yoy"][m] for m in my_months], width=0.55,
               color="#9bb7d4", alpha=0.85, label="利润当月同比（%，原文公布月份）")
    ax.set_title("① 利润增长：累计与当月同比", fontsize=11)
    ax.set_ylabel("%")
    ax.legend(fontsize=8, loc="upper right")
    ax.grid(axis="y", alpha=0.25)
    ax.tick_params(axis="x", labelrotation=90, labelsize=7)

    # B 利润分配：100% 堆叠面积
    ax = axes[0][1]
    share_months = [m for m in months if all(s["share"][g].get(m) is not None for g, _, _ in GROUPS)]
    if share_months:
        ys = [[s["share"][g].get(m) or 0 for m in share_months] for g, _, _ in GROUPS]
        ax.stackplot(share_months, *ys, labels=[lab for _, lab, _ in GROUPS],
                     colors=[col for _, _, col in GROUPS], alpha=0.85)
        ax.set_ylim(0, 100)
        ax.legend(fontsize=8, loc="lower left", ncol=2)
    ax.set_title("② 利润分配：上下游/公用占比（%）", fontsize=11)
    ax.set_ylabel("%")
    ax.tick_params(axis="x", labelrotation=90, labelsize=7)

    # C 新订单 vs 利润累计同比（双轴）—— 两轴共用同一月份刻度，缺月留空不连线
    ax = axes[1][0]
    no_vals = [s["new_order"].get(m) if s["new_order"].get(m) is not None else float("nan")
               for m in months]
    if any(v == v for v in no_vals):
        ax.plot(months, no_vals, color="#1f4e79", lw=2.0,
                marker="o", ms=2.6, label="制造业新订单（左轴，点）")
        ax.axhline(50, color="#b23b00", lw=0.9, ls=":")
        ax.set_ylim(44, 56)
        ax.set_ylabel("新订单指数")
        ax2 = ax.twinx()
        ax2.plot(months, cum_y, color="#b23b00", lw=1.6, ls="--", label="利润累计同比（右轴，%）")
        ax2.set_ylabel("利润累计同比 %")
        h1, l1 = ax.get_legend_handles_labels()
        h2, l2 = ax2.get_legend_handles_labels()
        ax.legend(h1 + h2, l1 + l2, fontsize=8, loc="upper left")
    ax.set_title("③ 需求端新订单与利润（同步对照）", fontsize=11)
    ax.tick_params(axis="x", labelrotation=90, labelsize=7)
    ax.grid(axis="y", alpha=0.25)

    # D 分环节利润总额（近 12 个月分组柱）
    ax = axes[1][1]
    amt = s["amt"]
    amt_months = [m for m in months if any(amt[g].get(m) is not None for g in amt)][-12:]
    if amt_months:
        w = 0.26
        for i, (g, label, col) in enumerate([(x[0], x[1], x[2]) for x in GROUPS if x[0] in amt]):
            ax.bar([j + (i - 1) * w for j in range(len(amt_months))],
                   [amt[g].get(m) or 0 for m in amt_months], width=w,
                   color=col, alpha=0.9, label=label)
        ax.set_xticks(range(len(amt_months)))
        ax.set_xticklabels(amt_months, rotation=90, fontsize=7)
        ax.legend(fontsize=7.5, loc="upper left")
    ax.set_title("④ 分环节利润总额（亿元，近 12 个月）", fontsize=11)
    ax.grid(axis="y", alpha=0.25)

    fig.tight_layout(rect=(0, 0, 1, 0.96))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


def build_section():
    """返回报告章节 Markdown（含图）；数据缺失时给出明确降级说明。"""
    try:
        c = compute()
    except Exception as e:  # DataHub 不可用不应阻断整份报告
        return (f"## 六、利润增长 × 利润分配 × 新订单（本节跳过）\n\n"
                f"取数失败：{type(e).__name__}（{e}），未用上月值硬凑。\n"), None
    if c.get("missing"):
        return (f"## 六、利润增长 × 利润分配 × 新订单（本节跳过）\n\n"
                f"{c.get('reason')}，未用上月值硬凑。\n"), None

    readings = _readings(c)
    png_name = f"profit_mix_{c['month'].replace('-', '')}.png"
    png_path = os.path.join(OUT_DIR, png_name)
    try:
        build_chart(c, png_path)
    except Exception as e:
        png_path = None
        print(f"[profit_outlook] 出图失败：{type(e).__name__}: {e}", flush=True)

    sh = c["share"]
    sh_rows = []
    for g, _, _ in GROUPS:
        it = sh[g]
        mom = f"{it['pp_mom']:+.2f}pp" if it["pp_mom"] is not None else "—"
        yoy = f"{it['pp_yoy']:+.2f}pp" if it["pp_yoy"] is not None else "—"
        sh_rows.append(f"| {it['label']} | {it['cur'] if it['cur'] is not None else '—'} | {mom} | {yoy} |")

    corr = c["corr"]
    _corr_label = {"sync": "同步", "lead1": "新订单领先 1 个月",
                   "lead2": "领先 2 个月", "lead3": "领先 3 个月"}
    corr_txt = "、".join(
        f"{_corr_label.get(k, k)} r={v['r']}"
        if v["r"] is not None else f"{_corr_label.get(k, k)} 样本不足"
        for k, v in corr.items()
    )
    month_txt = (f"{c['month_yoy']:+.1f}%" if c["month_yoy"] is not None
                 else f"原文未公布（{c['month_yoy_note']}）")
    img_line = f"\n![规上工业企业利润：增长、分配与需求]({png_name})\n" if png_path else \
        "\n（本期图表生成失败，以下为数据读数）\n"

    md = f"""## 六、利润增长 × 利润分配 × 新订单：利润去哪了、需求跟不跟得上

> 数据口径：DataHub EDB 的统计局发布稿序列（`CN.PROFIT.*` / `CN.PMI.*`），累计同比为「1—N 月份」口径；
> 每年 1 月不发布、12 月为年度稿，月度序列天然缺这两月，未插值。{img_line}
**{c['month']} 读数**：利润累计同比 **{c['cum_yoy']}%**（上月 {c['cum_yoy_prev']}%，去年同月 {c['cum_yoy_last_year']}%），
当月同比 **{month_txt}**；营业收入利润率 **{c['opm']}%**（上月 {c['opm_prev']}%，近12个月均值 {c['opm_ma12']}%）。

**① 利润增长**：{readings['growth']}。

**② 利润分配（上游/中游/下游/公用）**：

| 环节 | 占比 % | 环比 Δ | 同比 Δ |
|---|---|---|---|
{chr(10).join(sh_rows)}

{('；'.join(readings['allocation']) + '。') if readings['allocation'] else '分配数据缺失，无法判断迁移方向。'}

**③ 新订单与利润的传导**（新订单取 {c['new_order_month']} 月，与利润月{'同月' if c['new_order_month'] == c['month'] else '不同月，按各自最新可得'}）：{readings['demand']}；生产指数 {c['prod'] if c['prod'] is not None else '—'}、新出口订单 {c['new_export'] if c['new_export'] is not None else '—'}。
同为月度口径的相关系数：{corr_txt}（同步相关只说明同向程度，滞后项 r 值未稳定为正即不支持「新订单领先利润」的强假设）。

**规则化判读**（阈值固定、非投资建议）：累计同比 ≥10% 记高位、0~3% 记低速；上游占比环比 ±1.0pp 为分配迁移阈值；
新订单 50 为荣枯线、48 以下记需求收缩。
"""
    out = {
        "as_of": f"{c['month']}-01",   # auto_extract 只认 json 自带的日期字段，缺了就跳过该文件
        "month": c["month"],
        "readings": readings,
        "cum_yoy": c["cum_yoy"],
        "month_yoy": c["month_yoy"],
        "opm": c["opm"],
        "share": c["share"],
        "amt": c["amt"],
        "new_order": c["new_order"],
        "corr": c["corr"],
        "chart": png_path,
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(os.path.join(DATA_DIR, "profit_outlook.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    # 框架产物目录 out/：看板的面板指标（auto_extract 扫 out/*.json）与任务卡片的图
    # 都从这里取，报告目录 output/ 里的副本只服务报告本身。
    out_dir = os.environ.get("CASE_OUT_DIR") or ""
    if out_dir:
        try:
            os.makedirs(out_dir, exist_ok=True)
            with open(os.path.join(out_dir, "profit_outlook.json"), "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
            if png_path:
                # 固定别名：task.json 的 chart 指向它，避免每月换名后看板断图
                shutil.copyfile(png_path, os.path.join(out_dir, "profit_mix.png"))
        except OSError as e:
            print(f"[profit_outlook] 写 out/ 失败：{e}", flush=True)
    return md, png_path


def build_digest():
    """飞书摘要用的一行结论。"""
    try:
        c = compute()
    except Exception:
        return "**利润增长 × 分配 × 新订单**：DataHub 取数失败，本节跳过。"
    if c.get("missing"):
        return "**利润增长 × 分配 × 新订单**：数据缺失，本节跳过。"
    r = _readings(c)
    sh = c["share"]
    up, mid, down = sh["up"], sh["mid"], sh["down"]
    parts = [f"利润累计同比 {c['cum_yoy']}%（{c['month']}）"]

    def _mom_txt(v):
        # 首月/缺上月时 pp_mom 为 None：不能直接 :+.2f（会 TypeError 打断整份报告）
        return f"{v:+.2f}pp" if v is not None else "—"

    if up["cur"] is not None:
        parts.append(f"上游占比 {up['cur']}%（环比 {_mom_txt(up['pp_mom'])}）")
    if mid["cur"] is not None:
        parts.append(f"中游 {mid['cur']}%（{_mom_txt(mid['pp_mom'])}）")
    if down["cur"] is not None:
        parts.append(f"下游 {down['cur']}%（{_mom_txt(down['pp_mom'])}）")
    if c["new_order"] is not None:
        parts.append(f"新订单 {c['new_order']:.1f}")
    return "；".join(parts) + "。"


def main():
    md, png = build_section()
    print(md)
    print("图表:", png or "（未生成）")


if __name__ == "__main__":
    main()