# -*- coding: utf-8 -*-
try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
    from tasks._shared.csv_cache import read_csv_cached
import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
"""生成《抱团＋市场宽度背离判据对比（全口径）》中文 HTML 报告（自包含，图片 base64 内嵌）
口径：200 只活跃股 —— 全市场等权 + 6 个动态聚类 + 科创板26只横截面 + 科创50指数（单列）
"""
import base64, pickle
from datetime import datetime
import numpy as np, pandas as pd

BASE = (WS + "/ses_03def3e60ffe4vtZwanD6x94Ml/")
OUT = BASE + "抱团宽度背离判据对比报告-全口径.html"

CROSS = read_csv_cached(BASE + "breadth_rules_full_cross.csv")
STAR = read_csv_cached(BASE + "breadth_rules_full_star.csv")
MKT = read_csv_cached(BASE + "breadth_rules_full_market.csv")
F = pickle.load(open(BASE + "bt_full.pkl", "rb"))
SEGS, DET = F["segs"], F["det_cross"]
BR = pickle.load(open(BASE + "bt_breadth.pkl", "rb")).copy()
S, E = F["S"], F["E"]
BR["nh_ratio"] = BR["nh20"] / BR["nh20"].rolling(20).mean()
W = BR.loc[S:E]

ORD = ["全市场", "cluster_0(中际旭创/新易盛)", "cluster_1(兆易创新/寒武纪)", "cluster_2(药明康德/昆仑万维)",
       "cluster_3(贵州茅台/中国平安)", "cluster_4(宁德时代/东方财富)", "cluster_5(中国船舶/紫金矿业)",
       "科创板26只(横截面)", "科创50指数(000688)"]
NAME = {"全市场": "全市场（200 只活跃股等权）", "cluster_0(中际旭创/新易盛)": "聚类0 · 光模块（中际旭创/新易盛）",
        "cluster_1(兆易创新/寒武纪)": "聚类1 · 半导体（兆易创新/寒武纪）",
        "cluster_2(药明康德/昆仑万维)": "聚类2 · 医药+AI（药明康德/昆仑万维）",
        "cluster_3(贵州茅台/中国平安)": "聚类3 · 权重蓝筹（贵州茅台/中国平安）",
        "cluster_4(宁德时代/东方财富)": "聚类4 · 新能源+券商（宁德时代/东方财富）",
        "cluster_5(中国船舶/紫金矿业)": "聚类5 · 周期资源（中国船舶/紫金矿业）",
        "科创板26只(横截面)": "科创板26只（横截面等权）", "科创50指数(000688)": "科创50 指数（000688）"}
NSEG_CROSS = int(CROSS["总段数"].iloc[0])       # 21
NSEG_STAR = int(STAR["总段数"].iloc[0])         # 4


def b64(p):
    return "data:image/png;base64," + base64.b64encode(open(BASE + p, "rb").read()).decode()


def f3(v, dash="—"):
    return dash if pd.isna(v) else f"{float(v):.3f}"


def fint(v, dash="—"):
    return dash if pd.isna(v) else str(int(v))


CSS = """
<style>
*{box-sizing:border-box}
body{margin:0;background:#f4f6f8;font-family:"Noto Sans SC","Microsoft YaHei","PingFang SC",sans-serif;
 color:#1f2328;line-height:1.75;-webkit-font-smoothing:antialiased}
.wrap{max-width:1120px;margin:0 auto;padding:36px 22px 64px}
h1{font-size:28px;line-height:1.4;margin:0 0 10px;letter-spacing:.2px}
h2{font-size:20px;margin:38px 0 12px;padding-left:11px;border-left:4px solid #1f6feb}
h3{font-size:16px;margin:22px 0 8px;color:#24292f}
.meta{color:#6b7280;font-size:13px;margin-bottom:22px}
.card{background:#fff;border:1px solid #e3e8ee;border-radius:10px;padding:20px 22px;margin:14px 0;
 box-shadow:0 1px 2px rgba(16,24,40,.04)}
.tag{background:#eef4ff;color:#1f6feb;border-radius:20px;padding:3px 12px;font-size:12.5px}
.tag.g{background:#e9f7ef;color:#1a7f37}.tag.r{background:#fdeceb;color:#cf222e}
.tag.y{background:#fdf5e3;color:#9a6700}
table{width:100%;border-collapse:collapse;font-size:13.2px;background:#fff}
th,td{border-bottom:1px solid #e8ecf1;padding:7px 9px;text-align:center;white-space:nowrap}
th{background:#f6f8fa;color:#57606a;font-weight:600}
td.l,th.l{text-align:left;white-space:normal}
tr:hover td{background:#fafbfc}
.best{background:#e9f7ef!important;font-weight:600}
.warn{background:#fff9ec!important}
.bad{color:#cf222e;font-weight:600}
.good{color:#1a7f37;font-weight:600}
img{width:100%;border:1px solid #e3e8ee;border-radius:8px;background:#fff;margin-top:8px}
.cap{color:#6b7280;font-size:12.5px;margin:6px 0 0}
ul{margin:8px 0 4px;padding-left:22px}li{margin:5px 0}
.note{background:#fffaf0;border-left:4px solid #d29922;padding:12px 16px;border-radius:6px;font-size:13.4px;color:#5b4a1f}
.gray{color:#6b7280;font-size:12.6px}
.scroll{overflow-x:auto}
footer{margin-top:34px;border-top:1px solid #e3e8ee;padding-top:14px;color:#6b7280;font-size:12.6px}
code{background:#f2f4f7;border-radius:4px;padding:1px 5px;font-size:12.6px}
</style>
"""


def row_tab(df, best_key=(), warn_key=()):
    rows = []
    for _, r in df.iterrows():
        nm = r["规则"]
        cls = ""
        if any(k in nm for k in best_key):
            cls = "best"
        elif any(k in nm for k in warn_key):
            cls = "warn"
        rows.append(
            f"<tr class='{cls}'><td class='l'>{nm}</td><td>{fint(r['事件数'])}</td><td>{fint(r['命中'])}</td>"
            f"<td>{f3(r['误报率A'])}</td><td>{f3(r['均预警位置A'])}</td><td>{fint(r['覆盖段'])}</td>"
            f"<td>{fint(r['总段数'])}</td><td>{fint(r['漏报段'])}</td><td>{f3(r['误报率B'])}</td>"
            f"<td>{f3(r['均预警位置B'])}</td></tr>")
    return "\n".join(rows)


def fmt_mkt():
    rows = []
    for _, r in MKT.iterrows():
        days = str(r["触发日"]).replace(",", "；")
        rows.append(f"<tr><td class='l'>{r['市场级规则']}</td><td>{fint(r['2026年触发次数'])}</td>"
                    f"<td>{fint(r['有效'])}</td><td class='good'>{float(r['有效率']):.0%}</td>"
                    f"<td>{f3(r['均预警位置'])}</td><td class='l gray'>{days}</td></tr>")
    return "\n".join(rows)


def fmt_seg():
    rows = []
    for o in ORD:
        if o == "科创50指数(000688)":
            continue
        for a, b, hv, lv, rt in SEGS[o]:
            rows.append(f"<tr><td class='l'>{NAME[o]}</td><td>{a.date()}</td><td>{b.date()}</td>"
                        f"<td>{hv:.0f}</td><td>{lv:.0f}</td><td class='bad'>{rt:.1%}</td></tr>")
    for a, b, hv, lv, rt in SEGS["科创50指数(000688)"]:
        rows.append(f"<tr class='warn'><td class='l'>{NAME['科创50指数(000688)']}</td><td>{a.date()}</td><td>{b.date()}</td>"
                    f"<td>{hv:.0f}</td><td>{lv:.0f}</td><td class='bad'>{rt:.1%}</td></tr>")
    return "\n".join(rows)


NOTE_DAY = {
    "2026-02-02": "环境级宽度首次亮灯：市场仍涨（20日 +4.8%）但创新高家数比仅 0.14、上涨家数占比 0.150 → 对应聚类1 自 01-28 起的 −14.7% 段，比抱团结构信号更早",
    "2026-03-17": "创新高萎缩 0.49、宽度水位 0.454，全市场 20 日动量转负 −1.2%",
    "2026-03-23": "宽度极弱（上涨家数占比 0.075、创新高比 0.10），但当日全市场并未抱团（z_ψ 未破 1.5）",
    "2026-04-08": "抱团但宽度极强（上涨家数占比 0.925、创新高比 3.07、20日 +3.2%）→ 上涨中继，全市场与聚类0 的警报为假",
    "2026-05-14": "市场仍涨（20日 +25.7%）但创新高比 0.39、上涨家数占比 0.195 → 聚类2/5 真实下跌段被覆盖",
    "2026-07-02": "抱团＋创新高萎缩（0.22）→ 后续 06-30 起的 −29% 段已在进行中",
    "2026-07-16": "抱团且宽度崩塌（上涨家数占比 0.275、创新高比 0.65、20日 −7.7%）→ 全市场 −33.6% 段启动日附近",
    "2026-07-17": "宽度加速恶化（上涨家数占比 0.150、创新高比 0.48、20日 −18.4%）→ 危险确认",
    "2026-08-19": "抱团＋宽度收缩（创新高比 0.44、上涨家数占比 0.175）→ 全市场第二次下跌段起点附近",
    "2026-08-21": "环境级顶背离（市场仍涨 +3.5% 但创新高比 0.49）→ 全市场、聚类4 二次下跌被覆盖",
    "2026-09-04": "结构＋宽度动量＋价格三重确认（宽度水位 0.469）→ 命中",
    "2026-09-24": "宽度再度转弱（创新高比 0.30、上涨家数占比 0.185）→ 09 月下跌段确认",
}


def fmt_days():
    rows = []
    for day in NOTE_DAY:
        r = W.loc[day]
        cls = "warn" if day in ("2026-04-08", "2026-03-23") else ""
        rows.append(f"<tr class='{cls}'><td>{day}</td><td>{r['adv']:.3f}</td><td>{r['nh_ratio']:.2f}</td>"
                    f"<td>{r['nav_r20']:+.3f}</td><td>{r['adv_ma20']:.3f}</td><td class='l'>{NOTE_DAY[day]}</td></tr>")
    return "\n".join(rows)


def c2_days():
    out = []
    for o in ORD:
        for t, s in DET["C2 结构+宽度动量+价格(R1 & r20≤0 & R2)"].get(o, []):
            if s.startswith("覆盖@"):
                out.append(f"{NAME[o].split('（')[0]} {t}（段内@{s.split('@')[-1]}）")
            elif s == "落空":
                out.append(f"{NAME[o].split('（')[0]} {t}（段外）")
    return "；".join(out)


HTML = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>抱团＋市场宽度背离判据对比 · 全口径（2026-01-05 ~ 2026-10-15）</title>
{CSS}</head><body><div class="wrap">

<h1>“抱团”该配一把市场宽度的尺子<br><span class="gray" style="font-size:16px">宽度背离判据 vs 结构序参量 vs 价格闸门 · 200 只活跃股口径逐项对比回测</span></h1>
<div class="meta">回测窗口 2026-01-05 ~ 2026-10-15（187 个交易日）<br>
测试对象：<b>200 只活跃股</b>口径 —— 全市场等权 ＋ <b>6 个动态聚类</b>（Ward，120 日滚动，取最新成分）＋ <b>科创板 26 只横截面</b>；另单列 <b>科创50 指数（000688）</b><br>
样本内真实下跌段：横截面 {NSEG_CROSS} 段 ＋ 科创50 {NSEG_STAR} 段（≥12% 回撤，12% zigzag 切分）｜生成时间 {datetime.now().strftime('%Y-%m-%d %H:%M')}</div>

<div class="card">
<h3 style="margin-top:0">一句话结论</h3>
<p style="margin:6px 0 0">你的判断成立，但成立的方式和直觉略有不同：<b>市场宽度补上的是“精度”，不是“提前量”</b>。
当“抱团（z_ψ 高）＋宽度同步走强”时，结构信号给出的警报大概率是假警报（2026-04-08 全市场等权净值 20 日 +3.2%、创新高家数比 3.07、上涨家数占比 0.925，随后全市场与光模块聚类均未下跌）；
当“抱团＋宽度崩塌”时才是真危险（2026-07-16/17 创新高家数比降到 0.65/0.48、上涨家数占比 0.275/0.150，紧接全市场 −33.6% 下跌段）。
加上宽度条件后精度明显改善：原结构信号 <code>R1</code> 事件口径误报率 0.571 → <b>“结构＋宽度动量＋价格” 0.385</b>（最佳事件口径）、<b>“抱团＋顶背离”段口径 0.273</b>（最佳段口径）；
但<b>必须如实说明：把对象扩到全口径（8 个横截面对象、21 段下跌）后，没有哪条规则能全命中</b>——含宽度规则的预警位置在 0.84~0.90，与原结构信号（0.87）基本持平，宽度不是择时触发器。</p>
</div>

<h2>一、四条主要结论（全口径数据）</h2>
<div class="card">
<ul>
<li><b>① 宽度治的是“假警报”，方向被数据证实。</b>原结构信号 <code>R1（z_ψ&gt;1.5 且 z_χ&gt;1）</code>在窗口内共 14 次预警（事件口径），其中仅 6 次在预警后 20 日内出现 ≤−8% 回撤（事件口径误报率 0.571）；换成段口径，7 次落在真实下跌段内、7 次落空（段口径误报率 0.500）——落空集中在 04-08 的全市场与聚类0（当日上涨家数占比 0.925、创新高家数比 3.07，宽度极强）。加上宽度条件后，事件口径误报率从 <b>0.571 降到 0.385（C2）／0.429（B4）／0.455（E3）</b>，段口径从 <b>0.500 降到 0.273（E3）／0.333（C1）／0.385（C2）</b>；04-08 那批全市场／聚类0 的假警报在 B18／C2／E3／B4 里已不再出现。</li>
<li><b>② 宽度不能单独当判据，只能当过滤器。</b>板块级单用宽度（宽度动量／创新高萎缩／宽度水位）段口径误报率 0.522~0.611，环境级“市场仍涨但创新高萎缩／水位低”段口径 0.567~0.600，均不低于结构信号本身（段口径 0.500）；单用宽度还会在上涨中继里频繁误报（如 D1 宽度动量 24 次事件仅 6 次命中）。宽度只有叠加在“抱团／结构”前提上才有增益。</li>
<li><b>③ 全口径下，覆盖与精度的最优解是两条“抱团＋宽度”规则。</b><span class="tag g">抱团＋创新高萎缩 B18</span> 覆盖 {NSEG_CROSS} 段中的 10 段（原信号 7 段）、段口径误报率 0.444；<span class="tag g">抱团＋顶背离 E3</span> 段口径误报率 0.273（全场最低）、覆盖 8 段；<span class="tag g">结构＋宽度动量＋价格 C2</span> 事件口径误报率 0.385（全场最低）、段口径 0.385。三者各有所长，没有一条全面最优。</li>
<li><b>④ 环境级（市场整体）宽度信号：2026 年每次触发都对应到真实下跌段，但它帮的是“覆盖”，不是“提前”。</b>“市场仍涨但创新高萎缩”“市场仍涨但上涨家数水位低”等 5 条市场级规则，2026 年分别触发 3~6 次，每一次触发当天都至少有一个对象已处于真实下跌段内（有效率 100%，宽松口径，见第五部分）；触发时净值已降至阶段高点的 0.84~0.90（回调 10%~16%），与原结构信号（0.87）相比没有更早。它真正的独特价值是<b>不依赖“抱团”前提</b>：2026-02-02 就首次亮灯（创新高家数比 0.14、上涨家数占比 0.150），对应聚类1 从 01-28 开始的 −14.7% 下跌，而同期抱团结构信号全程沉默。</li>
</ul>
</div>

<h2>二、判据是怎么定的</h2>
<div class="card">
<h3>宽度三指标（在 200 只活跃股面板上按日计算，横截面口径）</h3>
<div class="scroll"><table>
<tr><th class="l">指标</th><th class="l">定义</th><th class="l">阈值 / 含义</th></tr>
<tr><td class="l">宽度动量 nav_r20</td><td class="l">全市场等权净值 20 日涨幅</td><td class="l">≤ 0 视为宽度未走强（B1/B6/C2 用 ≤0；D1 单用为 ≤ -2%）</td></tr>
<tr><td class="l">创新高萎缩 nh_ratio</td><td class="l">创 20 日新高家数 ÷ 其自身 20 日均值</td><td class="l">&lt; 0.5 视为扩张收缩（窗口内 ≤18.2% 的日子）</td></tr>
<tr><td class="l">宽度水位 adv_ma20</td><td class="l">上涨家数占比的 20 日均值</td><td class="l">&lt; 0.47 视为水位偏低（窗口内 27.3% 的日子）</td></tr>
</table></div>
<p class="cap">参照：窗口内 nav_r20 ≤ 0 的日子占 28.9%，“市场仍涨且创新高萎缩”的日子占 10.7% —— 后者才是真正稀缺的背离态。</p>
<h3>规则族</h3>
<div class="scroll"><table>
<tr><th class="l">族</th><th class="l">规则</th><th class="l">含义</th></tr>
<tr><td class="l">结构（原信号）</td><td class="l">R1：z_ψ&gt;1.5 且 z_χ&gt;1；R1严格：z_ψ&gt;2 且 z_χ&gt;1.5</td><td class="l">相变序参量抱团 + 涨落放大</td></tr>
<tr><td class="l">价格闸门 R2</td><td class="l">跌破 MA20，或自区间高点回撤 ≥10%</td><td class="l">纯价格确认，只求“不逆势”</td></tr>
<tr><td class="l">宽度单用 D*</td><td class="l">D1 宽度动量 ≤ -2%；D2 创新高萎缩 &lt;0.5×均；D3 水位 &lt;0.47</td><td class="l">检验宽度能否独立预警</td></tr>
<tr><td class="l">背离（环境级）E*</td><td class="l">E1 市场仍涨 ＆ 创新高萎缩；E2 市场仍涨 ＆ 水位偏低；E3 抱团 ＆ 市场仍涨 ＆ 创新高萎缩</td><td class="l">“抱团但宽度没跟上”的直接形式化</td></tr>
<tr><td class="l">抱团＋宽度 B*</td><td class="l">B1 抱团＆宽度动量≤0；B18 抱团＆创新高萎缩；B4 抱团＆动量＆水位</td><td class="l">抱团前提下叠加宽度过滤</td></tr>
<tr><td class="l">结构叠加 C*</td><td class="l">B6 结构＆宽度动量；C1 结构＆价格；C2 结构＆宽度动量＆价格</td><td class="l">在最优结构信号上逐层加过滤器</td></tr>
</table></div>
<h3>口径（避免歧义）</h3>
<ul>
<li><b>对象集</b>：全市场等权 ＋ 6 个动态聚类 ＋ 科创板26只横截面，共 8 个横截面对象、{NSEG_CROSS} 段真实下跌；科创50 指数（000688）为单序列，单列一节（{NSEG_STAR} 段），因缺少横截面，结构类规则对其不适用。</li>
<li><b>事件口径 A</b>：状态由 False→True 的首日记为一次预警，同一规则两次预警至少间隔 20 个交易日（去抖），窗口起点前一日状态作初始态。<b>命中</b>＝预警后 20 个交易日内最大跌幅 ≤ −8%；否则记误报。</li>
<li><b>段口径 B</b>：对象真实下跌段由 12% zigzag 切出；预警日落在某段 [峰, 谷] 区间内记“覆盖该段”，否则记落空事件。</li>
<li><b>误报率A（事件口径）</b>＝落空事件 ÷ 全部事件（含“未完成窗口”的事件不计入分母）；<b>误报率B（段口径）</b>＝落空事件数 ÷（覆盖段数 ＋ 落空事件数）。两列都列在表里，看结论时请认准同一口径。</li>
<li><b>预警位置 A / B（净值口径，越小＝越早）</b>：A ＝ 预警日净值 ÷ 预警日前 20 日的最高净值；B ＝ 预警日净值 ÷ 所在下跌段的峰值净值。0.85 表示预警时净值已从高点回落约 15%。两者都不是“时间位置”，是本报告避免时间口径歧义后采用的统一指标。</li>
<li><b>“未完成窗口”</b>：预警日距 2026-10-15 不足 20 个交易日，无法判定命中与否，单独列出、不计入误报率分母。</li>
</ul>
</div>

<h2>三、逐规则对比（横截面 8 对象 × {NSEG_CROSS} 段）</h2>
<div class="card">
<div class="scroll"><table>
<tr><th class="l">规则</th><th>事件数</th><th>命中</th><th>误报率A</th><th>位置A</th><th>覆盖段</th><th>总段数</th><th>漏报段</th><th>误报率B</th><th>位置B</th></tr>
{row_tab(CROSS, best_key=("★", "C2"), warn_key=("仅宽度", "环境级"))}
</table></div>
<p class="cap">绿底：含宽度过滤且精度最优；浅黄底：宽度单用／环境级背离（说明宽度不能单独作判据）。覆盖段共 {NSEG_CROSS} 段；位置列＝预警日净值 ÷ 阶段高点净值（越小越早）。市场级（环境级）上下文见第五部分。</p>
</div>

<h2>四、科创50 指数专项（单序列，{NSEG_STAR} 段）</h2>
<div class="card">
<div class="scroll"><table>
<tr><th class="l">规则</th><th>事件数</th><th>命中</th><th>误报率A</th><th>位置A</th><th>覆盖段</th><th>总段数</th><th>漏报段</th><th>误报率B</th><th>位置B</th></tr>
{row_tab(STAR)}
</table></div>
<p class="note"><b>怎么看这一节：</b>科创50 是单一指数，没有“多少只股票在涨”的横截面概念，因此结构类规则（R1／B1／B18／E3／B4／B6／C1／C2）对它不适用（事件数为 0，表中记为“—”）；表中给出的是<b>市场宽度信号对科创50 指数的检验</b>——即“大盘宽度转弱”能否预示科创50 的下跌。结果显示：宽度水位单用 D3 覆盖 {NSEG_STAR} 段、段口径误报率 0.000，价格闸门＋创新高萎缩 P18 覆盖 {NSEG_STAR} 段、误报率 0.000，是这一节表现最好的两条；而单纯的价格闸门 R2 只覆盖 3 段。这与横截面结论一致：<b>要预判科创50 这类单指数下跌，宽度仍需借大盘横截面口径</b>。</p>
</div>

<h2>五、市场级（环境级）宽度信号</h2>
<div class="card">
<div class="scroll"><table>
<tr><th class="l">市场级规则</th><th>2026 触发</th><th>有效</th><th>有效率</th><th>触发时净值/段峰值</th><th class="l">触发日 → 命中对象</th></tr>
{fmt_mkt()}
</table></div>
<p class="note"><b>口径提醒：</b>此处“有效”为宽松口径 —— 只要该触发日有任一对象正处于真实下跌段内即计有效。2026 年抱团板块反复急跌，这一口径天然偏乐观，因此样本内 100% 有效率应读作“方向性验证”，不可当作稳定胜率。</p>
</div>

<h2>六、图表</h2>
<div class="card">
<h3>图1　全市场：抱团度 vs 市场宽度</h3>
<img src="{b64('chart1_market.png')}" alt="全市场抱团度与市场宽度">
<p class="cap">② 中 z_ψ 在 7 月中旬到 8 月下旬持续高于 1.5（抱团成立），③ 创新高家数比与 ④ 上涨家数水位却在同期明显收缩——这就是“抱团但宽度没跟上”；绿点标出“结构＋宽度动量＋价格”在 全市场 上的两个预警日（07-16、09-04，均命中）。</p>
</div>
<div class="card">
<h3>图2　8 个横截面对象：真实下跌段 vs 两种预警落点</h3>
<img src="{b64('chart2_objects.png')}" alt="横截面对象下跌段与预警落点">
<p class="cap">灰底＝真实下跌段；灰色三角＝原结构信号 R1 预警（含 4 月那批假警报）；绿点＝“抱团＋创新高萎缩”命中、红点＝其落空。可见宽度条件滤掉了 4 月的假警报，同时把 8 月的二次下跌段纳入覆盖。聚类3（权重蓝筹）在窗口内无 ≥12% 下跌段，其预警全部落空——说明“抱团＋宽度”也会在无趋势的权重股上误报。</p>
</div>
<div class="card">
<h3>图3　覆盖 vs 误报率：宽度当过滤器的位置</h3>
<img src="{b64('chart3_tradeoff.png')}" alt="覆盖与误报率权衡">
<p class="cap">越靠左下越好。宽度单用／环境级背离（紫）偏向右上（高覆盖但高误报）；加入宽度过滤后的“抱团＋顶背离”“结构＋宽度＋价格”（红星）落向左下方，位于精度前沿。</p>
</div>

<h2>七、关键交易日证据</h2>
<div class="card">
<div class="scroll"><table>
<tr><th>日期</th><th>上涨家数占比 adv</th><th>创新高家数比 nh_ratio</th><th>20 日宽度动量 nav_r20</th><th>宽度水位 adv_ma20</th><th class="l">性质</th></tr>
{fmt_days()}
</table></div>
<p class="cap">04-08 与 07-16 的对照，就是“抱团＋宽度走强＝中继”与“抱团＋宽度崩塌＝顶”的分水岭：前者 nh_ratio 3.07、adv 0.925；后者 adv 0.275、nh_ratio 0.65，次日 adv 进一步跌到 0.150。</p>
</div>

<h2>八、{NSEG_CROSS + NSEG_STAR} 段真实下跌明细（回测靶子）</h2>
<div class="card">
<div class="scroll"><table>
<tr><th class="l">对象</th><th>峰值日</th><th>谷底日</th><th>峰值净值</th><th>谷底净值</th><th>跌幅</th></tr>
{fmt_seg()}
</table></div>
<p class="cap">浅黄底两行为科创50 指数（单序列）；其余 8 个横截面对象合计 {NSEG_CROSS} 段。最晚几段仍在进行中（截至 2026-10-15），全部落在回测窗口内，未使用窗口外数据。</p>
</div>

<h2>九、边界与限制（请不要忽略）</h2>
<div class="card">
<ul>
<li><b>宽度给的是精度，不是提前量。</b>横截面所有含宽度规则的均预警位置都在 0.84~0.90，与原结构信号（0.87）基本持平，个别（B4 0.849、C2 0.862）略早但差异不显著；期望它“提前跑掉”不现实。只有市场级规则（0.84~0.90）略早，但样本仅 3~6 次。</li>
<li><b>全口径下没有一条规则能“全命中”。</b>对象从 3 个抱团聚类扩到 8 个横截面对象后，事件数增加、误报率回升（原 3 聚类口径下的漂亮数字不再成立）。这更接近线上真实口径，也应视为更可信的结论：<b>精度改善是真的，但幅度有限</b>。</li>
<li><b>样本小、且高度相关。</b>10 个月、{NSEG_CROSS}（横截面）＋{NSEG_STAR}（科创50）段下跌，各对象下跌段在时间上大幅重叠（多处同源急跌），独立样本远少于 25；2026 年抱团板块多次急速下跌。结论方向可信，幅度与胜率不可外推为长期统计特征。</li>
<li><b>市场级“有效”是宽松口径</b>，见第五部分提醒。</li>
<li><b>聚类3 类“无趋势权重股”会拉高误报。</b>聚类3（贵州茅台/中国平安）窗口内无 ≥12% 下跌段，任何预警在此都记落空；若线上对象池以成长股为主，误报率会好于本表。</li>
<li><b>阈值是经验值</b>（nh_ratio 0.5、水位 0.47、宽度动量 ≤0），未做参数寻优，避免在这点样本上过拟合；若改用其他阈值，需重跑同一口径复检。</li>
</ul>
</div>

<h2>十、落地建议</h2>
<div class="card">
<p style="margin-top:0">按“确认层级”使用，而不是当单一买卖信号：</p>
<ul>
<li><b>第一层（环境预警，最敏感）</b>：市场仍涨 ＆ 创新高萎缩（或水位偏低）→ 提示“上涨由少数股支撑，减仓准备”，2026 年 3~6 次全部对应真实下跌段；且不依赖抱团前提，能更早（如 02-02）亮灯。</li>
<li><b>第二层（抱团确认）</b>：z_ψ&gt;1.5 且创新高家数比 &lt;0.5×均（B18）→ 把预警落到具体抱团对象，覆盖 10/{NSEG_CROSS} 段；此时检查宽度是否同步走强，走强则搁置（过滤 4 月假警报）。</li>
<li><b>第三层（执行，最严）</b>：结构＋宽度动量≤0＋价格闸门（跌破 MA20 或回撤 ≥10%）三者同时成立才动作（C2）→ 事件口径误报率 0.385（全场最低）、段口径 0.385、覆盖 8 段；代价是位置偏后（均位置 0.862），只适合趋势跟随型减仓，不适合抢反弹。</li>
</ul>
<p class="gray" style="margin:10px 0 0">C2 全部事件明细（“段内”＝落在真实下跌段，“段外”＝落空）：{c2_days()}。</p>
</div>

<footer>
数据：200 只活跃股口径的日频净值（全市场等权 ＋ 6 个动态聚类 ＋ 科创板26只横截面）＋ 科创50 指数 ＋ 宽度面板（2026-01-05 ~ 2026-10-15，187 个交易日）；下跌段用 12% zigzag 切分。<br>
报告与图为本地脚本复算产出，可复现：<code>bt_full_breadth.py</code>（全口径规则回测）、<code>make_charts_full.py</code>（出图）、<code>gen_report_full.py</code>（本报告）。
</footer>
</div></body></html>"""

open(OUT, "w", encoding="utf-8").write(HTML)
print("written:", OUT, len(HTML), "bytes")