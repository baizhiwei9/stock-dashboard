# -*- coding: utf-8 -*-
"""把 options_utility 的产出搬成 dashboard 指标点（不做二次计算）。

口径原则：**同源、只搬运**。缠论/IV/偏度/PCR/基差这些数由 options_utility 算，
这里只按文件取值，取不到就跳过（不补数、不用旧值冒充当日）。

数据来源两类：
1. 原生产物：`outputs/<YYYYMMDD>_basis_daily.json` / `_oi_abnormal.json` /
   `_midday_option.json` / `_close_option.json`（这些任务本来就在写）；
2. 补充产物：`outputs/<YYYYMMDD>_oi_pcr.json` / `_pcr_macd.json` / `_skew10.json`
   （由 options_utility 的 `case_summary.write_summary()` 落盘）。

返回 list[dict]，字段就是 `publish.normalize()` 认的简写：
`{"key": 指标键, "value_num": 数值, "obs_date": 日期}`。
"""
from __future__ import annotations

import glob
import json
import os
import sys
from typing import Dict, List, Optional
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

_HERE = os.path.dirname(os.path.abspath(__file__))


def _options_root() -> str:
    if _HERE not in sys.path:
        sys.path.insert(0, _HERE)
    try:
        import options_daily_runner as R           # noqa: PLC0415
        return R.options_root() or ""
    except Exception:                              # noqa: BLE001
        return os.environ.get("OPTIONS_UTILITY_ROOT") or ""


def _newest(root: str, slug: str) -> str:
    """取 `<slug>` 最新的一份 json（按文件名里的日期倒序）。"""
    if not root:
        return ""
    files = glob.glob(os.path.join(root, "outputs", "*%s.json" % slug))
    files = [f for f in files if os.path.basename(f)[:8].isdigit()]
    return sorted(files)[-1] if files else ""


def _newest_with_items(root: str, slug: str) -> str:
    """取最新一份 `items` 非空的汇总（同 slug 按文件日期倒序找）。

    当日跑过但链里没数据时，上报脚本照样会落一份 `items: {}`，
    按文件名取「最新」会读到这个空壳、把历史有值的日子挡住 —— 实测
    skew10 的 20261201 空文件遮住了 20261130 的真值。
    """
    if not root:
        return ""
    files = glob.glob(os.path.join(root, "outputs", "*%s.json" % slug))
    files = [f for f in files if os.path.basename(f)[:8].isdigit()]
    for f in sorted(files, reverse=True):
        d = _load(f)
        if isinstance(d, dict) and d.get("items"):
            return f
    return sorted(files)[-1] if files else ""


def _load(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _dash(yyyymmdd: str) -> str:
    """YYYYMMDD → YYYY-MM-DD（框架的 fresh 校验只认带横杠的日期）。"""
    s = str(yyyymmdd or "").replace("-", "")[:8]
    if len(s) == 8 and s.isdigit():
        return "%s-%s-%s" % (s[:4], s[4:6], s[6:8])
    return str(yyyymmdd or "")


def _date_of(path: str, fallback: str = "") -> str:
    base = os.path.basename(path)
    return _dash(base[:8]) if base[:8].isdigit() else fallback


def _num(v) -> Optional[float]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _p(key: str, val, obs: str) -> Optional[Dict]:
    n = _num(val)
    if n is None:
        return None
    return {"key": key, "value_num": round(n, 6), "obs_date": _dash(obs)}


# ── 各任务的搬运口径 ────────────────────────────────────────────────────
def _basis_pct(root: str) -> List[Dict]:
    """期货基差日报：各品种基差率（%）。"""
    f = _newest(root, "basis_daily")
    d = _load(f) or {}
    obs = _date_of(f)
    out = []
    for sym, info in (d.items() if isinstance(d, dict) else []):
        if not isinstance(info, dict) or info.get("error"):
            continue
        out.append(_p("opt.basis.pct.%s" % sym, info.get("basis_pct"), obs))
    return [x for x in out if x]


def _oi_basis(root: str) -> List[Dict]:
    """期权OI日报：各品种绝对基差（股指=点数，国债=收益率差%）。

    `oi_abnormal.json` 只有期权持仓，没有基差；基差是 oi_daily.py 现算的，
    由 `case_summary.write_summary('oi_basis', ...)` 单独落一份汇总。
    """
    f = _newest(root, "oi_basis")
    d = _load(f) or {}
    obs = (d.get("date") if isinstance(d, dict) else "") or _date_of(f)
    out = []
    for sym, val in ((d.get("items") or {}).items() if isinstance(d, dict) else []):
        out.append(_p("opt.oi.basis_abs.%s" % sym, val, obs))
    return [x for x in out if x]


def _close_skew(root: str) -> List[Dict]:
    """收盘期权监控：各标的 SKEW 指数（百分点）。"""
    f = _newest(root, "close_option")
    d = _load(f) or {}
    obs = _date_of(f)
    out = []
    for name, info in ((d.get("skew") or {}).items() if isinstance(d, dict) else []):
        if not isinstance(info, dict):
            continue
        # skew_pct（近一年分位）在冷启动/历史不足时为 None，此时退到 CBOE SKEW
        # 指数（100 基准的偏度指数，同源同向），否则整格恒空。
        val = info.get("skew_pct")
        if val is None:
            val = info.get("cboe_skew")
        out.append(_p("opt.skew.close.%s" % name, val, obs))
    return [x for x in out if x]


def _midday_iv(root: str) -> List[Dict]:
    """午盘期权：各标的 ATM 隐含波动率与 IV 偏度（百分点）。"""
    f = _newest(root, "midday_option")
    d = _load(f) or {}
    obs = _date_of(f)
    out = []
    for name, info in ((d.get("skew") or {}).items() if isinstance(d, dict) else []):
        if not isinstance(info, dict):
            continue
        out.append(_p("opt.mid.iv.%s" % name, info.get("atm_iv"), obs))
        # 上游 mid 产物字段名是 iv_skew（百分点），iv_skew_pct 只在部分版本出现，
        # 只认后者会让 5 个 ivskew 格恒空。
        v = info.get("iv_skew_pct")
        if v is None:
            v = info.get("iv_skew")
        out.append(_p("opt.mid.ivskew.%s" % name, v, obs))
    return [x for x in out if x]


def _pcr_close(root: str) -> List[Dict]:
    """持仓量 PCR（收盘确认）：全合约 Put OI / Call OI。"""
    f = _newest(root, "oi_pcr")
    d = _load(f) or {}
    obs = (d.get("date") if isinstance(d, dict) else "") or _date_of(f)
    out = []
    items = (d.get("items") or {}) if isinstance(d, dict) else {}
    for name, val in items.items():
        out.append(_p("opt.pcr.close.%s" % name, val, obs))
    return [x for x in out if x]


def _pcr_macd(root: str) -> List[Dict]:
    """PCR-MACD：各标的 PCR 与 MACD 柱。"""
    f = _newest(root, "pcr_macd")
    d = _load(f) or {}
    obs = (d.get("date") if isinstance(d, dict) else "") or _date_of(f)
    out = []
    for name, info in ((d.get("items") or {}).items() if isinstance(d, dict) else []):
        if not isinstance(info, dict):
            continue
        out.append(_p("opt.pcrmacd.pcr.%s" % name, info.get("pcr"), obs))
        out.append(_p("opt.pcrmacd.hist.%s" % name, info.get("histogram"), obs))
    return [x for x in out if x]


_SKEW10_ALIAS = {
    '科创50ETF': 'KC50',
    '创业板ETF': 'CYB',
    '中证1000': 'ZZ1000',
}


def _skew10(root: str) -> List[Dict]:
    """0.1Δ 偏度预警：各标的 0.1Δ 偏度（%）。"""
    f = _newest_with_items(root, "skew10")
    d = _load(f) or {}
    obs = (d.get("date") if isinstance(d, dict) else "") or _date_of(f)
    out = []
    for key, val in ((d.get("items") or {}).items() if isinstance(d, dict) else []):
        # 汇总 JSON 用中文标的名（科创50ETF/创业板ETF），指标契约用代码后缀
        # （KC50/CYB/ZZ1000）；不做映射会让这三格恒空、还额外回填出 3 个野键。
        out.append(_p("opt.skew10.%s" % _SKEW10_ALIAS.get(key, key), val, obs))
    return [x for x in out if x]


_PARSERS = {
    "options_basis_daily": _basis_pct,
    "options_oi_daily": _oi_basis,
    "options_close_monitor": _close_skew,
    "options_midday": _midday_iv,
    "options_pcr_close": _pcr_close,
    "options_pcr_macd": _pcr_macd,
    "options_skew10": _skew10,
}

# 各期权任务的指标 sec（与各自 task.json 里 metrics[].sec 一致）。
# _p() 只产出 key/value/obs，sec 由这里统一补——否则 publish 以空 sec 落库，
# 面板按 (key, sec) 取不到，永远显示「—」。
_SEC_BY_TASK = {
    "options_basis_daily": "OPT.BASIS",
    "options_oi_daily": "OPT.OI",
    "options_close_monitor": "OPT.SKEW",
    "options_midday": "OPT.IV",
    "options_pcr_close": "OPT.PCR",
    "options_pcr_macd": "OPT.PCRMACD",
    "options_skew10": "OPT.SKEW10",
}


def points_for(task_key: str) -> List[Dict]:
    """按任务键取点；没装 options_utility 或今天没产物 → 返回空列表（不报错）。"""
    fn = _PARSERS.get(task_key)
    if not fn:
        return []
    root = _options_root()
    if not root:
        return []
    try:
        pts = fn(root)
    except Exception:                              # noqa: BLE001
        return []
    sec = _SEC_BY_TASK.get(task_key)
    if sec:
        for p in pts:
            if isinstance(p, dict):
                p.setdefault("sec", sec)
    return pts


# ── 2026-12-01：上游产物缺失时的两级兜底 ──────────────────────────────────
# 背景：2026-12-01 全量跑批发现 options 五个任务共 37 格全空。查实不是 case 侧代码
# 问题，而是上游 options_utility 的产物没落盘（close.py / midday.py 脚本早退，
# oi_daily / pcr_macd / skew10 的 write_summary 也没写成），根因是逐合约收盘价与
# OI 取不到（tushare IP 限流、东财禁用）。任务侧原先只 `return []`，页面于是静默空白。
#
# 两级处理：
#   ① 库内同源兜底：只有 options_midday 与指标仓的 option.atm_iv / option.iv_skew
#      同口径（都是 ATM IV 与 put25-call25 偏度），上游 json 缺失时直接搬库里的；
#   ② 其余任务没有同源数据（SKEW 分位、绝对基差、PCR-MACD、0.1Δ偏度都由上游现算），
#      取不到就落 degraded 说明（status=degraded + missing），让页面和 status.json
#      都能看出「缺的是上游哪一份产物」，不再静默 0 点。
_STORE_IDS = {
    "300ETF": "000300.SH",
    "500ETF": "000905.SH",
    "中证1000": "000852.SH",
    "科创50ETF": "000688.SH",
    "创业板ETF": "399006.SZ",
}
_STORE_MAP = {
    "options_midday": (("option.atm_iv", "opt.mid.iv.%s"),
                       ("option.iv_skew", "opt.mid.ivskew.%s")),
}
_MISSING_HINT = {
    "options_basis_daily": "basis_daily 汇总（options_utility calc/basis_daily.py 落 {date}_basis_daily.json）",
    "options_oi_daily": "oi_basis 汇总（alert/reports/oi_daily.py 现算基差后 write_summary）",
    "options_close_monitor": "close_option（alert/reports/close.py 落 {date}_close_option.json）",
    "options_midday": "midday_option（alert/reports/midday.py 落 {date}_midday_option.json）",
    "options_pcr_close": "oi_pcr 汇总（alert/tasks/oi_pcr.py write_summary 落 {date}_oi_pcr.json）",
    "options_pcr_macd": "pcr_macd 汇总（alert/tasks/pcr_macd_task.py write_summary）",
    "options_skew10": "skew10 汇总（alert/tasks/skew10.py write_summary，items 为空）",
}


def _store_points(task_key: str) -> List[Dict]:
    """从指标仓搬同源数据（只对 _STORE_MAP 里声明过口径一致的任务生效）。"""
    pairs = _STORE_MAP.get(task_key)
    if not pairs:
        return []
    db = os.path.expanduser("~/.local/share/datahub/datahub.db")
    if not os.path.isfile(db):
        return []
    sec = _SEC_BY_TASK.get(task_key) or ""
    out: List[Dict] = []
    try:
        con = akdb.connect(db, read_only=True)
        try:
            for mk, tpl in pairs:
                for nm, sid in _STORE_IDS.items():
                    row = con.execute(
                        "SELECT value_num, obs_date FROM metric_points "
                        "WHERE metric_key=? AND security_id=? "
                        "ORDER BY obs_date DESC LIMIT 1", (mk, sid)).fetchone()
                    if not row or row[0] is None:
                        continue
                    out.append({"key": tpl % nm, "value_num": float(row[0]),
                                "obs_date": _dash(row[1]), "sec": sec})
        finally:
            con.close()
    except Exception:                                      # noqa: BLE001
        return []
    return out


def emit_for(task_key: str, ctx) -> List[Dict]:
    """统一 emit：上游产物 → 库内同源兜底 → degraded 说明（三档，不再静默 0 点）。"""
    pts = points_for(task_key)
    if pts:
        ctx.log("搬运 %d 条指标点（上游产物）" % len(pts))
        return pts
    alt = _store_points(task_key)
    if alt:
        ctx.log("上游产物缺失 → 指标仓同源兜底 %d 条" % len(alt))
        ctx.warn("期权上游产物缺失，已用指标仓兜底",
                 ["任务 %s 缺：%s" % (task_key, _MISSING_HINT.get(task_key, "上游 json")),
                  "兜底来源：metric_points 的 option.atm_iv / option.iv_skew"], "warn")
        return alt
    hint = _MISSING_HINT.get(task_key, "上游产物")
    payload = {"task": task_key, "as_of": "", "status": "degraded", "degraded": True,
               "missing": [hint], "points": []}
    for fn in ("degraded.json", "latest.json"):
        try:
            p = os.path.join(ctx.out_dir, fn)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
        except OSError:
            pass
    ctx.warn("期权上游产物缺失，任务降级", [task_key, hint], "warn")
    return []
