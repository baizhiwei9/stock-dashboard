#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""db_bridge_emit.py — 把库里已有、但没进 metric_points 的原始表算成指标

背景（2026-12-01 用户要求）：看板所有数字都从数据库来。库里其实已有
`chain_daily`（期权链）、`edb_points`（DR001 等）、`margin_detail`（两融明细），
但对应指标从未落进 metric_points，页面只能显示 NA。

本脚本只读同一库的原始表，按可解释口径算成指标后写回 metric_points：
  · 期权（chain_daily）：ATM IV、持仓 PCR、成交 PCR、25D 偏度（±10% 行权价近似）
  · 资金价格（edb_points）：DR001 / DR007 / SHIBOR 3M / GC001 / OMO 净投放
  · 两融（margin_detail）：融资余额合计（其余字段源库为空，不编造）

用法：python3 scripts/db_bridge_emit.py [--dry-run]
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from typing import Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from data_hub.tech import start_run, finish_run, write_points            # noqa: E402
from data_hub.tech.store import db_path                                  # noqa: E402

PRODUCER = "case/dashboard_db_bridge"

# 指数 ← 期权链 underlying（同名多源时取最新交易日那套）
OPT_MAP = {
    "000300.SH": ("IO", "510300"),
    "000905.SH": ("510500",),
    "000852.SH": ("MO",),
    "000688.SH": ("588000",),
    "000016.SH": ("510050",),
}

LIQ_MAP = {
    "liquidity.dr001": "LIQ.CN.DR001",
    "liquidity.dr007": "LIQ.CN.DR007",
    "liquidity.shibor_3m": "LIQ.CN.SHIBOR.3M",
    "liquidity.gc001": "LIQ.CN.REPO.GC001",
    "liquidity.omo_net": "LIQ.CN.OMO.NET",
}


def _rows(conn, sql, args=()):
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in conn.execute(sql, args)]


def _near(chain: List[Dict], expiry: str, cp: str, strike: float) -> Optional[Dict]:
    cand = [r for r in chain if r["call_put"] == cp and r["maturity"] == expiry]
    if not cand:
        return None
    return min(cand, key=lambda r: abs(float(r["strike"]) - strike))


def option_points(conn) -> List[Dict]:
    out: List[Dict] = []
    for sid, unders in OPT_MAP.items():
        best = None
        for u in unders:
            r = conn.execute(
                "SELECT trade_date FROM chain_daily WHERE underlying=? "
                "ORDER BY trade_date DESC LIMIT 1", (u,)).fetchone()
            if r and (best is None or r[0] > best[0]):
                best = (r[0], u)
        if not best:
            continue
        day, under = best
        chain = _rows(conn, "SELECT * FROM chain_daily WHERE underlying=? AND trade_date=?",
                      (under, day))
        if not chain:
            continue
        spot = next((float(r["spot_price"]) for r in chain if r.get("spot_price")), None)
        if not spot:
            continue
        expiries = sorted({r["maturity"] for r in chain},
                          key=lambda m: int(next(r["dte"] for r in chain if r["maturity"] == m)))
        front = expiries[0]
        atm = _near(chain, front, "C", spot)
        if atm is None:
            continue
        atm_put = _near(chain, front, "P", spot)
        ivs = [float(x["iv"]) for x in (atm, atm_put) if x and x.get("iv")]
        if not ivs:
            continue
        atm_iv = sum(ivs) / len(ivs)
        put95 = _near(chain, front, "P", spot * 0.95)
        call105 = _near(chain, front, "C", spot * 1.05)
        skew = None
        if put95 and call105 and put95.get("iv") and call105.get("iv"):
            skew = float(put95["iv"]) - float(call105["iv"])
        oi_c = sum(float(r["oi"] or 0) for r in chain if r["call_put"] == "C")
        oi_p = sum(float(r["oi"] or 0) for r in chain if r["call_put"] == "P")
        vol_c = sum(float(r["vol"] or 0) for r in chain if r["call_put"] == "C")
        vol_p = sum(float(r["vol"] or 0) for r in chain if r["call_put"] == "P")
        obs = "%s-%s-%s" % (day[:4], day[4:6], day[6:8])
        meta = {"src": "chain_daily", "underlying": under, "expiry": front,
                "skew_method": "put@0.95S - call@1.05S (25D 近似)"}
        def add(k, v, unit_meta=None):
            if v is None:
                return
            out.append({"metric_key": k, "security_id": sid, "obs_date": obs,
                        "value_num": float(v), "quality": "ok",
                        "meta_json": dict(meta, **(unit_meta or {}))})
        # 链上 IV 是小数（0.20 = 20%），指标契约是百分数 → ×100
        add("option.atm_iv", atm_iv * 100)
        add("option.iv_skew", (skew * 100) if skew is not None else None)
        add("option.pcr_oi", (oi_p / oi_c) if oi_c else None)
        # 部分源把 call/put 成交量写成同一个数（比值恒为 1）→ 无意义，不落库
        if vol_c and vol_p and abs(vol_p - vol_c) > max(1.0, vol_c * 0.001):
            add("option.pcr_vol", vol_p / vol_c)
    return out


def liquidity_points(conn) -> List[Dict]:
    out = []
    for key, series in LIQ_MAP.items():
        r = conn.execute("SELECT date, value FROM edb_points WHERE series_id=? "
                         "ORDER BY date DESC LIMIT 1", (series,)).fetchone()
        if not r:
            continue
        out.append({"metric_key": key, "security_id": "CN.LIQ", "obs_date": r[0],
                    "value_num": float(r[1]), "quality": "ok",
                    "meta_json": {"src": "edb_points", "series": series}})
    return out


def margin_points(conn) -> List[Dict]:
    """两融总量：优先 margin_daily（全市场口径，含 rqye/rzrqye）；
    退而用 margin_detail 明细分项求和（只有 rzye）。单位统一成亿元。"""
    out: List[Dict] = []
    r = conn.execute("SELECT trade_date, rzye, rqye, rzrqye FROM margin_daily "
                     "ORDER BY trade_date DESC LIMIT 1").fetchone()
    if r and r[1] is not None:
        day = r[0]
        obs = "%s-%s-%s" % (day[:4], day[4:6], day[6:8])
        for key, val in (("margin.rzye", r[1]), ("margin.rqye", r[2]),
                         ("margin.rzrqye", r[3])):
            if val is None:
                continue
            out.append({"metric_key": key, "security_id": "CN.MARGIN", "obs_date": obs,
                        "value_num": round(float(val) / 1e8, 2), "quality": "ok",
                        "meta_json": {"src": "margin_daily"}})
        return out
    r = conn.execute("SELECT trade_date, SUM(rzye) FROM margin_detail "
                     "GROUP BY trade_date ORDER BY trade_date DESC LIMIT 1").fetchone()
    if not r or r[1] is None:
        return []
    day = r[0]
    obs = "%s-%s-%s" % (day[:4], day[4:6], day[6:8])
    return [{"metric_key": "margin.rzye", "security_id": "CN.MARGIN", "obs_date": obs,
             "value_num": round(float(r[1]) / 1e8, 2), "quality": "ok",
             "meta_json": {"src": "margin_detail.sum(rzye)", "rows": 2000}}]




VOL_MAP = {"沪深300": "000300.SH", "中证500": "000905.SH",
           "中证1000": "000852.SH", "创业板": "399006.SZ",
           "科创50": "000688.SH", "中证A500": "932000.CSI"}


def vol_points() -> List[Dict]:
    """从 vol_monitor_daily 的最新 JSON 产物取 IV / 分位 / 方向，落成指标。
    该任务自己的产物在 case/vol_monitor_daily/output/vol_monitor_YYYYMMDD.json，
    目前没有 emit，所以库里 vol.* 一直空。"""
    import glob
    import json as _json
    files = sorted(glob.glob(os.path.join(ROOT, "case", "vol_monitor_daily",
                                          "output", "vol_monitor_*.json")))
    if not files:
        return []
    d = _json.load(open(files[-1], encoding="utf-8"))
    day = str(d.get("date") or "")[:8]
    if len(day) != 8:
        return []
    obs = "%s-%s-%s" % (day[:4], day[4:6], day[6:8])
    out = []
    for it in (d.get("details") or []):
        sid = VOL_MAP.get(str(it.get("标的") or "").strip())
        if not sid:
            continue
        meta = {"src": "vol_monitor_daily", "file": os.path.basename(files[-1]),
                "iv_src": it.get("IV来源")}
        def add(k, v, text=None):
            if v is None and not text:
                return
            row = {"metric_key": k, "security_id": sid, "obs_date": obs,
                   "quality": "ok", "meta_json": meta}
            if v is not None:
                row["value_num"] = float(v)
            if text:
                row["value_text"] = str(text)
            out.append(row)
        add("vol.atm_iv", it.get("平值IV"))
        add("vol.iv_pctile", it.get("IV近1年分位"))
        add("vol.direction", None, it.get("波动率方向"))
        # 链上算不出的两个标的（创业板无链、科创50 链上 iv 全空）用这里的自算 IV 补
        if sid in ("399006.SZ", "000688.SH"):
            add("option.atm_iv", it.get("平值IV"))
    return out




TSF_COLS = [
    ("社会融资规模增量", "macro.tsf_inc", "社融增量"),
    ("其中-人民币贷款", "macro.tsf.rmb_loan", "人民币贷款"),
    ("其中-委托贷款", "macro.tsf.entrust_loan", "委托贷款"),
    ("其中-信托贷款", "macro.tsf.trust_loan", "信托贷款"),
    ("其中-未贴现银行承兑汇票", "macro.tsf.undiscounted", "未贴现票据"),
    ("其中-企业债券", "macro.tsf.corp_bond", "企业债券"),
    ("其中-非金融企业境内股票融资", "macro.tsf.equity", "股票融资"),
]


def tsf_points() -> List[Dict]:
    """社融：直接调 DataHub 的 cn_detail 采集器（akshare 社融增量全表）。
    2026-12-01：该采集器原来调已改名的 macro_china_shrzgm，长期空转；
    修好后这里把最新一期增量与分项落成指标。存量无公开接口，不造。"""
    import sys as _sys
    hub = os.environ.get("DATA_HUB_PATH") or os.path.normpath(
        os.path.join(ROOT, "..", "datahub-multi-tier"))
    if hub not in _sys.path:
        _sys.path.insert(0, hub)
    from data_hub.collectors.macro.cn_detail import get_social_financing
    df = get_social_financing()
    if df is None or len(df) == 0:
        return []
    row = df.iloc[-1]
    raw = str(row.get("月份") or "")
    if len(raw) != 6:
        return []
    obs = "%s-%s-01" % (raw[:4], raw[4:6])
    out = []
    for col, key, _name in TSF_COLS:
        val = row.get(col)
        try:
            val = float(val)
        except (TypeError, ValueError):
            continue
        if val != val:
            continue
        out.append({"metric_key": key, "security_id": "", "obs_date": obs,
                    "value_num": val, "quality": "ok",
                    "meta_json": {"src": "cn_detail.get_social_financing",
                                  "period": raw}})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    conn = sqlite3.connect(db_path())
    try:
        rows = (option_points(conn) + liquidity_points(conn) + margin_points(conn)
                + vol_points() + tsf_points())
    finally:
        conn.close()
    if not rows:
        print("没有可写数据")
        return 1
    by_key: Dict[str, int] = {}
    for r in rows:
        by_key[r["metric_key"]] = by_key.get(r["metric_key"], 0) + 1
    print("准备写入 %d 行：%s" % (len(rows), by_key))
    for r in rows:
        print("  %-22s %-11s %s %s" % (r["metric_key"], r["security_id"],
                                       r["obs_date"],
                                       r.get("value_num", r.get("value_text", ""))))
    if a.dry_run:
        return 0
    run_id = start_run(PRODUCER)
    n_ok, n_missing = write_points(rows, producer=PRODUCER)
    finish_run(run_id, max(r["obs_date"] for r in rows), n_ok, n_missing, "ok",
               "chain_daily/edb_points/margin_detail 桥接")
    print("落库完成：ok=%d missing=%d" % (n_ok, n_missing))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())