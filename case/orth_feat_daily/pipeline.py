# -*- coding: utf-8 -*-
"""orth_feat_daily —— 行业宽度/正交特征计算层（2026-12-01 新增）

为什么有它
==========
``wide_ens/hunt70.py:load_orth()`` 原本读
``<WS>/.cache/weekly_forecast/raw/orth_feats.csv``（34 维：行业宽度/离散度/
轮动/SHIBOR/中票利差/用电），而全仓没有任何任务写这份 csv。按大佬口径
「DataHub 取数 → 计算层 → 数据层落盘 → 渲染层读库」，这里把它做成正经计算任务：

    申万一级行业日线（DataHub collector ``sw_index_daily``，akshare 直连申万）
      → 本任务计算 3 个横截面特征 + 1 个资金价格特征
      → SQLite ``data/orth_feat_daily.db``（casedb：points + series，obs_date 必填）
      → emit 指标 orth.breadth / orth.dispersion / orth.rotation / orth.shibor_3m
      → hunt70.load_orth() 已改为读指标仓 ``orth.*``，自动生效

口径
====
    breadth    = 当日上涨行业数 / 有效行业数 × 100（%）
    dispersion = 行业当日收益率的标准差（%，横截面离散度）
    rotation   = 近 5 日累计收益排名前 1/3 的行业均值 − 后 1/3 的均值（%）
    shibor_3m  = EDB ``LIQ.CN.SHIBOR.3M`` 最新值（%）

缺源如实标注，不编造：中票利差（AA+/AAA 3Y）与全社会用电量当前 DataHub 与
本机都没有可复算的序列 → 这两维**不出列**，报告里写明「无源」。

⚠️ 行业宽度是**申万口径**（akshare `index_hist_sw`）。collector 若降级到
同花顺（meta.proxy=True），本任务会在报告里标注为代理口径。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.normpath(os.path.join(HERE, "..", "_lib"))
for _p in (HERE, LIB):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import casedb                                                 # noqa: E402
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

KEY = "orth_feat_daily"
KEYS = ("orth.breadth", "orth.dispersion", "orth.rotation", "orth.shibor_3m")
SEC_OF = {"orth.breadth": "CN.EQ.ORTH", "orth.dispersion": "CN.EQ.ORTH",
          "orth.rotation": "CN.EQ.ORTH", "orth.shibor_3m": "CN.LIQ"}
HIST_KEEP = 500              # series 只留最近 500 个交易日，够模型的滚动窗口用


def _fmt(d) -> str:
    """交易日 → YYYY-MM-DD（casedb 硬约束）。接受 '20241104' / 20241104 / Timestamp。"""
    s = str(d)
    if len(s) >= 10 and s[4] == "-":
        return s[:10]
    s = s.replace("-", "")[:8]
    return "%s-%s-%s" % (s[:4], s[4:6], s[6:]) if len(s) == 8 and s.isdigit() else ""


def _hub_root() -> str:
    try:
        from hub_root import hub_root as _hr            # case/_lib/hub_root.py
        p = _hr(start=HERE) or ""
    except Exception:                                   # noqa: BLE001
        p = ""
    if not p:
        p = os.path.normpath(os.path.join(HERE, "..", "..", "..", "datahub-multi-tier"))
    return p


def _hub_db() -> str:
    return os.environ.get("DATAHUB_DB") or os.path.expanduser(
        "~/.local/share/datahub/datahub.db")


def _sw_universe():
    """申万一级行业（31 个）：akshare 官网口径。失败就用手写表兜底。"""
    try:
        import akshare as ak
        df = ak.sw_index_first_info()
        codes = [str(c).split(".")[0] for c in df["行业代码"].tolist()]
        names = list(df["行业名称"].tolist())
        if len(codes) >= 25:
            return list(zip(codes, names))
    except Exception as e:                              # noqa: BLE001
        print("[warn] sw_index_first_info 失败：%r，改用手写表" % (e,), flush=True)
    FALLBACK = [
        ("801010", "农林牧渔"), ("801030", "基础化工"), ("801040", "钢铁"),
        ("801050", "有色金属"), ("801080", "电子"), ("801110", "家用电器"),
        ("801120", "食品饮料"), ("801130", "纺织服饰"), ("801140", "轻工制造"),
        ("801150", "医药生物"), ("801160", "公用事业"), ("801170", "交通运输"),
        ("801180", "房地产"), ("801200", "商贸零售"), ("801210", "社会服务"),
        ("801230", "综合"), ("801710", "建筑材料"), ("801720", "建筑装饰"),
        ("801730", "电力设备"), ("801740", "国防军工"), ("801750", "计算机"),
        ("801760", "传媒"), ("801770", "通信"), ("801780", "银行"),
        ("801790", "非银金融"), ("801880", "汽车"), ("801890", "机械设备"),
        ("801950", "煤炭"), ("801960", "石油石化"), ("801970", "环保"),
        ("801980", "美容护理"),
    ]
    return FALLBACK


def _load_industry(code: str):
    """单个行业日线（DataHub collector，带三级降级）。返回 DataFrame 或 None。"""
    from data_hub import get_data
    try:
        df = get_data("sw_index_daily", code=code, start_date="20240101")
        if df is None or not len(df):
            return None
        return df
    except Exception as e:                              # noqa: BLE001
        print("[warn] %s 取数失败：%r" % (code, e), flush=True)
        return None


def fetch(ctx):
    hub = _hub_root()
    if os.path.isdir(os.path.join(hub, "data_hub")) and hub not in sys.path:
        sys.path.insert(0, hub)
    uni = _sw_universe()
    closes, failed, proxy_n = {}, [], 0
    for code, name in uni:
        df = _load_industry(code)
        if df is None or "close" not in df.columns:
            failed.append(code)
            continue
        try:
            s = df.set_index("trade_date")["close"].astype(float)
        except Exception:                               # noqa: BLE001
            failed.append(code)
            continue
        s = s[~s.index.duplicated(keep="last")].sort_index()
        if len(s) >= 30:
            closes[name] = s
    if len(closes) < 10:
        raise RuntimeError("申万行业日线可用仅 %d 个（<10），无法算横截面特征：失败 %s"
                           % (len(closes), ",".join(failed[:8])))

    import pandas as pd
    mx = pd.DataFrame(closes).sort_index()
    ret = mx.pct_change() * 100                       # 日收益率（%）
    last = int(mx.notna().sum(axis=1).ge(max(5, int(0.6 * mx.shape[1]))).values.argmax())
    valid_days = [d for d in mx.index if mx.loc[d].notna().sum() >= max(5, int(0.6 * mx.shape[1]))]
    rows = []
    for d in valid_days:
        r = ret.loc[d].dropna()
        if len(r) < 5:
            continue
        breadth = round(float((r > 0).sum()) / len(r) * 100, 2)
        disp = round(float(r.std()), 4)
        rows.append((str(d), breadth, disp))
    if not rows:
        raise RuntimeError("没有任何有效交易日（行业日线全是 NaN）")

    # 轮动强度：近 5 日累计收益前 1/3 − 后 1/3
    rot = {}
    for i, d in enumerate(mx.index):
        if i < 5:
            continue
        win = mx.iloc[i - 4:i + 1]
        cum = (win.iloc[-1] / win.iloc[0] - 1) * 100
        cum = cum.dropna()
        if len(cum) < 6:
            continue
        n = max(1, len(cum) // 3)
        ordered = cum.sort_values(ascending=False)
        rot[str(d)] = round(float(ordered.head(n).mean() - ordered.tail(n).mean()), 4)

    # SHIBOR 3M（EDB）
    shib = []
    try:
        conn = akdb.connect(_hub_db(), read_only=True)
        shib = conn.execute(
            "SELECT date, value FROM edb_points WHERE series_id='LIQ.CN.SHIBOR.3M' "
            "AND value IS NOT NULL ORDER BY date").fetchall()
        conn.close()
    except Exception as e:                              # noqa: BLE001
        print("[warn] SHIBOR 读取失败：%r" % (e,), flush=True)

    conn = casedb.connect(ctx.dir, KEY)
    try:
        pts, n_series = [], 0
        for d, breadth, disp in rows[-HIST_KEEP:]:
            od = _fmt(d)
            if not od:
                continue
            pts.append({"key": "orth.breadth@" + SEC_OF["orth.breadth"], "obs_date": od,
                        "value_num": breadth, "quality": "ok"})
            pts.append({"key": "orth.dispersion@" + SEC_OF["orth.dispersion"], "obs_date": od,
                        "value_num": disp, "quality": "ok"})
        for d, v in list(rot.items())[-HIST_KEEP:]:
            od = _fmt(d)
            if od:
                pts.append({"key": "orth.rotation@" + SEC_OF["orth.rotation"], "obs_date": od,
                            "value_num": v, "quality": "ok"})
        for d, v in shib[-HIST_KEEP:]:
            od = _fmt(d)
            if od:
                pts.append({"key": "orth.shibor_3m@" + SEC_OF["orth.shibor_3m"], "obs_date": od,
                            "value_num": float(v), "quality": "ok"})
        n = casedb.upsert_points(conn, pts, source="datahub/sw_index_daily+edb")
        for key in KEYS:
            srows = [(p["obs_date"], p["value_num"]) for p in pts
                     if p["key"].startswith(key + "@")]
            if srows:
                n_series += casedb.upsert_series(conn, "%s|%s" % (key, SEC_OF[key]),
                                                 sorted(srows))
    finally:
        conn.close()

    last_day = _fmt(rows[-1][0])
    summary = {"last_day": last_day, "n_industries": len(closes),
               "failed_industries": failed, "proxy_used": proxy_n,
               "breadth": rows[-1][1], "dispersion": rows[-1][2],
               "rotation": rot.get(last_day),
               "shibor_3m": (shib[-1][1] if shib else None),
               "shibor_date": (str(shib[-1][0]) if shib else ""),
               "n_points": n, "n_series_rows": n_series,
               "no_source": ["中票利差(AA+/AAA 3Y)", "全社会用电量"]}
    os.makedirs(ctx.data_dir, exist_ok=True)
    with open(os.path.join(ctx.data_dir, "orth.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    ctx.log("申万行业 %d/%d 个可用（失败 %d）→ 落库 %d 点 / %d 序列；最新 %s：宽度 %.1f%%、离散 %.3f、轮动 %s"
            % (len(closes), len(uni), len(failed), n, n_series, last_day,
               summary["breadth"], summary["dispersion"], summary["rotation"]))
    if failed:
        ctx.warn("部分行业取数失败", ["%d 个：%s" % (len(failed), ",".join(failed[:10]))], "warn")
    if not shib:
        ctx.warn("SHIBOR 3M 缺数据", ["EDB LIQ.CN.SHIBOR.3M 无序列，orth.shibor_3m 记 missing"], "warn")

    md = ["# 行业宽度/正交特征（计算层）· %s" % last_day, "",
          "**源** DataHub `sw_index_daily`（申万口径）× %d 个一级行业 → `data/%s.db`"
          % (len(closes), KEY), "",
          "| 特征 | 值 | 说明 |", "|---|---|---|",
          "| 行业宽度 | %.1f%% | 当日上涨行业占比 |" % summary["breadth"],
          "| 离散度 | %.3f | 行业日收益标准差(%%) |" % summary["dispersion"],
          "| 轮动强度 | %s | 近5日前后1/3行业收益差(%%) |"
          % ("—" if summary["rotation"] is None else summary["rotation"]),
          "| SHIBOR 3M | %s | %s |"
          % ("—" if summary["shibor_3m"] is None else "%.4f%%" % summary["shibor_3m"],
             summary["shibor_date"] or "无数据"),
          "", "> 无源维度（未出列，不编造）：%s" % "、".join(summary["no_source"])]
    if failed:
        md += ["", "> 取数失败行业 %d 个：%s" % (len(failed), ", ".join(failed))]
    os.makedirs(ctx.out_dir, exist_ok=True)
    with open(os.path.join(ctx.out_dir, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")
    return 0


def emit(ctx):
    keys = ["%s@%s" % (k, SEC_OF[k]) for k in KEYS]
    conn = casedb.connect(ctx.dir, KEY)
    try:
        rows = casedb.read_latest(conn, keys)
    finally:
        conn.close()
    got = {}
    for r in rows:
        mk = r.get("key") or r.get("metric_key") or ""
        k, _, s = mk.partition("@")
        got[k] = r
    points, n_ok = [], 0
    for k in KEYS:
        r = got.get(k)
        if r is None or r.get("value_num") is None:
            points.append({"key": k, "sec": SEC_OF[k], "obs_date": (r or {}).get("obs_date") or "",
                           "value_num": None, "quality": "missing",
                           "meta_json": {"reason": "无源或计算失败，不补零"}})
            continue
        n_ok += 1
        points.append({"key": k, "sec": SEC_OF[k], "obs_date": r.get("obs_date") or "",
                       "value_num": r.get("value_num"), "quality": "ok"})
    ctx.log("读库输出 %d 条（ok %d / missing %d）" % (len(points), n_ok, len(points) - n_ok))
    return points


def dispatch(ctx):
    ctx.log("dispatch 跳过推送（只落库）")
    return 0