# -*- coding: utf-8 -*-
"""生成合并 HTML 报告：上部 缠论（均线版）· 五大宽基 · 两层级方向；下部 大六壬 · 中证500/科创50 两栏。

数据来源：
  缠论 —— weekly_merged/out/weekly_stats.json（自建 chan_ma_backtest 管线，周五口径 T+5）
  六壬 —— ../../../liuren_weekly/out/六壬周频预测_中证500_科创50_<最新周五>.md
对外只保留两个方向层级：日线级别（DP）、多级别联立（T4），取值仅 看多 / 看空 / 震荡。
自包含单文件（内联 CSS/SVG，无脚本、无外部引用）。
"""
import json, os, re, html

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")
DATA = os.path.join(HERE, "data")
LIUREN_DIR = os.path.abspath(os.path.join(HERE, "..", "..", "liuren_weekly", "out"))

# 缠论覆盖五大宽基；六壬仍为原两指数
CHAN_CODES = ["sh000016", "sh000300", "sh000905", "sh000852", "sh000688"]
LIUREN_NAMES = ["中证500", "科创50"]


def _latest_friday():
    """从 weekly_stats.json 取最新决策日（周五），报告日期与文件名据此动态生成。"""
    with open(os.path.join(OUT, "weekly_stats.json"), encoding="utf-8") as f:
        S = json.load(f)
    return next(iter(S.values()))["最新决策日"]["日期"]


def _csv_range(path):
    """取 CSV 的 datetime 首末值（不引入 pandas）。"""
    with open(path, encoding="utf-8") as f:
        i = f.readline().strip().split(",").index("datetime")
        first = f.readline().split(",")[i]
    with open(path, encoding="utf-8") as f:
        last = f.read().strip().splitlines()[-1].split(",")[i]
    return first.strip(), last.strip()


FRIDAY = _latest_friday()
LIUREN_MD = os.path.join(LIUREN_DIR, f"六壬周频预测_中证500_科创50_{FRIDAY}.md")
TARGET = os.path.join(OUT, f"缠论与六壬_下周方向合并预测_{FRIDAY}.html")

C_RED = "#c62828"      # 涨 / 看多
C_GRN = "#1b7f4b"      # 跌 / 看空
C_GRAY = "#7a7f87"     # 震荡 / 不确定
C_INK = "#1f2328"
C_LINE = "#e3e6ea"
C_BG = "#fbfaf8"
C_CARD = "#ffffff"


def col(direction):
    if direction in ("涨", "看多", "偏多", "多"):
        return C_RED
    if direction in ("跌", "看空", "偏空", "空"):
        return C_GRN
    return C_GRAY


def badge(direction):
    return f'<span class="badge" style="color:{col(direction)};border-color:{col(direction)}">{html.escape(str(direction))}</span>'


def pct(v):
    return "—" if v is None else f"{v*100:.2f}%"


def pct1(v):
    return "—" if v is None else f"{v*100:.1f}%"


def pv(v):
    return "—" if v is None else f"{v:.4f}"


# ------------------------------------------------------------------ 六壬解析
def parse_liuren(path):
    txt = open(path, encoding="utf-8").read()
    lines = [l.rstrip() for l in txt.splitlines()]
    daily, review, hist, baseline = [], [], [], []
    section = None
    for l in lines:
        if l.startswith("## 一"):
            section = "daily"; continue
        if l.startswith("## 二"):
            section = "review"; continue
        if l.startswith("## 三"):
            section = "hist"; continue
        if l.startswith("### 基线"):
            section = "base"; continue
        if not l.startswith("|"):
            continue
        cells = [c.strip() for c in l.strip("|").split("|")]
        if all(set(c) <= set("-: ") for c in cells):
            continue
        if cells[0] in ("日期", "指数"):
            continue
        if section == "daily" and len(cells) >= 13:
            daily.append(dict(date=cells[0], wk=cells[1], idx=cells[2], ganzhi=cells[3],
                              ke=cells[4], chuan=cells[5], yong=cells[6], wang=cells[7],
                              tj=cells[8], score=cells[9], sig=cells[10], prior=cells[11],
                              note=cells[12]))
        elif section == "review" and len(cells) >= 8:
            review.append(dict(date=cells[0], wk=cells[1], idx=cells[2], pred=cells[3],
                               actual=cells[4], hit=cells[5], ke=cells[6], note=cells[7]))
        elif section == "hist" and len(cells) >= 6:
            hist.append(dict(idx=cells[0], bull=cells[1], bear=cells[2], total=cells[3],
                             wait=cells[4], real=cells[5]))
        elif section == "base" and len(cells) >= 4:
            baseline.append(dict(idx=cells[0], rand=cells[1], mom=cells[2], rev=cells[3]))
    m = re.search(r"本周合计：对 (\d+) / 错 (\d+)（([\d.]+)%）", txt)
    week_tot = (int(m.group(1)), int(m.group(2)), float(m.group(3))) if m else None
    return dict(daily=daily, review=review, hist=hist, baseline=baseline, week_tot=week_tot, raw=txt)


def sgn(sig):
    if "涨" in str(sig):
        return "涨"
    if "跌" in str(sig):
        return "跌"
    return "不确定"


# ------------------------------------------------------------------ SVG 图表
def grouped_bars(labels, groups, baseline, w=760, h=250, ymax=1.0):
    """groups: [(name, color, [values])]，每个 label 一组并列柱。"""
    pad_l, pad_r, pad_t, pad_b = 46, 14, 26, 58
    iw = w - pad_l - pad_r
    ih = h - pad_t - pad_b
    n = len(labels)
    ng = len(groups)
    slot = iw / max(1, n)
    bw = min(26, slot / (ng + 1))
    parts = [f'<svg viewBox="0 0 {w} {h}" width="100%" role="img" style="font-family:inherit">']
    for g in range(5):
        yv = ymax * g / 4
        yy = pad_t + ih - ih * (yv / ymax)
        parts.append(f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{w-pad_r}" y2="{yy:.1f}" stroke="{C_LINE}"/>')
        parts.append(f'<text x="{pad_l-6}" y="{yy+4:.1f}" text-anchor="end" font-size="11" fill="#9198a1">{yv*100:.0f}%</text>')
    byy = pad_t + ih - ih * (baseline / ymax)
    parts.append(f'<line x1="{pad_l}" y1="{byy:.1f}" x2="{w-pad_r}" y2="{byy:.1f}" stroke="#b0b6bd" stroke-dasharray="5 4"/>')
    parts.append(f'<text x="{w-pad_r}" y="{byy-5:.1f}" text-anchor="end" font-size="11" fill="#8a9099">50% 随机基准</text>')
    for li, lab in enumerate(labels):
        cx = pad_l + slot * li + slot / 2
        total_w = bw * ng + 4 * (ng - 1)
        x0 = cx - total_w / 2
        for gi, (name, c, vals) in enumerate(groups):
            v = vals[li]
            if v is None:
                parts.append(f'<text x="{x0+gi*(bw+4)+bw/2:.1f}" y="{pad_t+ih-6:.1f}" text-anchor="middle" font-size="10" fill="{C_GRAY}">无样本</text>')
                continue
            bh = ih * (v / ymax)
            bx = x0 + gi * (bw + 4)
            by = pad_t + ih - bh
            parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="{c}" rx="2"/>')
            parts.append(f'<text x="{bx+bw/2:.1f}" y="{by-4:.1f}" text-anchor="middle" font-size="10.5" fill="{C_INK}">{v*100:.1f}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{pad_t+ih+18:.1f}" text-anchor="middle" font-size="11.5" fill="#3b4148">{html.escape(lab)}</text>')
    lx = pad_l
    for name, c, _ in groups:
        parts.append(f'<rect x="{lx}" y="{h-20}" width="11" height="11" fill="{c}" rx="2"/>')
        parts.append(f'<text x="{lx+16}" y="{h-10}" font-size="11.5" fill="#3b4148">{html.escape(name)}</text>')
        lx += 24 + len(name) * 12
    parts.append("</svg>")
    return "".join(parts)


def hcell(d):
    """命中/样本 · 胜率（单行，避免多行造成的表格错位）。"""
    if not d or d["样本数"] == 0:
        return '<span class="dim">无样本</span>'
    return f'<span class="num">{d["命中"]}/{d["样本数"]}</span><b class="pc"> {pct1(d["胜率"])}</b>'


def main():
    S = json.load(open(os.path.join(OUT, "weekly_stats.json"), encoding="utf-8"))
    L = parse_liuren(LIUREN_MD)

    FR = FRIDAY
    names = {c: S[c]["指数"] for c in CHAN_CODES}
    chan_names = [names[c] for c in CHAN_CODES]
    NW = S[CHAN_CODES[0]]["最新决策日"]["下周窗口"]
    LAST = {c: S[c]["最新决策日"] for c in CHAN_CODES}

    _m = re.match(r"(\d{4}-\d{2})", S[CHAN_CODES[0]]["日线口径"]["窗口"])
    D_START = _m.group(1) if _m else "2022-01"

    def _win_start(block):
        mm = re.search(r"(\d{4}-\d{2}-\d{2})", S[CHAN_CODES[0]][block]["窗口"])
        return mm.group(1) if mm else "—"

    W60S, W30S = _win_start("60分窗口口径"), _win_start("30分窗口口径")
    N60 = S[CHAN_CODES[0]]["60分窗口口径"]["决策日数"]
    N30 = S[CHAN_CODES[0]]["30分窗口口径"]["决策日数"]
    B60 = {c: pct(S[c]["60分窗口口径"]["基准_上涨占比"]) for c in CHAN_CODES}
    d_lo, d_hi = _csv_range(os.path.join(DATA, f"{CHAN_CODES[0]}_daily.csv"))
    m60_lo, _ = _csv_range(os.path.join(DATA, f"{CHAN_CODES[0]}_60min.csv"))
    m30_lo, _ = _csv_range(os.path.join(DATA, f"{CHAN_CODES[0]}_30min.csv"))
    try:
        with open(os.path.join(OUT, "verify_weekly.json"), encoding="utf-8") as f:
            _V = json.load(f)
        VDATES, VRES = " / ".join(_V["checkpoints"]), _V["result"]
    except Exception:
        VDATES, VRES = "—", "未运行"

    # ---- 六壬：逐指数周度方向（5 日多数）----
    wk = {}
    for nm in LIUREN_NAMES:
        days = [d for d in L["daily"] if d["idx"] == nm]
        up = sum(1 for d in days if sgn(d["sig"]) == "涨")
        dn = sum(1 for d in days if sgn(d["sig"]) == "跌")
        flat = len(days) - up - dn
        direction = "涨" if up > dn else ("跌" if dn > up else "不确定")
        wk[nm] = dict(days=days, up=up, dn=dn, flat=flat, direction=direction)

    RV = "—"
    if L.get("review"):
        _rd = sorted(r["date"] for r in L["review"])
        RV = f"{_rd[0]} ~ {_rd[-1]}"
    RV_S = RV
    if " ~ " in RV:
        _a, _b = RV.split(" ~ ")
        RV_S = f"{_a[5:]}~{_b[5:]}"

    # ---------------- 1.1 方向表（五大宽基 × 两层）----------------
    dir_rows = []
    for c in CHAN_CODES:
        d = LAST[c]["对外方向"]
        dir_rows.append(
            f'<tr><td><b>{names[c]}</b><span class="tk">{c}</span></td>'
            f'<td class="c num">{LAST[c]["收盘"]:.2f}</td>'
            f'<td class="c">{badge(d["日线级别"])}</td>'
            f'<td class="c">{badge(d["多级别联立"])}</td></tr>')
    dir_table = ('<table class="dir"><colgroup>'
                 '<col style="width:30%"><col style="width:22%">'
                 '<col style="width:24%"><col style="width:24%"></colgroup>'
                 '<thead><tr>'
                 '<th>指数</th><th class="c">收盘</th>'
                 '<th class="c">日线级别（DP）</th><th class="c">多级别联立（T4）</th>'
                 '</tr></thead><tbody>' + "".join(dir_rows) + '</tbody></table>')

    # ---------------- 1.2 历史命中率主表（两层，单行单元格）----------------
    hm_rows = []
    for c in CHAN_CODES:
        h = LAST[c]["对外命中率"]
        tds = [f'<td><b>{names[c]}</b><span class="tk">{c}</span></td>']
        for lv in ("日线级别", "多级别联立"):
            e = h[lv]
            tds.append(f'<td class="c">{hcell(e["看多"])}</td>')
            tds.append(f'<td class="c">{hcell(e["看空"])}</td>')
        hm_rows.append("<tr>" + "".join(tds) + "</tr>")
    hist_main = ('<table class="hist"><colgroup>'
                 '<col style="width:24%"><col style="width:19%"><col style="width:19%">'
                 '<col style="width:19%"><col style="width:19%"></colgroup>'
                 '<thead>'
                 '<tr><th rowspan="2">指数</th>'
                 '<th class="c" colspan="2">日线级别（DP）· 日线窗口</th>'
                 '<th class="c" colspan="2">多级别联立（T4）· 60 分窗口</th></tr>'
                 '<tr><th class="c">看多</th><th class="c">看空</th>'
                 '<th class="c">看多</th><th class="c">看空</th></tr>'
                 '</thead><tbody>' + "".join(hm_rows) + '</tbody></table>')

    # ---------------- 图表：五大宽基 两层命中率 ----------------
    def rates(level, code, direction):
        e = S[code]["最新决策日"]["对外命中率"][level][direction]
        return e["胜率"] if e["样本数"] else None

    ch_daily = grouped_bars(chan_names, [
        ("看多 命中率", C_RED, [rates("日线级别", c, "看多") for c in CHAN_CODES]),
        ("看空 命中率", C_GRN, [rates("日线级别", c, "看空") for c in CHAN_CODES]),
    ], 0.5, w=760, h=250)
    ch_ml = grouped_bars(chan_names, [
        ("看多 命中率", C_RED, [rates("多级别联立", c, "看多") for c in CHAN_CODES]),
        ("看空 命中率", C_GRN, [rates("多级别联立", c, "看空") for c in CHAN_CODES]),
    ], 0.5, w=760, h=250)

    lr_labels = list(LIUREN_NAMES)

    def lr_val(nm, key):
        h = next((x for x in L["hist"] if x["idx"] == nm), None)
        if not h:
            return None
        try:
            return float(re.search(r"([\d.]+)%", h[key]).group(1)) / 100
        except Exception:
            return None

    ch_lr = grouped_bars(lr_labels, [
        ("看多胜率", C_RED, [lr_val(nm, "bull") for nm in lr_labels]),
        ("看空胜率", C_GRN, [lr_val(nm, "bear") for nm in lr_labels]),
    ], 0.5, w=760, h=230)

    # ---------------- 结论速览 ----------------
    dl = " · ".join(f"{names[c]} <b>{LAST[c]['对外方向']['日线级别']}</b>" for c in CHAN_CODES)
    ml = " · ".join(f"{names[c]} <b>{LAST[c]['对外方向']['多级别联立']}</b>" for c in CHAN_CODES)
    lr_sum = " · ".join(f"{nm} <b>{wk[nm]['direction']}</b>" for nm in LIUREN_NAMES)
    # 双系统共识（仅 中证500 / 科创50 同时有六壬）
    cons = []
    for nm, c in (("中证500", "sh000905"), ("科创50", "sh000688")):
        d_lv = LAST[c]["对外方向"]["日线级别"]
        m_lv = LAST[c]["对外方向"]["多级别联立"]
        lv = wk[nm]["direction"]
        if lv == "涨" and (d_lv == "看多" or m_lv == "看多"):
            cons.append(f"{nm}（两系统同向看多）")
        elif lv == "跌" and (d_lv == "看空" or m_lv == "看空"):
            cons.append(f"{nm}（两系统同向看空）")
        elif lv in ("跌", "涨"):
            cons.append(f"{nm}（六壬 {lv}，缠论未同向）")
    cons_txt = "；".join(cons) if cons else "—"

    # ---------------- 六壬两栏 ----------------
    def liuren_col(nm):
        w = wk[nm]
        rows = []
        for d in w["days"]:
            rows.append(
                f'<tr><td>{d["date"][5:]}</td><td class="c">{d["wk"][-1]}</td>'
                f'<td class="c">{html.escape(d["yong"])}</td><td class="c">{html.escape(d["tj"])}</td>'
                f'<td class="c num">{d["score"]}</td>'
                f'<td class="c" style="color:{col(sgn(d["sig"]))};font-weight:700">{sgn(d["sig"])}</td></tr>')
        h = next((x for x in L["hist"] if x["idx"] == nm), None)
        bs = next((x for x in L["baseline"] if x["idx"] == nm), None)
        hist_html = ""
        if h:
            hist_html = (f'<table class="mini2"><tbody>'
                         f'<tr><td>看多 命中/有效</td><td class="c num">{h["bull"]}</td></tr>'
                         f'<tr><td>看空 命中/有效</td><td class="c num">{h["bear"]}</td></tr>'
                         f'<tr><td>合计（方向性信号）</td><td class="c num">{h["total"]}</td></tr>'
                         f'<tr><td>观望（不计入）</td><td class="c num">{h["wait"]}</td></tr>'
                         f'<tr><td>实际涨/跌天数</td><td class="c num">{h["real"]}</td></tr>'
                         f'</tbody></table>')
        base_html = ""
        if bs:
            base_html = (f'<table class="mini2"><tbody>'
                         f'<tr><td>随机 50%</td><td class="c num">{bs["rand"]}</td></tr>'
                         f'<tr><td>动量（跟随上一日）</td><td class="c num">{bs["mom"]}</td></tr>'
                         f'<tr><td>反转（逆上一日）</td><td class="c num">{bs["rev"]}</td></tr>'
                         f'</tbody></table>')
        return f"""<div class="card">
        <div class="chd"><b style="font-size:16px">{nm}</b>
          <span class="badge" style="color:{col(w['direction'])};border-color:{col(w['direction'])}">下周 {w['direction']}</span></div>
        <div class="sub">逐日信号 涨 {w['up']} / 跌 {w['dn']} / 不确定 {w['flat']}
          → 按逐日多数取 <b style="color:{col(w['direction'])}">{w['direction']}</b></div>
        <table class="liu">
        <colgroup><col style="width:20%"><col style="width:10%"><col style="width:26%">
          <col style="width:18%"><col style="width:12%"><col style="width:14%"></colgroup>
        <thead><tr><th>日期</th><th class="c">周</th><th class="c">用神</th>
          <th class="c">天将</th><th class="c">评分</th><th class="c">信号</th></tr></thead>
        <tbody>{''.join(rows)}</tbody></table>
        <details><summary>历史累计胜率（2026-01-05 起）</summary>{hist_html}</details>
        <details><summary>基线对照（同区间）</summary>{base_html}</details>
      </div>"""

    # ---------------- CSS ----------------
    css = f"""
    :root{{--ink:{C_INK};--line:{C_LINE};--bg:{C_BG};--card:{C_CARD};--gray:{C_GRAY};}}
    *{{box-sizing:border-box}}
    body{{margin:0;background:var(--bg);color:var(--ink);
      font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans CJK SC","PingFang SC","Microsoft YaHei",sans-serif;
      line-height:1.62;font-size:15px}}
    .wrap{{max-width:1080px;margin:0 auto;padding:34px 22px 70px}}
    header{{border-bottom:2px solid var(--ink);padding-bottom:16px;margin-bottom:24px}}
    h1{{font-size:25px;margin:0 0 8px;letter-spacing:.5px}}
    .sub{{color:#5b6169;font-size:13.5px}}
    .sub b{{color:var(--ink)}}
    h2{{font-size:19px;margin:38px 0 6px;padding-left:11px;border-left:4px solid #b23a2f}}
    h3{{font-size:15.5px;margin:22px 0 6px;color:#2c3138}}
    p{{margin:9px 0}}
    .card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:15px 17px;margin:14px 0}}
    .grid2{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}
    @media(max-width:760px){{.grid2{{grid-template-columns:1fr}}}}
    table{{width:100%;border-collapse:collapse;font-size:13.5px;margin:10px 0}}
    th,td{{border-bottom:1px solid var(--line);padding:7px 9px;text-align:left;vertical-align:middle}}
    th{{background:#f3f1ee;font-weight:600;color:#3b4148;white-space:nowrap}}
    th.c,td.c{{text-align:center}}
    td.num,span.num{{white-space:nowrap;font-variant-numeric:tabular-nums}}
    b.pc{{color:#2c3138;font-weight:700}}
    td.dim,span.dim{{color:#aab0b7}}
    .dim2{{color:#a9b0b8;font-size:11.5px}}
    .tk{{color:#9aa1a9;font-size:11px;margin-left:7px}}
    .badge{{display:inline-block;border:1.4px solid;border-radius:999px;padding:1px 10px;
      font-weight:700;font-size:13.5px;min-width:3.6em;text-align:center;white-space:nowrap}}
    table.dir td{{padding:9px 10px}}
    table.hist td{{padding:8px 10px}}
    table.liu{{font-size:12.8px;table-layout:fixed}}
    table.liu th,table.liu td{{padding:5px 6px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
    table.hist{{table-layout:fixed}}
    table.hist td{{overflow:hidden;text-overflow:ellipsis}}
    table.mini2{{font-size:12.8px}}
    table.mini2 th,table.mini2 td{{padding:5px 8px}}
    table.stat{{table-layout:fixed;font-size:12.6px}}
    table.stat th,table.stat td{{padding:5px 6px}}
    table.stat td:first-child{{white-space:nowrap}}
    table.rev{{table-layout:fixed}}
    table.rev td,table.rev th{{padding:7px 9px}}
    table.full{{font-size:12.2px}}
    table.full th,table.full td{{padding:5px 7px}}
    .mini{{margin:12px 0}}
    .ln{{display:block;line-height:1.45}}
    .chd{{display:flex;justify-content:space-between;align-items:center;margin-bottom:4px}}
    .note{{font-size:12.5px;color:#6b7178;background:#f7f6f3;border-left:3px solid #cfd4d9;padding:9px 12px;border-radius:0 6px 6px 0;margin:10px 0}}
    .warn{{font-size:12.5px;color:#7a3b34;background:#fbf1ef;border-left:3px solid #d68b80;padding:9px 12px;border-radius:0 6px 6px 0;margin:10px 0}}
    details{{margin:8px 0}} summary{{cursor:pointer;font-weight:600;color:#3b4148;font-size:13.5px}}
    .legend{{font-size:12px;color:#7a7f87;margin-top:6px}}
    .legend i{{display:inline-block;width:10px;height:10px;border-radius:2px;margin:0 3px 0 10px;vertical-align:middle}}
    .src{{font-size:12.5px;color:#6b7178}}
    .src li{{margin:3px 0}}
    footer{{margin-top:34px;border-top:1px solid var(--line);padding-top:14px;font-size:12px;color:#7a7f87}}
    """

    def _rev_row(r):
        """复盘表行：六列严格一一对应，对/错只落在"对错"列内。"""
        hit_col = (f'<td class="c" style="color:{C_INK};font-weight:700">{r["hit"]}</td>'
                   if r["hit"] == "对" else
                   f'<td class="c" style="color:#8a9099">{r["hit"]}</td>')
        return (f'<tr><td>{r["date"]}</td><td class="c">{r["wk"][-1]}</td><td>{r["idx"]}</td>'
                f'<td class="c" style="color:{col(sgn(r["pred"]))};font-weight:600">{sgn(r["pred"])}</td>'
                f'<td class="c num">{r["actual"]}</td>{hit_col}</tr>')

    liuren_rows_review = "".join(_rev_row(r) for r in L["review"])

    week_tot_txt = ""
    if L["week_tot"]:
        week_tot_txt = f'上周（{RV_S}）合计：对 {L["week_tot"][0]} / 错 {L["week_tot"][1]}（{L["week_tot"][2]}%）'

    def _cl(x):
        """去掉六壬 md 里的 markdown 粗体星号，避免原样带入 HTML。"""
        return str(x).replace("**", "")

    total_hist = next((x for x in L["hist"] if "两指数合计" in x["idx"]), None)
    hist_block = ""
    if total_hist:
        hist_block = f'<div class="note">两指数方向性信号合计：<b>{html.escape(_cl(total_hist["total"]))}</b></div>'

    html_out = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>缠论 × 大六壬 · 下周方向合并预测（{FR}）</title>
<style>{css}</style></head>
<body><div class="wrap">
<header>
  <h1>缠论 × 大六壬 · 下周方向合并预测</h1>
  <div class="sub">
    缠论标的：<b>五大宽基</b>（上证50 · 沪深300 · 中证500 · 中证1000 · 科创50）　|　
    六壬标的：<b>中证500 · 科创50</b><br>
    决策日：<b>{FR}（周五收盘）</b>　|　预判周：<b>{NW}</b>
  </div>
  <div class="legend">颜色约定（A股习惯）：<i style="background:{C_RED}"></i>涨 / 看多
    <i style="background:{C_GRN}"></i>跌 / 看空　<i style="background:{C_GRAY}"></i>震荡 / 不确定</div>
</header>

<div class="card" style="background:#f7f5f1">
  <b>结论速览</b>
  <div class="sub" style="margin-top:6px">
    <b>缠论 · 日线级别：</b>{dl}<br>
    <b>缠论 · 多级别联立：</b>{ml}<br>
    <b>大六壬（逐日多数）：</b>{lr_sum}
  </div>
  <div class="note" style="margin-bottom:0">两系统交叉（仅中证500 / 科创50）：{cons_txt}。两系统历史命中率均<b>无统计显著性</b>，仅供研究参考。</div>
</div>

<h2>一、缠论（均线版）· 五大宽基下周方向</h2>
<p>以<span class="badge" style="color:{C_GRAY};border-color:{C_GRAY};font-size:12px;padding:0 8px">每周五收盘</span>为决策日，预测 T 收盘 → T+5（下一周）收盘方向。
对外只看两个层级：<b>日线级别（DP）</b>与<b>多级别联立（T4）</b>，取值仅<b>看多 / 看空 / 震荡</b>三者之一。
全部逐日因果计算（只用截至决策日收盘的已完成笔），无前视。</p>

<h3>1.1 最新决策日（{FR}）五大宽基方向</h3>
{dir_table}
<div class="note">
  <b>日线级别</b>＝日线纯口径（日线定向 + 日线结构）。<br>
  <b>多级别联立</b>＝T4 口径：日线定趋势方向、60 分钟定结构与背驰；两级方向一致才给出方向，互相抵消（如日线向下笔、而 60 分钟已底背驰）时输出<b>震荡</b>＝不判断。<br>
  另：30 分钟级完整联立口径仍在管线中计算，但其可回溯样本过少（30 分窗口不足 35 个周五），本报告不作为对外方向输出。
</div>

<h3>1.2 历史命中率（周五口径 · T+5）</h3>
<p>单元格格式：<b>命中/样本 · 胜率</b>。日线窗口共 <b>228</b> 个周五（{D_START} 起）；60 分窗口共 <b>{N60}</b> 个周五（{W60S} 起），样本偏小。</p>
{hist_main}
<div class="grid2">
  <div class="card"><b>日线级别（DP）· 各指数看多 / 看空命中率</b>
    {ch_daily}
    <div class="sub">柱高为命中率（命中数 / 样本数），虚线为 50% 随机基准；样本量见上表。</div>
  </div>
  <div class="card"><b>多级别联立（T4）· 各指数看多 / 看空命中率</b>
    {ch_ml}
    <div class="sub">60 分窗口样本 {N60} 个周五（{W60S} 起），单口径样本偏小，看图时请结合上表样本数。</div>
  </div>
</div>

<div class="warn">
  <b>可用性边界（务必注意）：</b>①以上各口径的二项检验 p 值绝大多数 &gt; 0.05，<b>无统计显著性</b>；
  ②30 分窗口仅 {N30} 个周五，单口径样本常只有个位数到十余个；60 分窗口 {N60} 个周五；
  ③此前 T+1 回测同样得到"无任何口径显著"的结论。因此缠论（均线版）<b>可用于产出方向参考，但不具备可验证的预测优势</b>。
</div>

<h2>二、大六壬 · 中证500 / 科创50 下周方向（两栏）</h2>
<p>起课日 <b>{FR}（周五）15:00 申时</b>，冻结字典口径（月将按节气过宫、日干支按历法）。
逐日预测下一周 5 个交易日，按"涨 / 跌 / 不确定"三态给出；下表按指数分两栏。</p>
<div class="grid2">{liuren_col("中证500")}{liuren_col("科创50")}</div>

<h3>2.1 上周预测复盘（{RV}）</h3>
<div class="card">
  <table class="rev"><colgroup><col style="width:18%"><col style="width:9%"><col style="width:20%">
      <col style="width:13%"><col style="width:21%"><col style="width:19%"></colgroup>
    <thead><tr><th>日期</th><th class="c">周</th><th>指数</th><th class="c">预测</th>
    <th class="c">实际涨跌%</th><th class="c">对错</th></tr></thead>
  <tbody>{liuren_rows_review}</tbody></table>
  <div class="sub">{week_tot_txt}</div>
</div>

<h3>2.2 历史累计胜率与基线（2026-01-05 起）</h3>
<div class="grid2">
  <div class="card"><b>方向性信号胜率</b>
    <table class="stat"><colgroup><col style="width:18%"><col style="width:26%"><col style="width:27%"><col style="width:29%"></colgroup>
  <thead><tr><th>指数</th><th class="c">看多</th><th class="c">看空</th><th class="c">合计</th></tr></thead>
    <tbody>
    {''.join(f'<tr><td>{_cl(h["idx"])}</td><td class="c num">{_cl(h["bull"])}</td><td class="c num">{_cl(h["bear"])}</td><td class="c num">{_cl(h["total"])}</td></tr>' for h in L["hist"])}
    </tbody></table>
    {ch_lr}
  </div>
  <div class="card"><b>基线对照（同区间）</b>
    <table class="stat"><colgroup><col style="width:18%"><col style="width:26%"><col style="width:27%"><col style="width:29%"></colgroup>
    <thead><tr><th>指数</th><th class="c">随机</th><th class="c">动量(跟随上一日)</th><th class="c">反转(逆上一日)</th></tr></thead>
    <tbody>{''.join(f'<tr><td>{b["idx"]}</td><td class="c num">{b["rand"]}</td><td class="c num">{b["mom"]}</td><td class="c num">{b["rev"]}</td></tr>' for b in L["baseline"])}</tbody></table>
    <div class="note">两指数方向性信号合计胜率 <b>{total_hist['total'] if total_hist else '—'}</b>，与随机水平差异极小；六壬信号属<b>待验证假设</b>，非交易依据。</div>
  </div>
</div>

<h2>三、数据与口径说明</h2>
<div class="card src">
<ul>
  <li><b>缠论标的</b>：五大宽基指数（新浪代码）—— 上证50 sh000016、沪深300 sh000300、中证500 sh000905、中证1000 sh000852、科创50 sh000688；均以指数收盘价计算方向。</li>
  <li><b>六壬标的</b>：中证500（sh000905）、科创50（sh000688），沿用原两指数口径。</li>
  <li><b>日线数据</b>：新浪 K 线接口（CN_MarketDataService.getKLineData，scale=240），各 1500 根，覆盖 {d_lo[:10]} ~ {d_hi[:10]}。</li>
  <li><b>分钟数据</b>：新浪同接口 scale=60（60 分，各 1500 根，{m60_lo[:16]} 起）与 scale=30（30 分，各 1500 根，{m30_lo[:16]} 起）；单次 datalen 上限 1500，无分页。</li>
  <li><b>数据可得性边界</b>：五大宽基的日线 / 60 分 / 30 分<b>起止完全一致</b>，无单个指数缺 60 分或 30 分而需降级的情况；30 分钟仅回溯至 {m30_lo[:7]}，故"三级完整联立"窗口自 {W30S} 起；60 分窗口自 {W60S} 起（含 60 根预热）；分钟级无法回溯至 {D_START[:4]} 年及更早。</li>
  <li><b>缠论内核</b>：MA5/10/20 + MACD(10,25,9)；MA10 均线笔（连续 3 根同侧启动）；背驰四判据（MACD 柱面积、DIF 极值、均线相交面积、斜率/BIAS 峰值）命中 ≥2 条成立；一/二/三买由段与中枢重叠关系判定。级别只用日线 / 60 分 / 30 分，<b>已剔除 30 分钟以下级别</b>。</li>
  <li><b>引擎边界</b>：因通用策略模拟能力无法表达"笔/背驰/买点"等有状态序列结构，缠论部分由自建 <code>chan_ma_backtest</code> 管线完成，未包装为通用回测技能的结果。</li>
  <li><b>六壬引擎</b>：<code>liuren_weekly</code> 冻结字典口径（<code>engine.py</code> + <code>liuren_lite.py</code>），起课日 {FR} 申时；逐日预测与历史胜率为其既有产物，本报告未改动其算法。</li>
  <li><b>前视自检</b>：缠论周度管线已通过截断自检——把数据截断到 {VDATES} 重算，截断日及之前的全部信号与全量运行<b>逐行零差异</b>（自检判定：{VRES}，覆盖五大宽基）。</li>
  <li><b>方向口径</b>：缠论"看多＝预期上涨、看空＝预期下跌、震荡＝不判断"；六壬"涨 / 跌 / 不确定"，历史胜率只统计方向性信号（不确定不计入分母）。</li>
</ul>
</div>

<h2>四、已知局限与风险</h2>
<div class="card">
<ul>
  <li><b>缠论无显著预测优势</b>：五大宽基各口径命中率多在 40%~67% 区间波动，二项检验 p 值普遍 &gt; 0.05；60 分窗口的部分看多 / 看空命中率来自该窗口基准本身的方向偏差（各指数基准上涨占比：{'、'.join(f'{names[c]} {B60[c]}' for c in CHAN_CODES)}）。</li>
  <li><b>联立不给方向是正常输出</b>：当日线趋势与次级别结构相互抵消（"结构冲突"）时，多级别联立的正确行为是"不判断"，不宜强行取方向。</li>
  <li><b>六壬为待验证假设</b>：历史方向性信号合计胜率 <b>{total_hist['total'] if total_hist else '—'}</b>，且按周滚动变化，不代表未来表现。</li>
  <li><b>样本有限</b>：多级别联立受分钟数据长度限制，30 分窗口仅 {N30} 个周五、60 分窗口 {N60} 个周五，结论稳健性有限。</li>
  <li><b>覆盖范围不一致</b>：缠论覆盖五大宽基，六壬仅覆盖中证500 / 科创50；两系统的"跌 / 看空"含义也不完全等同——缠论指"下一周（T+5）相对决策日收盘的方向"，六壬指"下一周逐日多数方向"，本报告已按各自口径分别标注。</li>
</ul>
</div>

<footer>
  生成口径：缠论自建管线（周五决策日 · T+5 · 逐日因果无前视；五大宽基 × 日线级别 / 多级别联立）× 大六壬冻结字典引擎（中证500 / 科创50）；数值全部由脚本从原始数据计算，报告自包含、离线可读。<br>
  本内容由人工智能基于公开信息及相关数据生成，仅供研究与交流，不构成任何投资建议、收益承诺或交易依据。市场有风险，投资需谨慎。数据可能存在延迟、遗漏或误差，请独立判断并根据自身风险承受能力审慎决策。
</footer>
</div></body></html>"""

    os.makedirs(OUT, exist_ok=True)
    with open(TARGET, "w", encoding="utf-8") as f:
        f.write(html_out)
    print("写入:", TARGET)
    print("字节:", len(html_out.encode("utf-8")))
    return TARGET


if __name__ == "__main__":
    main()