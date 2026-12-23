# -*- coding: utf-8 -*-
try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
    from tasks._shared.csv_cache import read_csv_cached
import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
"""用 TuShare report_rc（机构盈利预测）聚合一致预期，计算 PEG 并筛选 PEG≤1.5。

口径：
- 一致预期净利润：同一年度（quarter=YYYYQ4）各机构取"最近一份报告"，再取机构间中位数；
- 2027 增速 = 一致预期 2027 归母净利 / 2026 归母净利 − 1；
- 三年复合 = (一致预期 2029 / 2026)^(1/3) − 1（缺 2029 时用 2028 记两年复合并标注）；
- PEG 主口径 = 前瞻 PE(FY2) ÷ 2027 增速(%)；前瞻 PE 缺失或非正时回退 TTM PE；
- 质量过滤：低基数（NP2026 < 0.5 亿）、增速异常（>200%）、机构覆盖不足（<3 家）、
  预期陈旧（最新报告日距 as_of 超过 180 天）。
"""
import os, sys, json
import numpy as np
import pandas as pd

AS_OF = "2026-11-02"

WORK = (WS + "/ses_gffe5e6ceeb364ffeNZ3DY2SCHDLO20")
sys.path.insert(0, (WS + "/ses_gffe5e9bb55354ffe9Rg1AoYf1k3lwu"))
from ts_http import fetch_many

pool = read_csv_cached(WORK + "/narrow_pool.csv", dtype={"ts_code": str})
V = read_csv_cached(WORK + "/valuation_growth.csv", dtype={"ts_code": str})
CODES = list(pool.ts_code)

RAW = WORK + "/consensus_report_rc.csv"
if os.path.exists(RAW):
    big = read_csv_cached(RAW, dtype={"ts_code": str})
    print("复用已有原始响应：%d 行" % len(big), flush=True)
else:
    res = fetch_many("report_rc", [{"ts_code": c, "start_date": "20260101", "end_date": AS_OF.replace("-", "")} for c in CODES],
                     workers=4, tag="report_rc")
    frames, fail = [], []
    for c, d in zip(CODES, res):
        if isinstance(d, Exception) or d is None or len(d) == 0:
            fail.append(c); continue
        frames.append(d)
    big = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()
    big.to_csv(RAW, index=False, encoding="utf-8-sig")
    json.dump({"fail": fail, "codes": len(CODES)}, open(WORK + "/consensus_fetch_meta.json", "w", encoding="utf-8"), ensure_ascii=False)
    print("取数：成功 %d 只，失败/无数据 %d 只 %s" % (len(frames), len(fail), fail[:8]), flush=True)

big = big.copy()
big["year"] = big["quarter"].astype(str).str.extract(r"^(\d{4})Q4$")[0]
big = big[big["year"].notna() & big["np"].notna() & (big["np"] > 0)]
big["report_date"] = big["report_date"].astype(str)

rows = []
for c, g in big.groupby("ts_code"):
    latest = g.sort_values("report_date").groupby(["year", "org_name"]).tail(1)   # 每机构每年取最近一份
    cons = latest.groupby("year")["np"].median()
    d = {"ts_code": c, "一致预期报告数": int(g.shape[0]), "机构数": int(g.org_name.nunique()),
         "最新报告日": str(g["report_date"].max())[:8]}
    for y in ("2026", "2027", "2028", "2029"):
        d["NP" + y] = cons.get(y, np.nan)
    d["增速2027"] = (d["NP2027"] / d["NP2026"] - 1) * 100 if d["NP2026"] and d["NP2026"] > 0 and pd.notna(d["NP2027"]) else np.nan
    if pd.notna(d["NP2029"]) and d["NP2026"] > 0:
        d["三年复合"] = ((d["NP2029"] / d["NP2026"]) ** (1 / 3) - 1) * 100; d["复合口径"] = "2026→2029 三年"
    elif pd.notna(d["NP2028"]) and d["NP2026"] > 0:
        d["三年复合"] = ((d["NP2028"] / d["NP2026"]) ** (1 / 2) - 1) * 100; d["复合口径"] = "2026→2028 两年"
    else:
        d["三年复合"] = np.nan; d["复合口径"] = ""
    rows.append(d)

C = pd.DataFrame(rows)
m = pool.merge(C, on="ts_code", how="left").merge(
    V[["ts_code", "pe_ttm", "fore_np_yoy", "fore_pe_fy2"]], on="ts_code", how="left")
for _c in ("pe_ttm", "fore_pe_fy2", "增速2027"):
    m[_c] = pd.to_numeric(m[_c], errors="coerce")
m["PEG_2027_ts"] = m["pe_ttm"] / m["增速2027"]
m["PEG_复合_ts"] = m["pe_ttm"] / m["三年复合"]
m["PE口径"] = "iFind PE(TTM) 2026-10-30"

# —— 前瞻 PE 主口径 + 质量过滤 ——
_has_fwd = m["fore_pe_fy2"].notna() & (m["fore_pe_fy2"] > 0)
m["pe_主口径"] = np.where(_has_fwd, m["fore_pe_fy2"], m["pe_ttm"])
m["口径"] = np.where(_has_fwd, "前瞻PE(FY2)÷2027增速", "TTM PE÷2027增速")
m["PEG_主口径"] = np.where(
    (m["pe_主口径"] > 0) & (m["增速2027"] > 0),
    m["pe_主口径"] / m["增速2027"], np.nan)
_rd = pd.to_datetime(m["最新报告日"].astype(str), format="%Y%m%d", errors="coerce")
m["报告陈旧"] = _rd.isna() | (_rd < pd.Timestamp(AS_OF) - pd.Timedelta(days=180))
# report_rc 的 np 单位为亿元（伊利 NP2026=105 对应约 105 亿），故低基数门槛用 0.5 亿
m["低基数"] = m["NP2026"].notna() & (m["NP2026"] < 0.5)
m["增速异常"] = m["增速2027"] > 200

def verdict(r):
    if pd.isna(r["增速2027"]): return "无一致预期"
    if r["增速2027"] <= 0: return "增速为负"
    if pd.isna(r["pe_主口径"]): return "PE缺失"
    if r["pe_主口径"] <= 0: return "亏损(PE<0)"
    if bool(r["低基数"]): return "低基数(不采信)"
    if bool(r["增速异常"]): return "增速异常(不采信)"
    if pd.isna(r["机构数"]) or r["机构数"] < 3: return "覆盖不足(机构<3)"
    if bool(r["报告陈旧"]): return "预期陈旧(>180天)"
    if pd.isna(r["PEG_主口径"]): return "PE/增速不全"
    return "通过(≤1.5)" if r["PEG_主口径"] <= 1.5 else "未通过(>1.5)"

def verdict_old(r):
    if pd.isna(r["PEG_2027_ts"]): return "PE/增速不全"
    return "通过(≤1.5)" if r["PEG_2027_ts"] <= 1.5 else "未通过(>1.5)"

m["PEG结论"] = m.apply(verdict, axis=1)
m["PEG_老口径结论"] = m.apply(verdict_old, axis=1)
m.to_csv(WORK + "/consensus_peg.csv", index=False, encoding="utf-8-sig")

bp = m[m["命中"] != "无"]
print("\n有买点 %d 只（TuShare 一致预期覆盖 %d 只）" % (len(bp), int(bp["增速2027"].notna().sum())))
print("结论分布:", bp["PEG结论"].value_counts().to_dict())
ok = bp[bp["PEG结论"] == "通过(≤1.5)"].sort_values("PEG_主口径")
print("\n=== PEG≤1.5（前瞻 PE 主口径，按 PEG 升序）%d 只" % len(ok))
for i, (_, r) in enumerate(ok.iterrows(), 1):
    print("  %2d. %-8s %-2s PE %7.2f | 2027增速 %+7.1f%% | PEG %6.3f | 三年复合 %s | 买点 %s | 机构 %s 家 | %s" % (
        i, r["名称"], r["命中"], r["pe_主口径"], r["增速2027"], r["PEG_主口径"],
        ("%+.1f%%" % r["三年复合"]) if pd.notna(r["三年复合"]) else "—", r["命中"],
        int(r["机构数"]) if pd.notna(r["机构数"]) else "—", r["口径"]))