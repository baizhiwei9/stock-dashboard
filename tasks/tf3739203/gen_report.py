# -*- coding: utf-8 -*-
try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
    from tasks._shared.csv_cache import read_csv_cached
import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
"""生成《抱团＋市场宽度背离判据对比》中文 HTML 报告（自包含，图片 base64 内嵌）"""
import base64, pickle
from datetime import datetime
import numpy as np, pandas as pd

BASE = (WS + "/ses_03def3e60ffe4vtZwanD6x94Ml/")
OUT = BASE + "抱团宽度背离判据对比报告.html"

tab = read_csv_cached(BASE + "breadth_rules_compare.csv")
mkt = read_csv_cached(BASE + "breadth_rules_compare_market.csv")
SEG = pickle.load(open(BASE + "bt_breadth_segs.pkl", "rb"))["segs"]
d = pickle.load(open(BASE + "bt_data.pkl", "rb"))
BR = pickle.load(open(BASE + "bt_breadth.pkl", "rb")).copy()
S, E = d["bt_start"], d["bt_end"]
BR["nh_ratio"] = BR["nh20"] / BR["nh20"].rolling(20).mean()
W = BR.loc[S:E]
DET = pickle.load(open(BASE + "bt_final_rules.pkl", "rb"))["detail"]

NAME = {"全市场": "全市场（等权组合）", "cluster_0(中际旭创/新易盛)": "聚类0 光模块",
        "cluster_1(兆易创新/寒武纪)": "聚类1 半导体", "cluster_4(宁德时代/东方财富)": "聚类4 新能源+券商"}


def b64(p):
    return "data:image/png;base64," + base64.b64encode(open(BASE + p, "rb").read()).decode()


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
.kv{display:flex;flex-wrap:wrap;gap:10px;margin:4px 0 2px}
.tag{background:#eef4ff;color:#1f6feb;border-radius:20px;padding:3px 12px;font-size:12.5px}
.tag.g{background:#e9f7ef;color:#1a7f37}.tag.r{background:#fdeceb;color:#cf222e}
.tag.y{background:#fdf5e3;color:#9a6700}
table{width:100%;border-collapse:collapse;font-size:13.2px;background:#fff}
th,td{border-bottom:1px solid #e8ecf1;padding:7px 9px;text-align:center;white-space:nowrap}
th{background:#f6f8fa;color:#57606a;font-weight:600;position:sticky;top:0}
td.l,th.l{text-align:left;white-space:normal}
tr:hover td{background:#fafbfc}
.best{background:#e9f7ef!important;font-weight:600}
.warn{background:#fff5f5!important}
.bad{color:#cf222e;font-weight:600}
.good{color:#1a7f37;font-weight:600}
.mid{color:#9a6700}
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


def fmt_tab():
    rows = []
    for _, r in tab.iterrows():
        cls = ""
        nm = r["规则"]
        if "★" in nm or "C2" in nm:
            cls = "best"
        elif "单用" in nm or "环境级" in nm:
            cls = "warn"
        rows.append(
            f"<tr class='{cls}'><td class='l'>{nm}</td><td>{r['事件数']}</td><td>{r['命中']}</td>"
            f"<td>{r['误报率A']:.3f}</td><td>{r['均预警位置A']:.3f}</td><td>{r['覆盖段']}</td>"
            f"<td>{r['误报率B']:.3f}</td><td>{r['均预警位置B']:.3f}</td></tr>")
    return "\n".join(rows)


def fmt_mkt():
    rows = []
    for _, r in mkt.iterrows():
        days = str(r["触发日"]).replace(",", "；")
        rows.append(f"<tr><td class='l'>{r['市场级规则']}</td><td>{int(r['2026年触发次数'])}</td>"
                    f"<td>{int(r['有效'])}</td><td class='good'>{r['有效率']:.0%}</td>"
                    f"<td>{r['均预警位置']:.3f}</td><td class='l gray'>{days}</td></tr>")
    return "\n".join(rows)


def fmt_seg():
    rows = []
    for o, lst in SEG.items():
        for a, b, hv, lv, rt in lst:
            rows.append(f"<tr><td class='l'>{NAME[o]}</td><td>{a.date()}</td><td>{b.date()}</td>"
                        f"<td>{hv:.0f}</td><td>{lv:.0f}</td><td class='bad'>{rt:.1%}</td></tr>")
    return "\n".join(rows)


def fmt_days():
    days = ["2026-04-08", "2026-07-16", "2026-07-17", "2026-08-19", "2026-09-04", "2026-03-23"]
    note = {"2026-04-08": "抱团但宽度极强 → 上涨中继（原信号 3 次误报全在此）",
            "2026-07-16": "抱团且宽度崩塌 → 真顶（后接全市场 -33.6% 段）",
            "2026-07-17": "宽度加速恶化 → 危险确认",
            "2026-08-19": "抱团＋宽度收缩 → 二次下跌起点",
            "2026-09-04": "结构＋宽度动量＋价格三重确认 → 命中",
            "2026-03-23": "宽度极弱但未抱团 → B18 落空（无抱团前提，属噪声）"}
    rows = []
    for day in days:
        r = W.loc[day]
        cls = "best" if day in ("2026-04-08", "2026-07-16", "2026-07-17", "2026-08-19", "2026-09-04") else "warn"
        rows.append(f"<tr class='{cls}'><td>{day}</td><td>{r['adv']:.3f}</td><td>{r['nh_ratio']:.2f}</td>"
                    f"<td>{r['nav_r20']:+.3f}</td><td>{r['adv_ma20']:.3f}</td><td class='l'>{note[day]}</td></tr>")
    return "\n".join(rows)


def c2_days():
    """只列事件口径计入的预警（不含未完成窗口），并标明段口径是否落段内"""
    out = []
    for o, lst in DET["C2 结构+宽度动量+价格(R1 & r20≤0 & R2)"].items():
        for t, s in lst:
            if s.startswith("覆盖@"):
                out.append(f"{NAME[o]} {t}（段内@{s.split('@')[-1]}）")
            elif s == "落空":
                out.append(f"{NAME[o]} {t}（段外）")
    return "；".join(out)


HTML = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>抱团＋市场宽度背离判据对比（2026-01-05 ~ 2026-10-15）</title>
{CSS}</head><body><div class="wrap">

<h1>“抱团”该配一把市场宽度的尺子<br><span class="gray" style="font-size:16px">宽度背离判据 vs 结构序参量 vs 价格闸门 · 逐项对比回测</span></h1>
<div class="meta">回测窗口 2026-01-05 ~ 2026-10-15（187 个交易日）｜标的：全市场等权组合 ＋ 3 个抱团聚类｜样本内 11 段真实下跌（≥12% 回撤）
｜生成时间 {datetime.now().strftime('%Y-%m-%d %H:%M')}</div>

<div class="card">
<h3 style="margin-top:0">一句话结论</h3>
<p style="margin:6px 0 0">你的判断成立，但成立的方式和直觉略有不同：<b>市场宽度补上的是“精度”，不是“提前量”</b>。
当“抱团（z_ψ 高）＋宽度同步走强”时，结构信号给出的警报基本是假警报（2026-04-08 全市场等权净值 20 日 +3.2%、创新高家数比 3.07、上涨家数占比 0.925，随后并未下跌）；
当“抱团＋宽度崩塌”时才是真危险（2026-07-16/17 创新高家数比降到 0.65/0.48、上涨家数占比 0.275/0.150，紧接全市场 −33.6% 下跌段）。
加上宽度条件后，<b>“结构＋宽度动量＋价格”7 次预警在事件口径下全部命中（预警后 20 日内均出现 ≤−8% 回撤，误报率 0.000）；换成段口径，这 7 次预警覆盖 6 段真实下跌、另有 1 次落在下跌段之外（误报率 0.143）</b>；而原结构信号单独使用时，事件口径误报率 0.375。但预警并没有变得“更早”（含宽度规则触发时净值仍为阶段高点的 0.84~0.86，即已回落 14%~16%，与原信号相当），宽度不是择时触发器。</p>
</div>

<h2>一、四条主要结论</h2>
<div class="card">
<ul>
<li><b>① 宽度治的是“假警报”，这点被数据证实。</b>原结构信号 <code>R1（z_ψ&gt;1.5 且 z_χ&gt;1）</code>在窗口内共 8 次预警（事件口径），其中 3 次（全市场 04-08、聚类0 04-08、聚类1 04-13）事后 20 日内既没跌、也不在真实下跌段内——全部发生在宽度同步走强的日子。加上宽度条件后这 3 次被完全过滤。</li>
<li><b>② 宽度不能单独当判据，只能当过滤器。</b>板块级单用宽度（宽度动量／创新高萎缩／宽度水位）段口径误报率 0.364~0.556，环境级“市场仍涨但创新高萎缩”反而到 0.467~0.625，都明显差于结构信号本身（段口径 0.375）。宽度单独用会频繁在上涨中继里误报。</li>
<li><b>③ 最优组合是“结构／抱团 ＋ 宽度 ＋ 价格闸门”。</b><span class="tag g">结构＋宽度动量＋价格</span> 事件口径 7 次预警 7 次命中（误报率 0.000）、段口径覆盖 6/11 段（误报率 0.143）；<span class="tag g">抱团＋创新高萎缩</span> 段口径覆盖 7/11 段（原信号段口径 5/11）、段口径误报率 0.300，是覆盖与精度平衡最好的一条。</li>
<li><b>④ 环境级（市场整体）宽度信号：2026 年每次触发都对应到真实下跌段，但它帮的是“覆盖”，不是“提前”。</b>“市场还在涨但创新高萎缩”“市场还在涨但上涨家数水位低”等市场级规则，2026 年分别触发 4 次和 3 次（5 条规则共 3~6 次），每一次触发当天都至少有一个抱团对象已处于真实下跌段内（有效率 100%，但为宽松口径，见第四部分）；触发时净值已降至阶段高点的 0.843~0.913（回调 8.7%~15.7%），与原结构信号（0.833~0.856）相比没有更早。它真正的独特价值是<b>不依赖“抱团”前提</b>：2026-02-02 就首次亮灯（当日创新高家数比仅 0.14、上涨家数占比 0.150），对应聚类1 从 01-28 开始的那段 −14.7% 下跌，而同期抱团结构信号全程沉默。</li>
</ul>
</div>

<h2>二、判据是怎么定的</h2>
<div class="card">
<h3>宽度三指标（在活跃股面板上按日计算，横截面口径）</h3>
<div class="scroll"><table>
<tr><th class="l">指标</th><th class="l">定义</th><th class="l">阈值 / 含义</th></tr>
<tr><td class="l">宽度动量 nav_r20</td><td class="l">全市场等权净值 20 日涨幅</td><td class="l">≤ 0 视为宽度未走强（前期升至 +3% 再回落也计弱）</td></tr>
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
<tr><td class="l">背离（环境级）E*</td><td class="l">E1 市场仍涨 ＆ 创新高萎缩；E2 市场仍涨 ＆ 水位偏低；E3 抱团 ＆ 市场仍涨 ＆ 创新高萎缩</td><td class="l">你说的“抱团但宽度没跟上”的直接形式化</td></tr>
<tr><td class="l">抱团＋宽度 B*</td><td class="l">B1 抱团＆宽度动量≤0；B18 抱团＆创新高萎缩；B4 抱团＆动量＆水位</td><td class="l">抱团前提下叠加宽度过滤</td></tr>
<tr><td class="l">结构叠加 C*</td><td class="l">B6 结构＆宽度动量；C1 结构＆价格；C2 结构＆宽度动量＆价格</td><td class="l">在最优结构信号上逐层加过滤器</td></tr>
</table></div>
<h3>口径（避免歧义）</h3>
<ul>
<li><b>事件口径</b>：状态由 False→True 的首日记为一次预警，同一规则两次预警至少间隔 20 个交易日（去抖），窗口起点前一日状态作初始态。</li>
<li><b>命中 / 误报</b>：预警后 20 个交易日内最大跌幅 ≤ −8% 且该事件落在某段真实下跌区间 [峰, 谷] 内，计为覆盖；否则计落空。</li>
<li><b>误报率A（事件口径）</b>＝落空事件 ÷ 全部事件；<b>误报率B（段口径）</b>＝落空事件数 ÷（覆盖段数 ＋ 落空事件数）——即“抓到真跌的段”与“空喊的事件”放在一起看落空占比。两列都列在表里，看结论时请认准同一口径。</li>
<li><b>预警位置 A / B（净值口径，越小＝越早）</b>：A ＝ 预警日净值 ÷ 预警日前 20 日的最高净值；B ＝ 预警日净值 ÷ 所在下跌段的峰值净值。0.85 表示预警时净值已从高点回落约 15%。两者都不是“时间位置”，是本报告避免时间口径歧义后采用的统一指标。</li>
<li><b>真实下跌段</b>：用 zigzag（阈值 12%）在各对象净值上切分，窗口内共 11 段（全市场 2、聚类0 2、聚类1 5、聚类4 2）。</li>
</ul>
</div>

<h2>三、逐规则对比（板块级，15 条规则 × 11 段）</h2>
<div class="card">
<div class="scroll"><table>
<tr><th class="l">规则</th><th>事件数</th><th>命中</th><th>误报率A</th><th>位置A</th><th>覆盖段</th><th>误报率B</th><th>位置B</th></tr>
{fmt_tab()}
</table></div>
<p class="cap">绿底：含宽度过滤且精度最优；红底：宽度单用／环境级背离（说明宽度不能单独作判据）。覆盖段共 11 段；位置列＝预警日净值 ÷ 阶段高点净值（越小越早，0.85 ≈ 已回落 15%）。市场级（环境级）上下文见第四部分。</p>
</div>

<h2>四、市场级（环境级）宽度信号</h2>
<div class="card">
<div class="scroll"><table>
<tr><th class="l">市场级规则</th><th>2026 触发</th><th>有效</th><th>有效率</th><th>触发时净值/段峰值</th><th class="l">触发日 → 命中对象</th></tr>
{fmt_mkt()}
</table></div>
<p class="note"><b>口径提醒：</b>此处“有效”为宽松口径 —— 只要该触发日有任一抱团对象正处于真实下跌段内即计有效。2026 年抱团板块反复急跌，这一口径天然偏乐观，因此样本内 100% 有效率应读作“方向性验证”，不可当作稳定胜率。</p>
</div>

<h2>五、图表</h2>
<div class="card">
<h3>图1　全市场：抱团度 vs 市场宽度</h3>
<img src="{b64('chart1_market.png')}" alt="全市场抱团度与市场宽度">
<p class="cap">② 中 z_ψ 在 7 月中旬到 8 月下旬持续高于 1.5（抱团成立），③ 创新高家数比与 ④ 上涨家数水位却在同期明显收缩——这就是“抱团但宽度没跟上”；绿点标出三重确认（结构＋宽度动量＋价格）的预警日。</p>
</div>
<div class="card">
<h3>图2　四个抱团对象：真实下跌段 vs 两种预警落点</h3>
<img src="{b64('chart2_objects.png')}" alt="抱团对象下跌段与预警落点">
<p class="cap">灰底＝真实下跌段；灰色三角＝原结构信号 R1 预警（含 04 月那批假警报）；绿点＝“抱团＋创新高萎缩”命中、红点＝其落空。可见宽度条件滤掉了 4 月的假警报，同时把 8 月的二次下跌段纳入覆盖。</p>
</div>
<div class="card">
<h3>图3　覆盖 vs 误报率：宽度当过滤器的位置</h3>
<img src="{b64('chart3_tradeoff.png')}" alt="覆盖与误报率权衡">
<p class="cap">越靠左下越好。宽度单用／环境级背离（紫）集中在高误报区；加入宽度过滤后的组合（红★）落向左下方。</p>
</div>

<h2>六、关键交易日证据</h2>
<div class="card">
<div class="scroll"><table>
<tr><th>日期</th><th>上涨家数占比 adv</th><th>创新高家数比 nh_ratio</th><th>20 日宽度动量 nav_r20</th><th>宽度水位 adv_ma20</th><th class="l">性质</th></tr>
{fmt_days()}
</table></div>
<p class="cap">04-08 与 07-16 的对照，就是“抱团＋宽度走强＝中继”与“抱团＋宽度崩塌＝顶”的分水岭：前者 nh_ratio 3.07、adv 0.925；后者 adv 0.275、nh_ratio 0.65，次日 adv 进一步跌到 0.150。</p>
</div>

<h2>七、11 段真实下跌明细（回测靶子）</h2>
<div class="card">
<div class="scroll"><table>
<tr><th class="l">对象</th><th>峰值日</th><th>谷底日</th><th>峰值净值</th><th>谷底净值</th><th>跌幅</th></tr>
{fmt_seg()}
</table></div>
<p class="cap">最晚一段仍在进行中（截至 2026-10-15）。全部 11 段均落在回测窗口内，未使用窗口外数据。</p>
</div>

<h2>八、边界与限制（请不要忽略）</h2>
<div class="card">
<ul>
<li><b>宽度给的是精度，不是提前量。</b>板块级所有含宽度规则的均预警位置都在 0.79~0.86，晚于或持平原结构信号；期望它“提前跑掉”不现实。只有环境级规则（0.843~0.913）略早，但样本仅 3~6 次。</li>
<li><b>样本小。</b>10 个月、11 段下跌，且 2026 年抱团板块多次急速下跌。结论方向可信，幅度与胜率不可外推为长期统计特征。</li>
<li><b>市场级“有效”是宽松口径</b>，见第四部分提醒。</li>
<li><b>横截面指标对单指数无效。</b>宽度是“多少股票在涨”的概念，对科创50 这类单一指数没有增益（早前验证：3 段中仅 1 命中）；如需单指数预警，宽度需换成成分股口径或期权隐含信息。</li>
<li><b>阈值是经验值</b>（nh_ratio 0.5、水位 0.47、宽度动量 ≤0），未做参数寻优，避免在这点样本上过拟合；若改用其他阈值，需重跑同一口径复检。</li>
</ul>
</div>

<h2>九、落地建议</h2>
<div class="card">
<p style="margin-top:0">按“确认层级”使用，而不是当单一买卖信号：</p>
<ul>
<li><b>第一层（环境预警，最敏感）</b>：市场仍涨 ＆ 创新高萎缩（或水位偏低）→ 提示“上涨由少数股支撑，减仓准备”，2026 年 3~6 次全部对应真实下跌段。</li>
<li><b>第二层（抱团确认）</b>：z_ψ&gt;1.5 且创新高家数比 &lt;0.5×均 → 把预警落到具体抱团聚类（覆盖 7/11 段）；此时检查宽度是否同步走强，走强则搁置。</li>
<li><b>第三层（执行）</b>：结构＋宽度动量≤0＋价格闸门（跌破 MA20 或回撤 ≥10%）三者同时成立才动作 → 2026 年事件口径 7 次预警 7 次命中、段口径覆盖 6 段、另有 1 次落在段外（{c2_days()}），代价是位置偏后（均位置 0.859），只适合趋势跟随型减仓，不适合抢反弹。</li>
</ul>
</div>

<footer>
数据：全市场＋3 个抱团聚类的日频净值与宽度面板（2026-01-05 ~ 2026-10-15，187 个交易日）；下跌段用 12% zigzag 切分。
报告与图为本地脚本复算产出，可复现：<code>bt_final_rules.py</code>（规则回测）、<code>bt_breadth_segs.py</code>（下跌段）、<code>make_charts_v2.py</code>（出图）。
</footer>
</div></body></html>"""

open(OUT, "w", encoding="utf-8").write(HTML)
print("written:", OUT, len(HTML), "bytes")