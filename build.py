#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stock Dashboard 构建器

从 DataHub 的 tech 指标仓读取全部指标 → 生成按指数分栏的静态看板。

设计约束
════════════════════════════════════════════════════════════════
· 只读不写：不 import 任何任务的算法脚本；**所有数据一律从 DataHub 指标库读**，
  不再读 JSON/CSV/parquet 等文件产物（2026-12-01 用户要求，原期货快照例外已移除）
· 取不到值 → 显示 NA，绝不用 0 或上期值顶替
· 按指数分栏：每栏从上到下 = 缠论 → RMT → DFA → 趋势/偏多
· 流动性/风控/期权单独一栏（tech 库暂未覆盖的域显示 NA）
· 纯静态单文件 HTML，零外部 CDN，内联 SVG 图表

用法
════════════════════════════════════════════════════════════════
    python3 build.py
    python3 build.py --out index.html --open-date 2026-11-23
"""
from __future__ import annotations

import argparse
import html
import json
import os
import sys
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from datahub_path import datahub_root

DATAHUB_ROOT = datahub_root()
if DATAHUB_ROOT and DATAHUB_ROOT not in sys.path:
    sys.path.insert(0, DATAHUB_ROOT)

from data_hub.tech import (                                   # noqa: E402
    FUTURES, REGISTRY, count_alerts, fut_groups, fut_snapshot,
    list_risk_points, opt_asof, opt_snapshot,
    INDEX_ORDER, SECURITIES, pair_of, read_latest, read_series, security_name, stats,
)

HERE = os.path.dirname(os.path.abspath(__file__))

# 每栏要展示的指标分组
CHANLUN_KEYS = ["chanlun.bi_dir", "chanlun.bi_count", "chanlun.zs_count",
                "chanlun.zs_zg", "chanlun.zs_zd", "chanlun.signal",
                "chanlun.signal_date", "chanlun.macd_bar", "chanlun.bull_score"]
RMT_KEYS = ["rmt.ar5", "rmt.l1_l2", "rmt.l1_sum", "rmt.outlier_energy", "rmt.rc"]
DFA_KEYS = ["dfa.hurst_short", "dfa.hurst_long", "dfa.hurst_diff",
            "dfa.hurst_vol", "dfa.signal"]
TREND_KEYS = ["trend.ma20_slope", "trend.ma60_dist", "trend.pct_20d", "trend.vol_20d"]

# 拥挤度：成交额占比 250 日 z + 成分占比熵（只出读数，不合成/不分档）
CROWD_KEYS = ["crowd.index_z", "crowd.index_h", "crowd.index_share", "crowd.index_top5"]

# 宏观 / 流动性 / 两融（全市场口径，security 用虚拟标的）
MACRO_CN_KEYS = ["macro.m2_yoy", "macro.m1m2_scissor", "macro.gdp_yoy",
                 "macro.cpi_yoy", "macro.ppi_yoy", "macro.tsf_inc"]
MACRO_GL_KEYS = ["macro.dxy", "macro.cnh", "macro.usdcny"]
LIQ_KEYS = ["liquidity.dr001", "liquidity.dr007", "liquidity.shibor_3m",
            "liquidity.omo_net", "liquidity.gc001", "liquidity.cn10y",
            "liquidity.cn2y", "liquidity.spread_10y2y", "liquidity.spread_cn_us"]
MARGIN_KEYS = ["margin.rzye", "margin.rqye", "margin.rzrqye", "margin.maint_ratio"]

BOND_KEYS = ["bond.govt_3m", "bond.govt_6m", "bond.govt_1y", "bond.govt_3y",
             "bond.govt_5y", "bond.govt_7y", "bond.govt_10y", "bond.govt_30y",
             "bond.spread_10y1y", "bond.spread_30y10y", "bond.curve_shape",
             "bond.govt_10y_pct", "bond.corp_aaa_3y", "bond.corp_spread_3y",
             "bond.cd_aaa_1y", "bond.cd_spread_1y", "bond.mmf_7d_median",
             "bond.mmf_7d_p25", "bond.mmf_7d_p75", "bond.wealth_gap"]

# 期权 / 波动率（各标的）
# 中线任务按指数落库的 GEX / 期权偏斜（「期权」栏逐指数对比用）
# 2026-12-07：之前只装了 midline.gex_alert 一个汇总文本，各指数的净 GEX / Flip
# 从来没进 latest → 页面上 GEX 那一栏自然全是空。这里补进白名单。
MIDLINE_IDX_KEYS = ["midline.gex_net_yi", "midline.gex_flip",
                    "midline.gex_dist_flip_pct", "midline.gex_risk_label",
                    "midline.atm_iv", "midline.iv_skew", "midline.cboe_skew",
                    "midline.vol_pcr", "midline.oi_pcr", "midline.amt_pcr"]

OPTION_KEYS = ["option.atm_iv", "option.iv_skew", "option.pcr_oi",
               "option.pcr_vol", "option.vix"]
VOL_KEYS = ["vol.atm_iv", "vol.iv_pctile", "vol.direction",
            "vol.alert", "vol.surface_state", "vol.surface_risk_count"]

# 风险 / 结构（分口径落不同标的）
RISK_ALLA_KEYS = ["risk.score_all_a", "risk.struct_score", "risk.volume_score",
                  "risk.extreme_score", "risk.grade", "risk.cdi",
                  "risk.abs_factor", "struct.cfc", "struct.cfc_signal"]
RISK_IDX_KEYS = ["risk.concentration", "risk.up50", "midline.up50"]
RISK_HS3_KEYS = ["risk.release_composite", "risk.release_vix",
                 "risk.release_pcr", "risk.release_skew"]
RISK_VIRT_KEYS = ["risk.daily_composite", "risk.gsratio_cross",
                  "style.drift_z", "style.drift_state", "style.drift_advice",
                  "midline.gex_alert", "midline.kurt_alert"]

# 股债性价比（ERP）：沪深300 口径
ERP_KEYS = ["stock.erp_300", "stock.ey_300", "stock.pe_300", "stock.erp_300_pct"]

# 环流日报 · 告警汇总（a_circulation 转录，security 用空串虚拟标的）
# 这几个 key 必须进白名单，否则 load_all() 静默不装载，看板拿不到值。
FLOW_KEYS = ["flow.alert_count", "flow.warn_count",
             "flow.tighten_score", "flow.top_contrib"]

# ── 库指标板块（2026-12-01 用户要求：库里已有、页面从没展示的，按 tab 补上）──
# 一律走 metric_points 最新观测；观测日落后按频率标红（stale_obs_html 统一判定）。
# 社融分项 2026-12 起由 precious realestate_daily 以 sec=CN.MACRO 写入（#412/#418），
# 这里必须与写端同 sec，否则 read_latest 把新行过滤掉、格子永远停在迁移前的旧值（#423）。
MACRO_SEC = "CN.MACRO"
_A = ["000016.SH", "000300.SH", "000688.SH", "000852.SH", "000905.SH",
      "399006.SZ", "HSTECH.HI"]
_M = ["000016.SH", "000300.SH", "000852.SH", "000905.SH", "399006.SZ"]
LIB_TAB_DEF = [
    ("lib_stock", "股票 · 库指标", "技术共识 · 动量 · 房价告警", [
        ("tech.consensus", _A), ("tech.ret_1d", _A), ("tech.ret_5d", _A),
        ("tech.bull_ratio", _A),
        ("momentum.score", _M), ("momentum.rank", _M), ("momentum.turn", _M),
        ("house.alerts.n", [""]), ("house.cities.n", [""]),
        ("house.threshold", [""]),
    ]),
    ("lib_futures", "期货 · 库指标", "CFTC 持仓 · 股指基差", [
        ("cot.index", ["AU.SHF", "AG.SHF", "CU.SHF"]),
        ("cot.direction", ["AU.SHF", "AG.SHF", "CU.SHF"]),
        ("cot.weeks_left", ["AU.SHF", "AG.SHF", "CU.SHF"]),
        ("opt.basis.pct.IF", ["OPT.BASIS"]),
        ("opt.basis.pct.IC", ["OPT.BASIS"]),
        ("opt.basis.pct.IM", ["OPT.BASIS"]),
    ]),
    ("lib_liquidity", "流动性 · 库指标", "资金价格 · 两融 · 信用压力", [
        ("liquidity.dr001", ["CN.LIQ"]), ("liquidity.dr007", ["CN.LIQ"]),
        ("liquidity.shibor_3m", ["CN.LIQ"]), ("liquidity.gc001", ["CN.LIQ"]),
        ("liquidity.omo_net", ["CN.LIQ"]),
        ("margin.rzye", ["CN.MARGIN"]),
        ("liq.stress_level", ["CN.LIQ"]),
        # 2026-12-01：中国侧压力分原先只在库里写、页面没有格（任务是停用状态，
        # 不出任务卡），补进流动性库指标，与「美国信用压力分」成对显示。
        ("liq.credit.cn_score", ["CN.LIQ"]),
        ("liq.credit.us_score", ["GLOBAL.MACRO"]),
    ]),
    ("lib_macro", "宏观 · 库指标", "PMI · 库存周期 · 盈利", [
        ("macro.pmi", [""]), ("macro.pmi.manu", [""]),
        ("macro.pmi.new_orders", [""]), ("macro.pmi.new_export", [""]),
        ("macro.pmi.cons_new_orders", [""]), ("macro.pmi.input_price", [""]),
        ("macro.pmi.output_price", [""]), ("macro.pmi.production", [""]),
        ("macro.pmi.svc_new_orders", [""]), ("macro.pmi.max_mom", [""]),
        # 2026-12-01：贡献占比原先只写在报告正文里、页面没有格，补进宏观库指标
        ("macro.pmi.contrib_pct", [""]),
        ("macro.m1", [""]), ("macro.opm", [""]), ("macro.ppi", [""]),
        ("macro.rev.yoy", [""]), ("macro.ar.days", [""]),
        ("macro.inv.days", [""]), ("macro.inv.real", [""]),
        ("macro.inv.yoy", [""]),
        ("macro.tsf_inc", [MACRO_SEC]), ("macro.tsf.rmb_loan", [MACRO_SEC]),
        ("macro.tsf.entrust_loan", [MACRO_SEC]), ("macro.tsf.trust_loan", [MACRO_SEC]),
        ("macro.tsf.undiscounted", [MACRO_SEC]), ("macro.tsf.corp_bond", [MACRO_SEC]),
        ("macro.tsf.equity", [MACRO_SEC]),
        ("inv.cn.g", [""]), ("inv.cn.slope_demand", [""]),
        ("inv.cn.slope_inv", [""]), ("inv.us.g", [""]),
        ("inv.us.slope_demand", [""]), ("inv.us.slope_inv", [""]),
    ]),
    ("lib_us", "美股 · 库指标", "科技公司 CDS · FedWatch", [
        ("rate.cds.amzn", ["RATE.BOARD"]), ("rate.cds.googl", ["RATE.BOARD"]),
        ("rate.cds.meta", ["RATE.BOARD"]), ("rate.cds.msft", ["RATE.BOARD"]),
        ("rate.cds.nvda", ["RATE.BOARD"]), ("rate.cds.orcl", ["RATE.BOARD"]),
        ("rate.cds.alert", ["RATE.BOARD"]),
        ("rate.us.fedwatch.hike_next", ["RATE.BOARD"]),
        ("rate.us.fedwatch.ease_next", ["RATE.BOARD"]),
        ("rate.us.fedwatch.hold_next", ["RATE.BOARD"]),
        ("rate.us.fedwatch.days", ["RATE.BOARD"]),
        ("rate.us.fedwatch.target_mid", ["RATE.BOARD"]),
        ("rate.us.fedwatch.meeting", ["RATE.BOARD"]),
    ]),
    ("lib_option", "期权 · 库指标", "ETF 持仓 PCR · 基差率", [
        ("opt.pcr.close.300ETF", ["OPT.PCR"]),
        ("opt.pcr.close.500ETF", ["OPT.PCR"]),
        ("opt.pcr.close.创业板ETF", ["OPT.PCR"]),
        ("opt.pcr.close.科创50ETF", ["OPT.PCR"]),
        ("opt.pcr.close.中证1000", ["OPT.PCR"]),
        ("opt.basis.pct.IF", ["OPT.BASIS"]),
        ("opt.basis.pct.IC", ["OPT.BASIS"]),
        ("opt.basis.pct.IM", ["OPT.BASIS"]),
    ]),
]


ALLA_SEC = "881001.WI"        # 万得全 A：全市场口径
RISK_IDX_SEC = "000852.SH"    # 中证1000：多数结构指标落这个标的
RISK_HS3_SEC = "000300.SH"    # 沪深300：风险释放走这个标的
ERP_SEC = "000300.SH"         # 沪深300：股债性价比口径

BOND_SEC = "CN.BOND"

GLOBAL_SEC = "GLOBAL.MACRO"
NOWCAST_SEC = "US.NOWCAST"

# 美国 Nowcast：宏观 Tab 与 流动性→利率 两处都读这一组键（DataHub tech nowcast 域）
NOWCAST_KEYS = [
    "nowcast.gdpnow", "nowcast.nyfed", "nowcast.nyfed.lb", "nowcast.nyfed.ub",
    "nowcast.wei", "nowcast.core_pce_yoy", "nowcast.cpi_yoy",
    "nowcast.core_cpi_yoy", "nowcast.pce_yoy", "nowcast.core_pce_qann",
    "nowcast.gdpnow.chg_1w", "nowcast.nyfed.chg_1w", "nowcast.wei.chg_1w",
    "nowcast.core_pce_yoy.chg_1m", "nowcast.cpi_yoy.chg_1m",
]
LIQ_SEC = "CN.LIQ"
MARGIN_SEC = "CN.MARGIN"

SIGNAL_CN = {"B1": "一买", "B2": "二买", "B3": "三买",
             "S1": "一卖", "S2": "二卖", "S3": "三卖", "none": "无"}
DFA_CN = {"golden": "金叉", "dead": "死叉", "ordered": "有序",
          "disordered": "退相", "critical": "临界"}
BI_CN = {"up": "向上笔", "down": "向下笔", "unknown": "未知"}


# ════════════════════════════════════════════════════════════════
# 数据装载
# ════════════════════════════════════════════════════════════════
def load_all(asof: Optional[str] = None) -> Tuple[Dict, Dict, Optional[str]]:
    """返回 (latest, series, obs_date)。

    latest  = {(metric_key, security_id): row}
    series  = {(metric_key, security_id): [rows]}
    """
    all_keys = CHANLUN_KEYS + RMT_KEYS + DFA_KEYS + TREND_KEYS + CROWD_KEYS
    latest = read_latest(all_keys, INDEX_ORDER, asof=asof)

    obs = None
    dates = [r["obs_date"] for r in latest.values() if r.get("obs_date")]
    if dates:
        obs = max(dates)

    # 宏观 / 流动性 / 两融：全市场口径
    ext_latest = read_latest(MACRO_CN_KEYS, [MACRO_SEC], asof=asof)
    ext_latest.update(read_latest(MACRO_GL_KEYS, [GLOBAL_SEC], asof=asof))
    ext_latest.update(read_latest(LIQ_KEYS, [LIQ_SEC], asof=asof))
    ext_latest.update(read_latest(MARGIN_KEYS, [MARGIN_SEC], asof=asof))
    ext_latest.update(read_latest(BOND_KEYS, [BOND_SEC], asof=asof))
    latest.update(ext_latest)

    # 期权 / 波动率 / 顶底：按标的 + 虚拟标的（空串）
    _o = read_latest(OPTION_KEYS + VOL_KEYS, OPT_IDS, asof=asof)
    _o.update(read_latest(["vol.surface_risk_count"], ["CN.STOCK"], asof=asof))
    # 中线 GEX / 期权偏斜：按指数落库（2026-12-07 补装，期权栏逐指数对比用）
    _o.update(read_latest(MIDLINE_IDX_KEYS, OPT_IDS, asof=asof))
    latest.update(_o)

    # 风险 / 结构 / 风格 / 中线
    latest.update(read_latest(RISK_ALLA_KEYS, [ALLA_SEC], asof=asof))
    latest.update(read_latest(RISK_IDX_KEYS, [RISK_IDX_SEC], asof=asof))
    latest.update(read_latest(RISK_HS3_KEYS, [RISK_HS3_SEC], asof=asof))
    latest.update(read_latest(RISK_VIRT_KEYS, [""], asof=asof))
    # V5.2 每日风险综合评分落库标的是 CN.STOCK（虚拟空串取不到）
    latest.update(read_latest(["risk.daily_composite"], ["CN.STOCK"], asof=asof))

    # 股债性价比（ERP）：沪深300 口径，卡片挂在股票栏
    latest.update(read_latest(ERP_KEYS, [ERP_SEC], asof=asof))

    # 环流日报告警汇总：任务侧已判完阈值，这里只转录展示
    latest.update(read_latest(FLOW_KEYS, [""], asof=asof))

    # 土狗框架 + 降准降息预期档位（rate_board 写入 RATE.BOARD）——页面直接从库读
    latest.update(read_latest(["rate.cn.tugou_neutral", "rate.cn.tugou_discount",
                               "rate.cn.tugou_kill_spread", "rate.cn.tugou_state",
                               # 2026-12-01：regime_* 之前没进 latest → 「降准降息预期」
                               # 那格恒显示 —（chg5 靠 _hist_last 兜到了，text 没兜到）
                               "rate.cn.regime_label", "rate.cn.regime_level",
                               "rate.cn.regime_chg5"],
                              ["RATE.BOARD"], asof=asof))

    # 地产：报告文件常缺，库里 re.* 有值就直接读库渲染
    latest.update(read_latest(["re.tugou_state", "re.cycle_stage", "re.consumption",
                               "re.double_kill", "re.neutral_rate", "re.discount_rate",
                               "re.kill_spread", "re.bj_alert"], ["CN.REALESTATE"], asof=asof))

    # 库指标板块：按 tab 定义逐键装载（页面缺失的公开指标全部走这里）
    for _tid, _tt, _sub, _items in LIB_TAB_DEF:
        for _k, _sids in _items:
            try:
                latest.update(read_latest([_k], _sids, asof=asof))
            except Exception:                                # noqa: BLE001
                pass

    series: Dict[Tuple[str, str], List[Dict]] = {}
    for sid in INDEX_ORDER:
        for k in ("chanlun.bull_score", "rmt.ar5", "rmt.outlier_energy",
                  "dfa.hurst_short", "dfa.hurst_long", "trend.pct_20d",
                  "crowd.index_z"):
            series[(k, sid)] = read_series(k, sid)

    # 宏观/流动性时序
    for k in ("macro.m2_yoy", "macro.m1m2_scissor", "macro.tsf_inc"):
        series[(k, MACRO_SEC)] = read_series(k, MACRO_SEC)
    for k in ("macro.dxy", "macro.cnh"):
        series[(k, GLOBAL_SEC)] = read_series(k, GLOBAL_SEC)
    for k in ("liquidity.dr001", "liquidity.dr007", "liquidity.spread_cn_us"):
        series[(k, LIQ_SEC)] = read_series(k, LIQ_SEC)
    series[("margin.rzrqye", MARGIN_SEC)] = read_series("margin.rzrqye", MARGIN_SEC)
    for k in ("bond.govt_10y", "bond.spread_10y1y", "bond.corp_spread_3y",
              "bond.cd_aaa_1y"):
        series[(k, BOND_SEC)] = read_series(k, BOND_SEC)

    # 中线 GEX 逐指数时序（2026-12-07：主人要 Flip / GEX 每个指数的趋势图，
    # 至少一个月。Flip 从 2026-10-30 才落库，已从历史 JSON 回灌补齐）
    for _s in OPT_IDS:
        for _k in ("midline.gex_net_yi", "midline.gex_flip",
                   "midline.gex_dist_flip_pct"):
            try:
                series[(_k, _s)] = _gex_trim(read_series(_k, _s))
            except Exception:                              # noqa: BLE001
                series[(_k, _s)] = []
        series[("midline.gex_spot", _s)] = _gex_spot_rows(
            series[("midline.gex_flip", _s)],
            series[("midline.gex_dist_flip_pct", _s)])

    # 偏度 / 平值 IV 逐指数时序（2026-12-08：主人要「某个指数的偏度也能看趋势」）
    # 原来偏度只有沪深300 一条 option.iv_skew：15 个点、滞后 3 天、量纲还是小数，
    # 换个指数就没图。中线任务按指数落 midline.iv_skew / midline.atm_iv，
    # 5 个指数 50+ 天、当天到位、量纲统一（IV 百分点），所以这里切中线口径。
    for _s in OPT_IDS:
        for _k in ("midline.iv_skew", "midline.atm_iv", "midline.cboe_skew"):
            try:
                series[(_k, _s)] = _gex_trim(read_series(_k, _s))
            except Exception:                              # noqa: BLE001
                series[(_k, _s)] = []

    # 期权 / 风险 图表时序
    for k, s in (("option.vix", "000300.SH"), ("option.iv_skew", "000300.SH"),
                 ("option.pcr_oi", "000300.SH"), ("vol.iv_pctile", "000300.SH"),
                 ("risk.score_all_a", ALLA_SEC), ("risk.cdi", ALLA_SEC),
                 ("risk.struct_score", ALLA_SEC),
                 ("risk.release_composite", RISK_HS3_SEC),
                 ("stock.erp_300", ERP_SEC)):
        try:
            series[(k, s)] = read_series(k, s)
        except Exception:                                 # noqa: BLE001
            series[(k, s)] = []
    return latest, series, obs


def g(latest: Dict, key: str, sid: str) -> Optional[Dict]:
    return latest.get((key, sid))


class _StaleNum(float):
    """带观测日的数值：渲染时据此判断「非最新」并标红。

    为什么用 float 子类：全文件几百处 ``num(v(latest, k, s))``，改签名要逐处传参；
    子类把 obs_date/metric_key 搭在数值上，num()/signed() 一处判断就全覆盖。
    """
    __slots__ = ("obs", "mkey", "quality")

    def __new__(cls, val, obs=None, mkey=None, quality=None):
        o = float.__new__(cls, val)
        o.obs = obs
        o.mkey = mkey
        o.quality = quality
        return o


# 有值就展示的质量档：missing 表示「该有但没取到」，其余三档都有真实数值。
# 2026-11-30：stale/estimated 不再被吞成 NA —— 用户要求「没最新数据就用历史数据，
# 但必须标红」，吞掉就等于整页空白，反而看不出结构。
_SHOW_QUALITY = ("ok", "stale", "estimated", "file")

# 历史兜底：某个 (指标, 标的) 最新一行没值（或质量档不可展示）时，回退到库里
# 该指标**最后一个有值的历史行**，并把 quality 标成 stale —— 页面据此标红并写日期。
# 这样「今天取不到」的格子仍能显示上一次真实数值，而不是一片 NA（2026-11-30 用户要求）。
_HIST_CACHE: Dict = {}


def _hist_last(key: str, sid: str) -> Optional[Dict]:
    if (key, sid) in _HIST_CACHE:
        return _HIST_CACHE[(key, sid)]
    row: Optional[Dict] = None
    try:
        for r in reversed(read_series(key, sid) or []):
            if r.get("value_num") is not None:
                row = {"obs_date": r.get("obs_date"), "value_num": r.get("value_num"),
                       "value_text": r.get("value_text"), "quality": "stale"}
                break
    except Exception:                                      # noqa: BLE001
        row = None
    _HIST_CACHE[(key, sid)] = row
    return row


_FILE_CACHE: Dict = {}


def _file_last(key: str, sid: str) -> Optional[Dict]:
    """适配层（2026-12-01 用户要求）：数据库是第一优先级，库里没有才读文件源。

    只用于展示兜底，写入口径仍然是数据库（计算层落 metric_points）。
    返回 quality="file" → 页面渲染成黄色「文件源 日期」，与红色历史值区分。
    """
    try:
        if key.startswith("option.") and sid in OPT_IDS:
            snap = _opt_snap().get(sid) or {}
            f = {"option.atm_iv": "atm_iv", "option.iv_skew": "iv_skew",
                 "option.pcr_oi": "pcr_oi", "option.pcr_vol": "pcr_vol",
                 "option.vix": "vix"}.get(key)
            if f and snap.get(f) is not None:
                return {"value_num": snap[f], "value_text": None,
                        "obs_date": snap.get("trade_date") or "",
                        "quality": "file"}
        if key == "option.atm_iv" and sid == "399006.SZ":
            import glob
            import json as _json
            fp = os.path.join(HERE, "case", "vol_monitor_daily", "output",
                              "iv_history.json")
            if os.path.exists(fp):
                hist = (_json.load(open(fp, encoding="utf-8")) or {}).get("159915") or {}
                if hist:
                    day = max(hist)
                    return {"value_num": hist[day], "value_text": None,
                            "obs_date": "%s-%s-%s" % (day[:4], day[4:6], day[6:8]),
                            "quality": "file"}
    except Exception:                                    # noqa: BLE001
        return None
    return None


def v(latest: Dict, key: str, sid: str):
    """取数值；最新一行没值时回退到历史最后一个有值行（标红由 quality=stale 决定）。"""
    r = g(latest, key, sid)
    if not r or r.get("quality") not in _SHOW_QUALITY or r.get("value_num") is None:
        r = _hist_last(key, sid)
        if not r:
            r = _file_last(key, sid)        # 适配层：库没有才读文件，标黄
        if not r:
            return None
    return _StaleNum(r.get("value_num"), r.get("obs_date"), key, r.get("quality"))


# ── 数据新鲜度：非最新数据标红并注明日期（2026-11-30 用户要求）──
# 每个指标在 DataHub registry 里带 freq（D/W/M/Q/Y）与 lag。按各自周期给容忍窗口：
# 日频落后 1 天以上、周频 7 天、月频 31 天以上 → 判「历史数据」，值后标红日期。
# 不能拿全页最新日当唯一基准：宏观/财政是月频，用日频基准会把整页标红、信号失效。
_FREQ_SLACK = {"D": 1, "W": 7, "M": 31, "Q": 92, "Y": 366}
_FREQ_REF: Dict[str, str] = {}      # freq -> 该频率下页面内最新观测日
_PAGE_OBS = ""                      # 全页最新观测日

# 顶部汇总条计数（#223）：渲染时按实际打出的标记累计，只做展示，不改判定口径。
# stale=红（落后/旧值回填）、estimated=黄（csv 兜底）、file=黄（文件源兜底）。
_FRESH_STATS: Dict[str, int] = {"stale": 0, "estimated": 0, "file": 0}
_FRESH_FREQ: Dict[str, int] = {}    # freq -> 标红条数（日/周/月/季/年）
_FRESH_SUMMARY_MARK = "__FRESH_SUMMARY__"


def reset_fresh_stats() -> None:
    _FRESH_STATS.update(stale=0, estimated=0, file=0)
    _FRESH_FREQ.clear()


def _bump_fresh(kind: str, mkey: Optional[str] = None) -> None:
    _FRESH_STATS[kind] = _FRESH_STATS.get(kind, 0) + 1
    if kind == "stale":
        f = _freq_of(mkey)
        _FRESH_FREQ[f] = _FRESH_FREQ.get(f, 0) + 1


def _freq_of(mkey: Optional[str]) -> str:
    md = REGISTRY.get(mkey) if mkey else None
    f = getattr(md, "freq", None) or "D"
    return str(f).upper()[:1]


def _obs_gap_days(obs: str, ref: str) -> Optional[int]:
    try:
        a = datetime.strptime(str(obs)[:10], "%Y-%m-%d").date()
        b = datetime.strptime(str(ref)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None
    return (b - a).days


def mark_stale_refs(latest: Dict) -> str:
    """按频率算出标红基准；返回全页最新观测日。"""
    global _FREQ_REF, _PAGE_OBS
    refs: Dict[str, str] = {}
    allobs: List[str] = []
    for (mkey, _sid), r in latest.items():
        od = r.get("obs_date")
        if not od:
            continue
        allobs.append(str(od))
        f = _freq_of(mkey)
        if f not in refs or str(od) > refs[f]:
            refs[f] = str(od)
    _FREQ_REF = refs
    _PAGE_OBS = max(allobs) if allobs else ""
    return _PAGE_OBS


def stale_tag(vv) -> str:
    """非最新数据 → 值后红色「历史 YYYY-MM-DD」；最新数据返回空串。

    两条判红依据取其一：①观测日落后超过该频率的容忍窗口；②该行 quality 本身
    不是 ok（旧值回填 stale / 估算 estimated）—— 后者无论日期多新都不可信。
    """
    obs = getattr(vv, "obs", None)
    if not obs:
        return ""
    q = getattr(vv, "quality", None)
    f = _freq_of(getattr(vv, "mkey", None))
    ref = _FREQ_REF.get(f) or _PAGE_OBS
    gap = _obs_gap_days(obs, ref) if ref else None
    slack = _FREQ_SLACK.get(f, 1)
    if q == "file":
        _bump_fresh("file", getattr(vv, "mkey", None))
        d = html.escape(str(obs)[:10])
        return (' <em class="file" title="数据库无该指标，当前取自文件源 %s（已标黄）">'
                '文件源 %s</em>' % (d, d))
    if q in ("stale", "estimated") or (gap is not None and gap > slack):
        d = html.escape(str(obs)[:10])
        if q == "estimated":
            # 2026-12-01 用户口径：数据层没有、由 csv 兜底适配层回填 → 标黄（区别于历史标红）
            _bump_fresh("estimated", getattr(vv, "mkey", None))
            return (' <em class="estimated" title="该指标来自 csv 兜底（数据库无记录），观测日 %s">'
                    '兜底 %s</em>' % (d, d))
        _bump_fresh("stale", getattr(vv, "mkey", None))
        why = ("旧值回填" if q == "stale" else "落后 %d 天" % (gap or 0))
        return (' <em class="stale" title="该指标观测日 %s（%s），不是最新数据">'
                '历史 %s</em>' % (d, why, d))
    return ""


def t(latest: Dict, key: str, sid: str) -> Optional[str]:
    r = g(latest, key, sid)
    if not r or r.get("quality") not in _SHOW_QUALITY:
        return None
    return r.get("value_text")


# ════════════════════════════════════════════════════════════════
# 渲染小工具
# ════════════════════════════════════════════════════════════════
NA = '<span class="na">NA</span>'
# 「本来就没有这一项」用短横，跟「该有但没取到」的 NA 区分开
DASH = '<span class="dash">—</span>'

# ── 风险标签：任务写数据时自己打的 risk_level，这里只读 ──
_RISK: Dict = {}          # (metric_key, security_id) -> {"level","note"}
_RISK_BY_SEC: Dict = {}   # security_id -> 该标的最高等级


def load_risk(days: int = 7) -> None:
    """build 开始时加载一次风险标签，供卡片/指标打标与排序用。"""
    global _RISK, _RISK_BY_SEC
    try:
        rows = list_risk_points(days=days, limit=1000)
    except Exception:                                        # noqa: BLE001
        rows = []
    rank = {"alert": 3, "risk": 2, "opportunity": 1}
    _RISK = {}
    _RISK_BY_SEC = {}
    for r in rows:
        k = (r.get("metric_key") or "", r.get("security_id") or "")
        lv = r.get("risk_level") or "none"
        # 同一指标多天，保留等级最高的
        if k not in _RISK or rank.get(lv, 0) > rank.get(_RISK[k]["level"], 0):
            _RISK[k] = {"level": lv, "note": r.get("risk_note") or "",
                        "obs": r.get("obs_date") or ""}
        sid = k[1]
        if sid:
            if sid not in _RISK_BY_SEC or rank.get(lv, 0) > rank.get(_RISK_BY_SEC[sid], 0):
                _RISK_BY_SEC[sid] = lv


def risk_of(key: str, sid: str = "") -> Optional[str]:
    r = _RISK.get((key, sid))
    return r["level"] if r else None


def rbadge(key: str, sid: str = "") -> str:
    """指标级风险标记：alert/risk 红 ★，opportunity 绿 ☾，无标签空串。"""
    lv = risk_of(key, sid)
    if lv in ("alert", "risk"):
        return '<b class="bd up" title="%s">★ %s</b>' % (
            html.escape(_RISK[(key, sid)]["note"]), "严重" if lv == "alert" else "风险")
    if lv == "opportunity":
        return '<b class="bd down" title="%s">☾ 机会</b>' % html.escape(
            _RISK[(key, sid)]["note"])
    return ""


def sec_risk(sid: str) -> str:
    return _RISK_BY_SEC.get(sid, "none")


def sec_risk_rank(sid: str) -> int:
    return {"alert": 3, "risk": 2, "opportunity": 1}.get(sec_risk(sid), 0)


def any_val(latest: Dict, pairs) -> bool:
    """pairs=[(key, sec), ...] 里任意一个有值 → True。

    板块级「有没有数据」判定用。整块都没值就整块不渲染，
    不留一排 NA（主人 2026-11-25：没数据就不显示，要好看）。
    """
    for _k, _s in pairs:
        if v(latest, _k, _s) is not None:
            return True
    return False


def num(vv, dec=2, unit="", cls=""):
    if vv is None:
        return NA
    s = ("%." + str(dec) + "f") % vv
    if s.lstrip("-").strip("0.") == "" and s.startswith("-"):
        s = s[1:]                    # -0.0 → 0.0，别让负零难看
    c = (' class="%s"' % cls) if cls else ""
    return '<span%s>%s%s</span>%s' % (c, s, unit, stale_tag(vv))


def signed(vv, dec=2, unit=""):
    if vv is None:
        return NA
    cls = "up" if vv > 0 else ("down" if vv < 0 else "flat")
    s = ("%+." + str(dec) + "f") % vv
    return '<span class="%s">%s%s</span>%s' % (cls, s, unit, stale_tag(vv))


_OPT_SNAP: Optional[Dict] = None


def _opt_snap() -> Dict:
    """期权快照整个 build 只加载一次；失败就当空（展示 NA）。"""
    global _OPT_SNAP
    if _OPT_SNAP is None:
        try:
            _OPT_SNAP = opt_snapshot()
        except Exception:                                    # noqa: BLE001
            _OPT_SNAP = {}
    return _OPT_SNAP


def stale_obs_html(mkey: Optional[str], obs: Optional[str],
                   quality: Optional[str] = None) -> str:
    """指标行尾的观测日：非最新时红框，最新时灰色小字。

    指标行（registered model）本身就把 obs_date 摆在值后面，这里只决定颜色，
    不再重复「历史」二字，避免一行里出现两遍日期。quality 非 ok 的旧值/估算值
    一律标红（与 stale_tag 同一套判定）。
    """
    o = str(obs or "—")
    if not obs or o == "—":
        return '<span class="sm">—</span>'
    f = _freq_of(mkey)
    ref = _FREQ_REF.get(f) or _PAGE_OBS
    gap = _obs_gap_days(o, ref) if ref else None
    if quality in ("stale", "estimated") or (gap is not None and gap > _FREQ_SLACK.get(f, 1)):
        if quality == "estimated":
            # 2026-12-01：csv 兜底回填 → 黄色（与历史数据的红色区分）
            _bump_fresh("estimated", mkey)
            return ('<em class="estimated" title="该观测日来自 csv 兜底（数据库无记录）">'
                    '%s</em>' % html.escape(o))
        _bump_fresh("stale", mkey)
        why = ("旧值回填" if quality == "stale" else "落后 %d 天" % (gap or 0))
        return ('<em class="stale" title="该指标观测日 %s（%s），不是最新数据">'
                '%s</em>' % (html.escape(o), why, html.escape(o)))
    return '<span class="sm">%s</span>' % html.escape(o)


def fresh_summary_html(obs: str, na_n: int) -> str:
    """顶部「数据新鲜度汇总条」（#223）。

    计数全部来自渲染时实际打出的标记（stale_tag / stale_obs_html / NA 常量），
    只做展示，不参与任何判定；标红/黄标/NA 可点击跳到页面里第一个对应标记。
    """
    red = _FRESH_STATS.get("stale", 0)
    yellow = _FRESH_STATS.get("estimated", 0) + _FRESH_STATS.get("file", 0)
    labels = {"D": "日频", "W": "周频", "M": "月频", "Q": "季频", "Y": "年频"}
    bits = []
    for f, n in sorted(_FRESH_FREQ.items(),
                       key=lambda kv: "DWMQY".find(kv[0]) if kv[0] in "DWMQY" else 99):
        if n:
            bits.append("%s %d" % (labels.get(f, f), n))
    dist = " · ".join(bits) or "无"

    def _item(css: str, label: str, n: int, sel: str) -> str:
        if n <= 0:
            return '<span class="fs-%s">%s <b>0</b></span>' % (css, label)
        # 跳过顶部说明条里的示例 <em class="stale">（它不是数据行）
        js = ("var es=document.querySelectorAll('%s');"
              "for(var i=0;i<es.length;i++){var e=es[i];"
              "if(!e.closest('.fresh-bar')){e.scrollIntoView({block:'center'});break;}}"
              "return false;" % sel)
        return ('<a class="fs-%s" href="#" onclick="%s">%s <b>%d</b></a>'
                % (css, js, label, n))

    return ('<div class="fresh-sum" id="fresh-sum">'
            '<span class="fs-title">数据新鲜度汇总</span>'
            '<span>基准观测日 <b>%s</b></span>'
            '%s%s%s'
            '<span class="fs-dist">落后分布：<b>%s</b></span>'
            '</div>'
            % (html.escape(str(obs or "—")),
               _item("red", "标红", red, ".stale"),
               _item("yellow", "黄标", yellow, ".estimated, .file"),
               _item("na", "NA", na_n, ".na"),
               html.escape(dist)))


def kvh(label_html, val_html):
    """label 原样当 HTML 用（可带 <span class="sm"> 副标题）。"""
    return '<div class="kv"><span class="k">%s</span><span class="v">%s</span></div>' % (
        label_html, val_html)


def kv(label, val_html):
    return kvh(html.escape(label), val_html)


def kvl(label, note, val_html):
    """长文本指标：值另起一行，不跟 label 挤在同一行。

    顶部判断、漂移建议、GEX 告警这类是整句话，用 kvh 会挤成一坨。
    """
    return ('<div class="kv kv-long"><span class="k">%s%s</span>'
            '<span class="v">%s</span></div>'
            % (html.escape(label),
               ('<span class="sm">%s</span>' % html.escape(note)) if note else "",
               val_html))


def _kv_smart(label, note, latest, key, sid, dec=0, unit=""):
    """按内容自动选布局：数值 → 并排；短文本 → 并排；长文本 → 另起一行。

    没值也没文本返回空串（主人 2026-11-25：没数据就不显示，别摆 NA）。
    """
    vv = v(latest, key, sid)
    if vv is not None:
        return kvh('%s <span class="sm">%s</span>' % (label, note) if note
                   else html.escape(label), num(vv, dec, unit))
    tt = t(latest, key, sid)
    if not tt:
        return ""
    _s = str(tt).strip()
    _h = '<span class="tx">%s</span>' % html.escape(_s)
    if len(_s) > 10:
        return kvl(label, note, _h)
    return kvh('%s <span class="sm">%s</span>' % (label, note) if note
               else html.escape(label), _h)


def risk_bar(score: Optional[float]) -> str:
    """风险综合分的进度条：分越高越危险（跟缠论评分的语义相反）。

    仅适用于 0~100 分口径（如 risk.daily_composite）；
    risk.score_all_a / struct_score / volume_score / extreme_score 是
    -1~1 的小数分，不能直接用本函数，否则永远显示「低风险」。
    """
    if score is None:
        return '<div class="bar-wrap">%s</div>' % DASH
    p = max(0.0, min(100.0, float(score)))
    if p >= 60:
        col, lab = "#ff4d5e", "高风险"
    elif p >= 40:
        col, lab = "#e0a33e", "中风险"
    else:
        col, lab = "#22c55e", "低风险"
    return ('<div class="bar-wrap"><div class="bar">'
            '<i style="width:%.1f%%;background:%s"></i><u style="left:50%%"></u>'
            '</div><div class="bar-lab">%s %.2f/100</div></div>'
            % (p, col, lab, p))


def score_bar(score: Optional[float]) -> str:
    if score is None:
        return '<div class="bar-wrap">%s</div>' % NA
    p = max(0.0, min(100.0, float(score)))
    if p >= 60:
        col, lab = "#ff4d5e", "偏多"
    elif p <= 40:
        col, lab = "#22c55e", "偏空"
    else:
        col, lab = "#e0a33e", "中性"
    return ('<div class="bar-wrap"><div class="bar"><i style="width:%.1f%%;background:%s"></i>'
            '<u style="left:50%%"></u></div><div class="bar-lab">%s %.0f/100</div></div>'
            % (p, col, lab, p))


def _n_valid(series_rows) -> int:
    """有效点位数（quality=ok 且有数值）——与 chart_payload 的判定保持一致。"""
    return sum(1 for r in (series_rows or [])
               if r.get("quality") == "ok" and r.get("value_num") is not None)


GEX_FLIP_ALERT = 1.2      # 距 Flip% 告警阈值，与任务侧 FLIP_ALERT_THRESHOLD 对齐


def _gex_trim(rows, gap_days: int = 20) -> List[Dict]:
    """剔除孤点：与前后相邻点都隔了 gap_days 以上的零星点。

    Net GEX 从 2026-07-16 开始落库，但 07-16 之后直到 09-01 是空的，回灌后
    序列开头就挂着这么一个孤点。留在趋势图里横轴会被压扁，看着像连续其实是
    断档，所以两头都远于 gap_days 的点直接不画。
    """
    from datetime import date as _dt_cls

    def _pd(s):
        t = str(s or "").replace("-", "")[:8]      # obs_date 可能是 2026-10-30 或 20261030
        try:
            return _dt_cls(int(t[:4]), int(t[4:6]), int(t[6:8]))
        except (TypeError, ValueError):
            return None

    pts = [r for r in (rows or []) if _pd(r.get("obs_date") or "")]
    if len(pts) < 2:
        return pts
    keep = []
    for i, r in enumerate(pts):
        cur = _pd(r["obs_date"])
        prev_gap = (cur - _pd(pts[i - 1]["obs_date"])).days if i > 0 else 10 ** 6
        next_gap = ((_pd(pts[i + 1]["obs_date"]) - cur).days
                    if i + 1 < len(pts) else 10 ** 6)
        if prev_gap > gap_days and next_gap > gap_days:
            continue
        keep.append(r)
    return keep


def _gex_spot_rows(flip_rows, dist_rows) -> List[Dict]:
    """标的价格序列：spot = Flip ÷ (1 + 距Flip%)，逐日对齐 flip 的日期。

    指标仓只落 flip_point / dist_flip_pct，没有单独的标的价格；两者都是任务侧
    同一天算出来的，反推出来的现价与 JSON 的 spot_price 逐位一致
    （4.1278 / 1.016 = 4.063）。这里以 flip 的 obs_date 为基准对齐，
    保证趋势图里价格线和 Flip 线横轴完全同源，能直接比高低。
    """
    dm = {r.get("obs_date"): r.get("value_num") for r in (dist_rows or [])
          if r.get("quality") == "ok" and r.get("value_num") is not None}
    out: List[Dict] = []
    for r in (flip_rows or []):
        if r.get("quality") != "ok" or r.get("value_num") is None:
            continue
        d = dm.get(r.get("obs_date"))
        if d is None:
            continue
        try:
            sp = float(r["value_num"]) / (1.0 + float(d) / 100.0)
        except (TypeError, ValueError, ZeroDivisionError):
            continue
        out.append({"obs_date": r["obs_date"], "value_num": sp, "quality": "ok"})
    return out


def chart_block(cid: str, series_rows: List[Dict], field: str = "value_num") -> str:
    """生成一个图容器 + 数据脚本。点数不足 3 显示提示。"""
    pts = [(r["obs_date"], r.get(field)) for r in (series_rows or [])
           if r.get("quality") == "ok" and r.get(field) is not None]
    if len(pts) < 3:
        n = len(pts)
        return ('<div class="chart-empty">历史数据积累中（已有 %d 个交易日）</div>' % n)
    return '<div class="chart" id="%s"></div>' % cid


def chart_payload(cid: str, series_rows: List[Dict], name: str, color: str,
                  unit: str = "", dec: int = 2, extra: Optional[List[Dict]] = None,
                  axis: Optional[Dict] = None) -> str:
    pts = [(r["obs_date"], r.get("value_num")) for r in (series_rows or [])
           if r.get("quality") == "ok" and r.get("value_num") is not None]
    if len(pts) < 3:
        return ""
    labels = [p[0] for p in pts]
    sers = [{"name": name, "color": color, "values": [p[1] for p in pts]}]
    if extra:
        sers += extra
    cfg = {"labels": labels, "series": sers, "height": 168, "unit": unit,
           "aria": name, "vfmt": None}
    if axis:
        cfg.update(axis)
    return ('<script>drawChart(document.getElementById(%s),%s);</script>'
            % (json.dumps(cid), json.dumps(cfg, ensure_ascii=False)))


# ════════════════════════════════════════════════════════════════
# 单个指数卡片
# ════════════════════════════════════════════════════════════════
def render_index_card(sid: str, latest: Dict, series: Dict, obs: Optional[str]) -> str:
    name = security_name(sid)
    code = sid
    score = v(latest, "chanlun.bull_score", sid)
    bi_dir = t(latest, "chanlun.bi_dir", sid)
    sig = t(latest, "chanlun.signal", sid)
    dfa_sig = t(latest, "dfa.signal", sid)

    # 卡片头部状态徽标
    badges = []
    if score is not None:
        if score >= 60:
            badges.append('<b class="bd up">缠论偏多 %.0f</b>' % score)
        elif score <= 40:
            badges.append('<b class="bd down">缠论偏空 %.0f</b>' % score)
        else:
            badges.append('<b class="bd mid">缠论中性 %.0f</b>' % score)
    else:
        badges.append('<b class="bd na">缠论 NA</b>')
    if dfa_sig:
        m = {"golden": "up", "dead": "down", "critical": "mid"}.get(dfa_sig, "mid")
        badges.append('<b class="bd %s">Hurst %s</b>' % (m, DFA_CN.get(dfa_sig, dfa_sig)))

    # 该标的下任一指标带风险标签 → 卡片头打标（标签由任务侧写入，这里只读）
    _sr = sec_risk(sid)
    if _sr in ("alert", "risk", "opportunity"):
        _ico = "☾ 机会" if _sr == "opportunity" else ("★ 严重" if _sr == "alert" else "★ 风险")
        _cls = "down" if _sr == "opportunity" else "up"
        badges.append('<b class="bd %s">%s</b>' % (_cls, _ico))

    # ── 缠论区 ──
    chan = ['<div class="blk">',
            '<h4>缠论结构 <em>日线 · 上一交易日</em></h4>',
            '<div class="kvs">']
    chan.append(kv("当前笔", '<span class="%s">%s</span>' % (
        "up" if bi_dir == "up" else ("down" if bi_dir == "down" else "flat"),
        BI_CN.get(bi_dir, "—")) if bi_dir else NA))
    chan.append(kv("笔数量", num(v(latest, "chanlun.bi_count", sid), 0, " 笔")))
    chan.append(kv("中枢数量", num(v(latest, "chanlun.zs_count", sid), 0, " 个")))
    zg, zd = v(latest, "chanlun.zs_zg", sid), v(latest, "chanlun.zs_zd", sid)
    if zg is not None and zd is not None:
        chan.append(kv("最近中枢", '<span class="mono">%.1f ~ %.1f</span>' % (zd, zg)))
    else:
        chan.append(kv("最近中枢", NA))
    if sig and sig != "none":
        sdate = t(latest, "chanlun.signal_date", sid) or ""
        chan.append(kv("最近买卖点", '<b class="%s">%s %s</b> <em class="sm">%s</em>' % (
            "up" if sig.startswith("B") else "down",
            SIGNAL_CN.get(sig, sig), sig, sdate)))
    else:
        chan.append(kv("最近买卖点", '<span class="flat">近60日无</span>' if sig == "none" else NA))
    chan.append(kv("MACD柱", num(v(latest, "chanlun.macd_bar", sid), 3,
                                 cls="up" if (v(latest, "chanlun.macd_bar", sid) or 0) > 0 else "down")))
    chan.append('</div>')
    chan.append(score_bar(score))
    chan.append(chart_block("c_%s" % sid.replace(".", "_"), series.get(("chanlun.bull_score", sid))))
    chan.append('</div>')

    # ── RMT 区 ──
    rmt = ['<div class="blk">',
           '<h4>RMT 随机矩阵 <em>60 日滚动窗</em></h4>',
           '<div class="kvs">']
    rmt.append(kv("AR5 吸收比", num(v(latest, "rmt.ar5", sid), 4)))
    rmt.append(kv("λ1/λ2", num(v(latest, "rmt.l1_l2", sid), 2, " 倍")))
    rmt.append(kv("λ1/Σλ", num(v(latest, "rmt.l1_sum", sid), 4)))
    rmt.append(kv("离群能量", num(v(latest, "rmt.outlier_energy", sid), 4)))
    rmt.append(kv("RC 压缩比", num(v(latest, "rmt.rc", sid), 2, " 倍")))
    rmt.append('</div>')
    rmt.append(chart_block("r_%s" % sid.replace(".", "_"), series.get(("rmt.ar5", sid))))
    rmt.append('</div>')

    # ── DFA 区 ──
    dfa = ['<div class="blk">',
           '<h4>DFA / Hurst <em>趋势记忆性</em></h4>',
           '<div class="kvs">']
    dfa.append(kv("短周期 H", num(v(latest, "dfa.hurst_short", sid), 4)))
    dfa.append(kv("长周期 H", num(v(latest, "dfa.hurst_long", sid), 4)))
    dh = v(latest, "dfa.hurst_diff", sid)
    dfa.append(kv("短−长", signed(dh, 4)))
    dfa.append(kv("波动率 H", num(v(latest, "dfa.hurst_vol", sid), 4)))
    if dfa_sig:
        m = {"golden": "up", "dead": "down"}.get(dfa_sig, "mid")
        dfa.append(kv("信号", '<b class="%s">%s</b>' % (m, DFA_CN.get(dfa_sig, dfa_sig))))
    else:
        dfa.append(kv("信号", NA))
    dfa.append('</div>')
    dfa.append(chart_block("d_%s" % sid.replace(".", "_"), series.get(("dfa.hurst_short", sid))))
    dfa.append('</div>')

    # ── 趋势 / 偏多区 ──
    tr = ['<div class="blk">',
          '<h4>趋势 / 偏多 <em>动量与期权定价</em></h4>',
          '<div class="kvs">']
    tr.append(kv("MA20 斜率", signed(v(latest, "trend.ma20_slope", sid), 3, "%")))
    tr.append(kv("距 MA60", signed(v(latest, "trend.ma60_dist", sid), 2, "%")))
    tr.append(kv("20 日涨跌", signed(v(latest, "trend.pct_20d", sid), 2, "%")))
    tr.append(kv("20 日波动", num(v(latest, "trend.vol_20d", sid), 2, "%")))
    # 2026-12-01：指数卡期权行只读 DataHub 指标库（不再读 parquet 快照缓存）
    _o = {}
    for _k2 in ("atm_iv", "iv_skew", "pcr_oi"):
        _vv2 = v(latest, "option." + _k2, sid)
        if _vv2 is not None:
            _o[_k2] = float(_vv2)
    if _o and _o.get("atm_iv") is not None:
        _pk = _o.get("atm_iv_pk")
        tr.append(kv("期权 平值IV",
                     "%.1f%%" % _o["atm_iv"]
                     + ("" if _pk is None else ' <span class="sm">分位%.0f%%</span>' % _pk)))
    else:
        tr.append(kv("期权 平值IV", NA))
    if _o and _o.get("iv_skew") is not None:
        _sv = _o["iv_skew"]
        _sc = "down" if _sv > 0 else ("up" if _sv < 0 else "flat")
        tr.append(kv("期权 25D偏度", '<span class="%s">%+.1f%%</span>' % (_sc, _sv)))
    else:
        tr.append(kv("期权 25D偏度", NA))
    if _o and _o.get("pcr_oi") is not None:
        # 2026-12-01：VIX 最新一行常是当天「missing」占位（链上 IV 还没出），
        # 直接取 None 会让整格显 NA；这里回退到最近一个有值的观测日，并标出日期。
        _vix, _vix_tag = _o.get("vix"), ""
        if _vix is None:
            _hv = _hist_last("option.vix", sid) or {}
            _vix = _hv.get("value_num")
            if _vix is not None and _hv.get("obs_date"):
                _vix_tag = ' <span class="sm">%s</span>' % _hv["obs_date"]
        tr.append(kv("期权 PCR / VIX", "%.2f / %s" % (
            _o["pcr_oi"],
            ("%.1f%s" % (_vix, _vix_tag)) if _vix is not None else NA)))
    else:
        tr.append(kv("期权 PCR / VIX", NA))
    tr.append('</div>')
    tr.append(chart_block("t_%s" % sid.replace(".", "_"), series.get(("trend.pct_20d", sid))))
    tr.append('</div>')

    # ── 拥挤度区（成交额占比 z + 成分占比熵；只出读数） ──
    cr = ['<div class="blk">',
          '<h4>拥挤度 <em>250 日 · 成交额占比</em></h4>',
          '<div class="kvs">']
    cr.append(kv("拥挤度因子", num(v(latest, "crowd.index_z", sid), 2)))
    cr.append(kv("占比熵 H", num(v(latest, "crowd.index_h", sid), 3, " nats")))
    cr.append(kv("成交额占比", num(v(latest, "crowd.index_share", sid), 2, "%")))
    cr.append(kv("Top5 占比", num(v(latest, "crowd.index_top5", sid), 2, "%")))
    cr.append('</div>')
    cr.append(chart_block("k_%s" % sid.replace(".", "_"),
                          series.get(("crowd.index_z", sid))))
    cr.append('</div>')

    _pr = pair_of(sid)
    _pt = []
    if _pr.get("etf"):
        _pt.append("ETF %s" % _pr["etf"])
    if _pr.get("opt"):
        _pt.append("期权 %s" % "/".join(_pr["opt"]))
    _pair_html = ('<span class="sm pair">%s</span>' % html.escape(" · ".join(_pt))
                  if _pt else "")
    return ('<section class="idx-card" id="i_%s">'
            '<header><div class="ttl"><h3>%s</h3><code>%s</code>%s</div>'
            '<div class="bds">%s</div></header>%s</section>'
            % (sid.replace(".", "_"), html.escape(name), code, _pair_html,
               "".join(badges), "".join(chan + rmt + dfa + tr + cr)))


# ════════════════════════════════════════════════════════════════
# 侧栏：流动性与风控
# ════════════════════════════════════════════════════════════════
def _domain_cov(items) -> List[Tuple[str, str, int, int, Optional[str]]]:
    """(中文名, 域, 已定义数, 已入库数, 最新日期)"""
    from data_hub.tech import registry as _reg
    from data_hub.tech import store as _store
    try:
        conn = _store.connect()
    except Exception:                                         # noqa: BLE001
        return [(nm, d, 0, 0, None) for nm, d in items]
    out = []
    try:
        for nm, d in items:
            keys = [k for k, vv in _reg.REGISTRY.items() if vv.domain == d]
            if not keys:
                out.append((nm, d, 0, 0, None))
                continue
            q = ",".join("?" * len(keys))
            r = conn.execute(
                "SELECT COUNT(DISTINCT metric_key), MAX(obs_date) FROM metric_points "
                "WHERE metric_key IN (%s) AND quality='ok'" % q, keys).fetchone()
            out.append((nm, d, len(keys), r[0] or 0, r[1]))
    finally:
        conn.close()
    return out


def _cloud_snapshot_path() -> str:
    """云盘快照的真实路径。

    文件名与 ``case/_tools/push_snapshot.py`` 同源取 ``data_hub.core.dbpath.DEFAULT_NAME``
    （2026-11-26 起指标表并入统一库，快照压的是整库 ``datahub.db.gz``；``store.DB_NAME``
    仍是迁移期的旧名 ``tech_metrics.db``，拿它算预期路径会指到迁移前的旧文件/「未生成」）。
    ``dbpath`` 不可 import 时才回退 ``store.DB_NAME``。

    目录由 ``store.cloud_dir()`` 决定（默认 ``<DataHub>/output``，可用
    TECH_METRICS_CLOUD_DIR 覆盖）。这里一律**问库要**，不写死文件名/目录。
    """
    try:
        from data_hub.tech import store as _store
        cloud = _store.cloud_dir()
    except Exception:                                         # noqa: BLE001
        return ""
    try:
        from data_hub.core.dbpath import DEFAULT_NAME as _unified_name
    except Exception:                                         # noqa: BLE001
        _unified_name = ""
    name = _unified_name or getattr(_store, "DB_NAME", "") or ""
    if not name:
        return ""
    try:
        from data_hub.core.localdb import snapshot_path as _snap_path
        return _snap_path(name, cloud)
    except Exception:                                         # noqa: BLE001
        return os.path.join(cloud, os.path.basename(name) + ".gz")


def _snapshot_note() -> str:
    """云盘快照那一行的文案：路径 + 真实状态（存在给大小/时间，不存在如实说未生成）。"""
    p = _cloud_snapshot_path()
    if not p:
        return '云盘快照 <b class="todo">路径解析失败</b>'
    esc = html.escape(p)
    try:
        stt = os.stat(p)
    except OSError:
        return ('云盘快照 <code>%s</code>（<b class="todo">未生成</b>，'
                '由 tech_snapshot 任务推送）' % esc)
    mt = datetime.fromtimestamp(stt.st_mtime).strftime("%Y-%m-%d %H:%M")
    return ('云盘快照 <code>%s</code>（%.1f MB，%s）'
            % (esc, stt.st_size / 1048576.0, mt))


def render_side_panel(latest: Dict, st: Optional[Dict] = None,
                      obs: Optional[str] = None) -> str:
    # ── 关键指标快照：有就显示真值，没有就 NA ──
    dr1 = v(latest, "liquidity.dr001", LIQ_SEC)
    dr7 = v(latest, "liquidity.dr007", LIQ_SEC)
    dr_txt = ("%s / %s" % (num(dr1, 3, "%"), num(dr7, 3, "%"))
              if (dr1 is not None or dr7 is not None) else NA)
    snap = [
        ("美元指数 DXY", num(v(latest, "macro.dxy", GLOBAL_SEC), 2)),
        ("离岸人民币 CNH", num(v(latest, "macro.cnh", GLOBAL_SEC), 4)),
        ("DR001 / DR007", dr_txt),
        ("央行 OMO 净投放", num(v(latest, "liquidity.omo_net", LIQ_SEC), 0, " 亿")),
        ("两融余额（两市）", num(v(latest, "margin.rzrqye", MARGIN_SEC), 0, " 亿")),
        ("中美 10Y 利差", num(v(latest, "liquidity.spread_cn_us", LIQ_SEC), 1, " bp")),
    ]
    # 没取到的项直接不显示（主人 2026-11-25：没数据就别显示，别摆一排 NA）
    lis = "".join(kv(k, val) for k, val in snap if val != NA)

    # ── 接入进度：查库统计，不写死 ──
    items = [("缠论结构", "chanlun"), ("RMT 随机矩阵", "rmt"),
             ("DFA / Hurst", "dfa"), ("趋势 / 偏多", "trend"),
             ("拥挤度", "crowd"),
             ("宏观", "macro"), ("流动性", "liquidity"),
             ("两融 / 杠杆", "margin"), ("期权 IV / 偏度", "option"),
             ("市场宽度", "breadth"), ("北向资金", "watch")]
    cov = _domain_cov(items)
    prows = []
    n_done = 0
    for nm, d, n_def, n_in, latest_d in cov:
        if n_in > 0:
            n_done += 1
            tag = '<span class="ok">✓ %d/%d</span>' % (n_in, n_def)
        elif n_def > 0:
            tag = '<span class="todo">待跑</span>'
        else:
            tag = '<span class="todo">待接入</span>'
        prows.append('<div class="kv"><span class="k">%s <code>%s.*</code></span>'
                     '<span class="v">%s</span></div>' % (nm, d, tag))
    prog = ('<section class="side-card">'
            '<h3>数据接入进度 <em>%d / %d 组</em></h3>'
            '<div class="kvs">%s</div>'
            '<p class="note">✓ 后是「已入库指标数 / 契约已定义数」。'
            '只显示已按契约写入 tech 指标仓的数据，未接入就不显示、'
            '不拿别处的旧值顶替。</p>'
            '</section>' % (n_done, len(cov), "".join(prows)))

    ov = ""
    if st:
        # 快照文案单独拼：路径里可能带 % 之类的字符，不能混进 % 格式串
        note = '活库 <code>%s</code><br>%s' % (
            html.escape(str(st.get("db_path") or "")), _snapshot_note())
        ov = ('<section class="side-card">'
              '<h3>指标仓概览</h3>'
              '<div class="kvs">%s</div>'
              '<p class="note">%s</p>'
              '</section>'
              % ("".join([
                  kv("指标点位数", "%s" % st.get("total_points")),
                  kv("指标数", "%s" % st.get("n_metrics")),
                  kv("证券数", "%s" % st.get("n_securities")),
                  kv("日期范围", "%s ~ %s" % (st.get("date_min") or "—",
                                             st.get("date_max") or "—")),
              ]), note))

    return ('<section class="side-card">'
            '<h3>关键指标快照 <em>%s</em></h3>'
            '<div class="kvs">%s</div>'
            '<p class="note">全部来自 tech 指标仓最新一期。'
            '未接入的项直接不显示，不摆 NA、不拿旧值顶替。</p>'
            '</section>' % (obs or "—", lis)) + prog + ov


# ════════════════════════════════════════════════════════════════
# 主渲染
# ════════════════════════════════════════════════════════════════
CSS = """
*{box-sizing:border-box}
:root{
  --bg:#0b0e14; --card:#121821; --card2:#0f141c; --line:#1f2836;
  --tx:#e6ecf5; --tx2:#8d99ab; --tx3:#6b7889;
  --up:#ff4d5e; --down:#22c55e; --mid:#e0a33e; --blue:#4a9eff;
}
html,body{margin:0;padding:0;background:var(--bg);color:var(--tx);
  font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  font-size:14px;line-height:1.5;-webkit-font-smoothing:antialiased}
a{color:var(--blue);text-decoration:none}
code,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.wrap{max-width:1560px;margin:0 auto;padding:20px 18px 60px}

/* ── 页头 ── */
header.top{display:flex;flex-wrap:wrap;align-items:flex-end;gap:16px;
  padding:18px 22px;margin-bottom:18px;background:linear-gradient(135deg,#141c28,#0d1219);
  border:1px solid var(--line);border-radius:12px}
header.top h1{margin:0;font-size:22px;letter-spacing:.5px;font-weight:650}
header.top h1 small{display:block;font-size:11.5px;color:var(--tx3);
  font-weight:400;letter-spacing:1.5px;margin-top:3px}
.top-meta{margin-left:auto;display:flex;gap:26px;flex-wrap:wrap}
.top-meta div{text-align:right}
.top-meta b{display:block;font-size:19px;font-family:ui-monospace,monospace}
.top-meta span{font-size:11px;color:var(--tx3);letter-spacing:.5px}

/* ── 导航 ── */
nav.jump{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}
nav.jump a{padding:5px 13px;background:var(--card);border:1px solid var(--line);
  border-radius:20px;font-size:12.5px;color:var(--tx2)}
nav.jump a:hover{border-color:var(--blue);color:var(--blue)}

/* ── 主栅格 ── */
.layout{display:grid;grid-template-columns:1fr 336px;gap:16px;align-items:start}
@media(max-width:1240px){.layout{grid-template-columns:1fr}}
#side{position:sticky;top:14px;max-height:calc(100vh - 28px);overflow-y:auto;
  scrollbar-width:thin;scrollbar-color:#26313f transparent}
#side::-webkit-scrollbar{width:5px}
#side::-webkit-scrollbar-thumb{background:#26313f;border-radius:3px}
@media(max-width:1240px){#side{position:static;max-height:none}}
.grid-idx{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,620px),1fr));gap:16px}

/* ── 指数卡片 ── */
.idx-card{background:var(--card);border:1px solid var(--line);border-radius:12px;
  overflow:hidden;scroll-margin-top:16px}
.idx-card>header{display:flex;align-items:center;gap:14px;padding:13px 18px;
  background:linear-gradient(90deg,#161f2c,#121821);border-bottom:1px solid var(--line)}
.idx-card .ttl{display:flex;align-items:baseline;gap:10px}
.idx-card h3{margin:0;font-size:16.5px;font-weight:650}
.idx-card code{font-size:11.5px;color:var(--tx3)}
.idx-card .bds{margin-left:auto;display:flex;gap:7px;flex-wrap:wrap}
.bd{font-size:11.5px;font-weight:500;padding:3px 10px;border-radius:12px;
  border:1px solid var(--line);background:#0e131a;color:var(--tx2)}
.bd.up{border-color:rgba(255,77,94,.4);color:var(--up);background:rgba(255,77,94,.08)}
.bd.down{border-color:rgba(34,197,94,.4);color:var(--down);background:rgba(34,197,94,.08)}
.bd.mid{border-color:rgba(224,163,62,.4);color:var(--mid);background:rgba(224,163,62,.08)}
.bd.na{color:var(--tx3)}

/* 卡片内模块：自动流网格（2026-12-01 响应式）
   旧写法 1fr 1fr + nth-child 边框 + 直子元素 inline-block：模块数为奇数、
   或某模块缺数据不渲染时，最后一块只占半行、边框错位，看着就是个空洞。
   改为 auto-fit + 1px gap 当分隔线：列数随可用宽度自动增减，
   缺掉的模块后面自动前移补位，不留空。 */
.idx-card{display:block;position:relative;--x:0}
.idx-card>.blk,.idx-card>section{display:block}
.idx-body{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));
  gap:1px;background:var(--line)}
.blk{padding:14px 18px;background:var(--card)}
.blk h4{margin:0 0 11px;font-size:13px;font-weight:600;color:var(--tx);
  display:flex;align-items:baseline;gap:8px}
.blk h4 em{font-style:normal;font-size:10.5px;color:var(--tx3);font-weight:400}
/* 暂无指标的私有任务：紧凑任务卡，不铺大块空白 */
.blk.mini{padding:10px 18px}
.blk.mini h4{margin:0 0 3px;font-size:12.5px}
.blk.mini .note{margin:0}

/* 键值对 */
.kvs{display:grid;grid-template-columns:1fr 1fr;gap:5px 14px}
@media(max-width:640px){.kvs{grid-template-columns:1fr}}
.kv{display:flex;justify-content:space-between;align-items:baseline;gap:8px;
  padding:3px 0;border-bottom:1px dotted #1a2230}
.kv .k{font-size:12px;color:var(--tx3);white-space:nowrap}
.kv .v{font-size:12.5px;font-family:ui-monospace,monospace;text-align:right}
.kv .v em{font-style:normal}
.sm{font-size:10.5px;color:var(--tx3)}

/* 评分条 */
.bar-wrap{margin:12px 0 4px}
.bar{position:relative;height:7px;background:#1a2230;border-radius:4px;overflow:hidden}
.bar i{position:absolute;left:0;top:0;height:100%;border-radius:4px}
.bar u{position:absolute;top:-2px;width:1px;height:11px;background:#3a4658}
.bar-lab{font-size:11px;color:var(--tx3);margin-top:5px;text-align:right}

/* 图表 */
.chart{position:relative;margin-top:10px}
.chart svg{width:100%;height:auto;display:block}
.chart .tip{position:absolute;pointer-events:none;opacity:0;transition:opacity .12s;
  background:#0a0e14;border:1px solid var(--line);border-radius:7px;padding:7px 9px;
  font-size:11px;white-space:nowrap;z-index:5;box-shadow:0 6px 18px rgba(0,0,0,.5)}
.chart .tip.on{opacity:1}
.chart .tip .d{color:var(--tx3);margin-bottom:4px;font-family:ui-monospace,monospace}
.chart .tip .r{display:flex;justify-content:space-between;gap:14px;
  font-family:ui-monospace,monospace}
.chart-empty{margin-top:10px;padding:16px;text-align:center;font-size:11.5px;
  color:var(--tx3);background:var(--card2);border:1px dashed #1e2734;border-radius:8px}

/* 状态色 */
.up{color:var(--up)} .down{color:var(--down)} .flat{color:var(--tx2)}
/* 非最新数据：值后红色「历史 YYYY-MM-DD」小标（不是报警，是数据新鲜度提示） */
.stale{color:var(--up);font-style:normal;font-size:10.5px;line-height:1.4;
  margin-left:5px;padding:0 4px;border:1px solid rgba(255,77,94,.45);
  border-radius:3px;background:rgba(255,77,94,.12);white-space:nowrap;
  font-family:ui-monospace,monospace;letter-spacing:.2px}
/* 库无记录、由 csv 兜底适配层回填：值后黄色「兜底 YYYY-MM-DD」（2026-12-01 用户口径） */
.estimated{color:#E6A23C;font-style:normal;font-size:10.5px;line-height:1.4;
  margin-left:5px;padding:0 4px;border:1px solid rgba(230,162,60,.45);
  border-radius:3px;background:rgba(230,162,60,.12);white-space:nowrap;
  font-family:ui-monospace,monospace;letter-spacing:.2px}
/* 迷你趋势线：有 3 期以上历史的指标在值后面挂一条 64×14 的内联折线 */
svg.spark{vertical-align:-2px;margin-left:6px;opacity:.85;overflow:visible}
svg.spark polyline{shape-rendering:geometricPrecision}
/* 顶部数据新鲜度说明条：解释标红含义，避免被当成风险告警 */
.fresh-bar{margin:0 0 14px;padding:9px 14px;background:rgba(255,77,94,.06);
  border:1px solid rgba(255,77,94,.25);border-radius:8px;font-size:12.5px;
  color:var(--tx2);line-height:1.75}
.fresh-bar b{color:var(--tx);font-weight:600}
.fresh-bar .stale{margin:0 2px}
/* #223 数据新鲜度汇总：标红/黄标/NA 计数 + 落后频率分布，只做展示不做判定 */
.fresh-sum{display:flex;flex-wrap:wrap;align-items:center;gap:6px 14px;
  margin:0 0 10px;padding:8px 14px;background:rgba(120,140,170,.06);
  border:1px solid rgba(120,140,170,.22);border-radius:8px;font-size:12.5px;
  color:var(--tx2);line-height:1.7}
.fresh-sum b{color:var(--tx);font-weight:600}
.fresh-sum .fs-title{color:var(--tx);font-weight:600}
.fresh-sum a,.fresh-sum span{text-decoration:none;white-space:nowrap}
.fresh-sum a{border-bottom:1px dotted transparent}
.fresh-sum a:hover{border-bottom-color:currentColor}
.fresh-sum .fs-red{color:#ff6b7a}
.fresh-sum .fs-yellow{color:#e0a33e}
.fresh-sum .fs-na{color:#7c8798}
.fresh-sum .fs-dist{color:var(--tx2)}
.file{color:#e0a33e;font-style:normal;font-size:10.5px;line-height:1.4}
em.file{color:#e0a33e;font-style:normal}
.na{color:#4d5866;font-style:italic}
.tx{color:#c8d2e0}
.kv-long{flex-direction:column;align-items:flex-start;gap:3px}
.kv-long .k{white-space:normal}
.kv-long .v{text-align:left;line-height:1.6;font-family:inherit;font-size:12.5px;
color:#c8d2e0;white-space:normal}
.opt-tab{width:100%;font-size:12.5px}
.opt-tab th{font-weight:500;color:#7c8798;text-align:right;padding:6px 8px;border-bottom:1px solid #232b36;white-space:nowrap}
.opt-tab th:first-child,.opt-tab td.nm{text-align:left}
.opt-tab td{text-align:right;padding:6px 8px;border-bottom:1px solid #1b222b;color:#c8d2e0;white-space:nowrap}
.opt-tab td.nm{color:#e6edf6;font-weight:500}
.opt-tab tbody tr:last-child td{border-bottom:0}
.gex-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,290px),1fr));gap:12px}
.gex-card{background:#101720;border:1px solid #232b36;border-radius:10px;padding:10px 12px}
.gex-card h5{margin:0 0 7px;font-size:13.5px;font-weight:600;color:#e6edf6;
  display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.gex-card h5 code{font-size:11px;color:#7c8798;font-weight:400}
.gex-tab td{padding:4px 6px;font-size:12.5px}
.gex-tab td.nm{color:#8a94a6;font-weight:400;white-space:nowrap}
.gex-trend-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,400px),1fr));gap:12px}
.gex-tc{background:#101720;border:1px solid #232b36;border-radius:10px;padding:10px 12px}
.gex-tc h5{margin:0 0 4px;font-size:13.5px;font-weight:600;color:#e6edf6;
  display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.gex-tc h5 code{font-size:11px;color:#7c8798;font-weight:400}
.gex-ch{margin-top:6px}
.gex-ch-t{font-size:11.5px;color:#8a94a6;margin-bottom:2px}
.gex-ch-t i{font-style:normal;color:#5b6b82;margin-left:6px;font-size:11px}
.gex-ch-t em{font-style:normal;color:#8a7a4a;margin-left:6px;font-size:10.5px}
.gex-chart{height:auto}
.dash{color:#3d4652}
.ok{color:var(--down)} .todo{color:#7a6a3a}
.mid{color:var(--mid)}

/* ── 管理入口与面板 ── */
.adm-btn{position:absolute;top:14px;right:16px;padding:6px 13px;font-size:12px;
  background:rgba(74,158,255,.1);color:var(--blue);border:1px solid rgba(74,158,255,.35);
  border-radius:8px;cursor:pointer;font-family:inherit;letter-spacing:.3px}
.adm-btn:hover{background:rgba(74,158,255,.2)}
header.top{position:relative}
.adm-mask{position:fixed;inset:0;background:rgba(5,8,12,.78);z-index:9000;
  display:none;align-items:center;justify-content:center;padding:20px;
  backdrop-filter:blur(3px)}
.adm-box{width:100%;max-width:440px;max-height:82vh;overflow-y:auto;
  background:var(--card);border:1px solid var(--line);border-radius:14px;
  padding:20px 22px;box-shadow:0 18px 60px rgba(0,0,0,.6)}
.adm-hd{display:flex;align-items:center;margin-bottom:14px}
.adm-hd b{font-size:15px}
.adm-x{margin-left:auto;background:none;border:0;color:var(--tx3);font-size:22px;
  line-height:1;cursor:pointer;padding:0 4px;font-family:inherit}
.adm-x:hover{color:var(--tx)}
.adm-tip{margin:0 0 12px;font-size:12.5px;color:var(--tx2)}
#regPw{width:100%;padding:9px 12px;background:var(--card2);border:1px solid var(--line);
  border-radius:8px;color:var(--tx);font-size:14px;font-family:inherit;
  letter-spacing:3px;outline:none;margin-bottom:8px;box-sizing:border-box}
#regPw:focus{border-color:var(--blue)}
.adm-err{min-height:18px;font-size:12px;color:var(--up);margin:6px 0 4px}
.adm-primary{width:100%;padding:9px;background:rgba(74,158,255,.16);color:var(--blue);
  border:1px solid rgba(74,158,255,.4);border-radius:8px;font-size:13.5px;
  cursor:pointer;font-family:inherit}
.adm-primary:hover{background:rgba(74,158,255,.26)}
.adm-list{display:flex;flex-direction:column;gap:2px;margin:4px 0 14px}
.adm-row{display:flex;align-items:center;gap:9px;padding:8px 10px;border-radius:8px;
  cursor:pointer;font-size:13px}
.adm-row:hover{background:var(--card2)}
.adm-row input{width:15px;height:15px;accent-color:#4a9eff;cursor:pointer;flex:none}
.adm-row b{font-weight:600}
.adm-row span{font-size:11.5px;color:var(--tx3);margin-left:auto;text-align:right}
.adm-row.adm-l2{padding-left:34px;font-size:12.5px}
.adm-row.adm-l2 b{font-weight:400;color:var(--tx2)}
.adm-acts{display:flex;gap:8px;flex-wrap:wrap}
.adm-acts button{flex:1;min-width:88px;padding:8px;background:var(--card2);
  color:var(--tx2);border:1px solid var(--line);border-radius:8px;font-size:12.5px;
  cursor:pointer;font-family:inherit}
.adm-acts button:hover{color:var(--tx);border-color:var(--tx3)}
.adm-acts button.adm-primary{flex:1.4}
.adm-note{margin:14px 0 0;font-size:11.5px;color:var(--tx3);line-height:1.65}
.adm-note code{color:var(--mid)}

/* ── 四大分区 ── */
.sec-head{display:flex;align-items:center;gap:14px;margin:30px 0 4px;
  padding:0 2px;border-bottom:1px solid var(--line);padding-bottom:10px}
.sec-head:first-child{margin-top:0}
.sec-num{font-size:22px;font-weight:800;color:var(--line);letter-spacing:-1px;
  font-variant-numeric:tabular-nums;line-height:1}
.sec-head h2{margin:0;font-size:17px;font-weight:700;letter-spacing:.2px}
.sec-head p{margin:3px 0 0;font-size:12px;color:var(--tx3)}
.sec-obs{margin-left:auto;font-size:12px;color:var(--tx3);
  font-variant-numeric:tabular-nums;white-space:nowrap}
.sec-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,620px),1fr));gap:16px;margin-top:14px}
nav.jump .sub{font-size:12px;padding:3px 10px;background:transparent;
  color:var(--tx3);border-color:transparent}
nav.jump .sub:hover{background:var(--card);color:var(--blue)}
nav.jump .sub::before{content:"· "}
.jump-sep{width:1px;background:var(--line);margin:4px 2px}

/* ── 模块管理表 ── */
.mod-tab{width:100%;border-collapse:collapse;font-size:12.5px}
.mod-tab th{text-align:left;font-weight:600;color:var(--tx3);font-size:11.5px;
  padding:7px 10px;border-bottom:1px solid var(--line);white-space:nowrap}
.mod-tab td{padding:8px 10px;border-bottom:1px solid rgba(31,40,54,.55);
  vertical-align:top}
.mod-tab tr:last-child td{border-bottom:0}
.mod-tab td:first-child code{color:var(--mid);font-size:12px}
.mod-tab td code{font-size:11.5px;color:var(--tx2)}
.note{font-size:11.5px;color:var(--tx3);line-height:1.65;margin:10px 0 0}
details.hl-fold summary{cursor:pointer;font-size:13px;font-weight:600;
color:var(--tx);list-style:none;padding:2px 0}
details.hl-fold summary::-webkit-details-marker{display:none}
details.hl-fold summary::before{content:"▸ ";color:var(--tx3)}
details.hl-fold[open] summary::before{content:"▾ "}
details.hl-fold .mod-tab{margin-top:10px}

/* 侧栏 */
.side-card{background:var(--card);border:1px solid var(--line);border-radius:12px;
  padding:15px 17px;margin-bottom:16px}
.side-card h3{margin:0 0 12px;font-size:14px;font-weight:600;
  display:flex;align-items:baseline;gap:8px}
.side-card h3 em{font-style:normal;font-size:10.5px;color:var(--tx3);font-weight:400}
.side-card .kvs{grid-template-columns:1fr}

footer{margin-top:30px;padding-top:16px;border-top:1px solid var(--line);
  font-size:11.5px;color:var(--tx3);line-height:1.8}
footer code{color:var(--tx2)}
.chart.na-box{display:flex;align-items:center;justify-content:center;min-height:88px;
  color:var(--dim);font-size:12px;border:1px dashed var(--line);border-radius:8px}
table.mod-tab th.nw,table.mod-tab td.nw{white-space:nowrap}
.sm.pair{color:var(--tx3);font-size:11px;letter-spacing:.2px}
table.mod-tab.fut{font-size:12px}
table.mod-tab.fut th{font-size:11px;font-weight:500}
table.mod-tab.fut td{padding:5px 8px;vertical-align:middle}
table.mod-tab.fut td:first-child{white-space:nowrap}
table.mod-tab.fut td:nth-child(2){font-variant-numeric:tabular-nums}
.adm-sec-h{margin:18px 0 8px;font-size:13px;font-weight:650;color:var(--tx2);
  border-top:1px solid var(--line);padding-top:14px}
.adm-sec-h em{font-style:normal;font-weight:400;color:var(--tx3);font-size:11.5px;margin-left:8px}
.adm-spec{margin-top:12px}
.adm-spec summary{cursor:pointer;font-size:12.5px;color:var(--blue);padding:4px 0}
.adm-spec .mod-tab.spec{font-size:11.5px}
.adm-spec .mod-tab.spec td{padding:4px 8px;vertical-align:top}
.adm-spec .mod-tab.spec td:first-child{width:110px;white-space:nowrap}
#regBox .mod-tab.spec{font-size:11.5px}
#regBox button{background:var(--card2);border:1px solid var(--line);color:var(--tx2);
  border-radius:6px;padding:3px 9px;font-size:11.5px;cursor:pointer}
#regBox button:hover{border-color:var(--blue);color:var(--blue)}
/* ══ 告警 / 机会（只展示，不判断）══ */
.alerts{margin:14px 0 18px;border:1px solid var(--line);border-radius:12px;
  background:var(--card);overflow:hidden}
.al-hd{display:flex;align-items:center;gap:16px;padding:10px 16px;
  border-bottom:1px solid var(--line);background:var(--card2);font-size:13px}
.al-hd .t{font-weight:700;letter-spacing:.2px}
.al-hd .t.red{color:var(--up)}
.al-hd .t.green{color:var(--down)}
.al-hd .t.mute{color:var(--tx3);font-weight:600}
.al-hd .date{margin-left:auto;color:var(--tx3);font-size:12px}
.al-list{padding:5px 0;max-height:264px;overflow:auto}
.al-item{display:flex;align-items:baseline;gap:10px;padding:6px 16px;font-size:13px;
  border-left:3px solid transparent}
.al-item.alert{border-left-color:var(--up);background:rgba(255,77,94,.06)}
.al-item.risk{border-left-color:var(--up)}
.al-item.opportunity{border-left-color:var(--down);background:rgba(34,197,94,.05)}
.al-item .lv{font-size:11px;flex:none;padding:1px 6px;border-radius:4px;background:var(--card2);color:var(--tx2)}
.al-item.alert .lv{background:rgba(255,77,94,.18);color:var(--up);font-weight:700}
.al-item.risk .lv{background:rgba(255,77,94,.12);color:var(--up)}
.al-item.opportunity .lv{background:rgba(34,197,94,.15);color:var(--down)}
.al-item .val{font-variant-numeric:tabular-nums;color:var(--tx);flex:none;font-weight:600}
.al-item .note{color:var(--tx3);font-size:12px;flex:1;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap;margin-left:8px}
.al-item .ico{font-size:13px;line-height:1;flex:none}
.al-item.alert .ico{color:var(--up)}
.al-item.opportunity .ico{color:var(--down)}
.al-item .src{color:var(--tx3);font-size:11.5px;flex:none;min-width:132px;
  font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.al-item .ti{color:var(--tx);font-weight:600;flex:none}
.al-item .dt{color:var(--tx2);font-size:12px}
.al-empty{padding:12px 16px;color:var(--tx3);font-size:12.5px}

/* ══ 股债性价比（股票栏专属）══ */
.erp-card{grid-column:1/-1}
.erp-card .idx-body{padding:0}
.erp-card .kvs{grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}

/* ══ 响应式：PC 与安卓手机双端（2026-12-01）══
   宽屏并排、窄屏单列；模块缺数据时后排自动前移，不留空位；
   表格在窄屏内部横向滚动，不把整页撑宽。 */
.layout>*,.grid-idx>*,.sec-grid>*,.idx-body>*{min-width:0}
.blk,.mod-tab,.opt-tab{max-width:100%}

@media(max-width:1100px){
  .wrap{padding:16px 14px 48px}
}

@media(max-width:900px){
  header.top{padding:14px 15px;border-radius:10px}
  header.top h1{font-size:19px}
  .top-meta{margin-left:0;gap:14px 22px;width:100%}
  .adm-btn{position:static;margin-left:auto;align-self:flex-start}
  nav.jump{flex-wrap:nowrap;overflow-x:auto;-webkit-overflow-scrolling:touch;
    scrollbar-width:none;padding-bottom:2px}
  nav.jump::-webkit-scrollbar{display:none}
  nav.jump a{flex:none;padding:7px 14px}
  nav.jump .jump-sep,.jump-sep{display:none}
  .sec-head{flex-wrap:wrap;gap:8px}
  .sec-obs{margin-left:0;white-space:normal}
}

@media(max-width:760px){
  /* 表格自己内部滚，页面不横向溢出 */
  .mod-tab,.opt-tab{display:block;overflow-x:auto;-webkit-overflow-scrolling:touch}
  .mod-tab thead,.mod-tab tbody,.opt-tab thead,.opt-tab tbody{display:table;width:100%}
  .al-item{flex-wrap:wrap;gap:6px}
  .al-item .note{white-space:normal;flex:1 1 100%;margin-left:0}
  .al-item .src{min-width:0;flex:1 1 100%}
  .kv .k{white-space:normal}
  .kv .v{word-break:break-word}
  .fresh-bar{font-size:12px;padding:8px 11px}
  .fresh-sum{font-size:12px;padding:7px 11px;gap:4px 10px}
  .chart .tip{display:none}          /* 触屏没有 hover，浮层只会挡内容 */
  /* 长路径/长代码串不会换行，会把整页撑宽（390 实测被一条 637px 的 code 撑到 664） */
  code,pre,.note,.adm-note{word-break:break-word;overflow-wrap:anywhere}
  html,body{overflow-x:hidden}       /* 兜底：残留 1-2px 内联元素不产生横向拖动 */
}

@media(max-width:480px){
  .wrap{padding:12px 10px 40px}
  .idx-card>header{padding:11px 13px;flex-wrap:wrap;gap:8px}
  .idx-card .bds{margin-left:0;width:100%}
  .idx-card h3{font-size:15.5px}
  .blk{padding:12px 13px}
  .kvs{gap:4px 10px}
  .kv .k{font-size:11.5px}
  .kv .v{font-size:12px}
  .sec-head h2{font-size:15.5px}
  .sec-num{font-size:18px}
  table{font-size:11.5px}
  .stale,.estimated{font-size:10px;margin-left:3px;padding:0 3px}
}

/* 触屏：抬高可点区域 */
@media(hover:none){
  nav.jump a{padding-top:8px;padding-bottom:8px}
  .adm-row{padding-top:11px;padding-bottom:11px}
}

"""

JS_ADMIN = r"""
(function(){
  // 管理口令不内嵌：只在解锁外部模块时由用户输入，发往同源调度器校验，
  // 暂存 sessionStorage，关掉标签页即失效。
  var PW = sessionStorage.getItem("sd_pw") || "";
  var KEY = "sd_vis_v1";
  var btn = document.getElementById("admBtn");
  var mask = document.getElementById("admMask");
  var panel = document.getElementById("admPanel");
  if (!btn || !mask) return;

  function load(){ try { return JSON.parse(localStorage.getItem(KEY) || "{}"); }
                   catch(e){ return {}; } }
  function save(o){ try { localStorage.setItem(KEY, JSON.stringify(o)); } catch(e){} }

  function apply(){
    var o = load();
    var els = document.querySelectorAll("[data-sec]");
    for (var i=0;i<els.length;i++){
      var el = els[i], k = el.getAttribute("data-sec");
      var def = el.getAttribute("data-def") === "0" ? false : true;
      var on = Object.prototype.hasOwnProperty.call(o, k) ? !!o[k] : def;
      el.style.display = on ? "" : "none";
    }
    var ctl = document.querySelectorAll("[data-ctl]");
    for (var j=0;j<ctl.length;j++){
      var c = ctl[j], kk = c.getAttribute("data-ctl");
      var el2 = document.querySelector('[data-sec="'+kk+'"]');
      var d2 = el2 && el2.getAttribute("data-def") === "0" ? false : true;
      c.checked = Object.prototype.hasOwnProperty.call(o, kk) ? !!o[kk] : d2;
    }
  }

  function open(){ mask.style.display = "flex";
    panel.style.display = "block"; apply();
    var rp = document.getElementById("regPw");
    if (!PW && rp){ setTimeout(function(){ rp.focus(); }, 60); } }
  function close(){ mask.style.display = "none"; }

  btn.onclick = open;
  document.getElementById("admClose").onclick = close;
  mask.onclick = function(e){ if (e.target === mask) close(); };

  var acts = panel.querySelectorAll("[data-act]");
  for (var i=0;i<acts.length;i++){
    acts[i].onclick = function(){
      var a = this.getAttribute("data-act");
      if (a === "all"){ var o={}; var e1=document.querySelectorAll("[data-sec]");
        for(var x=0;x<e1.length;x++){ o[e1[x].getAttribute("data-sec")]=true; }
        save(o); apply(); }
      else if (a === "none"){ var o2={}; var e2=document.querySelectorAll("[data-sec]");
        for(var y=0;y<e2.length;y++){ o2[e2[y].getAttribute("data-sec")]=false; }
        save(o2); apply(); }
      else if (a === "reset"){ try{ localStorage.removeItem(KEY); }catch(e){}
        apply(); }
      else if (a === "exit"){ close(); }
    };
  }

  // 勾选联动：改一个就存一个，立即生效
  var ctls = document.querySelectorAll("[data-ctl]");
  for (var ii=0; ii<ctls.length; ii++){
    ctls[ii].addEventListener("change", function(){
      var o = load();
      o[this.getAttribute("data-ctl")] = this.checked;
      save(o); apply();
    });
  }

  // ── 外部模块注册：审批与管理 ──
  var regBox = document.getElementById("regBox");
  function esc(t){ return String(t==null?"":t).replace(/[&<>"]/g, function(c){
    return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]; }); }
  // sched.at 可能是字符串，也可能是数组（一天多个时间点）
  function atTxt(a){
    if (a == null) return "—";
    if (Object.prototype.toString.call(a) === "[object Array]"){
      var xs = []; for (var i=0;i<a.length;i++){ if (a[i]) xs.push(String(a[i])); }
      return xs.length ? xs.join(" / ") : "—";
    }
    return String(a) || "—";
  }

  function renderReg(d){
    var ws = d.workers || [];
    var pend = [], appr = [];
    for (var i=0;i<ws.length;i++){
      if (ws[i].status === "pending") pend.push(ws[i]);
      else if (ws[i].status === "approved") appr.push(ws[i]);
    }
    var h = '<p class="adm-tip">待批准 <b class="'+(pend.length?"mid":"")+'">'+pend.length
          + '</b> · 已批准 <b>'+appr.length+'</b></p>';
    function tab(list, acts){
      if (!list.length) return "";
      var x = '<table class="mod-tab spec"><thead><tr><th>app_id</th><th>model</th>'
            + '<th>大类</th><th>调度</th><th>操作</th></tr></thead><tbody>';
      for (var i=0;i<list.length;i++){
        var w = list[i], b = "";
        for (var j=0;j<acts.length;j++){
          b += '<button data-rv="'+acts[j][0]+'" data-id="'+esc(w.app_id)+'">'
             + acts[j][1] + '</button> ';
        }
        x += '<tr><td><code>'+esc(w.app_id)+'</code></td>'
           + '<td>'+esc(w.title||w.key)+'<br><span class="sm">'+esc(w.key)+'</span></td>'
           + '<td>'+esc(w.tab||"—")+'</td>'
           + '<td>'+esc(atTxt(w.sched&&w.sched.at))+'</td>'
           + '<td class="nw">'+b+'</td></tr>';
      }
      return x + '</tbody></table>';
    }
    h += tab(pend, [["approve","批准"],["reject","拒绝"]]);
    h += tab(appr, [["delete","注销"]]);
    if (!ws.length) h = '<p class="adm-note">还没有外部模块注册。按下面的规范提交即可。</p>';
    regBox.innerHTML = h;
    var bs = regBox.querySelectorAll("[data-rv]");
    for (var k=0;k<bs.length;k++){
      bs[k].onclick = function(){
        var id = this.getAttribute("data-id"), act = this.getAttribute("data-rv");
        var btn = this;
        btn.disabled = true; btn.textContent = "处理中…";
        fetch("/api/worker/"+id+"/"+act, {method:"POST", cache:"no-store",
          headers:{"X-SD-PW":PW,"Content-Type":"application/json"}, body:"{}"})
          .then(function(r){ return r.json(); })
          .then(function(d){
            if (d && d.error){ alert("操作失败：" + d.error); }
            loadReg();
          })
          .catch(function(e){ alert("请求失败：" + e); loadReg(); });
      };
    }
  }

  var regLock = document.getElementById("regLock");
  var regPw = document.getElementById("regPw");
  var regGo = document.getElementById("regGo");

  function regNote(txt){
    if (regBox) regBox.innerHTML = '<p class="adm-note">' + txt + '</p>';
  }

  function loadReg(){
    if (!regBox) return;
    if (!PW){
      regNote("未解锁。在上方输入管理密码后，才能在这里审批外部模块。");
      return;
    }
    fetch("/api/registry", {cache:"no-store", headers:{"X-SD-PW":PW}})
      .then(function(r){
        if (r.status === 401){
          PW = ""; sessionStorage.removeItem("sd_pw");
          throw new Error("auth");
        }
        return r.json();
      })
      .then(function(d){
        if (!d || d.error) throw new Error("x");
        renderReg(d);
        if (regLock) regLock.style.display = "none";
      })
      .catch(function(){
        if (regLock) regLock.style.display = "";
        regNote("当前是静态页，或管理密码不对，读不到调度器。"
          + "审批请打开控制台 <code>http://&lt;主机&gt;:__PORT__/</code>"
          + "（同源才能调 API），静态页只负责展示。");
      });
  }

  if (regGo) regGo.onclick = function(){
    var v = (regPw && regPw.value || "").trim();
    if (!v) return;
    PW = v; sessionStorage.setItem("sd_pw", PW);
    if (regPw) regPw.value = "";
    loadReg();
  };
  if (regPw) regPw.onkeydown = function(e){
    if (e.key === "Enter" && regGo) regGo.click();
  };

  apply();
  loadReg();
})();
"""

JS_CORE = r"""
(function(){
  "use strict";
  var NS="http://www.w3.org/2000/svg";
  function el(tag,attrs){var e=document.createElementNS(NS,tag);
    for(var k in attrs){e.setAttribute(k,attrs[k]);}return e;}
  function fmt(v,dec){if(v===null||v===undefined||isNaN(v))return "—";
    dec=(dec===undefined?2:dec);return Number(v).toFixed(dec);}
  function tickText(v,r){if(Math.abs(v)>=1000)return String(Math.round(v));
    var dec=r>=20?0:r>=3?1:r>=0.15?2:3;return v.toFixed(dec);}

  window.drawChart=function(host,cfg){
    if(!host) return;
    host.innerHTML="";
    var labels=cfg.labels||[];
    var series=(cfg.series||[]).filter(function(s){
      return s.values&&s.values.some(function(v){return v!==null&&v!==undefined;});});
    if(!labels.length||!series.length){host.innerHTML='<p class="note">无数据</p>';return;}
    var W=800,H=cfg.height||170;
    var P={t:12,r:10,b:22,l:44};
    var iw=W-P.l-P.r, ih=H-P.t-P.b;
    var all=[];
    series.forEach(function(s){s.values.forEach(function(v){
      if(v!==null&&v!==undefined&&!isNaN(v))all.push(v);});});
    if(!all.length){host.innerHTML='<p class="note">无数据</p>';return;}
    var lo=Math.min.apply(null,all),hi=Math.max.apply(null,all);
    if(cfg.min!==undefined)lo=Math.min(lo,cfg.min);
    if(cfg.max!==undefined)hi=Math.max(hi,cfg.max);
    if(hi===lo){hi=lo+1;lo=lo-1;}
    if(!(cfg.min!==undefined&&cfg.max!==undefined)){
      var padV=(hi-lo)*0.12;lo-=padV;hi+=padV;
    }
    function X(i){return P.l+(labels.length===1?iw/2:iw*i/(labels.length-1));}
    function Y(v){return P.t+ih*(1-(v-lo)/(hi-lo));}
    var svg=el("svg",{viewBox:"0 0 "+W+" "+H,role:"img","aria-label":cfg.aria||"走势图"});
    for(var t=0;t<=4;t++){
      var val=lo+(hi-lo)*t/4,y=Y(val);
      svg.appendChild(el("line",{x1:P.l,x2:W-P.r,y1:y,y2:y,stroke:"#1a2230","stroke-width":1}));
      var tx=el("text",{x:P.l-6,y:y+3.5,"text-anchor":"end",fill:"#6b7889",
        "font-size":10,"font-family":"ui-monospace,monospace"});
      tx.textContent=cfg.yfmt?cfg.yfmt(val):tickText(val,hi-lo);
      svg.appendChild(tx);
    }
    if(lo<0&&hi>0){
      svg.appendChild(el("line",{x1:P.l,x2:W-P.r,y1:Y(0),y2:Y(0),
        stroke:"#3a4658","stroke-width":1,"stroke-dasharray":"3 3"}));
    }
    // 阈值区间带（2026-12-07：主人要图上看得到报警范围）
    (cfg.bands||[]).forEach(function(b){
      var top=Y(Math.min(b.hi,hi)),bot=Y(Math.max(b.lo,lo));
      if(bot-top>0.5){
        svg.appendChild(el("rect",{x:P.l,y:top,width:iw,height:bot-top,
          fill:b.color,opacity:(b.opacity!==undefined?b.opacity:0.13)}));
      }
    });
    var step=Math.max(1,Math.ceil(labels.length/5));
    for(var i=0;i<labels.length;i+=step){
      var xt=el("text",{x:X(i),y:H-6,"text-anchor":i===0?"start":
        (i>=labels.length-step?"end":"middle"),fill:"#6b7889","font-size":10,
        "font-family":"ui-monospace,monospace"});
      xt.textContent=String(labels[i]).slice(5);
      svg.appendChild(xt);
    }
    series.forEach(function(s){
      var d="",open=false;
      s.values.forEach(function(v,i){
        if(v===null||v===undefined||isNaN(v)){open=false;return;}
        d+=(open?"L":"M")+X(i).toFixed(1)+" "+Y(v).toFixed(1)+" ";open=true;});
      if(d){
        var pa={d:d,fill:"none",stroke:s.color,
          "stroke-width":(s.width||1.7),"stroke-linejoin":"round","stroke-linecap":"round"};
        if(s.dash){pa["stroke-dasharray"]=s.dash;}
        svg.appendChild(el("path",pa));
      }
    });
    // 水平阈值线（报警位）
    (cfg.hlines||[]).forEach(function(h){
      if(h.y===undefined||h.y===null||h.y<lo||h.y>hi)return;
      var hy=Y(h.y);
      svg.appendChild(el("line",{x1:P.l,x2:W-P.r,y1:hy,y2:hy,
        stroke:(h.color||"#e0a33e"),"stroke-width":1,"stroke-dasharray":"4 3",opacity:"0.8"}));
      if(h.label){
        var lt=el("text",{x:W-P.r-2,y:hy-3,"text-anchor":"end",
          fill:(h.color||"#e0a33e"),"font-size":9.5,
          "font-family":"ui-monospace,monospace",opacity:"0.85"});
        lt.textContent=h.label;svg.appendChild(lt);
      }
    });
    var hov=el("g",{opacity:"0"});
    var vline=el("line",{y1:P.t,y2:P.t+ih,stroke:"#5b6b82","stroke-width":1,
      "stroke-dasharray":"3 3"});
    hov.appendChild(vline);
    var dots=series.map(function(s){
      var c=el("circle",{r:3,fill:s.color,stroke:"#0b0e14","stroke-width":1.2});
      if(s.ghost){c.setAttribute("opacity","0");}
      hov.appendChild(c);return c;});
    svg.appendChild(hov);
    var hit=el("rect",{x:P.l,y:P.t,width:iw,height:ih,fill:"transparent",
      style:"cursor:crosshair"});
    svg.appendChild(hit);
    var tip=document.createElement("div");tip.className="tip";
    function move(ev){
      var box=svg.getBoundingClientRect();
      var px=(ev.clientX-box.left)/box.width*W;
      var i=Math.round((px-P.l)/(iw||1)*(labels.length-1));
      i=Math.max(0,Math.min(labels.length-1,i));
      hov.setAttribute("opacity","1");
      vline.setAttribute("x1",X(i));vline.setAttribute("x2",X(i));
      var rows="";
      series.forEach(function(s,j){
        if(s.ghost){return;}
        var v=s.values[i];
        var has=(v!==null&&v!==undefined&&!isNaN(v));
        dots[j].setAttribute("opacity",has?"1":"0");
        if(has){dots[j].setAttribute("cx",X(i));dots[j].setAttribute("cy",Y(v));}
        rows+='<div class="r"><span style="color:'+s.color+'">'+s.name+'</span><span>'+
          (has?(cfg.vfmt?cfg.vfmt(v):fmt(v)):"—")+(cfg.unit||"")+'</span></div>';
      });
      tip.innerHTML='<div class="d">'+labels[i]+'</div>'+rows;
      tip.classList.add("on");
      var bw=box.width,tw=tip.offsetWidth;
      var left=(X(i)/W)*bw+12;
      if(left+tw>bw-8){left=(X(i)/W)*bw-tw-12;}
      tip.style.left=Math.max(0,left)+"px";
      tip.style.top=Math.max(0,(Y(0)/H)*box.height-10)+"px";
    }
    hit.addEventListener("mousemove",move);
    hit.addEventListener("mouseleave",function(){
      hov.setAttribute("opacity","0");tip.classList.remove("on");});
    hit.addEventListener("touchstart",function(e){if(e.touches[0])move(e.touches[0]);},{passive:true});
    hit.addEventListener("touchmove",function(e){if(e.touches[0])move(e.touches[0]);},{passive:true});
    host.appendChild(svg);host.appendChild(tip);
  };
})();
"""



# ════════════════════════════════════════════════════════════════
# 分区渲染：期货 / 宏观 / 流动性 / 模块管理
# ════════════════════════════════════════════════════════════════
# ════════════════════════════════════════════════════════════════
# 告警 / 机会（只展示，判断在各任务侧）
# ════════════════════════════════════════════════════════════════

ALERT_DAYS = 7

# 三档标签：alert 最上（任务侧已发邮件），其次 risk，最后 opportunity
_LEVEL_META = {
    "alert":       ("★", "red",   "严重"),
    "risk":        ("★", "red",   "风险"),
    "opportunity": ("☾", "green", "机会"),
}
_LEVEL_ORDER = ("alert", "risk", "opportunity")


def render_alerts(days: int = ALERT_DAYS) -> str:
    """渲染「严重 / 风险 / 机会」条。

    数据来自 ``metric_points.risk_level`` —— 每个任务写数据时自己打的标签。
    这里**不做任何判断**：不重算阈值、不筛标的、不合并同类项，
    只按标签分色、按等级排序原样展示。

    排序固定为 alert → risk → opportunity（风险永远在最上面）。
    """
    try:
        rows = list_risk_points(days=days, limit=300)
        cnt = count_alerts(days=days)
    except Exception:                                        # noqa: BLE001
        rows, cnt = [], {}

    if not rows:
        return ""            # 没有带标签的结论 → 整块不渲染

    def _row(r: Dict) -> str:
        lv = r.get("risk_level") or "none"
        ico, _cls, lv_cn = _LEVEL_META.get(lv, ("·", "flat", lv))
        key = r.get("metric_key") or ""
        mdef = REGISTRY.get(key)
        nm = html.escape(mdef.name if mdef else key)
        sid = r.get("security_id") or ""
        sid_txt = html.escape(security_name(sid) or sid) if sid else ""
        note = html.escape(str(r.get("risk_note") or ""))
        val = r.get("value_num")
        if val is None:
            vtxt = html.escape(str(r.get("value_text") or ""))
        else:
            unit = (mdef.unit if mdef and mdef.unit else "")
            vtxt = ("%.4g" % val) + (unit if unit and unit != "text" else "")
        head = nm + (" · " + sid_txt if sid_txt else "")
        tail = ('<span class="val">%s</span>' % vtxt) if vtxt else ""
        return ('<div class="al-item %s"><span class="ico">%s</span>'
                '<span class="lv">%s</span>'
                '<span class="ti">%s</span>'
                '%s'
                '<span class="dt">%s</span>'
                '<span class="note">%s</span></div>'
                % (lv, ico, lv_cn, head, tail,
                   html.escape(str(r.get("obs_date") or "")), note))

    ordered = []
    for lv in _LEVEL_ORDER:
        ordered.extend([r for r in rows if (r.get("risk_level") or "") == lv])
    body = "".join(_row(r) for r in ordered)
    if not body:
        body = ('<div class="al-empty">近 %d 天没有任务打出风险或机会标签。'
                '（判断在各任务侧，看板只读标签）</div>' % days)

    today = datetime.now().strftime("%Y-%m-%d")
    n_today = sum(1 for r in rows if r.get("obs_date") == today)

    def _cnt(lv: str) -> str:
        n = cnt.get(lv, 0)
        ico, cls, lv_cn = _LEVEL_META[lv]
        if not n:
            return '<span class="t mute">%s %s 0</span>' % (ico, lv_cn)
        return '<span class="t %s">%s %s %d</span>' % (cls, ico, lv_cn, n)

    return ('<section class="alerts" id="alerts">'
            '<div class="al-hd">%s%s%s<span class="date">共 %d 条 · 今日 %d 条 · 每项只留最新</span></div>'
            '<div class="al-list">%s</div></section>'
            % (_cnt("alert"), _cnt("risk"), _cnt("opportunity"),
               len(rows), n_today, body))

_LIB_NAMES: Optional[Dict[str, str]] = None
_VIRT_SEC = {"", "CN.LIQ", "CN.MARGIN", "RATE.BOARD", "OPT.PCR",
             "OPT.BASIS", "GLOBAL.MACRO", "CN.MACRO", "CN.STOCK",
             "CN.REALESTATE"}


_LIB_SEC_NAMES: Dict[str, str] = {}


def _lib_names() -> Dict[str, str]:
    """(key|sec) -> 中文名；取自各 case/task.json 的 metrics[].name。"""
    global _LIB_NAMES
    if _LIB_NAMES is not None:
        return _LIB_NAMES
    out: Dict[str, str] = {}
    for d in os.listdir(os.path.join(HERE, "case")):
        tp = os.path.join(HERE, "case", d, "task.json")
        if not os.path.isfile(tp):
            continue
        try:
            t = json.load(open(tp, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for it in (t.get("metrics") or []):
            if isinstance(it, dict) and it.get("key") and it.get("name"):
                out["%s|%s" % (it["key"], it.get("sec") or "")] = it["name"]
    _LIB_NAMES = out
    return out


_LIB_FALLBACK = {
    "rate.cds.amzn": "亚马逊 CDS", "rate.cds.googl": "谷歌 CDS",
    "rate.cds.meta": "Meta CDS", "rate.cds.msft": "微软 CDS",
    "rate.cds.nvda": "英伟达 CDS", "rate.cds.orcl": "甲骨文 CDS",
    "rate.cds.alert": "CDS 预警数", "rate.cds.quoted": "CDS 报价家数",
    "rate.cds.asof": "CDS 数据日",
    "rate.us.fedwatch.hike_next": "下次会议加息概率",
    "rate.us.fedwatch.ease_next": "下次会议降息概率",
    "rate.us.fedwatch.hold_next": "下次会议维持不变概率",
    "rate.us.fedwatch.target_mid": "隐含目标利率中值",
    "rate.us.fedwatch.days": "距下次 FOMC 天数",
    "rate.us.fedwatch.meeting": "下次 FOMC 会议日",
    "tech.consensus": "技术共识", "tech.ret_1d": "当日涨跌",
    "tech.ret_5d": "5 日涨跌", "tech.bull_ratio": "看多占比",
    "momentum.score": "动量分", "momentum.rank": "动量排名",
    "momentum.turn": "动量转向",
    "house.alerts.n": "房价告警数", "house.cities.n": "监测城市数",
    "house.threshold": "告警阈值",
    "cot.index": "CFTC 区间位置", "cot.direction": "CFTC 方向",
    "cot.weeks_left": "剩余持有周",
    "opt.basis.pct.IF": "IF 基差率", "opt.basis.pct.IC": "IC 基差率",
    "opt.basis.pct.IM": "IM 基差率",
    "liq.stress_level": "流动性压力档",
    "liq.credit.cn_score": "中国信用压力分",
    "liq.credit.us_score": "美国信用压力分",
    "macro.pmi": "PMI 综合", "macro.pmi.manu": "制造业 PMI",
    "macro.pmi.new_orders": "新订单", "macro.pmi.new_export": "新出口订单",
    "macro.pmi.cons_new_orders": "非制造业新订单",
    "macro.pmi.input_price": "购进价格", "macro.pmi.output_price": "出厂价格",
    "macro.pmi.production": "生产", "macro.pmi.svc_new_orders": "服务业新订单",
    "macro.pmi.max_mom": "PMI 最大动量",
    "macro.pmi.contrib_pct": "PMI 拉动分项贡献（%）",
    "macro.m1": "M1 同比", "macro.opm": "工业企业利润", "macro.ppi": "PPI 同比",
    "macro.rev.yoy": "营收同比", "macro.ar.days": "应收周转天数",
    "macro.inv.days": "库存周转天数", "macro.inv.real": "实际库存",
    "macro.inv.yoy": "库存同比", "macro.tsf_inc": "社融增量",
    "macro.tsf.rmb_loan": "社融·人民币贷款", "macro.tsf.entrust_loan": "社融·委托贷款",
    "macro.tsf.trust_loan": "社融·信托贷款", "macro.tsf.undiscounted": "社融·未贴现票据",
    "macro.tsf.corp_bond": "社融·企业债券", "macro.tsf.equity": "社融·股票融资",
    "inv.cn.g": "中国库存增速", "inv.cn.slope_demand": "中国需求斜率",
    "inv.cn.slope_inv": "中国库存斜率",
    "inv.us.g": "美国库存增速", "inv.us.slope_demand": "美国需求斜率",
    "inv.us.slope_inv": "美国库存斜率",
    "re.tugou_state": "土狗状态机", "re.cycle_stage": "周期阶段",
    "re.consumption": "消费判断", "re.double_kill": "双杀判定",
    "re.neutral_rate": "中性利率", "re.discount_rate": "贴现率",
    "re.kill_spread": "杀估值利差", "re.bj_alert": "北京房价告警",
}

# 2026-12-01：个别库指标光看数值会误读，附一句口径提示（小字挂在数值右侧）。
# macro.pmi.contrib_pct 是其中之一：ΔPMI 极小时比值被单一分项放大到 175%，
# 读成「生产拉动七成」就错了，这里明确只表方向、不表量级。
_LIB_NOTE = {
    "macro.pmi.contrib_pct": "官方权重口径；>100% 表示当月 ΔPMI 过小、"
                             "被单一分项放大，只表主拉动方向、不表量级",
}


def render_lib_section(tab_id: str, title: str, sub: str,
                       latest: Dict, items) -> str:
    """库指标板块：只渲染库里真有值的行，观测日按频率标红。"""
    names = _lib_names()
    rows = []
    for key, sids in items:
        md = REGISTRY.get(key)
        label = ((md.name if md and md.name else "")
                 or _LIB_FALLBACK.get(key)
                 or names.get("%s|" % key) or key)
        dec = int(getattr(md, "dec", 2) or 2)
        unit = getattr(md, "unit", "") or ""
        for sid in sids:
            vv = v(latest, key, sid)
            tt = t(latest, key, sid)
            if vv is None and not tt:
                continue
            # 2026-12-01：有 3 期以上历史的指标挂一条迷你趋势线（内联 SVG，不依赖图表库）
            _sv2 = _series_of(key, sid, {})
            _spk = (" " + spark_svg(_sv2)) if _n_valid(_sv2) >= 3 else ""
            if vv is not None:
                val = num(vv, dec, "" if unit in ("", "text") else unit) + _spk
            else:
                rec = latest.get((key, sid)) or {}
                val = ('<span class="tx">%s</span> %s'
                       % (html.escape(str(tt)),
                          stale_obs_html(key, rec.get("obs_date"), rec.get("quality"))))
            who = "" if sid in _VIRT_SEC else (security_name(sid) or sid)
            lab = html.escape(label) + ((' <span class="sm">%s</span>' % html.escape(who)) if who else "")
            _ln = (_LIB_NOTE.get(key) or "").strip()
            if _ln:
                lab += ' <span class="sm">%s</span>' % html.escape(_ln)
            rows.append(kvh(lab, val))
    if not rows:
        return ""
    return ('<section class="idx-card sec" id="%s">'
            '<header><h3>%s <em>%s</em></h3><div class="obs">库指标</div></header>'
            '<div class="idx-body"><div class="kvs">%s</div>'
            '<p class="note">全部取自 DataHub 指标仓最新观测；日期红标 = 落后该指标频率的容忍窗口。</p>'
            '</div></section>'
            % (tab_id, html.escape(title), html.escape(sub), "".join(rows)))


def render_erp_card(latest: Dict, series: Dict, obs: Optional[str]):
    """股债性价比卡（股票栏专属，按用户要求不放宏观栏）。

    股债利差 = 沪深300 盈利收益率 EY − 10Y 国债收益率 BY。
    值越高 = 股票相对债券越便宜。分位越高 = 当前越偏股票便宜。

    返回 (html, chart_script)；无数据时 chart_script 为空串。
    """
    SID = "000300.SH"
    erp = v(latest, "stock.erp_300", SID)
    ey = v(latest, "stock.ey_300", SID)
    pe = v(latest, "stock.pe_300", SID)
    pct = v(latest, "stock.erp_300_pct", SID)

    head = ('<header><div class="ttl"><h3>股债性价比</h3>'
            '<code>%s</code><span class="sm pair">EY − 10Y国债</span></div>'
            '<div class="bds">%s</div></header>' % (SID, ""))
    if erp is None:
        return "", ""        # 无数据 → 整张卡不渲染

    # 分位分档：越高越偏股票便宜（绿），越低越偏债券贵（红）
    if pct is None:
        zone, zcls = "—", "flat"
    elif pct >= 80:
        zone, zcls = "股票很便宜", "down"
    elif pct >= 60:
        zone, zcls = "偏股票", "down"
    elif pct > 40:
        zone, zcls = "中性", "flat"
    elif pct > 20:
        zone, zcls = "偏债券", "up"
    else:
        zone, zcls = "股票偏贵", "up"

    kvs = []
    kvs.append(kv("股债利差",
                  '<span class="%s">%.2f</span> <span class="sm">pp</span>'
                  % (zcls, erp)))
    kvs.append(kv("盈利收益率 EY", num(ey, 2, "%")))
    kvs.append(kv("沪深300 PE", num(pe, 2, "倍")))
    kvs.append(kv("历史分位",
                  '%s <span class="sm %s">%s</span>'
                  % (num(pct, 1, "%"), zcls, zone)))

    rows = series.get(("stock.erp_300", SID)) or []
    blk = ('<div class="blk"><div class="kvs">%s</div>%s</div>'
           % ("".join(kvs),
              chart_block("t_erp_300", rows)))
    script = chart_payload("t_erp_300", rows, "股债利差", "#e0a33e",
                           unit="pp", dec=2)
    body = '<div class="idx-body">%s</div>' % blk
    return ('<section class="idx-card erp-card" data-sec="erp" data-def="1">'
            '%s%s</section>' % (head, body)), script

def render_etf_fund_card():
    """宽基ETF资金跟踪卡（股票栏）：盘中每轮落库的快照 + 判定 + 数据时间戳。

    数据来自 case/etf_fund_watch/data/etf_fund_watch.db（任务 etf_fund_watch 每轮写入），
    页面只读库、不重算；JS 每 60 秒拉同目录 etf_fund_watch.json 刷新（发布时一并上传）。

    口径：主动净买入 = (外盘−内盘)/(外盘+内盘)×成交额，属二级市场逐笔方向推算；
          份额为交易所 T+1 官方披露；核心池为主力宽基 ETF 人工配置，非官方持仓名单。
    """
    import sqlite3
    db = os.path.join(HERE, "case", "etf_fund_watch", "data", "etf_fund_watch.db")
    json_path = os.path.join(HERE, "etf_fund_watch.json")
    if not os.path.exists(db):
        return ""
    try:
        con = sqlite3.connect(db)
        con.row_factory = sqlite3.Row
        j = con.execute("SELECT * FROM judge ORDER BY ts DESC LIMIT 1").fetchone()
        if j is None:
            con.close()
            return ""
        rows = con.execute("SELECT * FROM snapshot WHERE ts=? ORDER BY amount_yi DESC",
                           (j["ts"],)).fetchall()
        con.close()
    except Exception:                                        # noqa: BLE001
        return ""
    if not rows:
        return ""

    verdict = j["verdict"] or "—"
    vcls = "up" if verdict in ("大概率上班", "有护盘迹象") else \
           ("down" if verdict == "放量方向不对" else "flat")
    ratio_txt = ("%.2f×" % j["core_ratio"]) if j["core_ratio"] is not None else "—"
    kvs = "".join([
        '<div class="kv"><span class="k">今日判定</span><span class="v">'
        '<span id="etf-fund-verdict" class="%s" style="font-weight:600">%s</span></span></div>'
        % (vcls, html.escape(verdict)),
        '<div class="kv"><span class="k">核心池成交额</span>'
        '<span class="v" id="etf-fund-amt">%.2f 亿元</span></div>' % j["core_amount_yi"],
        '<div class="kv"><span class="k">主动净买入</span>'
        '<span class="v" id="etf-fund-act">%s</span></div>'
        % signed(j["core_active_yi"], 2, " 亿元"),
        '<div class="kv"><span class="k">放量倍数</span><span class="v" id="etf-fund-ratio">'
        '%s</span></div>' % ratio_txt,
        '<div class="kv"><span class="k">快照时间</span><span class="v sm">%s</span></div>'
        % html.escape(str(j["ts"])),
        ('<div class="kv"><span class="k">行情来源</span><span class="v sm">%s</span></div>'
         % html.escape(str(j["source"]))) if "source" in j.keys() else "",
    ])
    body_rows = []
    for r in rows:
        body_rows.append(
            "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td>"
            "<td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                html.escape(str(r["name"])), html.escape(str(r["index_name"])),
                num(r["scale_yi"], 1), num(r["amount_yi"], 2),
                signed(r["active_yi"], 2), signed(r["pct"], 2, "%"),
                num(r["share_yi"], 1),
                signed(r["d_share_yi"], 2) if r["d_share_yi"] is not None else NA,
                signed(r["flow_yi"], 2) if r["flow_yi"] is not None else NA,
                ("%.2f×" % r["vol_ratio"]) if r["vol_ratio"] else "—"))
    thead = ("<tr><th>ETF</th><th>跟踪指数</th><th>规模(亿)</th><th>成交额(亿)</th>"
             "<th>主动净买入(亿)</th><th>涨跌</th><th>份额(亿份)</th>"
             "<th>份额变化(亿份)</th><th>净申赎(亿)</th><th>倍数</th></tr>")
    note = ('<p class="note" style="margin:10px 0 0">'
            '主动净买入 = (外盘−内盘)/(外盘+内盘)×成交额，是二级市场逐笔方向推算，'
            '不是资金净流入或申赎；份额 = 交易所官方披露（T+1），申赎市值 ≈ 份额变化 × 现价；'
            '核心池为主要宽基主力 ETF 人工配置，非汇金当前持仓名单；'
            '倍数 = 成交额 ÷ (20 日均额 × 已走交易分钟比例)；所有结论均为量价推测。'
            '数据时间戳 <b>' + html.escape(str(j["ts"])) + '</b>，页面每 60 秒自动对齐最新快照。</p>')
    inner = ('<div class="blk"><div class="kvs">' + kvs + '</div>'
             '<div style="overflow:auto"><table class="mod-tab fut" '
             'style="width:100%;min-width:840px"><thead>' + thead +
             '</thead><tbody id="etf-fund-rows">' + "".join(body_rows) +
             '</tbody></table></div>' + note + '</div>')
    head = ('<header><div class="ttl"><h3>宽基ETF资金跟踪</h3>'
            '<span class="sm pair">成交额 · 主动净买入 · 份额变化</span></div>'
            '<div class="bds"><span>%s</span></div></header>'
            % html.escape(str(j["ts"])))

    js = """
<script>
(function(){
  var box=document.getElementById('etf-fund');
  if(!box) return;
  function f2(x,d){ return (x===null||x===undefined||x==='')?'NA':Number(x).toFixed(d); }
  function sg(x,d){ if(x===null||x===undefined||x==='') return 'NA';
    var n=Number(x), c=n>0?'up':(n<0?'down':'flat');
    return '<span class="'+c+'">'+(n>0?'+':'')+n.toFixed(d)+'</span>'; }
  function esc(s){ return String(s==null?'':s).replace(/[&<>]/g,function(m){
    return {'&':'&amp;','<':'&lt;','>':'&gt;'}[m]; }); }
  function render(d){
    var j=d.judge||{};
    var v=document.getElementById('etf-fund-verdict');
    if(v){ v.textContent=j.verdict||'—';
      v.className=(j.verdict==='大概率上班'||j.verdict==='有护盘迹象')?'up':
                  ((j.verdict==='放量方向不对')?'down':'flat'); }
    var a=document.getElementById('etf-fund-amt');
    if(a) a.textContent=f2(j.core_amount_yi,2)+' 亿元';
    var b=document.getElementById('etf-fund-act');
    if(b) b.innerHTML=sg(j.core_active_yi,2)+' 亿元';
    var c=document.getElementById('etf-fund-ratio');
    if(c) c.textContent=(j.core_ratio===null||j.core_ratio===undefined)?'—':
                        Number(j.core_ratio).toFixed(2)+'×';
    var tb=document.getElementById('etf-fund-rows');
    if(!tb) return;
    var rows=(d.rows||[]).slice().sort(function(x,y){return (y.amount_yi||0)-(x.amount_yi||0);});
    tb.innerHTML=rows.map(function(r){
      return '<tr><td>'+esc(r.name)+'</td><td>'+esc(r.index_name)+'</td><td>'+f2(r.scale_yi,1)+'</td>'
        +'<td>'+f2(r.amount_yi,2)+'</td><td>'+sg(r.active_yi,2)+'</td><td>'+sg(r.pct,2)+'%</td>'
        +'<td>'+f2(r.share_yi,1)+'</td><td>'+sg(r.d_share_yi,2)+'</td><td>'+sg(r.flow_yi,2)+'</td>'
        +'<td>'+(r.vol_ratio?Number(r.vol_ratio).toFixed(2)+'×':'—')+'</td></tr>';
    }).join('');
  }
  function tick(){
    fetch('./etf_fund_watch.json?t='+Date.now(),{cache:'no-store'})
      .then(function(r){ return r.ok?r.json():null; })
      .then(function(d){ if(d&&d.rows&&d.rows.length) render(d); })
      .catch(function(){});
  }
  setInterval(tick, 60000);
  setTimeout(tick, 3000);
})();
</script>"""
    return ('<section class="idx-card erp-card" id="etf-fund" data-sec="etf_fund" data-def="1">'
            + head + '<div class="idx-body">' + inner + '</div>' + js + '</section>')


def section_head(num_txt: str, title: str, sub: str, obs: Optional[str],
                 enabled: bool = True) -> str:
    return ('<div class="sec-head"><span class="sec-num">%s</span>'
            '<div><h2>%s</h2><p>%s</p></div>'
            '<span class="sec-obs">%s</span></div>'
            % (num_txt, html.escape(title), sub, obs or "—"))


def _fpx(v) -> str:
    """期货价格按量级选精度。"""
    if v is None:
        return NA
    a = abs(v)
    if a >= 10000:
        return "%.0f" % v
    if a >= 1000:
        return "%.1f" % v
    return "%.2f" % v


def _fwan(v) -> str:
    if v is None:
        return NA
    return "%.1f万" % (v / 10000.0) if abs(v) >= 10000 else "%.0f" % v


def render_futures_section() -> str:
    """期货板块（只读库）。

    2026-12-01 用户要求：页面数据一律从 DataHub 指标库读，
    不再调用 fut_snapshot() 联网/读本地 JSON 缓存。
    期货相关的库内指标（股指基差率、CFTC 持仓）由 build 的
    「期货 · 库指标」板块统一渲染，这里返回空串。
    """
    return ""

def _case_task_dir(key: str) -> str:
    """按调度器同款顺序定位任务目录：主仓 case/ 在前，CASE_EXTRA_DIRS 追加在后。

    realestate_daily 这类私有任务已迁到 precious-task，不在本仓 case/ 下；
    顺序与 case_registry.task_dirs() 保持一致，避免两边看到的不是同一个任务。
    """
    roots = [os.path.join(HERE, "case")]
    extra = (os.environ.get("CASE_EXTRA_DIRS") or "").replace(";", ":")
    for p in extra.split(":"):
        p = p.strip()
        if p and os.path.isdir(p) and p not in roots:
            roots.append(p)
    for root in roots:
        d = os.path.join(root, key)
        if os.path.isfile(os.path.join(d, "task.json")):
            return d
    return ""


def _re_report_path() -> str:
    """realestate_daily 的 report.md 路径；任务目录找不到时返回空串。"""
    d = _case_task_dir("realestate_daily")
    return os.path.join(d, "out", "report.md") if d else ""


def _re_report_sections() -> Dict[str, List[str]]:
    """把 realestate_daily 的 report.md 按「## 【城市】」切出各城市条目。"""
    path = _re_report_path()
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return {}
    out: Dict[str, List[str]] = {}
    cur = None
    known = dict(RE_CITY_SUBS)
    for raw in lines:
        s = raw.strip()
        if s.startswith("## "):
            name = s[3:].strip()
            cur = None
            if name.startswith("【") and name.endswith("】"):
                name = name[1:-1]
                if name in known:
                    cur = name
                    out.setdefault(cur, [])
            continue
        if cur and s.startswith("- ") and len(s) > 2:
            out[cur].append(s[2:].strip())
    return {k: v for k, v in out.items() if v}


def _re_md_bold(s: str) -> str:
    """行内 **粗体** → <b>，其余按 HTML 转义；未闭合的 ** 原样保留。"""
    parts = html.escape(s).split("**")
    out = []
    for i, p in enumerate(parts):
        if i % 2 == 0:
            out.append(p)
        elif i < len(parts) - 1:
            out.append("<b>%s</b>" % p)
        else:
            out.append("**%s" % p)
    return "".join(out)


def _re_fetch_meta() -> Dict:
    """取 fetch_input.py 落盘的取数元数据（data/fetch_meta.json）。

    只用来判断本期真取了哪些字段（sources.*.ok）；基准日一律从正文的
    行内截止日推，不用 fetched_at。文件缺失不阻断渲染——没跑过自动取数
    的旧部署也得能出页面。
    """
    import json as _json
    task_dir = _case_task_dir("realestate_daily")
    p = os.path.join(task_dir, "data", "fetch_meta.json") if task_dir else ""
    try:
        with open(p, encoding="utf-8") as f:
            meta = _json.load(f)
        return meta if isinstance(meta, dict) else {}
    except (OSError, ValueError):
        return {}


def _re_month_end(y: int, m: int):
    """该月最后一天；月频数据按此对齐，避免年月差把边界日算少一个月。"""
    import calendar as _cal
    import datetime as _dt
    return _dt.date(y, m, _cal.monthrange(y, m)[1])


def _re_add_months(d, n: int):
    """日历月加法（日按月末夹紧），用于「超过 N 个月」的边界判断。"""
    import calendar as _cal
    import datetime as _dt
    y = d.year + (d.month - 1 + n) // 12
    m = (d.month - 1 + n) % 12 + 1
    return _dt.date(y, m, min(d.day, _cal.monthrange(y, m)[1]))


def _re_ref_date(cities: Dict[str, List[str]]):
    """数据基准日：取正文里最新的「截至」日期，不用 fetch_meta.fetched_at。

    抓取日只说明脚本什么时候跑过，数据可能是沿用的旧值；拿它当基准会把
    没取到数的那期也显示成「本期取数」。优先取日频截止日的最大值，没有
    日频时退回最新的月频月末，再没有才用今天，保证页面还能出。
    """
    import datetime as _dt
    import re as _re
    day_dates, mon_dates = [], []
    for items in (cities or {}).values():
        for text in items:
            m = _re.search(r"截至\s*(\d{4})-(\d{2})-(\d{2})", text)
            if m:
                try:
                    day_dates.append(_dt.date(int(m.group(1)), int(m.group(2)),
                                              int(m.group(3))))
                except ValueError:
                    pass
                continue
            m = _re.search(r"截至\s*(\d{4})-(\d{2})(?!\d)", text)
            if m:
                try:
                    mon_dates.append(_re_month_end(int(m.group(1)), int(m.group(2))))
                except ValueError:
                    pass
    if day_dates:
        return max(day_dates)
    if mon_dates:
        return max(mon_dates)
    return _dt.date.today()


_RE_STALE_STYLE = ("font-style:normal;font-size:11px;color:#b03a2e;"
                   "border:1px solid #e6b0aa;border-radius:3px;"
                   "padding:0 5px;margin-left:6px;white-space:nowrap")


def _re_stale(text: str, ref) -> str:
    """按行内「截至 YYYY-MM-DD / YYYY-MM」判断过期，返回标记 HTML。

    日频超 14 天、月频超 2 个月才算过期（月频数据 20 多天前是正常的，
    拿日频阈值套月频会把正常的月度数据全标成过期）。月频按数据月末对齐，
    否则只减年月会在边界日少算一个月；数据日晚于基准日视为异常并显式标出，
    不能当成「新」。没有截止日的行同样标出来——读者无从判断它是什么时候的数。
    「数据基准」是说明行而非数据行，跳过不标。
    """
    import datetime as _dt
    import re as _re
    if text.startswith("数据基准"):
        return ""
    m = _re.search(r"截至\s*(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        try:
            d = _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return ""
        days = (ref - d).days
        if days < 0:
            # 数据日晚于基准日：不是「新」，是日期写错或穿越了，显式标出来
            return '<em style="%s">数据日异常 · 超前 %d 天</em>' % (
                _RE_STALE_STYLE, -days)
        if days <= 14:
            return ""
        return '<em style="%s">未更新 · %d 天前</em>' % (_RE_STALE_STYLE, days)
    m = _re.search(r"截至\s*(\d{4})-(\d{2})(?!\d)", text)
    if m:
        try:
            e = _re_month_end(int(m.group(1)), int(m.group(2)))
        except ValueError:
            return ""
        # 月频按「数据月末 + 2 个月」判过期，比直接减年月少一次边界误差
        if ref > _re_add_months(e, 2):
            # 已过完整月数：基准日当天若是月末就算满月，否则去掉不足一月的零头
            months = (ref.year - e.year) * 12 + (ref.month - e.month)
            if ref < _re_month_end(ref.year, ref.month):
                months -= 1
            return '<em style="%s">未更新 · %d 个月前</em>' % (
                _RE_STALE_STYLE, months)
        return ""
    return '<em style="%s">未标注截止日</em>' % _RE_STALE_STYLE


def _re_chart_png() -> str:
    """四指标合图（datahub `chart-four` 的产物）本地路径；找不到返回空串。

    本仓是纯展示模块：不自己出图、不联网，只按候选路径找现成的 PNG。
    图由 `python -m data_hub.house chart-four` 生成，默认落在 house 域 data 目录
    （`datahub-multi-tier/data_hub/house/data/four_panel.png`，该目录不入库）。
    找不到就不显示这一块，绝不阻断整页构建。
    """
    hd = (os.environ.get("HOUSE_DATA_DIR") or "").strip()
    cands = [
        (os.environ.get("HOUSE_CHART_PNG") or "").strip(),
        os.path.join(hd, "four_panel.png") if hd else "",
        os.path.abspath(os.path.join(HERE, "..", "datahub-multi-tier",
                                     "data_hub", "house", "data", "four_panel.png")),
        os.path.abspath(os.path.join(HERE, "case", "house_watch", "data", "four_panel.png")),
    ]
    for p in cands:
        if p and os.path.isfile(p) and os.path.getsize(p) > 10240:
            return p
    return ""


def _re_chart_html() -> str:
    """四指标图 → 内联 <figure>（base64）。

    为什么内联 base64 而不是写 <img src="xxx.png">：本仓产出的是**单文件** index.html
    （`--out index.html`），一旦引用外部图片，换机部署或直接发文件就会裂图。
    代价是页面变大（图 ~420KB → base64 ~560KB），换来的是「发给别人就能看」。
    """
    p = _re_chart_png()
    if not p:
        return ""
    import base64

    try:
        with open(p, "rb") as f:
            raw = f.read()
    except OSError:
        return ""
    if not raw:
        return ""
    b64 = base64.b64encode(raw).decode("ascii")
    cap = ("① 新房成交面积（统计局 1-N 月累计）　② 新房成交均价（房天下商品住宅成交）　"
           "③ 二手挂牌量（中国房价行情·样本）　④ 二手参考均价（房天下挂牌房源，非成交价）　"
           "⑤ 上海周度成交套数（网签；斜纹＝未满周）　⑥ 北京周度二手挂牌均价（房天下周报）。"
           "柱＝环比%；红圈＝源数据环比跳变≥8%，疑口径/样本变动。")
    # 注意：样式里有 100% 和 ;，不能用 % 格式化（会报 unsupported format character ';'），
    # 一律用字符串拼接。
    return (
        '<figure style="margin:0">'
        '<img alt="京沪楼市：月度四指标 + 周度成交与挂牌" '
        'style="width:100%;height:auto;border:1px solid #e6e6e6;border-radius:6px;display:block" '
        'src="data:image/png;base64,' + b64 + '">'
        '<figcaption style="font-size:12px;color:#666;line-height:1.7;margin:8px 0 0 0">'
        + cap + '</figcaption></figure>')


def render_realestate_section() -> str:
    """地产板块（只读库 re.*）。

    2026-12-01：不再读 case/realestate_daily/out/report.md 之类的文件产物，
    统一由 build 的库内板块用 re.* 渲染（见 render_lib_section 的 realestate 分支）。
    """
    return ""

def load_sections(path: str) -> Dict:
    import json as _json
    try:
        with open(path, encoding="utf-8") as f:
            return _json.load(f)
    except (OSError, ValueError):
        # 读不到 sections.json 就当作「全部板块默认显示」，绝不带任何密码兜底
        return {"sections": []}


def sec_style(enabled: bool) -> str:
    return "" if enabled else ' style="display:none"'


def render_nowcast_block(latest: Dict, compact: bool = False) -> str:
    """美国 Nowcast 区块：宏观 Tab 用全量，利率页用 compact。

    两个页面都读 ``US.NOWCAST`` 同一批指标（DataHub tech nowcast 域），
    不各自落一份数据；这里只做展示，不重算阈值。

    Args:
        latest: ``{(metric_key, security_id): row}``，允许缺键。
        compact: True 只保留 GDPNow / NY Fed / 核心 PCE 三行，给利率页嵌入。

    Returns:
        str: HTML；整块无数据返回空串（不摆 NA）。
    """
    rows = {k: latest.get((k, NOWCAST_SEC)) for k in NOWCAST_KEYS}
    missing = [k for k, r in rows.items() if r is None]
    if missing:
        try:
            fetched = read_latest(missing, [NOWCAST_SEC]) or {}
            for key in missing:
                rec = fetched.get((key, NOWCAST_SEC))
                if rec:
                    rows[key] = rec
        except Exception:                                   # noqa: BLE001
            pass

    def _ok(key):
        r = rows.get(key)
        return r if r and r.get("quality") == "ok" else None

    def _v(key):
        r = _ok(key)
        return r.get("value_num") if r else None

    def _chg(key, dec=2):
        val = _v(key)
        return "" if val is None else " " + signed(val, dec, "pp")

    def _obs_date():
        # 核心 PCE 季折年的观测日是目标季末（可能被夹到今天），不代表模型更新日，
        # 页头用它会把 GDPNow 的 11-18 显示成 11-25，故排除。
        dates = [str(r.get("obs_date") or "") for key, r in rows.items()
                 if r and key != "nowcast.core_pce_qann"]
        dates = [d for d in dates if d]
        return max(dates) if dates else ""

    if _v("nowcast.gdpnow") is None and _v("nowcast.core_pce_yoy") is None \
            and _v("nowcast.nyfed") is None and _v("nowcast.cpi_yoy") is None \
            and _v("nowcast.wei") is None:
        return ""
    if compact and not any(_v(key) is not None for key in
                           ("nowcast.gdpnow", "nowcast.nyfed", "nowcast.core_pce_yoy")):
        # 利率页只放这三行；三行都缺时不占位（否则只能摆一个空标题）
        return ""

    def _row(label, key, dec=2, unit="%", chg_key=None, note=""):
        val = _v(key)
        if val is None:
            return ""
        label_html = html.escape(label)
        if note:
            label_html += ' <span class="sm">%s</span>' % html.escape(note)
        value_html = num(val, dec, unit)
        if chg_key:
            value_html += _chg(chg_key)
        return kvh(label_html, value_html)

    band = ""
    lo, hi = _v("nowcast.nyfed.lb"), _v("nowcast.nyfed.ub")
    if lo is not None and hi is not None:
        band = "（80%% 区间 %.2f–%.2f）" % (lo, hi)

    if compact:
        parts = [
            _row("GDPNow", "nowcast.gdpnow", 2, "%", "nowcast.gdpnow.chg_1w", "周变动"),
            _row("纽约联储 Nowcast", "nowcast.nyfed", 2, "%",
                 "nowcast.nyfed.chg_1w", band or "周变动"),
            _row("核心 PCE 同比", "nowcast.core_pce_yoy", 2, "%",
                 "nowcast.core_pce_yoy.chg_1m", "月变动"),
        ]
        body = "".join(p for p in parts if p)
        if not body:
            return ""
        return ('<div class="blk"><h4>美国 · Nowcast '
                '<span class="sm">（观测日 %s；与宏观 Tab 同源）</span></h4>'
                '<div class="kvs">%s</div>'
                '<p class="note">GDP 类为当前季度环比折年率；完整 GDP / 通胀 nowcast '
                '见「宏观」Tab。</p></div>'
                % (html.escape(_obs_date() or "—"), body))

    parts = [
        _row("GDPNow", "nowcast.gdpnow", 2, "%", "nowcast.gdpnow.chg_1w", "较一周前"),
        _row("纽约联储 Nowcast", "nowcast.nyfed", 2, "%",
             "nowcast.nyfed.chg_1w", band or "较一周前"),
        _row("WEI", "nowcast.wei", 2, "%", "nowcast.wei.chg_1w", "较一周前"),
        _row("核心 PCE 同比", "nowcast.core_pce_yoy", 2, "%",
             "nowcast.core_pce_yoy.chg_1m", "较上月"),
        _row("CPI 同比", "nowcast.cpi_yoy", 2, "%", "nowcast.cpi_yoy.chg_1m", "较上月"),
        _row("核心 CPI 同比", "nowcast.core_cpi_yoy", 2, "%", note="目标月"),
        _row("PCE 同比", "nowcast.pce_yoy", 2, "%", note="目标月"),
        _row("核心 PCE 季折年", "nowcast.core_pce_qann", 2, "%", note="目标季"),
    ]
    body = "".join(p for p in parts if p)
    return ('<div class="blk"><h4>美国 · Nowcast 实时预测</h4>'
            '<div class="kvs">%s</div>'
            '<p class="note">观测日 %s；数据源：亚特兰大 GDPNow / 纽约联储 Staff Nowcast / '
            '达拉斯 WEI / 克利夫兰通胀 nowcast（经 DataHub EDB，'
            '与「流动性 → 利率」同源）。GDP 两套模型只保留当前季度轨迹，'
            '季度切换会重置，跨季度不可直接连成增长曲线。</p></div>'
            % (body, html.escape(_obs_date() or "—")))


def render_macro_section(latest: Dict, series: Dict, obs: Optional[str]) -> str:
    cn = [
        ("M2 同比", "macro.m2_yoy", 1, "%", "宽货币的锚"),
        ("M1-M2 剪刀差", "macro.m1m2_scissor", 1, "pp", "企业活期活化度"),
        ("GDP 同比", "macro.gdp_yoy", 1, "%", "当季不变价"),
        ("CPI 同比", "macro.cpi_yoy", 1, "%", "居民端通胀"),
        ("PPI 同比", "macro.ppi_yoy", 1, "%", "上游盈利周期"),
        ("社融增量", "macro.tsf_inc", 0, "亿", "当月新增"),
        # 2026-12-01 用户口径：「社融存量·信用总水位」源侧停在 2026-04 且值为 NULL，
        # 长期只能标红/标 missing，直接不展示这一格（任务里也不再声明）。
    ]
    gl = [
        ("美元指数 DXY", "macro.dxy", 2, "", "走强压制新兴市场"),
        ("离岸 USD/CNH", "macro.cnh", 4, "", "上行=人民币贬值"),
        ("在岸 USD/CNY", "macro.usdcny", 4, "", "在岸即期"),
    ]
    nc_blk = render_nowcast_block(latest)
    has_cn_gl = any_val(latest, [(k, MACRO_SEC) for _n, k, _d, _u, _x in cn]
                        + [(k, GLOBAL_SEC) for _n, k, _d, _u, _x in gl])
    if not has_cn_gl and not nc_blk:
        return "", []        # 整块无数据 → 不渲染

    # 两块各自判断有没有数：只有 Nowcast 数据时，不能摆一排 NA 的「货币与信用」
    # 和「美元与人民币」（render_macro_section({}, {}, None) 的边界早先就漏了）。
    cn_html = ""
    if any_val(latest, [(k, MACRO_SEC) for _n, k, _d, _u, _x in cn]):
        cn_html = "".join(kvh("%s <span class=\"sm\">%s</span>" % (n, note),
                              num(v(latest, k, MACRO_SEC), d, u))
                          for n, k, d, u, note in cn)
    gl_html = ""
    if any_val(latest, [(k, GLOBAL_SEC) for _n, k, _d, _u, _x in gl]):
        gl_html = "".join(kvh("%s <span class=\"sm\">%s</span>" % (n, note),
                              num(v(latest, k, GLOBAL_SEC), d, u))
                          for n, k, d, u, note in gl)

    charts = [
        ("mc_m2", ("macro.m2_yoy", MACRO_SEC), "M2同比", "#4a9eff", "%", 1),
        ("mc_sc", ("macro.m1m2_scissor", MACRO_SEC), "M1-M2剪刀差", "#e0a33e", "pp", 1),
        ("mc_tsf", ("macro.tsf_inc", MACRO_SEC), "社融增量", "#ff4d5e", "亿", 0),
        ("mc_dxy", ("macro.dxy", GLOBAL_SEC), "美元指数", "#9b7bff", "", 2),
        ("mc_cnh", ("macro.cnh", GLOBAL_SEC), "离岸人民币", "#22c55e", "", 4),
    ]
    ch_html = ""
    _live = []
    for _c in charts:
        _cid, _k, _nm = _c[0], _c[1], _c[2]
        _n = _n_valid(series.get(_k))
        if _n < 3:
            ch_html += ('<div class="blk"><h4>%s</h4>'
                        '<div class="chart na-box">数据点不足（%d 个），暂不绘图</div></div>'
                        % (_nm, _n))
        else:
            ch_html += ('<div class="blk"><h4>%s</h4>'
                        '<div class="chart" id="%s"></div></div>' % (_nm, _cid))
            _live.append(_c)
    charts = _live
    if not has_cn_gl:
        # 只有 Nowcast 数据时，不摆 5 个「数据点不足」的空图块
        ch_html, charts = "", []

    cn_block = ""
    if cn_html:
        cn_block = ('<div class="blk"><h4>货币与信用（全国口径）</h4>'
                    '<div class="kvs">%s</div></div>' % cn_html)
    gl_block = ""
    if gl_html:
        gl_block = ('<div class="blk"><h4>美元与人民币</h4><div class="kvs">%s</div>'
                    '<p class="note">宏观为月/季频，与日频 nowcast 不是同一条时间轴，'
                    '所以数值按各自最新一期显示，日期见指标仓。</p></div>' % gl_html)

    return ('<section class="idx-card sec" id="macro">'
            '<header><h3>宏观与美元环流 <em>M2 · GDP · 社融 · 汇率 · Nowcast</em></h3>'
            '<div class="obs">日 · 月 · 季频</div></header>'
            '<div class="idx-body">'
            '%s%s%s%s</div></section>'
            % (cn_block, gl_block, nc_blk, ch_html)), charts


def render_liquidity_section(latest: Dict, series: Dict, obs: Optional[str]) -> str:
    rate = [
        ("DR001", "liquidity.dr001", 3, "%", "银行间隔夜"),
        ("DR007", "liquidity.dr007", 3, "%", "7天政策观察锚"),
        ("SHIBOR 3M", "liquidity.shibor_3m", 3, "%", "中期资金成本"),
        ("GC001", "liquidity.gc001", 3, "%", "交易所逆回购"),
        ("央行 OMO 净投放", "liquidity.omo_net", 0, "亿", "正=净投放"),
    ]
    spread = [
        ("中国 10Y 国债", "liquidity.cn10y", 3, "%", ""),
        ("中国 2Y 国债", "liquidity.cn2y", 3, "%", ""),
        ("期限利差 10Y-2Y", "liquidity.spread_10y2y", 1, "bp", "走阔=曲线陡化"),
        ("中美利差 10Y", "liquidity.spread_cn_us", 1, "bp", "负=倒挂"),
    ]
    mg = [
        ("两融余额", "margin.rzrqye", 0, "亿", "两市合计"),
        ("融资余额", "margin.rzye", 0, "亿", ""),
        ("融券余额", "margin.rqye", 0, "亿", ""),
        ("维持担保比例", "margin.maint_ratio", 1, "%", "越低越近强平区"),
    ]
    if not any_val(latest, [(k, LIQ_SEC) for _n, k, _d, _u, _x in rate + spread]
                          + [(k, MARGIN_SEC) for _n, k, _d, _u, _x in mg]):
        return "", []        # 整块无数据 → 不渲染

    rate_html = "".join(kvh("%s <span class=\"sm\">%s</span>" % (n, note),
                           num(v(latest, k, LIQ_SEC), d, u))
                        for n, k, d, u, note in rate)
    sp_html = "".join(kvh("%s <span class=\"sm\">%s</span>" % (n, note),
                         num(v(latest, k, LIQ_SEC), d, u))
                      for n, k, d, u, note in spread)
    mg_html = "".join(kvh("%s <span class=\"sm\">%s</span>" % (n, note),
                         num(v(latest, k, MARGIN_SEC), d, u))
                      for n, k, d, u, note in mg)

    # 环流日报告警汇总：报警/警告计数 + 流动性收紧评分 + 首位嫌疑贡献。
    # 阈值全由任务侧 alert_book 判完，这里只转录，不重算、不降级。
    flow_rows = [
        ("环流报警", "flow.alert_count", 0, " 项", "任务侧判定需处置"),
        ("环流警告", "flow.warn_count", 0, " 项", "数据缺失 / 关注项"),
        ("流动性收紧评分", "flow.tighten_score", 1, " /10", "越低越紧"),
    ]
    flow_html = ""
    if any_val(latest, [(k, "") for _n, k, _d, _u, _x in flow_rows]
                          + [("flow.top_contrib", "")]):
        flow_html = "".join(kvh("%s <span class=\"sm\">%s</span>" % (n, note),
                                num(v(latest, k, ""), d, u))
                            for n, k, d, u, note in flow_rows)
        _tn = t(latest, "flow.top_contrib", "") or "—"
        _tv = v(latest, "flow.top_contrib", "")
        flow_html += kvh("首位嫌疑 <span class=\"sm\">流动性收紧主因</span>",
                         "<span>%s %s</span>" % (html.escape(_tn), num(_tv, 0, " 分")))
        flow_html = ('<div class="blk"><h4>环流告警（日报判定）</h4>'
                     '<div class="kvs">%s</div></div>' % flow_html)

    charts = [
        ("lq_dr", ("liquidity.dr001", LIQ_SEC), "DR001", "#4a9eff", "%", 3),
        ("lq_us", ("liquidity.spread_cn_us", LIQ_SEC), "中美10Y利差", "#e0a33e", "bp", 1),
        ("lq_mg", ("margin.rzrqye", MARGIN_SEC), "两融余额", "#ff4d5e", "亿", 0),
    ]
    ch_html = ""
    _live = []
    for _c in charts:
        _cid, _k, _nm = _c[0], _c[1], _c[2]
        _n = _n_valid(series.get(_k))
        if _n < 3:
            ch_html += ('<div class="blk"><h4>%s</h4>'
                        '<div class="chart na-box">数据点不足（%d 个），暂不绘图</div></div>'
                        % (_nm, _n))
        else:
            ch_html += ('<div class="blk"><h4>%s</h4>'
                        '<div class="chart" id="%s"></div></div>' % (_nm, _cid))
            _live.append(_c)
    charts = _live

    return ('<section class="idx-card sec" id="liquidity">'
            '<header><h3>流动性与杠杆 <em>资金价格 · 利差 · 两融</em></h3>'
            '<div class="obs">日频</div></header>'
            '<div class="idx-body">'
            '<div class="blk"><h4>资金价格</h4><div class="kvs">%s</div></div>'
            '<div class="blk"><h4>国债与利差</h4><div class="kvs">%s</div></div>'
            '<div class="blk"><h4>两融与杠杆（两市账户口径）</h4><div class="kvs">%s</div>'
            '<p class="note">两融用 <code>margin_account.db</code> 两市合计口径，'
            '不用只有沪市的 <code>margin_history.db</code>。</p></div>'
            '%s%s</div></section>' % (rate_html, sp_html, mg_html,
                                      flow_html, ch_html)), charts


def render_rate_section(latest: Dict, series: Dict, obs: Optional[str]) -> tuple:
    """利率子页（流动性 → 利率）：FedWatch 概率矩阵 + 中国降准降息预期。

    数据口径见 `case/rate_board/run.py`：美国侧读 DataHub EDB
    `US.FEDWATCH.NEXT.*`（采集器 quikstrike:fedwatch），中国侧读 EDB 的
    1Y-3M 利差与土狗地产日报产物。CDS 已拆成独立私有任务，不在本页展示。
    矩阵走 `case/rate_board/out/fedwatch.json`（EDB 只存标量序列，矩阵单独落盘）。
    """
    RSEC = "RATE.BOARD"

    _cache: Dict = {}

    def _rec(k):
        """先查 latest，再回落指标仓：load_all 只预载固定板块，RATE.BOARD 需按需读。"""
        if k not in _cache:
            r = latest.get((k, RSEC))
            if r is None:
                try:
                    r = (read_latest([k], [RSEC]) or {}).get((k, RSEC))
                except Exception:                              # noqa: BLE001
                    r = None
            _cache[k] = r
        return _cache[k]

    def _v2(k):
        # 最新一期可能是 missing（任务没跑/失败）→ 回退历史最后有值行，标红由 num() 负责
        return v(latest, k, RSEC)

    def _t2(k):
        tt = t(latest, k, RSEC)
        if tt:
            return tt
        return (_hist_last(k, RSEC) or {}).get("value_text")

    def _val(k, dec=1, unit="%"):
        return num(_v2(k), dec, unit)

    def _txt(k):
        return html.escape(_t2(k) or "—")

    nc_blk = render_nowcast_block(latest, compact=True)

    us = [
        ("下次 FOMC 会议", _txt("rate.us.fedwatch.meeting"), "30天联邦基金期货定价"),
        ("距会议", _val("rate.us.fedwatch.days", 0, " 天"), ""),
        ("加息概率", _val("rate.us.fedwatch.hike_next", 1, "%"), "至少加一次"),
        ("不变 / 降息", "%s / %s" % (_val("rate.us.fedwatch.hold_next", 1),
                                    _val("rate.us.fedwatch.ease_next", 1)), ""),
        ("隐含目标中值", _val("rate.us.fedwatch.target_mid", 3, "%"), "区间概率加权"),
        ("有效利率 EFFR", _val("rate.us.effr", 3, "%"), "实际成交口径"),
        ("目标区间", "%s – %s" % (_val("rate.us.target_lower", 2, "%"),
                                  _val("rate.us.target_upper", 2, "%")), ""),
        ("美债 2Y", _val("rate.us.2y", 3, "%"), "近24个月预期锚"),
    ]
    us_html = "".join(kvh("%s <span class=\"sm\">%s</span>" % (n, note), val)
                      for n, val, note in us)

    _LVL = {1: "强", 2: "偏强", 3: "中性", 4: "偏弱", 5: "弱"}

    def _reg(k):
        """利差数值后挂同口径档位标签（等级来自 DataHub 统一判定 spread_regime）。"""
        lv = _v2(k)
        if lv is None:
            return ""
        lab = _LVL.get(int(round(float(lv))))
        return (' <span class="sm">%s</span>' % lab) if lab else ""

    cn = [
        ("国开 1Y-3M", _val("rate.cn.cdb_1y3m", 1, " bp") + _reg("rate.cn.regime_level"),
         "降准降息预期核心"),
        ("存单 1Y-3M", _val("rate.cn.ncd_1y3m", 1, " bp") + _reg("rate.cn.ncd_regime_level"),
         "同口径印证"),
        ("3M 国开-逆回购", _val("rate.cn.cdb3m_policy", 1, " bp") + _reg("rate.cn.cdb3m_regime_level"),
         "短端对政策利率溢价"),
        ("隔夜逆回购利率", _val("rate.cn.omo_policy", 2, "%"), "政策利率"),
        ("存款准备金率", _val("rate.cn.rrr", 2, "%"), "大型机构口径"),
        ("LPR 1Y / 5Y", "%s / %s" % (_val("rate.cn.lpr1y", 2, "%"),
                                     _val("rate.cn.lpr5y", 2, "%")), ""),
        ("降准降息预期", _txt("rate.cn.regime_label"),
         "%s｜国开主口径" % ("5日%s" % num(_v2("rate.cn.regime_chg5"), 1, "bp")
                            if _v2("rate.cn.regime_chg5") is not None else "5日变动 NA")),
        ("土狗中性利率", _val("rate.cn.tugou_neutral", 2, "%"), "潜在增速+CPI"),
        ("贴现率", _val("rate.cn.tugou_discount", 3, "%"), "FFTR+1Y掉期年化"),
        ("按揭-租金利差", _val("rate.cn.tugou_kill_spread", 2, " pp"), "双杀判定"),
        # 2026-12-01 用户口径：「土狗状态机」是文本判定、producer 一直落 NULL，
        # 修不了就不占格子。task.json 声明保持不动（rate_board 是 build_workers=false，
        # 页面不走通用 worker 块），这里只是 render_rate_section 不再出这一格。
    ]
    cn_html = "".join(kvh("%s <span class=\"sm\">%s</span>" % (n, note), val)
                      for n, val, note in cn)

    # 信用 CDS 已拆成独立私有任务（precious-task/case/cds_weekly），本页不展示。

    # 目标区间概率矩阵
    m = {}
    try:
        with open(os.path.join(HERE, "case", "rate_board", "out", "fedwatch.json"),
                  encoding="utf-8") as _f:
            m = json.load(_f) or {}
    except (OSError, ValueError):
        m = {}
    rows = [r for r in (m.get("rows") or [])
            if max(r.get("now") or 0, r.get("d1") or 0,
                   r.get("w1") or 0, r.get("m1") or 0) > 0]
    mat_blk = ""
    if rows:
        tr = "".join(
            "<tr><td>%s%s</td><td>%.1f%%</td><td>%.1f%%</td><td>%.1f%%</td><td>%.1f%%</td></tr>"
            % (r.get("range"), "（当前）" if r.get("current") else "",
               r.get("now") or 0, r.get("d1") or 0, r.get("w1") or 0, r.get("m1") or 0)
            for r in rows)
        mat_blk = ('<div class="blk"><h4>目标区间概率 '
                   '<span class="sm">（%s 会议 · 数据 %s CT）</span></h4>'
                   '<table class="mod-tab"><thead><tr><th>目标区间(bp)</th>'
                   '<th>现在</th><th>1天前</th><th>1周前</th><th>1月前</th></tr></thead>'
                   '<tbody>%s</tbody></table>'
                   '<p class="note">概率为 CME FedWatch 口径（30 天联邦基金期货定价），'
                   '与芝商所工具页同源；Ease/Hold/Hike 三档合计 100%%。</p></div>'
                   % (html.escape(str(m.get("meeting_date") or "—")),
                      html.escape(str(m.get("asof_ct") or "—")), tr))

    charts = []
    ch_html = ""
    for _cid, _k, _nm, _c, _u, _d in (
        ("rt_hike", "rate.us.fedwatch.hike_next", "下次会议加息概率", "#ff4d5e", "%", 1),
        ("rt_cdb", "rate.cn.cdb_1y3m", "国开 1Y-3M 利差", "#4a9eff", "bp", 1),
    ):
        _rows = series.get((_k, RSEC))
        if _rows is None:
            try:
                _rows = read_series(_k, RSEC)
            except Exception:                                  # noqa: BLE001
                _rows = []
        _p = chart_payload(_cid, _rows, _nm, _c, unit=_u, dec=_d)
        if _p:
            ch_html += ('<div class="blk"><h4>%s</h4><div class="chart" id="%s"></div></div>'
                        % (_nm, _cid))
            charts.append((_cid, (_k, RSEC), _nm, _c, _u, _d))

    _any = any(_v2(k) is not None for k in (
        "rate.us.fedwatch.hike_next", "rate.cn.cdb_1y3m", "rate.cn.rrr"))
    if not (_any or rows or nc_blk):
        return "", []

    return ('<section class="idx-card sec" id="liquidity_rate" '
            'data-sec="liquidity_rate" data-def="1">'
            '<header><h3>利率与政策预期 <em>FedWatch · 降准降息预期</em></h3>'
            '<div class="obs">%s</div></header>'
            '<div class="idx-body">'
            '<div class="blk"><h4>美国 · CME FedWatch</h4><div class="kvs">%s</div></div>'
            '%s%s'
            '<div class="blk"><h4>中国 · 政策利率与降准降息预期</h4><div class="kvs">%s</div>'
            '<p class="note">降准降息预期看「1Y − 3M」利差而非 OMO：预期宽松时利差被压平，'
            '压到 20bp 附近通常对应降准/降息落地窗口（口径见 DataHub registry）。</p></div>'
            '%s</div></section>'
            % (html.escape(m.get("fetch_date") or obs or "—"),
               us_html, mat_blk, nc_blk, cn_html, ch_html)), charts


def render_bond_section(latest: Dict, series: Dict, obs: Optional[str]) -> tuple:
    """债券与理财：利率曲线 / 期限结构 / 信用利差 / 理财替代锚。

    数据口径：国债曲线来自中债估值（8 期限），信用债走中债企业债 AAA 与
    同业存单 AAA 曲线，理财用**货币基金 7 日年化**做类理财收益锚 ——
    银行理财不披露日频净值，这里不推算、不冒称理财业绩基准。
    """
    curve = [
        ("国债 3M", "bond.govt_3m", 3, "%", "短端资金面"),
        ("国债 6M", "bond.govt_6m", 3, "%", ""),
        ("国债 1Y", "bond.govt_1y", 3, "%", "期限利差基准"),
        ("国债 3Y", "bond.govt_3y", 3, "%", "信用利差基准"),
        ("国债 5Y", "bond.govt_5y", 3, "%", "配置主力"),
        ("国债 7Y", "bond.govt_7y", 3, "%", ""),
        ("国债 10Y", "bond.govt_10y", 3, "%", "债市定价之锚"),
        ("国债 30Y", "bond.govt_30y", 3, "%", "超长端"),
    ]
    term = [
        ("期限利差 10Y-1Y", "bond.spread_10y1y", 1, "bp", "走阔=曲线变陡"),
        ("期限利差 30Y-10Y", "bond.spread_30y10y", 1, "bp", "超长端溢价"),
    ]
    credit = [
        ("企业债 AAA 3Y", "bond.corp_aaa_3y", 3, "%", "中债估值曲线"),
        ("信用利差 AAA 3Y", "bond.corp_spread_3y", 1, "bp", "走阔=风险溢价上升"),
        ("同业存单 AAA 1Y", "bond.cd_aaa_1y", 3, "%", "银行负债成本"),
        ("存单利差 1Y", "bond.cd_spread_1y", 1, "bp", "边际负债压力"),
    ]
    wealth = [
        ("货基 7 日年化 · 中位数", "bond.mmf_7d_median", 3, "%", "类理财收益锚"),
        ("25 分位", "bond.mmf_7d_p25", 3, "%", "头部货基"),
        ("75 分位", "bond.mmf_7d_p75", 3, "%", "尾部货基"),
        ("存单 − 货基价差", "bond.wealth_gap", 1, "bp", "锁久期的收益补偿"),
    ]

    if not any_val(latest, [(k, BOND_SEC) for _n, k, _d, _u, _x
                            in curve + term + credit + wealth]):
        return "", []        # 整块无数据 → 不渲染

    curve_html = "".join(kvh('%s <span class="sm">%s</span>' % (n, note),
                             num(v(latest, k, BOND_SEC), d, u))
                         for n, k, d, u, note in curve)

    _shp = (g(latest, "bond.curve_shape", BOND_SEC) or {}).get("value_text") or "—"
    _pct = num(v(latest, "bond.govt_10y_pct", BOND_SEC), 1, "%")
    term_html = "".join(kvh('%s <span class="sm">%s</span>' % (n, note),
                            num(v(latest, k, BOND_SEC), d, u))
                        for n, k, d, u, note in term)
    term_html += kvh('曲线形态 <span class="sm">10Y 方向 × 利差方向</span>',
                     '<b>%s</b>' % html.escape(str(_shp)))
    term_html += kvh('10Y 历史分位 <span class="sm">近 500 交易日</span>', _pct)

    credit_html = "".join(kvh('%s <span class="sm">%s</span>' % (n, note),
                              num(v(latest, k, BOND_SEC), d, u))
                          for n, k, d, u, note in credit)
    wealth_html = "".join(kvh('%s <span class="sm">%s</span>' % (n, note),
                              num(v(latest, k, BOND_SEC), d, u))
                          for n, k, d, u, note in wealth)

    charts = [
        ("bd_10y", ("bond.govt_10y", BOND_SEC), "国债 10Y", "#4a9eff", "%", 3),
        ("bd_sp", ("bond.spread_10y1y", BOND_SEC), "期限利差 10Y-1Y", "#e0a33e", "bp", 1),
        ("bd_cs", ("bond.corp_spread_3y", BOND_SEC), "信用利差 AAA 3Y", "#ff4d5e", "bp", 1),
    ]
    ch_html = ""
    _live = []
    for _c in charts:
        _cid, _k, _nm = _c[0], _c[1], _c[2]
        _n = _n_valid(series.get(_k))
        if _n < 3:
            ch_html += ('<div class="blk"><h4>%s</h4>'
                        '<div class="chart na-box">数据点不足（%d 个），暂不绘图</div></div>'
                        % (_nm, _n))
        else:
            ch_html += ('<div class="blk"><h4>%s</h4>'
                        '<div class="chart" id="%s"></div></div>' % (_nm, _cid))
            _live.append(_c)
    charts = _live

    return ('<section class="idx-card sec" id="bond">'
            '<header><h3>债券与理财 <em>利率曲线 · 信用利差 · 类理财收益</em></h3>'
            '<div class="obs">日频</div></header>'
            '<div class="idx-body">'
            '<div class="blk"><h4>国债收益率曲线（中债估值）</h4>'
            '<div class="kvs">%s</div></div>'
            '<div class="blk"><h4>期限结构与形态</h4><div class="kvs">%s</div></div>'
            '<div class="blk"><h4>信用债与信用利差</h4><div class="kvs">%s</div>'
            '<p class="note">信用利差 = 同期限信用债 − 同期限国债。走阔通常对应'
            '信用风险溢价上升、风险偏好下降。</p></div>'
            '<div class="blk"><h4>理财替代锚（货币基金口径）</h4>'
            '<div class="kvs">%s</div>'
            '<p class="note">银行理财不披露日频净值，公开接口没有统一的理财收益率序列。'
            '这里用<b>货币基金 7 日年化</b>做「类理财收益」的可得锚，'
            '只陈述数据本身，<b>不是银行理财业绩基准</b>，两者口径不同不可直接比较。</p></div>'
            '%s</div></section>' % (curve_html, term_html, credit_html,
                                    wealth_html, ch_html)), charts


# ════════════════════════════════════════════════════════════════
# 期权 / 风险 两个 Tab
#
# 主人 2026-11-25：标签除了股票/期货/地产/宏观/流动性，还可以往上扩。
# 这里扩「期权」和「风险」两块，数据全部来自指标仓 option.* / vol.* /
# bottom.* / risk.* / struct.* / style.* / midline.*，
# 页面只读不判断，风险等级一律用指标自带的标签（rbadge）。
# ════════════════════════════════════════════════════════════════

# 期权标的顺序：先股指后 ETF，跟期权任务自己的口径一致
OPT_IDS = ["000300.SH", "000905.SH", "000852.SH", "399006.SZ",
           "000688.SH", "932000.CSI"]

# 波动率曲面状态机的中文名（任务侧给的是 safe/medium/high）
_VOL_ST = {"safe": "安全", "medium": "关注", "high": "风险"}


def _tv(latest: Dict, key: str, sid: str, dec: int = 0, unit: str = "") -> str:
    """有数值就显示数值，纯文本就显示文本，都没有才显示短横。

    评级、状态、建议这类指标只落 text 不落 value_num，
    不能一律当 NA 处理（主人 2026-11-25：没数据才不显示，有文本就得显示）。
    """
    vv = v(latest, key, sid)
    if vv is not None:
        return num(vv, dec, unit)
    tt = t(latest, key, sid)
    if tt:
        return '<span class="tx">%s</span>' % html.escape(str(tt))
    return DASH


def render_option_section(latest: Dict, series: Dict,
                          obs: Optional[str]) -> tuple:
    """期权栏 —— 各标的 IV / 偏度 / PCR，加波动率曲面与顶底判断。"""
    cols = [
        ("平值 IV", "option.atm_iv", 2, "%"),
        ("25D 偏度", "option.iv_skew", 2, ""),
        ("持仓 PCR", "option.pcr_oi", 2, ""),
        ("成交 PCR", "option.pcr_vol", 2, ""),
        ("VIX", "option.vix", 2, ""),
        ("IV 分位", "vol.iv_pctile", 0, "%"),
    ]
    pairs = [(k, s) for s in OPT_IDS for _n, k, _d, _u in cols]
    pairs += [("vol.surface_state", s) for s in OPT_IDS]
    pairs += [("bottom.position", ""), ("bottom.triggered", ""),
              ("bottom.prediction", ""), ("vol.surface_risk_count", "CN.STOCK")]
    if not any_val(latest, pairs):
        return "", []        # 整块无数据 → 不渲染

    # ── 逐指数 GEX 对比（主人 2026-12-07：一个指数一张表，指数和它的 GEX 摆一起）──
    # 背景：原来 6 个标的挤一张宽表，GEX 那几列一半空、横向拉不动；改成每指数一张
    # 小表，表里就是「标的价格 ↔ GEX Flip / 净 GEX / 风险」的对比，谁缺谁不缺一眼看到。
    def _gex_target(sid: str) -> str:
        r = g(latest, "midline.gex_net_yi", sid) or {}
        try:
            meta = json.loads(r.get("meta_json") or "{}")
        except Exception:                                  # noqa: BLE001
            meta = {}
        return str(meta.get("target") or "")

    def _gex_spot(flip, dist):
        """现价 = Flip / (1 + 距Flip%)。

        指标仓没有单独落「标的价格」，但任务侧同时给了 flip_point 和 dist_flip_pct，
        反推出来的现价与 JSON 里的 spot_price 完全一致（4.1278/1.016 = 4.063）。
        """
        if flip is None or dist is None:
            return None
        try:
            val = float(flip) / (1.0 + float(dist) / 100.0)
        except (ZeroDivisionError, TypeError, ValueError):
            return None
        return _StaleNum(val, getattr(flip, "obs", None), "midline.gex_flip",
                         getattr(flip, "quality", None))

    def _gex_card(sid: str) -> str:
        net = v(latest, "midline.gex_net_yi", sid)
        flip = v(latest, "midline.gex_flip", sid)
        dist = v(latest, "midline.gex_dist_flip_pct", sid)
        risk = t(latest, "midline.gex_risk_label", sid)
        spot = _gex_spot(flip, dist)
        tgt = _gex_target(sid)
        iv = v(latest, "midline.atm_iv", sid)
        skew = v(latest, "midline.iv_skew", sid)
        pcr_v = v(latest, "midline.vol_pcr", sid)
        pcr_a = v(latest, "midline.amt_pcr", sid)
        pcr_o = v(latest, "midline.oi_pcr", sid)
        stt = v(latest, "vol.surface_state", sid)
        stt_t = t(latest, "vol.surface_state", sid)
        # 这张卡所有项都空（比如没期权品种的指数）→ 不出卡，别摆一排 NA
        if all(x is None for x in (net, flip, dist, iv, skew, pcr_o, stt, stt_t)):
            return ""

        if flip is not None and dist is not None:
            _d = float(dist)
            side = ('Flip 在现价上方 <b>%.2f%%</b>' % _d) if _d >= 0 else \
                   ('Flip 在现价下方 <b>%.2f%%</b>' % abs(_d))
        else:
            side = DASH
        rows = []

        def _row(label, val_html):
            rows.append('<tr><td class="nm">%s</td><td>%s</td></tr>'
                        % (label, val_html))

        _row("标的价格", (num(spot, 3) if spot is not None else DASH) +
             ((' <span class="tx">%s</span>' % html.escape(tgt)) if tgt else ""))
        _row("GEX Flip", num(flip, 4))
        _row("现价 vs Flip", side)
        _row("Net GEX", signed(net, 2, " 亿") if net is not None else NA)
        _row("GEX 风险", ('<span class="tx">%s</span>' % html.escape(risk))
             if risk else DASH)
        _row("平值 IV", num(iv, 2, "%"))
        _row("25D 偏度", signed(skew, 2) if skew is not None else NA)
        _row("PCR 量/额/持仓", "%s / %s / %s" % (num(pcr_v, 2), num(pcr_a, 2),
                                               num(pcr_o, 2)))
        _lab = _VOL_ST.get(str(stt_t or "").strip().lower(), "")
        if stt is None and not stt_t:
            st = DASH
        else:
            st = '<span class="tx">%s</span>' % html.escape(
                _lab or str(stt_t or stt or ""))
        _row("曲面状态", st)
        return ('<div class="gex-card"><h5>%s <code>%s</code></h5>'
                '<table class="opt-tab gex-tab"><tbody>%s</tbody></table></div>'
                % (html.escape(security_name(sid)), html.escape(sid),
                   "".join(rows)))

    gex_cards = "".join(_gex_card(s) for s in OPT_IDS)

    # ── 逐指数 GEX 趋势（主人 2026-12-07：Flip / GEX 每个指数都要能看趋势）──
    def _gex_trend_card(sid: str) -> str:
        _sk = sid.replace(".", "_")
        _sp = [r for r in (series.get(("midline.gex_spot", sid)) or [])
               if r.get("quality") == "ok" and r.get("value_num") is not None]
        _n_net = _n_valid(series.get(("midline.gex_net_yi", sid)))
        if len(_sp) < 3 and _n_net < 3:
            return ""
        body = ""
        if len(_sp) >= 3:
            body += ('<div class="gex-ch"><div class="gex-ch-t">标的价格 vs GEX Flip'
                     '<i>%d 个交易日</i><em>黄虚线带 = ±%.1f%% 告警区，价格穿进去即触发</em>'
                     '</div><div class="chart gex-chart" id="gexp_%s"></div></div>'
                     % (len(_sp), GEX_FLIP_ALERT, _sk))
        if _n_net >= 3:
            body += ('<div class="gex-ch"><div class="gex-ch-t">Net GEX 净敞口（亿元）'
                     '<i>%d 个交易日</i><em>红区 = 净负 Gamma，波动放大</em></div>'
                     '<div class="chart gex-chart" id="gexn_%s"></div></div>'
                     % (_n_net, _sk))
        return ('<div class="gex-tc"><h5>%s <code>%s</code></h5>%s</div>'
                % (html.escape(security_name(sid)), html.escape(sid), body))

    gex_trend = "".join(_gex_trend_card(s) for s in OPT_IDS)

    # ── 逐指数偏度 / IV 趋势（主人 2026-12-08：偏度也要能看趋势）──
    def _sstat(rows, nd: int = 20):
        """最新值 / 20 日均 / 近 50 日分位——判断偏度是抬升还是回落。"""
        vals = [float(r["value_num"]) for r in (rows or [])
                if r.get("quality") == "ok" and r.get("value_num") is not None]
        if not vals:
            return None
        last = vals[-1]
        ma = sum(vals[-nd:]) / len(vals[-nd:])
        win = vals[-50:]
        pct = 100.0 * sum(1 for x in win if x <= last) / len(win)
        return last, ma, pct

    def _skew_trend_card(sid: str) -> str:
        _sk = sid.replace(".", "_")
        _sr = [r for r in (series.get(("midline.iv_skew", sid)) or [])
               if r.get("quality") == "ok" and r.get("value_num") is not None]
        _ir = [r for r in (series.get(("midline.atm_iv", sid)) or [])
               if r.get("quality") == "ok" and r.get("value_num") is not None]
        if len(_sr) < 3 and len(_ir) < 3:
            return ""
        body = ""
        if len(_sr) >= 3:
            _st = _sstat(_sr)
            body += ('<div class="gex-ch"><div class="gex-ch-t">25D 偏度'
                     '（虚值认沽 IV − 虚值认购 IV）<i>%d 个交易日</i>'
                     '<em>最新 %+.2f pt · 20 日均 %+.2f · 近 50 日分位 %.0f%%</em>'
                     '</div><div class="chart gex-chart" id="skw_%s"></div></div>'
                     % (len(_sr), _st[0], _st[1], _st[2], _sk))
        if len(_ir) >= 3:
            _it = _sstat(_ir)
            body += ('<div class="gex-ch"><div class="gex-ch-t">平值 IV'
                     '<i>%d 个交易日</i><em>最新 %.2f%% · 20 日均 %.2f%%</em></div>'
                     '<div class="chart gex-chart" id="ivt_%s"></div></div>'
                     % (len(_ir), _it[0], _it[1], _sk))
        return ('<div class="gex-tc"><h5>%s <code>%s</code></h5>%s</div>'
                % (html.escape(security_name(sid)), html.escape(sid), body))

    skew_trend = "".join(_skew_trend_card(s) for s in OPT_IDS)

    # ── 波动率曲面汇总（没值的项直接跳过）──
    surf_html = "".join(x for x in (
        _kv_smart("风险标的数", "medium/high 标的个数",
                  latest, "vol.surface_risk_count", "CN.STOCK", 0, " 个"),
        _kv_smart("曲面告警", "", latest, "vol.alert", "", 0, ""),
    ) if x)

    # ── 图表 ──
    # GEX 趋势图（第 7 位 extra 承载第二条线：Flip；主序列是反推的标的价格）
    gex_charts = []
    for _s in OPT_IDS:
        _sk = _s.replace(".", "_")
        _sp = [r for r in (series.get(("midline.gex_spot", _s)) or [])
               if r.get("quality") == "ok" and r.get("value_num") is not None]
        if len(_sp) >= 3:
            _fm = {r["obs_date"]: r["value_num"]
                   for r in (series.get(("midline.gex_flip", _s)) or [])
                   if r.get("quality") == "ok" and r.get("value_num") is not None}
            _fv = [_fm.get(r["obs_date"]) for r in _sp]
            # 告警通道：现价进入 Flip×(1±1.2%) 即触发（与任务侧 FLIP_ALERT_THRESHOLD 一致）
            _ex = [{"name": "GEX Flip", "color": "#e0a33e", "values": _fv}]
            for _r, _cc in ((1.0 + GEX_FLIP_ALERT / 100.0, "#ffd166"),
                            (1.0 - GEX_FLIP_ALERT / 100.0, "#ffd166")):
                _ex.append({"name": "±%.1f%% 告警带" % GEX_FLIP_ALERT, "color": _cc,
                            "values": [(x * _r if x is not None else None) for x in _fv],
                            "dash": "3 3", "width": 1, "ghost": True})
            gex_charts.append((
                "gexp_" + _sk, ("midline.gex_spot", _s),
                "%s 标的价格 vs GEX Flip" % security_name(_s), "#8fb7ff", "", 3,
                _ex, {"height": 210}))
        if _n_valid(series.get(("midline.gex_net_yi", _s))) >= 3:
            gex_charts.append(("gexn_" + _sk, ("midline.gex_net_yi", _s),
                               "%s Net GEX" % security_name(_s), "#5b8def", " 亿", 1,
                               None,
                               {"height": 210,
                                "bands": [{"lo": 0, "hi": 1e12, "color": "#22c55e"},
                                          {"lo": -1e12, "hi": 0, "color": "#ff4d5e"}],
                                "hlines": [{"y": 0, "color": "#8a94a6",
                                            "label": "0 分界 · 下方净负Gamma"}]}))

    # 偏度 / 平值 IV 逐指数趋势（中线口径，5 个指数同一套，替代原来只沪深300 的 op_skew）
    for _s in OPT_IDS:
        _sk2 = _s.replace(".", "_")
        if _n_valid(series.get(("midline.iv_skew", _s))) >= 3:
            gex_charts.append((
                "skw_" + _sk2, ("midline.iv_skew", _s),
                "%s 25D偏度" % security_name(_s), "#e0a33e", " pt", 2, None,
                {"height": 210,
                 "hlines": [{"y": 0, "color": "#8a94a6",
                             "label": "0 · 上方=认沽保护更贵"}]}))
        if _n_valid(series.get(("midline.atm_iv", _s))) >= 3:
            gex_charts.append((
                "ivt_" + _sk2, ("midline.atm_iv", _s),
                "%s 平值IV" % security_name(_s), "#4a9eff", "%", 2, None,
                {"height": 210}))

    charts = gex_charts + [
        ("op_vix", ("option.vix", "000300.SH"), "沪深300 VIX", "#4a9eff", "", 2),
        ("op_pcr", ("option.pcr_oi", "000300.SH"), "沪深300 持仓PCR",
         "#9b7bff", "", 2),
        ("op_pct", ("vol.iv_pctile", "000300.SH"), "沪深300 IV分位",
         "#22c55e", "%", 0),
    ]
    ch_html = ""
    _live = []
    for _c in charts:
        _cid, _k, _nm = _c[0], _c[1], _c[2]
        _n = _n_valid(series.get(_k))
        if _n >= 3:
            ch_html += ('<div class="blk"><h4>%s</h4>'
                        '<div class="chart" id="%s"></div></div>' % (_nm, _cid))
            _live.append(_c)
    charts = _live

    return ('<section class="idx-card sec" id="option">'
            '<header><h3>期权 · 波动率 <em>逐指数 GEX · IV · 偏度 · PCR</em></h3>'
            '<div class="obs">日频</div></header>'
            '<div class="idx-body">'
            '<div class="blk"><h4>逐指数 GEX 对比</h4>'
            '<div class="gex-grid">%s</div>'
            '<p class="note">一张卡=一个指数：上半是它的期权标的价格与 GEX Flip '
            '的位置关系，下半是同一标的的 IV / 偏度 / PCR。'
            '<b>标的价格</b>按 Flip ÷ (1+距Flip%%) 反推，和任务侧 spot_price 一致；'
            '中证1000 是 MO 股指期权、价格单位是指数点，其余是 ETF 价格（元）；'
            '它的 Net GEX 名义额和 ETF 期权不是一个量级，只比方向和距 Flip，别横向比大小。'
            'Net GEX 为正=做市商净多头 Gamma、波动被压制；'
            '现价贴近 Flip（±1.2%% 内）时对冲方向易翻转。'
            'PCR &gt; 1 说明认沽占比高；25D 偏度越大说明虚值认沽越贵。'
            '数据缺失的指数不出卡（上证50 的 50ETF 期权已不在任务标的池，停在 2026-10-13）。'
            '</p></div>'
            '<div class="blk"><h4>GEX 趋势 · 逐指数</h4>'
            '<div class="gex-trend-grid">%s</div>'
            '<p class="note">每条线都是指标仓里的逐日历史，最少一个月：'
            '<b>Net GEX</b> 自 2026-07 起、<b>Flip</b> 自 2026-10-30 起（更早的'
            '任务版本没算 Flip，已从历史 JSON 回灌，能补的都在）。'
            '上图价格线与 Flip 线同一坐标系：价格在 Flip 上方＝做市商净正 Gamma、'
            '波动倾向被压制；跌破 Flip 意味着对冲盘从高抛低吸转成追涨杀跌，'
            '同一根阳线会被放大。下图 Net GEX 转负时，波动放大风险明显上升。'
            '图上的黄虚线带是告警阈值：现价距 Flip 进入 ±%.1f%% 内（任务侧 '
            'FLIP_ALERT_THRESHOLD）就报"做市商对冲方向易翻转"；'
            'Net GEX 图零轴以下为净负 Gamma 区。'
            '各指数期权品种不同（中证1000 是 MO、其余是 ETF 期权），'
            'Net GEX 名义额只看方向和拐点，别横向比大小。</p></div>'
            '<div class="blk"><h4>偏度 · IV 趋势 · 逐指数</h4>'
            '<div class="gex-trend-grid">%s</div>'
            '<p class="note">偏度＝<b>虚值认沽 IV − 虚值认购 IV</b>（25D，单位 IV 百分点）：'
            '数值抬升说明下跌保护变贵、市场在为下跌付溢价；回落到 0 附近说明'
            '两边定价对称、恐慌定价在退。看三件事：'
            '<b>① 方向</b>（是否连续抬升，单日跳动不算）、'
            '<b>② 分位</b>（近 50 日分位 &gt;80%% 属高位，回落才代表风险释放）、'
            '<b>③ 和 IV 的配合</b>（偏度抬升＋IV 抬升＝真恐慌；'
            '偏度抬升但 IV 没动＝只是局部对冲需求）。'
            '上图偏度、下图平值 IV，同一标的同一横轴，直接对着看。'
            '口径统一走中线任务（midline.iv_skew / midline.atm_iv），'
            '5 个指数都是当天数据；中证1000 走 MO 股指期权，偏度数值和 ETF 期权'
            '可比方向、别硬比大小。</p></div>'
            '<div class="blk"><h4>波动率曲面</h4><div class="kvs">%s</div></div>'
            '%s</div></section>' % (gex_cards, gex_trend, GEX_FLIP_ALERT,
                                    skew_trend, surf_html, ch_html)), charts


def render_risk_section(latest: Dict, series: Dict,
                        obs: Optional[str]) -> tuple:
    """风险栏 —— 全 A 风险评分、结构健康、风险释放、风格漂移、中线偏好。"""
    ALLA = "881001.WI"       # 万得全 A：全市场口径
    IDX = "000852.SH"        # 中证1000：多数结构指标落这个标的
    HS3 = "000300.SH"        # 沪深300：风险释放走这个标的

    score = [
        ("全A综合风险分", "risk.score_all_a", ALLA, 1, "", "越高越该谨慎"),
        ("结构风险分", "risk.struct_score", ALLA, 1, "", "结构层面拥挤度"),
        ("量能情绪风险分", "risk.volume_score", ALLA, 1, "", "成交与情绪过热"),
        ("极端风险分", "risk.extreme_score", ALLA, 1, "", "尾部事件概率"),
        ("每日风险综合评分", "risk.daily_composite", "CN.STOCK", 2, "分", "V5.2 日频"),
        ("风险评级", "risk.grade", ALLA, 0, "", "任务自带分级"),
    ]
    health = [
        ("CDI 结构健康度", "risk.cdi", ALLA, 2, "", "越高结构越健康"),
        ("结构因子 AbsFactor", "risk.abs_factor", ALLA, 4, "", "多空力量净额"),
        ("成交额集中度", "risk.concentration", IDX, 1, "%", "中证1000 口径"),
        ("up50 分位", "risk.up50", IDX, 1, "%", "上行空间分位"),
    ]
    release = [
        ("风险释放度", "risk.release_composite", HS3, 1, "分", "越高释放越充分"),
        ("释放 VIX", "risk.release_vix", HS3, 2, "", "沪深300 口径"),
        ("释放 PCR", "risk.release_pcr", HS3, 2, "", "沪深300 口径"),
        ("释放 skew", "risk.release_skew", HS3, 3, "", "沪深300 口径"),
    ]
    style = [
        ("风格漂移 z", "style.drift_z", "", 2, "", "z_opt 越大越偏"),
        ("漂移状态", "style.drift_state", "", 0, "", "任务自己的判定"),
        ("漂移建议", "style.drift_advice", "", 0, "", "任务自己的建议"),
    ]
    mid = [
        ("中线 up50 分位", "midline.up50", IDX, 1, "%", "≥90% 风险 / ≤10% 机会"),
        ("CFC 结构因子", "struct.cfc", ALLA, 4, "", "资金流结构"),
        ("CFC 信号", "struct.cfc_signal", ALLA, 0, "", "任务自己的信号"),
        ("中线 GEX 告警", "midline.gex_alert", "", 0, "", "Flip 只认现价 ±20% 内"),
    ]

    all_groups = score + health + release + style + mid
    if not any_val(latest, [(k, s) for _n, k, s, _d, _u, _x in all_groups]):
        # 数值全空时还要看文本类指标有没有落库
        if not any(t(latest, k, s) for _n, k, s, _d, _u, _x in all_groups):
            return "", []

    def _grp(items) -> str:
        # 没值的项直接跳过，不留 NA/DASH（主人 2026-11-25）
        return "".join(x for x in (
            _kv_smart(n, note, latest, k, s, d, u)
            for n, k, s, d, u, note in items) if x)

    score_html = _grp(score)
    health_html = _grp(health)
    release_html = _grp(release)
    style_html = _grp(style)
    mid_html = _grp(mid)

    # 每日风险综合评分单独画一条进度条，比数字直观
    _dc = v(latest, "risk.daily_composite", "CN.STOCK")
    bar_html = ('<div class="blk"><h4>每日风险综合评分</h4>%s'
                '<p class="note">V5.2 任务自己的综合分，<b>分越高风险越大</b>；'
                '评级与穿越事件见上方告警区。</p></div>'
                % risk_bar(_dc))

    charts = [
        ("rk_all", ("risk.score_all_a", ALLA), "全A综合风险分", "#ff4d5e", "", 1),
        ("rk_cdi", ("risk.cdi", ALLA), "CDI 结构健康度", "#22c55e", "", 2),
        ("rk_rel", ("risk.release_composite", HS3), "风险释放度", "#4a9eff", "", 1),
        ("rk_str", ("risk.struct_score", ALLA), "结构风险分", "#e0a33e", "", 1),
    ]
    ch_html = ""
    _live = []
    for _c in charts:
        _cid, _k, _nm = _c[0], _c[1], _c[2]
        _n = _n_valid(series.get(_k))
        if _n >= 3:
            ch_html += ('<div class="blk"><h4>%s</h4>'
                        '<div class="chart" id="%s"></div></div>' % (_nm, _cid))
            _live.append(_c)
    charts = _live

    def _blk(title: str, body: str, note: str = "") -> str:
        """组内一条值都没有 → 整组连标题一起不渲染（不留空标题）。"""
        if not (body or "").strip():
            return ""
        return ('<div class="blk"><h4>%s</h4><div class="kvs">%s</div>%s</div>'
                % (title, body, ('<p class="note">%s</p>' % note) if note else ""))

    return ('<section class="idx-card sec" id="risk">'
            '<header><h3>风险 · 结构 <em>综合评分 · CDI · 风险释放 · 风格漂移</em></h3>'
            '<div class="obs">日频</div></header>'
            '<div class="idx-body">'
            '<div class="blk"><h4>风险评分</h4><div class="kvs">%s</div>'
            '<p class="note">四类分项都来自任务自己算的分数，'
            '页面只读不重算阈值。</p></div>'
            '%s%s%s%s%s%s</div></section>'
            % (score_html, bar_html,
               _blk("结构健康度", health_html,
                    "CDI 越高说明结构越健康；AbsFactor 是多空力量的净额，"
                    "正值偏多、负值偏空。"),
               _blk("风险释放", release_html,
                    "释放度越高说明这波风险释放得越充分，"
                    "不等于马上见底，要配合结构看。"),
               _blk("风格漂移", style_html),
               _blk("中线偏好与结构因子", mid_html),
               ch_html)), charts


_SPARK: Dict[Tuple[str, str], List[Dict]] = {}


def _series_of(k: str, sc: str, cache: Dict) -> List[Dict]:
    """指标历史序列（按 (key, sec) 缓存，缺失时按需查库）。

    2026-12-01 用户要求「有趋势就填趋势图」：原先只有 chanlun/rmt/dfa/trend 等
    少数 key 预加载了 series，其余指标即使库里有几十期历史也不出图。这里按需兜底。
    """
    ck = (k, sc)
    if ck in _SPARK:
        return _SPARK[ck]
    sv = (cache or {}).get(ck)
    if sv is None:
        try:
            sv = read_series(k, sc) or []
        except Exception:                                    # noqa: BLE001
            sv = []
    _SPARK[ck] = sv
    return sv


def spark_svg(rows: List[Dict], up: str = "#e05a5a", down: str = "#2fa36b") -> str:
    """历史序列 → 64×14 内联 SVG 迷你趋势线（不依赖任何前端图表库）。

    不足 3 个有效点返回空串：两期连不出形状，硬画会误导。
    """
    pts = []
    for r in rows or []:
        v = r.get("value_num")
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if fv != fv:
            continue
        pts.append(fv)
    if len(pts) < 3:
        return ""
    pts = pts[-60:]
    lo, hi = min(pts), max(pts)
    span = (hi - lo) or 1.0
    w, h, pad = 64.0, 14.0, 1.5
    n = len(pts) - 1
    xy = [("%.1f,%.1f" % (pad + i * (w - 2 * pad) / n,
                          h - pad - (p - lo) / span * (h - 2 * pad)))
          for i, p in enumerate(pts)]
    color = up if pts[-1] >= pts[0] else down
    return ('<svg class="spark" width="64" height="14" viewBox="0 0 64 14" '
            'preserveAspectRatio="none" role="img" aria-label="趋势">'
            '<polyline points="%s" fill="none" stroke="%s" stroke-width="1.2" '
            'stroke-linejoin="round" stroke-linecap="round"/></svg>'
            % (" ".join(xy), color))


def _case_chart_figure(w: Dict) -> str:
    """case 任务自带的图 → base64 内联 figure（task.json 的 chart，相对任务 out/）。

    公开页是单文件 index.html：``<img src="xxx.png">`` 换机部署或转发就裂图，
    所以一律内联。chart 未声明、文件不存在或过大时返回空串，卡片保持原样。
    """
    src = (w.get("chart") or "").strip()
    d = w.get("dir")
    if not src or not d:
        return ""
    p = src if os.path.isabs(src) else os.path.join(HERE, d, "out", src)
    try:
        if not os.path.isfile(p) or os.path.getsize(p) > 2_500_000:
            return ""
        with open(p, "rb") as f:
            raw = f.read()
    except OSError:
        return ""
    if not raw:
        return ""
    import base64

    b64 = base64.b64encode(raw).decode("ascii")
    cap = (w.get("chart_caption") or "").strip()
    fig_cap = ('<figcaption style="font-size:12px;color:#666;line-height:1.7;'
               'margin:8px 0 0 0">%s</figcaption>' % html.escape(cap)) if cap else ""
    return ('<figure style="margin:10px 0 0 0">'
            '<img alt="%s" style="width:100%%;height:auto;border:1px solid #e6e6e6;'
            'border-radius:6px;display:block" src="data:image/png;base64,%s">'
            '%s</figure>' % (html.escape(w.get("title") or ""), b64, fig_cap))


def render_registered_model(w: Dict, latest: Dict, series: Dict) -> tuple:
    """把外部注册的 model 渲染成一个大类下的子块。返回 (html, charts)。"""
    key = w.get("key")
    rows, charts = [], []
    groups: Dict[str, list] = {}
    dflt_sec = w.get("sec") or "CN.MACRO"
    for it in (w.get("metrics") or []):
        if isinstance(it, str):
            it = {"key": it, "sec": dflt_sec, "name": it}
        k = it.get("key")
        sc = it.get("sec") or dflt_sec
        nm = it.get("name") or k
        d = latest.get((k, sc)) or {}
        # 最新一行没值 → 回退历史最后一条有值行（quality 会被标成 stale，页面据此标红）
        if d.get("quality") not in _SHOW_QUALITY or d.get("value_num") is None:
            _h = _hist_last(k, sc)
            if _h:
                d = _h
        vnum = d.get("value_num")
        o = d.get("obs_date") or "—"
        unit = it.get("unit") or ""
        dec = int(it.get("dec", 2))
        # 2026-11-27：枚举型指标（如 cot.direction = -1/0/1）光看数字没法读。
        # 指标声明里写 "text": true 时优先渲染 value_text（"做多"/"做空"/"观望"），
        # 拿不到 text 再退回数字，两个都没有就 —。
        _vtxt = (d.get("value_text") or "").strip() if d.get("quality") in _SHOW_QUALITY else ""
        if it.get("text") and _vtxt:
            vs = html.escape(_vtxt) + unit
        elif vnum is None:
            vs = "—"
        else:
            vs = (("%." + str(dec) + "f") % vnum) + unit
        _sv = _series_of(k, sc, series)
        _spark = (" " + spark_svg(_sv)) if _n_valid(_sv) >= 3 else ""
        # 2026-12-01：指标声明可带 note —— 口径陷阱提示，按小字挂在数值右侧。
        # 典型场景：macro.pmi.contrib_pct 在 ΔPMI 极小时比值被单分项放大，
        # 光看 175% 会被读成「生产拉动七成」，实际只表明方向不表明量级。
        _note = (it.get("note") or "").strip()
        _row = kv(nm, '<b>%s</b>%s %s%s' % (
            vs, _spark, stale_obs_html(k, o, d.get("quality")),
            (' <span class="sm">%s</span>' % html.escape(_note)) if _note else ""))
        rows.append(_row)
        # 主子项（2026-11-28）：指标声明带 group 时按组出多个子块（h4=组名），
        # 不带 group 的任务仍是原来那一块，行为不变。
        groups.setdefault(it.get("group") or "", []).append(_row)
        sv = _sv
        if sv and _n_valid(sv) >= 3:
            cid = "rw_%s_%d" % (key, len(charts))
            # series 的 key 是 (metric_key, security_id) 元组，不是单个指标名
            charts.append((cid, (k, sc), nm, it.get("color") or "#4a9eff", unit, dec))
    ch_html = "".join(
        '<div class="blk"><h4>%s</h4><div class="chart" id="%s"></div></div>' % (nm, cid)
        for cid, _k, nm, _c, _u, _d in charts)
    badge = ""
    is_case = (w.get("source") == "case"
               or str(w.get("app_id") or "").startswith("case:"))
    if is_case:
        meta_txt = "case 任务 %s" % html.escape(str(key))
        if w.get("visibility") == "private":
            # 私有页（build_private.py）才需要标记；公开页整页都是 public，不加徽标、保持原样
            badge = '<span class="tag">私有</span> '
    else:
        meta_txt = "注册 Worker %s" % html.escape(str(w.get("app_id") or ""))
    meta = ('%s<span class="sm">%s · %s</span>'
            % (badge, meta_txt, html.escape(_sched_txt(w.get("sched")))))
    note = html.escape(w.get("desc") or "")
    fig = _case_chart_figure(w)
    if not rows:
        # 暂无指标（多为私有任务首跑前）：出紧凑任务卡，不铺大块空白；
        # 若任务声明了 chart，图照出，避免「有图却被当空卡丢掉」。
        if not fig:
            return ('<div class="blk mini"><h4>%s %s</h4>'
                    '<p class="note">%s <span class="sm">· 暂无指标，跑一次由 publish 回填后自动出数值</span></p>'
                    '</div>' % (html.escape(w.get("title") or key), meta, note)), []
        return ('<div class="blk"><h4>%s %s</h4><p class="note">%s</p>%s</div>'
                % (html.escape(w.get("title") or key), meta, note, fig)), []
    if [g for g in groups if g]:
        head = ('<div class="blk"><h4>%s %s</h4><p class="note">%s</p></div>'
                % (html.escape(w.get("title") or key), meta, note))
        for gname in groups:
            head += ('<div class="blk"><h4>%s</h4><div class="kvs">%s</div></div>'
                     % (html.escape(gname or "指标"), "".join(groups[gname])))
    else:
        head = ('<div class="blk"><h4>%s %s</h4>'
                '<p class="note">%s</p><div class="kvs">%s</div></div>'
                % (html.escape(w.get("title") or key), meta, note, "".join(rows)))
    if fig:
        head += '<div class="blk">%s</div>' % fig
    return head + ch_html, charts


def _at_txt(v) -> str:
    """sched.at 的展示：字符串照旧，数组用 " / " 连接（07:50 / 19:55）。"""
    if isinstance(v, (list, tuple)):
        xs = [str(x).strip() for x in v if str(x or "").strip()]
        return " / ".join(xs) if xs else "—"
    return str(v or "").strip() or "—"


def _sched_txt(sched: Optional[Dict]) -> str:
    """{"at":"21:00","weekdays":[1..5]} → 工作日 21:00；monthly 用 days。

    at 为数组（一天多个时间点）时显示成 "工作日 07:50 / 19:55"。
    """
    if not sched:
        return "—"
    at = _at_txt(sched.get("at"))
    if sched.get("mode") == "monthly":
        days = sorted(int(x) for x in (sched.get("days") or []) if str(x).isdigit())
        return "每月 %s 日 %s" % ("/".join(str(x) for x in days) or "?", at)
    wd = sorted(int(x) for x in (sched.get("weekdays") or []) if str(x).isdigit())
    if not wd or len(wd) == 7:
        d = "每天"
    elif wd == [1, 2, 3, 4, 5]:
        d = "工作日"
    elif wd == [6, 7]:
        d = "周末"
    else:
        d = "周" + "".join("一二三四五六日"[x - 1] for x in wd if 1 <= x <= 7)
    return "%s %s" % (d, at)


def _load_workers(only_approved: bool = True) -> list:
    """读外部注册的 Worker（registry.json）。"""
    import json as _json
    fp = os.path.join(HERE, "registry.json")
    try:
        with open(fp, encoding="utf-8") as f:
            d = _json.load(f)
    except (OSError, ValueError):
        return []
    ws = d.get("workers") or []
    if only_approved:
        ws = [w for w in ws if w.get("status") == "approved"]
    return ws


def _case_workers() -> list:
    """case/*/task.json 的任务（dumate 分支）：metrics 回填后当 worker 渲染。"""
    lib = os.path.join(HERE, "case", "_lib")
    try:
        if lib not in sys.path:
            sys.path.insert(0, lib)
        import case_registry
        return case_registry.as_workers(os.path.join(HERE, "case"))
    except Exception:                                         # noqa: BLE001
        return []


def _case_modules() -> list:
    """case 任务清单（含 metrics 还没回填的），用于模块管理页。

    配置错误的也留着（标「配置错误」、不算启用），别让它在页面上悄悄消失。
    """
    lib = os.path.join(HERE, "case", "_lib")
    try:
        if lib not in sys.path:
            sys.path.insert(0, lib)
        import case_registry
        mods = []
        for m in case_registry.as_modules(os.path.join(HERE, "case")):
            if m.get("visibility") == "private":
                continue                  # 私有任务在 private.html 里看，不混进公开页
            errs = m.get("_errors") or []
            if errs and m.get("_enabled_declared", True):
                # 同 scheduler/manager：enabled=false 的任务不展示「配置错误」。
                m = dict(m)
                m["enabled"] = False
                m["_config_error"] = "；".join(errs)
            mods.append(m)
        return mods
    except Exception:                                         # noqa: BLE001
        return []


def _all_modules(cfg: Dict) -> list:
    """内置 + 已批准的注册 Worker + case 任务，key 唯一，内置优先。"""
    mods, seen = [], set()
    for m in (cfg.get("modules") or []):
        if m.get("key") and m["key"] not in seen:
            m = dict(m)
            m["source"] = "builtin"
            mods.append(m)
            seen.add(m["key"])
    for w in _load_workers(True):
        k = w.get("key")
        if k and k not in seen:
            w = dict(w)
            w["source"] = "registered"
            mods.append(w)
            seen.add(k)
    for w in _case_modules():
        k = w.get("key")
        if k and k not in seen:
            w = dict(w)
            w["source"] = "case"
            w["metrics"] = w.get("metrics") or []
            mods.append(w)
            seen.add(k)
    return mods


def render_health_section() -> str:
    """任务健康块 —— 读 task_health 表，连败排前、正常折叠。

    只读不判断：不在这层算任何阈值（fails >= THRESHOLD 是 health.py 发邮件的口径），
    这里只展示计数。task_health 空 → 整块不渲染（没数据不显示）。
    """
    # 分色阈值跟着 health.py 走，不硬编码：health 的 THRESHOLD 改成几，
    # 看板这边就同步变成几，避免「邮件已发、看板还是橙」的两边不一致。
    # 注意：import data_hub.tech.health 首次会拖进 collectors.misc →
    # option_metrics_history（顶层 _migrate_legacy_cache_once 扫 FUSE），
    # 冷启动实测 19~34s、二次命中 0s。build.py 顶层 from data_hub.tech 已付
    # 这笔，这里命中 sys.modules；若在长驻进程用 health，先预热一次，别在 tick 里首次 import。
    try:
        from data_hub.tech.health import THRESHOLD
    except Exception:                                         # noqa: BLE001
        THRESHOLD = 5
    try:
        from data_hub.tech import store as _store
        conn = _store.connect()
    except Exception:                                         # noqa: BLE001
        return ""
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT task_key, fails, first_fail_at, last_fail_at, last_ok_at, "
            "last_error, last_alert_at FROM task_health "
            "ORDER BY fails DESC, last_fail_at DESC").fetchall()]
    except Exception:                                         # noqa: BLE001
        rows = []
    finally:
        try:
            conn.close()
        except Exception:                                     # noqa: BLE001
            pass

    if not rows:
        return ""

    failing = [r for r in rows if int(r.get("fails") or 0) > 0]
    healthy = [r for r in rows if int(r.get("fails") or 0) <= 0]

    def _row(r):
        key = str(r.get("task_key") or "—")
        fails = int(r.get("fails") or 0)
        cls = "up" if fails >= THRESHOLD else ("mid" if fails > 0 else "down")
        err = str(r.get("last_error") or "")
        err_cell = ('<span class="sm" title="%s">%s</span>'
                    % (html.escape(err),
                       html.escape(err[:60] + ("…" if len(err) > 60 else "")))) \
            if err else '<span class="sm">—</span>'
        return ('<tr><td class="nw"><code>%s</code></td>'
                '<td class="nw"><b class="bd %s">%d</b></td>'
                '<td class="nw sm">%s</td>'
                '<td class="nw sm">%s</td>'
                '<td>%s</td></tr>'
                % (html.escape(key), cls, fails,
                   html.escape(str(r.get("last_fail_at") or "—")),
                   html.escape(str(r.get("last_ok_at") or "—")), err_cell))

    thead = ('<tr><th class="nw">任务</th><th class="nw">连败</th>'
             '<th class="nw">最后失败</th><th class="nw">最后成功</th>'
             '<th>最近错误</th></tr>')

    fail_html = ""
    if failing:
        fail_html = ('<div class="blk"><h4>连败中 '
                     '<em>fails &gt; 0 · 连续 %d 次才发邮件</em></h4>'
                     '<table class="mod-tab"><thead>%s</thead>'
                     '<tbody>%s</tbody></table></div>'
                     % (THRESHOLD, thead, "".join(_row(r) for r in failing)))

    ok_html = ""
    if healthy:
        ok_html = ('<details class="blk hl-fold"><summary>正常任务 '
                   '<span class="sm">%d 个 · 已清零 · 点击展开</span></summary>'
                   '<table class="mod-tab"><thead>%s</thead>'
                   '<tbody>%s</tbody></table></details>'
                   % (len(healthy), thead, "".join(_row(r) for r in healthy)))

    return ('<section class="idx-card sec" id="health">'
            '<header><h3>任务健康 <em>连续失败计数 · 成功清零</em></h3>'
            '<div class="obs">%d 条 · %d 连败中</div></header>'
            '<div class="idx-body">%s%s'
            '<div class="blk" style="grid-column:1/-1"><p class="note">计数由任务侧 '
            '<code>data_hub.tech.health</code> 在每次跑任务时顺带记录，'
            '看板只读展示、不重算阈值：连续 %d 次失败发一封邮件，'
            '成功一次立刻清零。这里不建任何巡检 crontab。</p></div>'
            '</div></section>'
            # 实参顺序必须和占位符顺序一一对应：%d(条) %d(连败) %s%s ... %d(阈值)。
            # THRESHOLD 是给末尾那个 %d 的，不能提到最前面 —— 提到最前面就整体错位
            # 一位，末尾 %d 收到 ok_html（str）直接 TypeError，整站构建失败。
            % (len(rows), len(failing), fail_html, ok_html, THRESHOLD))


def render_modules_panel(cfg_path: str, st: Optional[Dict]) -> str:
    """模块管理 —— 大类 Tab / 子类 model / 每个 model 一条 task。"""
    import json as _json
    from datetime import date as _date, datetime as _dt
    try:
        with open(cfg_path, encoding="utf-8") as f:
            cfg = _json.load(f)
    except (OSError, ValueError):
        cfg = {"modules": []}
    from data_hub.tech import registry as _reg
    try:
        from data_hub.tech import store as _store
        conn = _store.connect()
    except Exception:                                         # noqa: BLE001
        conn = None

    st = st or {}
    mstate = st.get("modules") or {}
    mods = _all_modules(cfg)
    api_port = (cfg.get("api") or {}).get("port") or 8767
    console_url = "http://&lt;主机&gt;:%s/" % api_port

    def _fresh(m):
        """数据新鲜度：case 任务用自己申报的 metrics，内置/注册按 domain 反查。"""
        doms = m.get("domains") or []
        own = ([it.get("key") for it in (m.get("metrics") or []) if it.get("key")]
               if m.get("source") == "case" else None)
        if own is not None and not doms:
            doms = ["case"]
        cells = []
        for d in doms:
            keys = own if own is not None else \
                [k for k, vv in _reg.REGISTRY.items() if vv.domain == d]
            latest = None
            if conn is not None and keys:
                q = ",".join("?" * len(keys))
                r = conn.execute("SELECT MAX(obs_date) FROM metric_points "
                                 "WHERE metric_key IN (%s) AND quality='ok'" % q,
                                 keys).fetchone()
                latest = r[0] if r else None
            if not latest:
                cells.append('<span class="na">%s 空</span>' % d)
                continue
            try:
                age = (_date.today() - _dt.strptime(latest, "%Y-%m-%d").date()).days
            except ValueError:
                age = 99
            cls = "up" if age <= 1 else ("mid" if age <= 4 else "down")
            cells.append('<span class="%s">%s %s</span>' % (cls, d, latest))
        return " · ".join(cells) if cells else '<span class="sm">—</span>'

    rows = []
    for m in mods:
        k = m.get("key")
        ms = mstate.get(k) or {}
        on = m.get("enabled", True)
        lstat = ms.get("last_status") or ""
        st_cls = {"ok": "up", "timeout": "down", "fail": "down",
                  "stopped": "down"}.get(lstat, "sm")
        st_txt = {"ok": "成功", "timeout": "超时", "fail": "失败",
                  "stopped": "已停"}.get(lstat, "—")
        if m.get("_config_error"):
            st_cls, st_txt = "down", "配置错误"
        dur = ("%ss" % ms["duration"]) if ms.get("duration") else "—"
        src = {"case": "case", "registered": "注册"}.get(m.get("source"), "内置")
        rows.append(
            '<tr><td><code>%s</code></td><td>%s</td>'
            '<td class="nw"><span class="sm">%s</span></td>'
            '<td class="nw">%s</td>'
            '<td class="nw %s">%s</td>'
            '<td class="nw">%s</td><td class="nw">%s</td>'
            '<td class="nw %s">%s <span class="sm">%s</span></td>'
            '<td>%s</td></tr>'
            % (html.escape(k), html.escape(m.get("title") or k), src,
               html.escape(_sched_txt(m.get("sched"))),
               "up" if on else "down", "启用" if on else "停用",
               html.escape(str(ms.get("next_run") or "—")),
               html.escape(str(ms.get("last_run") or "—")),
               st_cls, st_txt, dur,
               _fresh(m)))

    # 大类 → 子类 model 树
    try:
        with open(os.path.join(HERE, "sections.json"), encoding="utf-8") as f:
            secs = (_json.load(f).get("sections") or [])
    except (OSError, ValueError):
        secs = []
    tree = []
    for s in secs:
        if s.get("key") == "modules":
            continue
        subs = s.get("subs") or []
        if subs:
            items = "".join(
                '<span class="tag">%s</span>' % html.escape(
                    x.get("title") or x.get("key") or "")
                for x in subs)
        else:
            items = '<span class="sm">（单 model）</span>'
        tag = ('<span class="sm">注册</span>'
               if s.get("source") == "registered" else "")
        tree.append('<tr><td class="nw"><b>%s</b> %s</td><td class="nw">%s</td>'
                    '<td>%s</td></tr>'
                    % (html.escape(s.get("title") or s.get("key")),
                       tag, "%d" % max(1, len(subs)), items))
    if conn is not None:
        conn.close()

    pend = [w for w in _load_workers(False) if w.get("status") == "pending"]

    return ('<section class="idx-card sec" id="modules">'
            '<header><h3>模块管理 <em>大类 Tab → 子类 model → 每个 model 一条 task</em></h3>'
            '<div class="obs">%d 条 task · %d 个大类</div></header>'
            '<div class="idx-body"><div class="blk">'
            '<h4>大类与子类 model</h4>'
            '<table class="mod-tab"><thead><tr><th class="nw">大类 Tab</th>'
            '<th class="nw">model 数</th><th>子类 model</th></tr></thead>'
            '<tbody>%s</tbody></table>'
            '</div>'
            '<div class="blk">'
            '<h4>Task 清单 <span class="sm">（Python 调度器管理，不用 crontab）</span></h4>'
            '<table class="mod-tab"><thead><tr>'
            '<th>key</th><th>名称</th><th class="nw">来源</th>'
            '<th class="nw">调度</th><th class="nw">状态</th>'
            '<th class="nw">下次跑</th><th class="nw">上次跑</th>'
            '<th class="nw">结果</th><th>数据新鲜度</th>'
            '</tr></thead><tbody>%s</tbody></table>'
            '<p class="note">调度器 <code>scheduler.py</code> 常驻管理全部 task，'
            '不用系统 crontab。控制台：<code>%s</code>'
            '（同源，可直接启停 / 立即跑 / 审批注册）。<br>'
            '外部模块接入：<code>POST /api/register</code> 带注册密钥提交，'
            '后台批准后自动出现在对应大类下并开始定时更新。'
            '%s</p>'
            '</div></div></section>'
            % (len(mods), len(tree), "".join(tree), "".join(rows), console_url,
               ('<br><b class="mid">有 %d 个注册申请待批准</b>' % len(pend))
               if pend else ""))


def build(out_path: str, asof: Optional[str] = None) -> str:
    latest, series, obs = load_all(asof)
    # 先定「非最新数据」的标红基准，之后所有 num()/signed() 自动带上日期标
    mark_stale_refs(latest)
    reset_fresh_stats()          # #223 汇总计数从零开始，只统计本页实际打出的标记
    st = stats()
    # 先加载风险标签：卡片打标与排序都要用
    load_risk(ALERT_DAYS)

    # 顶部总览
    scores = [v(latest, "chanlun.bull_score", s) for s in INDEX_ORDER]
    scores = [x for x in scores if x is not None]
    avg_score = sum(scores) / len(scores) if scores else None
    oes = [v(latest, "rmt.outlier_energy", s) for s in INDEX_ORDER]
    oes = [x for x in oes if x is not None]
    avg_oe = sum(oes) / len(oes) if oes else None

    # ── 板块配置 ──
    SEC = load_sections(os.path.join(HERE, "sections.json"))
    SECMAP = {x["key"]: x for x in SEC.get("sections", [])}

    def en(k: str) -> bool:
        return SECMAP.get(k, {}).get("enabled", True)

    def sty(k: str) -> str:
        return sec_style(en(k))

    def sh(k: str, obs_d: Optional[str] = None) -> str:
        m = SECMAP.get(k) or {}
        return section_head(m.get("num", ""), m.get("title", k),
                            m.get("sub", ""), obs_d, en(k))

    def wrap(k: str, body: str, reg: str = "",
             obs_d: Optional[str] = None) -> str:
        """板块外壳。body 和 reg 都空 → 整块不渲染。

        主人 2026-11-25：没数据的模块就别显示，少一两个没啥，页面要好看。
        """
        inner = (body or "") + (reg or "")
        if not inner.strip():
            return ""
        return ('<div class="sec-wrap" data-sec="%s" data-def="1"%s>%s'
                '<div class="sec-grid">%s</div></div>'
                % (k, sty(k), sh(k, obs_d), inner))

    cards = []
    # 卡片自动排序：带风险标签的标的最前（alert > risk > opportunity），其余保持原序
    _sid_sorted = sorted(INDEX_ORDER, key=lambda x: -sec_risk_rank(x))
    for sid in _sid_sorted:
        body = render_index_card(sid, latest, series, obs)
        # 把 blk 们包进 .idx-body（header 之后）
        body = body.replace("</header>", '</header><div class="idx-body">', 1)
        body = body.replace("</section>", "</div></section>", 1)
        sk = "i_%s" % sid.replace(".", "_")
        sub_def = 1
        for _m in (SECMAP.get("stock", {}).get("subs") or []):
            if _m.get("key") == sk:
                sub_def = 1 if _m.get("enabled", True) else 0
        body = body.replace('id="%s"' % sk,
                            'id="%s" data-sec="%s" data-def="%d"' % (sk, sk, sub_def), 1)
        cards.append(body)

    # 图表脚本
    scripts = []
    for sid in INDEX_ORDER:
        sk = sid.replace(".", "_")
        scripts.append(chart_payload("c_%s" % sk, series.get(("chanlun.bull_score", sid)),
                                     "缠论评分", "#e0a33e", dec=0,
                                     axis={"min": 0, "max": 100}))
        extra_oe = None
        scripts.append(chart_payload("r_%s" % sk, series.get(("rmt.ar5", sid)),
                                     "AR5", "#4a9eff", dec=3))
        hs = series.get(("dfa.hurst_short", sid)) or []
        hl = series.get(("dfa.hurst_long", sid)) or []
        # 短长 H 合并成双线
        m = {}
        for r in hs:
            if r.get("quality") == "ok" and r.get("value_num") is not None:
                m.setdefault(r["obs_date"], {})["s"] = r["value_num"]
        for r in hl:
            if r.get("quality") == "ok" and r.get("value_num") is not None:
                m.setdefault(r["obs_date"], {})["l"] = r["value_num"]
        if len(m) >= 3:
            labels = sorted(m)
            cfg = {"labels": labels, "height": 168, "aria": "Hurst",
                   "series": [
                       {"name": "短H(60日)", "color": "#4a9eff",
                        "values": [m[d].get("s") for d in labels]},
                       {"name": "长H(250日)", "color": "#ff4d5e",
                        "values": [m[d].get("l") for d in labels]},
                   ]}
            scripts.append('<script>drawChart(document.getElementById(%s),%s);</script>'
                           % (json.dumps("d_%s" % sk), json.dumps(cfg, ensure_ascii=False)))
        scripts.append(chart_payload("t_%s" % sk, series.get(("trend.pct_20d", sid)),
                                     "20日涨跌", "#22c55e", unit="%", dec=2))
        scripts.append(chart_payload("k_%s" % sk, series.get(("crowd.index_z", sid)),
                                     "拥挤度", "#a78bfa", dec=2))

    # ── 分区内容 ──
    futures_sec = render_futures_section()
    re_sec = render_realestate_section()
    if not (re_sec or "").strip():
        # 报告文件不在（任务未产出/未挂目录）→ 用库里 re.* 渲染，保证板块有数
        # 2026-12-01：re.tugou_state（土狗状态机）同样修不了、不再占格
        _RE_ITEMS = [("re.cycle_stage", ["CN.REALESTATE"]),
                     ("re.consumption", ["CN.REALESTATE"]),
                     ("re.double_kill", ["CN.REALESTATE"]),
                     ("re.neutral_rate", ["CN.REALESTATE"]),
                     ("re.discount_rate", ["CN.REALESTATE"]),
                     ("re.kill_spread", ["CN.REALESTATE"]),
                     ("re.bj_alert", ["CN.REALESTATE"])]
        re_sec = render_lib_section("realestate", "地产 · 周期", "付鹏周期 · 京沪告警", latest, _RE_ITEMS)
    lib_secs = {tid: render_lib_section(tid, tt, sub, latest, items)
                for tid, tt, sub, items in LIB_TAB_DEF}
    macro_sec, macro_charts = render_macro_section(latest, series, obs)
    liq_sec, liq_charts = render_liquidity_section(latest, series, obs)
    rate_sec, rate_charts = render_rate_section(latest, series, obs)
    if rate_sec:
        liq_sec = (liq_sec or "") + rate_sec
        liq_charts = list(liq_charts or []) + list(rate_charts or [])
    bond_sec, bond_charts = render_bond_section(latest, series, obs)
    mod_sec = render_modules_panel(os.path.join(HERE, "modules.json"), st)
    health_sec = render_health_section()

    # ── 外部注册的 model：按所属大类分组 ──
    KNOWN_TABS = ("stock", "futures", "realestate", "macro", "liquidity",
                  "bond", "option", "risk")
    reg_in = {t: [] for t in KNOWN_TABS}
    reg_new = []
    reg_charts = []
    _rws = _load_workers(True) + _case_workers()
    for _w in _rws:
        _need = {}
        for _it in (_w.get("metrics") or []):
            if isinstance(_it, str):
                _it = {"key": _it, "sec": _w.get("sec") or "CN.MACRO"}
            _k2 = _it.get("key")
            _s2 = _it.get("sec") or _w.get("sec") or "CN.MACRO"
            if _k2 and (_k2, _s2) not in latest:
                _need.setdefault(_s2, []).append(_k2)
            if _k2 and (_k2, _s2) not in series:
                try:
                    series[(_k2, _s2)] = read_series(_k2, _s2)
                except Exception:                             # noqa: BLE001
                    series[(_k2, _s2)] = []
        for _s2, _ks in _need.items():
            try:
                latest.update(read_latest(_ks, [_s2]))
            except Exception:                                 # noqa: BLE001
                pass
    for _w in _rws:
        _h, _cs = render_registered_model(_w, latest, series)
        reg_charts.extend(_cs)
        _tab = _w.get("tab") or ""     # case 任务的 tab 由 as_workers 按 section 填好
        if _tab in KNOWN_TABS:
            reg_in[_tab].append(_h)
        else:
            reg_new.append((_w.get("key"), _w.get("title") or _w.get("key"),
                            _w.get("desc") or "", _h))
    reg_in = {k: "".join(v) for k, v in reg_in.items()}
    extra_secs = "".join(
        '<div class="sec-wrap" data-sec="%s" data-def="1"%s>'
        '<section class="idx-card sec" id="%s">'
        '<header><h3>%s <em>外部注册</em></h3><div class="obs">Worker</div></header>'
        '<div class="idx-body">%s</div></section></div>'
        % (html.escape(k), sty(k), html.escape(k), html.escape(t), h)
        for k, t, _d, h in reg_new)
    for cid, key, nm, color, unit, dec in reg_charts:
        scripts.append(chart_payload(cid, series.get(key), nm, color, unit=unit, dec=dec))

    for cid, key, nm, color, unit, dec in macro_charts:
        scripts.append(chart_payload(cid, series.get(key), nm, color, unit=unit, dec=dec))
    for _c in liq_charts:
        # 元组长度不固定（部分板块多带阈值/注释字段），统一取前 6 个
        cid, key, nm, color, unit, dec = _c[:6]
        scripts.append(chart_payload(cid, series.get(key), nm, color, unit=unit, dec=dec))
    # 期权 / 风险 两个 Tab（主人 2026-11-25 批准扩的标签）
    opt_sec, opt_charts = render_option_section(latest, series, obs)
    risk_sec, risk_charts = render_risk_section(latest, series, obs)

    for cid, key, nm, color, unit, dec in bond_charts:
        scripts.append(chart_payload(cid, series.get(key), nm, color, unit=unit, dec=dec))
    for _c in (opt_charts + risk_charts):
        cid, key, nm, color, unit, dec = _c[:6]
        _ex = _c[6] if len(_c) > 6 else None
        _ax = _c[7] if len(_c) > 7 else None
        scripts.append(chart_payload(cid, series.get(key), nm, color,
                                     unit=unit, dec=dec, extra=_ex, axis=_ax))

    # ── 管理面板：板块显隐清单 ──
    adm_rows = []
    for m in SEC.get("sections", []):
        adm_rows.append(
            '<label class="adm-row"><input type="checkbox" data-ctl="%s"%s>'
            '<b>%s</b><span>%s</span></label>'
            % (m["key"], " checked" if m.get("enabled", True) else "",
               html.escape(m["title"]), html.escape(m.get("sub") or "")))
        for sm in (m.get("subs") or []):
            adm_rows.append(
                '<label class="adm-row adm-l2"><input type="checkbox" data-ctl="%s"%s>'
                '<b>%s</b><span></span></label>'
                % (sm["key"], " checked" if sm.get("enabled", True) else "",
                   html.escape(sm["title"])))
    adm_html = "".join(adm_rows)
    # 管理口令、注册密钥只存在服务端 config/secrets.json，绝不写进生成的 HTML。
    try:
        _mc = json.load(open(os.path.join(HERE, "modules.json"), encoding="utf-8"))
        _api = _mc.get("api") or {}
    except (OSError, ValueError):
        _api = {}
    adm_port = int(_api.get("port") or 8767)

    erp_html, erp_script = render_erp_card(latest, series, obs)
    if erp_script:
        scripts.append(erp_script)
    etf_html = render_etf_fund_card()

    # 导航只给「真渲染出来」的板块出链接（空板块不显示，链接也别留）
    _NAV = [("stock", "股票 · 宽基"), ("lib_stock", "股票 · 库指标"),
            ("futures", "期货 · 基差"), ("lib_futures", "期货 · 库指标"),
            ("realestate", "地产"), ("macro", "宏观"),
            ("lib_macro", "宏观 · 库指标"),
            ("liquidity", "流动性"), ("lib_liquidity", "流动性 · 库指标"),
            ("liquidity_rate", "利率"),
            ("bond", "债券 · 理财"), ("lib_us", "美股"),
            ("option", "期权 · 波动率"), ("lib_option", "期权 · 库指标"),
            ("risk", "风险 · 结构"),
            ("health", "任务健康"), ("modules", "模块管理")]
    _has = {
        "stock": bool((erp_html or "").strip() or (etf_html or "").strip()
                      or cards or reg_in.get("stock")),
        "futures": bool((futures_sec or "").strip() or reg_in.get("futures")),
        "realestate": bool((re_sec or "").strip() or reg_in.get("realestate")),
        "macro": bool((macro_sec or "").strip() or reg_in.get("macro")),
        "liquidity": bool((liq_sec or "").strip() or reg_in.get("liquidity")),
        "liquidity_rate": bool((rate_sec or "").strip()),
        "bond": bool((bond_sec or "").strip() or reg_in.get("bond")),
        "option": bool((opt_sec or "").strip() or reg_in.get("option")),
        "risk": bool((risk_sec or "").strip() or reg_in.get("risk")),
        "health": bool((health_sec or "").strip()),
        "modules": True,
    }
    for _tid, _tt, _sub, _items in LIB_TAB_DEF:
        _has[_tid] = bool((lib_secs.get(_tid) or "").strip())
    jump = "".join('<a href="#%s">%s</a>' % (k, t) for k, t in _NAV
                   if _has.get(k))
    idx_jump = "".join('<a class="sub" href="#i_%s">%s</a>'
                       % (s.replace(".", "_"), security_name(s)) for s in INDEX_ORDER)

    def _obs_of(pairs):
        ds = []
        for _k, _sc in pairs:
            _d = (latest.get((_k, _sc)) or {}).get("obs_date")
            if _d:
                ds.append(_d)
        return max(ds) if ds else None

    macro_obs = _obs_of([(k, MACRO_SEC) for k in MACRO_CN_KEYS]
                        + [(k, GLOBAL_SEC) for k in MACRO_GL_KEYS])
    liq_obs = _obs_of([(k, LIQ_SEC) for k in LIQ_KEYS]
                      + [(k, MARGIN_SEC) for k in MARGIN_KEYS])
    bond_obs = _obs_of([(k, BOND_SEC) for k in BOND_KEYS])
    opt_obs = _obs_of([("option.vix", s) for s in OPT_IDS]
                      + [("vol.surface_state", s) for s in OPT_IDS])
    risk_obs = _obs_of([("risk.score_all_a", "881001.WI"),
                        ("risk.daily_composite", "CN.STOCK")])

    alerts_html = render_alerts()
    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Stock Dashboard · 股票 / 期货 / 宏观 / 流动性 / 债券理财</title>
<style>{CSS}
</style>
</head>
<body>
<div class="wrap">

<header class="top">
  <h1>Stock Dashboard<small>股票 · 期货 · 宏观 · 流动性 · 债券理财</small></h1>
  <button id="admBtn" class="adm-btn" title="管理板块显示">⚙ 管理</button>
  <div class="top-meta">
    <div><b>{obs or "—"}</b><span>数据日（上一交易日）</span></div>
    <div><b class="{'up' if (avg_score or 50) >= 50 else 'down'}">
      {("%.0f" % avg_score) if avg_score is not None else "—"}</b><span>缠论评分均值</span></div>
    <div><b>{("%.4f" % avg_oe) if avg_oe is not None else "—"}</b><span>平均离群能量</span></div>
    <div><b>{st['total_points']}</b><span>指标点位数</span></div>
  </div>
</header>

{_FRESH_SUMMARY_MARK}
<div class="fresh-bar">数据新鲜度：全页最新观测日 <b>{obs or "—"}</b>。
  带 <em class="stale">历史 YYYY-MM-DD</em> 标记的数值<b>不是最新</b> —— 按各自指标频率判定，
  日频落后 1 天、周频 7 天、月频 31 天以上即标红；旧值回填/估算值一律标红。
  点右上角「管理」可隐藏无数据的板块。构建 {datetime.now().strftime("%Y-%m-%d %H:%M")}。</div>

<nav class="jump">{jump}<span class="jump-sep"></span>{idx_jump}</nav>

{alerts_html}

<div class="layout">
  <div class="grid-idx">

    {wrap("stock", erp_html + etf_html + "".join(cards), reg_in['stock'], obs)}

    {wrap("lib_stock", lib_secs.get("lib_stock", ""), "", None)}

    {wrap("futures", futures_sec, reg_in['futures'], None)}

    {wrap("lib_futures", lib_secs.get("lib_futures", ""), "", None)}

    {wrap("realestate", re_sec, reg_in['realestate'], None)}

    {wrap("macro", macro_sec, reg_in['macro'], macro_obs)}

    {wrap("lib_macro", lib_secs.get("lib_macro", ""), "", None)}

    {wrap("liquidity", liq_sec, reg_in['liquidity'], liq_obs)}

    {wrap("lib_liquidity", lib_secs.get("lib_liquidity", ""), "", None)}

    {wrap("bond", bond_sec, reg_in['bond'], bond_obs)}

    {wrap("lib_us", lib_secs.get("lib_us", ""), "", None)}

    {wrap("option", opt_sec, reg_in['option'], opt_obs)}

    {wrap("lib_option", lib_secs.get("lib_option", ""), "", None)}

    {wrap("risk", risk_sec, reg_in['risk'], risk_obs)}

    {wrap("health", health_sec, "", None)}

    {extra_secs}

    <div class="sec-wrap" data-sec="modules" data-def="1"{sty("modules")}>
      {sh("modules")}
      <div class="sec-grid">
        {mod_sec}
      </div>
    </div>

  </div>
  <aside id="side">
    {render_side_panel(latest, st, obs)}
  </aside>
</div>

<footer>
  数据源：DataHub · tech 指标仓（<code>{html.escape(st['db_path'])}</code>）·
  覆盖 {st['n_metrics']} 个指标 / {st['n_securities']} 个证券 ·
  日期范围 {st['date_min'] or "—"} ~ {st['date_max'] or "—"}<br>
  整块没数据的板块直接不显示，不插值、不用上期值顶替。
  算法口径见 <code>data_hub/tech/CONTRACT.md</code>。<br>
  生成时间 {datetime.now().strftime("%Y-%m-%d %H:%M:%S")} ·
  所有数据只读 DataHub 指标库渲染，不触发其它取数/计算。
</footer>

</div>

<div class="adm-mask" id="admMask">
  <div class="adm-box">
    <div class="adm-hd">
      <b>管理</b>
      <button id="admClose" class="adm-x" title="关闭">×</button>
    </div>

    <div id="admPanel" style="display:none">
      <p class="adm-tip">勾选要显示的板块，立即生效（记在这台浏览器）</p>
      <div class="adm-list">{adm_html}</div>
      <div class="adm-acts">
        <button data-act="all">全显示</button>
        <button data-act="none">全隐藏</button>
        <button data-act="reset">恢复默认</button>
        <button data-act="exit" class="adm-primary">完成</button>
      </div>
      <p class="adm-note">这里的门锁只防误触，不是服务端鉴权——所以页面里不存任何密码。<br>
      管理密码与注册密钥统一放在部署机的 <code>~/.config/stock-dashboard/secrets.json</code>，<br>
      用 <code>python3 manager.py sections pw</code> 修改。要让所有人生效，改 <code>sections.json</code> 后重新构建发布。</p>

      <div class="adm-sec-h">外部模块接入 <em>注册密钥见服务端 config/secrets.json</em></div>
      <div id="regLock">
        <p class="adm-note">审批外部模块需先验证管理密码；密码只发往同源调度器校验，
        不写进页面，也不落盘。</p>
        <input id="regPw" type="password" placeholder="管理密码" autocomplete="off">
        <button id="regGo" class="adm-primary">解锁</button>
      </div>
      <div id="regBox"><p class="adm-note">未解锁。</p></div>
      <details class="adm-spec">
        <summary>接口规范（POST /api/register）</summary>
        <p class="adm-note">请求头 <code>X-SD-KEY: &lt;注册密钥&gt;</code>（服务端
        <code>config/secrets.json</code> 的 <code>api.registry_key</code>），body 为 JSON：</p>
        <table class="mod-tab spec"><tbody>
        <tr><td><code>tab</code></td><td>挂到哪个大类 Tab，如 <code>macro</code>；写新名字就新建一个大类</td></tr>
        <tr><td><code>key</code></td><td>model 唯一键，字母开头，如 <code>my_indicator</code></td></tr>
        <tr><td><code>title</code></td><td>显示名，如「我的指标」</td></tr>
        <tr><td><code>desc</code></td><td>一句话说明</td></tr>
        <tr><td><code>metrics</code></td><td>它写进库的指标：<code>[{{"key":"macro.m2_yoy","sec":"CN.MACRO","name":"M2同比","unit":"%","dec":1}}]</code></td></tr>
        <tr><td><code>sched</code></td><td>定时：<code>{{"at":"21:30","weekdays":[1,2,3,4,5]}}</code>；
        一天多个时间点就写数组：<code>{{"at":["07:50","19:55"],"weekdays":[1,2,3,4,5]}}</code>（最多 6 个）</td></tr>
        <tr><td><code>cmd</code></td><td>到点执行的命令</td></tr>
        <tr><td><code>cwd</code></td><td>执行目录（可选）</td></tr>
        <tr><td><code>timeout</code></td><td>超时秒数（可选，默认 1800）</td></tr>
        </tbody></table>
        <p class="adm-note">curl 示例：<br>
        <code>curl -X POST -H 'X-SD-KEY: &lt;注册密钥&gt;' -H 'Content-Type: application/json' \\<br>
        &nbsp;&nbsp;-d '{{"tab":"macro","key":"my_ind","title":"我的指标","sched":{{"at":"21:30","weekdays":[1,2,3,4,5]}},"cmd":"python3 /path/x.py"}}' \\<br>
        &nbsp;&nbsp;http://&lt;主机&gt;:8767/api/register</code></p>
        <p class="adm-note">提交后是 <b>pending</b>，在上面的列表点「批准」才会显示和调度。</p>
      </details>
    </div>
  </div>
</div>

<script>{JS_CORE}</script>
<script>{JS_ADMIN.replace("__PORT__", str(adm_port))}</script>
{"".join(scripts)}
</body>
</html>"""

    # #223：整页拼完后才知道 NA 总数，用实际字符计数回填汇总条
    na_n = doc.count('<span class="na">')
    doc = doc.replace(_FRESH_SUMMARY_MARK, fresh_summary_html(obs, na_n), 1)

    with open(out_path, "w", encoding="utf-8") as f:
        f.write(doc)
    return out_path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "index.html"))
    ap.add_argument("--asof", default=None, help="指定观测日 YYYY-MM-DD")
    a = ap.parse_args()
    p = build(a.out, a.asof)
    size = os.path.getsize(p)
    print("已生成 %s  %.1f KB" % (p, size / 1024))
    return 0


if __name__ == "__main__":
    sys.exit(main())
