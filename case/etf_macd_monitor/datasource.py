# -*- coding: utf-8 -*-
"""栏目四取数层：统一走 DataHub（AK Data / EDB 数据集接口）
=============================================================
口径（与主链路一致）
--------------------
本工程**不直连** AKShare / TuShare 网关，也不内置任何 token、代理地址：ETF 份额、
ETF 行情、指数日线一律经 DataHub 的 EDB 数据集接口取得，由 DataHub 侧统一凭据、
代理与降级：

    NAV（元/份）    CN.MARKET.ETF.PRICE   字段 close（DataHub 优先 fund_daily，缺失退 fund_nav）
    份额（份）      CN.MARKET.ETF.SHARE   字段 fd_share（单位万份，本层 ×1e4 换成份）
    指数点位（点）  CN.MARKET.INDEX.DAILY 字段 close

数据集编号与字段定义见 ``ak_data/edb/datasets.py``；取数失败抛 ``DataUnavailable``，
**不返回空表冒充「当日无数据」**，由 run_chain / run_daily 记录并跳过该宽基。

落盘
----
``data/raw/<宽基>_panel.csv``：该宽基当次取到的 (trade_date, ts_code, nav, share)。
``data/raw/<宽基>_panel.src.json``：本次每只 ETF 的实际通道与行数（供报告/审计引用）。
"""
from __future__ import annotations

import json
import os
import sys

import pandas as pd

import _paths

_paths.bootstrap()

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, "data", "raw")

DS_SHARE = "CN.MARKET.ETF.SHARE"
DS_PRICE = "CN.MARKET.ETF.PRICE"
DS_INDEX = "CN.MARKET.INDEX.DAILY"

_AK_ENV = ("AK_DATA_ROOT", "EDB_REPO", "DATA_HUB_PATH", "DATAHUB_DIR")


class DataUnavailable(RuntimeError):
    """DataHub 取数失败（区别于「当日确实无数据」）。"""


_EDB = None


def _ak_roots():
    """ak_data 仓库根候选（按优先级）。必须先定位再导入：pylibs 里可能装了旧副本，
    其 EDB 指向别的库文件（实测无 ETF 数据），先 import 会命中它而静默取到空表。"""
    cands = []
    for k in _AK_ENV:
        v = (os.environ.get(k) or "").strip()
        if v:
            cands.append(os.path.abspath(v))
    ws = _paths.workspace()
    if ws:
        cands += [os.path.join(ws, "ak-data"), os.path.join(ws, "projects", "ak-data"),
                  os.path.join(ws, "projects", "AnchorStructor", "ak-data")]
    out = []
    for d in cands:
        if d and d not in out and os.path.isdir(os.path.join(d, "ak_data", "edb")):
            out.append(d)
    return out


def _edb():
    """取得 ak_data.edb 模块：先把仓库根插到 sys.path 最前，再导入。"""
    global _EDB
    if _EDB is not None:
        return _EDB
    roots = _ak_roots()
    if not roots:
        raise DataUnavailable(
            "找不到 ak_data.edb（DataHub 数据层）：可设 AK_DATA_ROOT/EDB_REPO 指向 ak-data 仓库")
    for d in reversed(roots):             # 逆序插到 0 位，使首个候选排在 sys.path 最前
        if d in sys.path:
            sys.path.remove(d)
        sys.path.insert(0, d)
    try:
        from ak_data import edb          # noqa: WPS433
    except Exception as e:                # noqa: BLE001
        raise DataUnavailable(
            f"导入 ak_data.edb 失败（根：{roots}）：{e}") from e
    mod_file = getattr(edb, "__file__", "")
    if roots and os.path.abspath(mod_file).find(os.path.abspath(roots[0])) != 0:
        raise DataUnavailable(f"导入到的 ak_data 不是仓库本体：{mod_file}（期望 {roots[0]}）")
    _EDB = edb
    return edb


def _query(dataset_id, codes, start, end, columns):
    r = _edb().get_dataset_result(dataset_id, codes=list(codes),
                                  start_date=str(start), end_date=str(end))
    if not r.get("ok"):
        raise DataUnavailable(f"{dataset_id} 取数失败：{r.get('error')}")
    df = r.get("data") if r.get("data") is not None else r.get("df")
    if df is None or df.empty:
        raise DataUnavailable(f"{dataset_id} 返回空表（{start}~{end}，{len(codes)} 只）")
    df = df.copy()
    df["trade_date"] = pd.to_numeric(df["trade_date"], errors="coerce").astype("Int64")
    for c in columns:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.dropna(subset=["trade_date"])


def fetch_panel(codes, start, end, cache=True):
    """取一组 ETF 的 (nav, share) 面板。

    返回 ``{"panel": DataFrame[trade_date, ts_code, nav, share], "meta": {...}}``；
    nav 单位元/份（ETF 收盘价），share 单位份（fd_share 万份 ×1e4）。
    """
    os.makedirs(RAW, exist_ok=True)
    sh = _query(DS_SHARE, codes, start, end, ["fd_share"])
    px = _query(DS_PRICE, codes, start, end, ["close"])

    sh = sh[["ts_code", "trade_date", "fd_share"]].rename(columns={"fd_share": "share"})
    px = px[["ts_code", "trade_date", "close"]].rename(columns={"close": "nav"})
    sh["share"] = sh["share"] * 1e4                      # 万份 -> 份
    panel = sh.merge(px, on=["ts_code", "trade_date"], how="inner")
    if panel.empty:
        raise DataUnavailable("份额与行情无重叠交易日，无法构建总市值序列")

    meta = {"datasets": [DS_SHARE, DS_PRICE],
            "rows": int(len(panel)),
            "codes": sorted(panel["ts_code"].unique().tolist()),
            "missing_codes": sorted(set(codes) - set(panel["ts_code"].unique())),
            "first": int(panel["trade_date"].min()), "last": int(panel["trade_date"].max()),
            "note": "nav=ETF 收盘价（DataHub 优先 fund_daily、缺失退 fund_nav）；share=fund_share 万份×1e4"}
    return {"panel": panel.sort_values(["ts_code", "trade_date"]).reset_index(drop=True),
            "meta": meta}


def fetch_index(codes, start, end):
    """取指数日线收盘（点）。返回 DataFrame[trade_date, ts_code, close]。"""
    df = _query(DS_INDEX, codes, start, end, ["close"])
    return df[["ts_code", "trade_date", "close"]]


def save_audit(name, meta):
    os.makedirs(RAW, exist_ok=True)
    p = os.path.join(RAW, f"{name}_panel.src.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
    return p


if __name__ == "__main__":
    cfg = json.load(open(os.path.join(HERE, "config", "etfs.json"), encoding="utf-8"))
    for name, info in cfg["indices"].items():
        r = fetch_panel(info["etfs"], 20260601, 20261231)
        m = r["meta"]
        print(f"{name:<6} rows={m['rows']} {m['first']}~{m['last']} "
              f"缺={m['missing_codes'] or '无'}")