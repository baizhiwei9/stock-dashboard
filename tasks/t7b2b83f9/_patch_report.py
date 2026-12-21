# -*- coding: utf-8 -*-
"""把 make_merged_report.py 的写死日期/样本量改为数据驱动（一次性补丁）。"""
import io, sys

P = "make_merged_report.py"
src = io.open(P, encoding="utf-8").read()

pairs = []

pairs.append((
'''LIUREN_MD = os.path.abspath(os.path.join(HERE, "..", "..", "liuren_weekly", "out",
                                         "六壬周频预测_中证500_科创50_2026-10-23.md"))
TARGET = os.path.join(OUT, "缠论与六壬_中证500_科创50_下周方向合并预测_2026-10-23.html")''',
'''DATA = os.path.join(HERE, "data")
LIUREN_DIR = os.path.abspath(os.path.join(HERE, "..", "..", "liuren_weekly", "out"))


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
TARGET = os.path.join(OUT, f"缠论与六壬_中证500_科创50_下周方向合并预测_{FRIDAY}.html")'''))

pairs.append((
'''  六壬 —— ../../../liuren_weekly/out/六壬周频预测_中证500_科创50_2026-10-23.md''',
'''  六壬 —— ../../../liuren_weekly/out/六壬周频预测_中证500_科创50_<最新周五>.md'''))

pairs.append((
'''    S = json.load(open(os.path.join(OUT, "weekly_stats.json"), encoding="utf-8"))
    L = parse_liuren(LIUREN_MD)

    codes = ["sh000905", "sh000688"]
    names = {c: S[c]["指数"] for c in codes}''',
'''    S = json.load(open(os.path.join(OUT, "weekly_stats.json"), encoding="utf-8"))
    L = parse_liuren(LIUREN_MD)

    codes = ["sh000905", "sh000688"]
    names = {c: S[c]["指数"] for c in codes}

    # ---- 动态口径标签（避免日期与样本量写死，供每周自动运行）----
    FR = FRIDAY
    NW = S[codes[0]]["最新决策日"]["下周窗口"]
    RV = "—"
    if L.get("review"):
        _rd = sorted(r["date"] for r in L["review"])
        RV = f"{_rd[0]} ~ {_rd[-1]}"
    RV_S = RV
    if " ~ " in RV:
        _a, _b = RV.split(" ~ ")
        RV_S = f"{_a[5:]}~{_b[5:]}"
    _m = re.match(r"(\\d{4}-\\d{2})", S[codes[0]]["日线口径"]["窗口"])
    D_START = _m.group(1) if _m else "2022-01"

    def _win_start(block):
        mm = re.search(r"(\\d{4}-\\d{2}-\\d{2})", S[codes[0]][block]["窗口"])
        return mm.group(1) if mm else "—"

    W60S, W30S = _win_start("60分窗口口径"), _win_start("30分窗口口径")
    N60 = S[codes[0]]["60分窗口口径"]["决策日数"]
    N30 = S[codes[0]]["30分窗口口径"]["决策日数"]
    B60 = {c: pct(S[c]["60分窗口口径"]["基准_上涨占比"]) for c in codes}
    d_lo, d_hi = _csv_range(os.path.join(DATA, f"{codes[0]}_daily.csv"))
    m60_lo, _m60hi = _csv_range(os.path.join(DATA, f"{codes[0]}_60min.csv"))
    m30_lo, _m30hi = _csv_range(os.path.join(DATA, f"{codes[0]}_30min.csv"))
    try:
        with open(os.path.join(OUT, "verify_weekly.json"), encoding="utf-8") as f:
            _V = json.load(f)
        VDATES, VRES = " / ".join(_V["checkpoints"]), _V["result"]
    except Exception:
        VDATES, VRES = "—", "未运行"'''))

pairs.append((
'''        d_states = set(daily_dir.values())
        d_sum = "不确定" if d_states == {"震荡"} else "/".join(sorted(d_states))
        cards.append(dict(code=c, name=nm, close=ml["收盘"], ml=ml_sum, daily=d_sum,
                          liuren=wk[nm]["direction"], ml_dir=ml_dir, daily_dir=daily_dir,
                          mlraw=ml))''',
'''        d_states = set(daily_dir.values())
        d_sum = "不确定" if d_states == {"震荡"} else "/".join(sorted(d_states))

        def uniq(s):
            return next(iter(s)) if len(s) == 1 else "、".join(sorted(s))

        cards.append(dict(code=c, name=nm, close=ml["收盘"], ml=ml_sum, daily=d_sum,
                          ml_uniq=uniq(ml_states), d_uniq=uniq(d_states),
                          liuren=wk[nm]["direction"], ml_dir=ml_dir, daily_dir=daily_dir,
                          mlraw=ml))'''))

pairs.append((
'''    for cd in cards:
        cd["comp"], cd["comp_note"] = composite(cd)''',
'''    for cd in cards:
        cd["comp"], cd["comp_note"] = composite(cd)

    inter = [cd["name"] for cd in cards
             if (cd["liuren"] == "涨" and cd["d_uniq"] == "偏多")
             or (cd["liuren"] == "跌" and cd["d_uniq"] == "偏空")]
    inter_txt = ("两系统方向一致的标的：" + "、".join(inter) + "。") if inter \\
        else "两系统本周无方向一致的标的。"'''))

pairs.append((
'''        week_tot_txt = f'本周（10-19~10-23）合计：对 {L["week_tot"][0]} / 错 {L["week_tot"][1]}（{L["week_tot"][2]}%）\'''',
'''        week_tot_txt = f'上周（{RV_S}）合计：对 {L["week_tot"][0]} / 错 {L["week_tot"][1]}（{L["week_tot"][2]}%）\''''))

pairs.append((
'''<title>缠论 × 大六壬 · 中证500 / 科创50 下周方向合并预测（2026-10-23）</title>''',
'''<title>缠论 × 大六壬 · 中证500 / 科创50 下周方向合并预测（{FR}）</title>'''))

pairs.append((
'''    数据截止：<b>2026-10-23（周五收盘）</b>　|　预判窗口：<b>2026-10-26 ~ 2026-10-30</b></div>''',
'''    数据截止：<b>{FR}（周五收盘）</b>　|　预判窗口：<b>{NW}</b></div>'''))

pairs.append((
'''    缠论（多级别联立）本周对两指数<b>均给出「不确定」</b>（日线处于向下笔，而 60 分钟同时出现底背驰/一买，方向相互抵消）；
    大六壬（逐日多数）对两指数<b>均给出「跌」</b>。
    两者唯一交汇处是：中证500 在缠论日线纯口径下同为偏空。两系统历史命中率均<b>无统计显著性</b>，仅供研究参考。''',
'''    缠论日线纯口径：中证500 <b>{cards[0]['d_uniq']}</b>、科创50 <b>{cards[1]['d_uniq']}</b>；多级别联立：中证500 <b>{cards[0]['ml_uniq']}</b>、科创50 <b>{cards[1]['ml_uniq']}</b>。
    大六壬（逐日多数）：中证500 <b>{wk['中证500']['direction']}</b>、科创50 <b>{wk['科创50']['direction']}</b>。
    {inter_txt}两系统历史命中率均<b>无统计显著性</b>，仅供研究参考。'''))

pairs.append((
'''<h3>1.1 最新决策日（2026-10-23）各口径方向</h3>''',
'''<h3>1.1 最新决策日（{FR}）各口径方向</h3>'''))

pairs.append((
'''<div class="note">
  <b>为何「多级别联立」给出不确定：</b>两指数日线均处<b>向下笔</b>（顶部以来的下跌段），
  但 60 分钟级别<b>同时出现底背驰</b>（中证500 判为「一买」、科创50 亦为「一买」），
  即"大级别向下、次级别已现反转力度"，方向证据相互抵消，故联立口径（A/AF/S1/T1/T4 等）全部回落为「震荡」。
  唯一给出方向的层级是<b>日线纯口径</b>：中证500 日线买点为「一买候选」（背驰未确认）→ 判偏空；科创50 日线买点已构成「一买」（背驰确认）→ 亦回落为震荡。
</div>''',
'''<div class="note">
  <b>联立口径如何给出方向：</b>联立口径要求「日线趋势方向」与「次级别结构 / 力度」同向，才输出方向性判断；
  当两者相互抵消（典型如日线处于向下笔、而 60 分钟已出现底背驰或一买），联立口径的正确行为是输出「震荡」＝不判断，
  此时只有<b>日线纯口径</b>仍可能给出方向。本期各层级的具体判定见上表。
</div>'''))

pairs.append((
'''  <b>日线窗口 · 看多/看空命中率（2022-01 起，周五口径 T+5）</b>''',
'''  <b>日线窗口 · 看多/看空命中率（{D_START} 起，周五口径 T+5）</b>'''))

pairs.append((
'''  <b>60 分窗口 · 多级别联立各口径命中率（2025-05 起，周五口径 T+5）</b>''',
'''  <b>60 分窗口 · 多级别联立各口径命中率（{W60S[:7]} 起，周五口径 T+5）</b>'''))

pairs.append((
'''  <div class="sub">60 分窗口样本 69 个周五（基准上涨占比：中证500 56.5%、科创50 49.3%），样本仍偏小，且中证500 窗口处于偏多区间，看多命中率会被基准抬高。</div>''',
'''  <div class="sub">60 分窗口样本 {N60} 个周五（基准上涨占比：中证500 {B60['sh000905']}、科创50 {B60['sh000688']}），样本仍偏小；若某指数窗口基准本身偏多或偏空，其看多或看空命中率会被相应抬高或压低。</div>'''))

pairs.append((
'''  ②30 分窗口仅 34 个周五，单口径样本常只有 1~12 个，不足以支撑稳定结论；''',
'''  ②30 分窗口仅 {N30} 个周五，单口径样本常只有个位数到十余个，不足以支撑稳定结论；'''))

pairs.append((
'''<p>起课日 <b>2026-10-23（周五）15:00 申时</b>，冻结字典口径''',
'''<p>起课日 <b>{FR}（周五）15:00 申时</b>，冻结字典口径'''))

pairs.append((
'''<h3>2.1 上周预测复盘（2026-10-19 ~ 2026-10-23）</h3>''',
'''<h3>2.1 上周预测复盘（{RV}）</h3>'''))

pairs.append((
'''    <div class="note">两指数方向性信号合计胜率约 50.3%（156/310），与随机水平差异极小；六壬信号属<b>待验证假设</b>，非交易依据。</div>''',
'''    <div class="note">两指数方向性信号合计胜率 <b>{total_hist['total'] if total_hist else '—'}</b>，与随机水平差异极小；六壬信号属<b>待验证假设</b>，非交易依据。</div>'''))

pairs.append((
'''各 1500 根，覆盖 2020-08-13 ~ 2026-10-23。''',
'''各 1500 根，覆盖 {d_lo[:10]} ~ {d_hi[:10]}。'''))

pairs.append((
'''scale=60（60 分，各 1500 根，2025-04-08 10:30 起）与 scale=30（30 分，各 1500 根，2026-01-12 13:30 起）''',
'''scale=60（60 分，各 1500 根，{m60_lo[:16]} 起）与 scale=30（30 分，各 1500 根，{m30_lo[:16]} 起）'''))

pairs.append((
'''30 分钟仅回溯至 2026-01，故"三级完整联立"窗口自 2026-01-23 起；60 分窗口自 2025-05-09 起（含 60 根预热）；分钟级无法回溯至 2022–2024。''',
'''30 分钟仅回溯至 {m30_lo[:7]}，故"三级完整联立"窗口自 {W30S} 起；60 分窗口自 {W60S} 起（含 60 根预热）；分钟级无法回溯至 {D_START[:4]} 年及更早。'''))

pairs.append((
'''起课日 2026-10-23 申时；逐日预测与历史胜率为其既有产物''',
'''起课日 {FR} 申时；逐日预测与历史胜率为其既有产物'''))

pairs.append((
'''把数据截断到 2024-06-28 / 2026-02-27 / 2026-06-12 / 2026-09-11 / 2026-10-22 重算，截断日及之前的全部信号与全量运行<b>逐行零差异</b>。''',
'''把数据截断到 {VDATES} 重算，截断日及之前的全部信号与全量运行<b>逐行零差异</b>（自检判定：{VRES}）。'''))

pairs.append((
'''60 分窗口的看多高命中率部分来自该窗口基准本身偏多（56.5%）。''',
'''60 分窗口的看多 / 看空命中率部分来自该窗口基准本身的方向偏差（中证500 {B60['sh000905']}、科创50 {B60['sh000688']}）。'''))

pairs.append((
'''  <li><b>本周联立不给方向</b>：两指数日线向下、次级别（60 分）已现底背驰，属典型的"结构冲突"，联立口径正确行为是"不判断"，不宜强行取方向。</li>''',
'''  <li><b>联立不给方向是正常输出</b>：当日线趋势与次级别结构相互抵消（"结构冲突"）时，联立口径的正确行为是"不判断"，不宜强行取方向。</li>'''))

pairs.append((
'''  <li><b>六壬为待验证假设</b>：历史方向性信号胜率约 50.3%，历史胜率亦按周滚动变化，不代表未来表现。</li>''',
'''  <li><b>六壬为待验证假设</b>：历史方向性信号合计胜率 <b>{total_hist['total'] if total_hist else '—'}</b>，且按周滚动变化，不代表未来表现。</li>'''))

pairs.append((
'''  <li><b>样本有限</b>：多级别联立受分钟数据长度限制，30 分窗口仅 34 个周五、60 分窗口 69 个周五，结论稳健性有限。</li>''',
'''  <li><b>样本有限</b>：多级别联立受分钟数据长度限制，30 分窗口仅 {N30} 个周五、60 分窗口 {N60} 个周五，结论稳健性有限。</li>'''))

fail = []
for i, (old, new) in enumerate(pairs, 1):
    n = src.count(old)
    if n != 1:
        fail.append((i, n, old[:70]))
        continue
    src = src.replace(old, new)

if fail:
    print("补丁失败，未写入；以下锚点未唯一命中：")
    for i, n, s in fail:
        print(f"  P{i}: 命中 {n} 次 | {s}...")
    sys.exit(1)

io.open(P, "w", encoding="utf-8").write(src)
print(f"补丁完成：{len(pairs)} 处全部命中并替换")