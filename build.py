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
    REGISTRY, list_risk_points, opt_asof, opt_snapshot,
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

# 公开页与风险告警共用同一指标边界；私有域即使仍在本地库中也不得进入 HTML。
PUBLIC_METRIC_PREFIXES = (
    "chanlun.", "rmt.", "dfa.", "trend.", "crowd.", "tech.", "momentum.",
    "breadth.", "cot.", "opt.", "option.", "vol.", "midline.", "bottom.",
)


def public_metric(key: str) -> bool:
    return bool(key) and key.startswith(PUBLIC_METRIC_PREFIXES)


MIDLINE_IDX_KEYS = ["midline.gex_net_yi", "midline.gex_flip",
                    "midline.gex_dist_flip_pct", "midline.gex_risk_label",
                    "midline.atm_iv", "midline.iv_skew", "midline.cboe_skew",
                    "midline.vol_pcr", "midline.oi_pcr", "midline.amt_pcr"]
OPTION_KEYS = ["option.atm_iv", "option.iv_skew", "option.pcr_oi",
               "option.pcr_vol", "option.vix"]
VOL_KEYS = ["vol.atm_iv", "vol.iv_pctile", "vol.direction",
            "vol.alert", "vol.surface_state", "vol.surface_risk_count"]

# 库指标板块：只列公开股票、期货与期权指标。
_A = ["000016.SH", "000300.SH", "000688.SH", "000852.SH", "000905.SH",
      "399006.SZ", "HSTECH.HI"]
_M = ["000016.SH", "000300.SH", "000852.SH", "000905.SH", "399006.SZ"]
LIB_TAB_DEF = [
    ("lib_stock", "股票 · 库指标", "技术共识 · 动量", [
        ("tech.consensus", _A), ("tech.ret_1d", _A), ("tech.ret_5d", _A),
        ("tech.bull_ratio", _A),
        ("momentum.score", _M), ("momentum.rank", _M), ("momentum.turn", _M),
    ]),
    ("lib_futures", "期货 · 库指标", "CFTC 持仓 · 股指基差", [
        ("cot.index", ["AU.SHF", "AG.SHF", "CU.SHF"]),
        ("cot.direction", ["AU.SHF", "AG.SHF", "CU.SHF"]),
        ("cot.weeks_left", ["AU.SHF", "AG.SHF", "CU.SHF"]),
        ("opt.basis.pct.IF", ["OPT.BASIS"]),
        ("opt.basis.pct.IC", ["OPT.BASIS"]),
        ("opt.basis.pct.IM", ["OPT.BASIS"]),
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

    # 期权 / 波动率 / 顶底：按标的 + 虚拟标的（空串）
    _o = read_latest(OPTION_KEYS + VOL_KEYS, OPT_IDS, asof=asof)
    _o.update(read_latest(["vol.surface_risk_count"], ["CN.STOCK"], asof=asof))
    # 中线 GEX / 期权偏斜：按指数落库（2026-12-07 补装，期权栏逐指数对比用）
    _o.update(read_latest(MIDLINE_IDX_KEYS, OPT_IDS, asof=asof))
    latest.update(_o)

    # 库指标板块：沿用公开指标白名单，避免私有域键被带入。
    for _tid, _tt, _sub, _items in LIB_TAB_DEF:
        for _k, _sids in _items:
            if not public_metric(_k):
                continue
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

# 中线 GEX 逐指数时序（上游 2026-12-07 新增，公开期权口径）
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

    # 偏度 / 平值 IV 逐指数时序（上游 2026-12-08 新增，公开期权口径）
    for _s in OPT_IDS:
        for _k in ("midline.iv_skew", "midline.atm_iv", "midline.cboe_skew"):
            try:
                series[(_k, _s)] = _gex_trim(read_series(_k, _s))
            except Exception:                              # noqa: BLE001
                series[(_k, _s)] = []

    # 期权 / 波动率图表时序（公开行情口径）
    for k, s in (("option.vix", "000300.SH"), ("option.iv_skew", "000300.SH"),
                 ("option.pcr_oi", "000300.SH"), ("vol.iv_pctile", "000300.SH")):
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
        if not public_metric(r.get("metric_key") or ""):
            continue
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
    # ── 接入进度：只统计公开股票、期货、期权指标 ──
    items = [("缠论结构", "chanlun"), ("RMT 随机矩阵", "rmt"),
             ("DFA / Hurst", "dfa"), ("趋势 / 偏多", "trend"),
             ("拥挤度", "crowd"), ("期权 IV / 偏度", "option"),
             ("市场宽度", "breadth")]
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

    return prog + ov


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

/* ── 通用数据表 ── */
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

/* ══ 跨栏整宽卡（etf-fund 宽基ETF资金跟踪）══ */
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
# 分区渲染：公开股票 / 期货 / 期权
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
        rows = list_risk_points(days=days, limit=2000)
    except Exception:                                        # noqa: BLE001
        rows = []
    rows = [r for r in rows if public_metric(r.get("metric_key") or "")]
    cnt = {lv: sum(1 for r in rows if r.get("risk_level") == lv)
           for lv in ("alert", "risk", "opportunity")}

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

_LIB_FALLBACK = {
    "tech.consensus": "技术共识", "tech.ret_1d": "当日涨跌",
    "tech.ret_5d": "5 日涨跌", "tech.bull_ratio": "看多占比",
    "momentum.score": "动量分", "momentum.rank": "动量排名",
    "momentum.turn": "动量转向", "cot.index": "CFTC 区间位置",
    "cot.direction": "CFTC 方向", "cot.weeks_left": "剩余持有周",
}


_LIB_NAMES: Optional[Dict[str, str]] = None
_VIRT_SEC = {"", "OPT.PCR", "OPT.BASIS", "CN.STOCK"}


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



# 2026-12-01：个别库指标光看数值会误读，附一句口径提示（小字挂在数值右侧）。
# macro.pmi.contrib_pct 是其中之一：ΔPMI 极小时比值被单一分项放大到 175%，
# 读成「生产拉动七成」就错了，这里明确只表方向、不表量级。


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
            rows.append(kvh(lab, val))
    if not rows:
        return ""
    return ('<section class="idx-card sec" id="%s">'
            '<header><h3>%s <em>%s</em></h3><div class="obs">库指标</div></header>'
            '<div class="idx-body"><div class="kvs">%s</div>'
            '<p class="note">全部取自 DataHub 指标仓最新观测；日期红标 = 落后该指标频率的容忍窗口。</p>'
            '</div></section>'
            % (tab_id, html.escape(title), html.escape(sub), "".join(rows)))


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























_RE_STALE_STYLE = ("font-style:normal;font-size:11px;color:#b03a2e;"
                   "border:1px solid #e6b0aa;border-radius:3px;"
                   "padding:0 5px;margin-left:6px;white-space:nowrap")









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

    # ── 分区内容：只保留公开股票、期货、期权与健康状态 ──
    lib_secs = {tid: render_lib_section(tid, tt, sub, latest, items)
                for tid, tt, sub, items in LIB_TAB_DEF}
    health_sec = render_health_section()

    # ── 外部注册的 model：按公开大类分组，私有指标不取数也不渲染 ──
    KNOWN_TABS = ("stock", "futures", "option")
    reg_in = {t: [] for t in KNOWN_TABS}
    reg_charts = []
    _rws = []
    for _w in _load_workers(True) + _case_workers():
        _metrics = [dict(_it) if isinstance(_it, dict) else _it
                    for _it in (_w.get("metrics") or [])
                    if public_metric(_it.get("key") if isinstance(_it, dict) else _it)]
        if not _metrics or (_w.get("tab") or "") not in KNOWN_TABS:
            continue
        _w = dict(_w, metrics=_metrics)
        _rws.append(_w)
        _need = {}
        for _it in (_w.get("metrics") or []):
            if isinstance(_it, str):
                _it = {"key": _it, "sec": _w.get("sec") or "CN.STOCK"}
            _k2 = _it.get("key")
            _s2 = _it.get("sec") or _w.get("sec") or "CN.STOCK"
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
        reg_in[_tab].append(_h)
    reg_in = {k: "".join(v) for k, v in reg_in.items()}
    for cid, key, nm, color, unit, dec in reg_charts:
        scripts.append(chart_payload(cid, series.get(key), nm, color, unit=unit, dec=dec))

    # 期权 Tab
    opt_sec, opt_charts = render_option_section(latest, series, obs)

    for _c in opt_charts:
        cid, key, nm, color, unit, dec = _c[:6]
        _ex = _c[6] if len(_c) > 6 else None
        _ax = _c[7] if len(_c) > 7 else None
        scripts.append(chart_payload(cid, series.get(key), nm, color,
                                     unit=unit, dec=dec, extra=_ex, axis=_ax))

    etf_html = render_etf_fund_card()

    # 导航只给「真渲染出来」的板块出链接（空板块不显示，链接也别留）
    _NAV = [("stock", "股票 · 宽基"), ("lib_stock", "股票 · 库指标"),
            ("futures", "期货 · 基差"), ("lib_futures", "期货 · 库指标"),
            ("option", "期权 · 波动率"), ("lib_option", "期权 · 库指标"),
            ("health", "任务健康")]
    _has = {
        "stock": bool((etf_html or "").strip() or cards
                      or reg_in.get("stock")),
        "futures": bool(reg_in.get("futures")),
        "option": bool((opt_sec or "").strip() or reg_in.get("option")),
        "health": bool((health_sec or "").strip()),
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

    opt_obs = _obs_of([("option.vix", s) for s in OPT_IDS]
                      + [("vol.surface_state", s) for s in OPT_IDS])

    alerts_html = render_alerts()
    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Stock Dashboard · 股票 / 期货 / 期权</title>
<style>{CSS}
</style>
</head>
<body>
<div class="wrap">

<header class="top">
  <h1>Stock Dashboard<small>股票 · 期货 · 期权</small></h1>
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
  构建 {datetime.now().strftime("%Y-%m-%d %H:%M")}。</div>

<nav class="jump">{jump}<span class="jump-sep"></span>{idx_jump}</nav>

{alerts_html}

<div class="layout">
  <div class="grid-idx">

    {wrap("stock", etf_html + "".join(cards), reg_in['stock'], obs)}

    {wrap("lib_stock", lib_secs.get("lib_stock", ""), "", None)}

    {wrap("futures", "", reg_in['futures'], None)}

    {wrap("lib_futures", lib_secs.get("lib_futures", ""), "", None)}

    {wrap("option", opt_sec, reg_in['option'], opt_obs)}

    {wrap("lib_option", lib_secs.get("lib_option", ""), "", None)}

    {wrap("health", health_sec, "", None)}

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

<script>{JS_CORE}</script>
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
