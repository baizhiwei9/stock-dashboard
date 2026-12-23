# -*- coding: utf-8 -*-
"""DataHub / EDB 取数入口（本工程唯一的取数通道）
==================================================

原则
----
本工程**不再直连 TuShare 网关、不再自建 requests 调用**：所有数据（两融汇总、
个股两融明细、每日指标、ETF 份额与价格、指数日线、涨跌停家数、股票基础信息、
申万行业映射、交易日历）一律经 EDB 数据集接口取得。

2026-12 起 EDB 实现已从公开仓 ``data_hub.edb`` 迁到私有包 ``ak_data.edb``
（见 ak-data 仓 ``MIGRATION.md`` W3 波次）；本模块优先 ``ak_data.edb``，
仅在其缺失时回退旧的 ``data_hub.edb``。两个包的接口完全一致：
``get_dataset_result(dataset_id, **params)`` → ``{ok, data, error, ...}``。

- 取数实现：``ak_data/edb/fetchers/market_flow.py``（数据集口径）
- 取数通道：统一数据源（统一凭据、代理与降级、全局串行限流）；本工程不自建 HTTP
- 接口定义：``ak_data/edb/datasets.py`` → ``edb.get_dataset`` / ``get_dataset_result``

仓库定位
--------
先按 ``case/_lib`` 的统一解析（``hub_root.py`` / ``akdata_root.py``，与 ``case/*``
任务同一口径）：环境变量 → 成员根同级 checkout → 已安装包反推；再叠加本机显式候选
（``EDB_REPO``/``DATAHUB_ROOT`` 等 → 成员根与其上一层的 ``datahub-multi-tier`` /
``datahub-three-tier`` / ``ak-data``）。

特别注意 ``DUMATE_WORKSPACE`` 在调度环境里指向**会话目录**（``ses_*``），直接拿它拼
``<ws>/projects/datahub-three-tier`` 必然落空（2026-12-23 两融任务即因此报
「未找到 DataHub 仓库」）——这里先剥掉 ``ses_*`` 层级再当工作区根用。
两者都尽力解析，缺哪个在真正 import 时给出明确报错（不静默连错库）。
同时把工作区 ``py_deps`` 加入 ``sys.path``（部分数据源依赖其内置库）。

取数失败的语义
--------------
``get_dataset_result`` 返回 ``ok=False`` 时本模块**抛 RuntimeError**，
由 run_daily 统一记录并中止该子步骤——不返回空 DataFrame 冒充「当日无数据」，
避免把断供写成「融资余额为 0」这种假结论。
"""

from __future__ import annotations

import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(os.path.dirname(HERE))          # stock-dashboard 仓库根


def _workspace_bases() -> List[str]:
    """返回「成员根」（如 ``projects/AnchorStructor``）与「工作区根」，不猜任意上层目录。"""
    out: List[str] = []

    def _push(p: str) -> None:
        p = os.path.normpath(p or "")
        if p and os.path.isdir(p) and p not in out:
            out.append(p)

    cur = HERE
    for _ in range(6):
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
        if any(os.path.isdir(os.path.join(cur, n)) for n in
               ("datahub-multi-tier", "datahub-three-tier", "ak-data", "ak-data-master")):
            _push(cur)

    ws = (os.environ.get("DUMATE_WORKSPACE") or "").strip()
    if ws:
        ws = os.path.abspath(ws)
        if os.path.basename(ws).startswith("ses_"):       # 会话目录 → 工作区根
            ws = os.path.dirname(ws)
        _push(ws)
    if out:
        _push(os.path.dirname(out[0]))                    # 成员根的上一层（工作区根）
    return out


_BASES = _workspace_bases()
WORKSPACE = _BASES[0] if _BASES else os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
PY_DEPS = next((os.path.join(b, "py_deps") for b in list(_BASES) + [WORKSPACE]
                if os.path.isdir(os.path.join(b, "py_deps"))),
               os.path.join(WORKSPACE, "py_deps"))

# DataHub / AK Data 根：优先用 case/_lib 的统一解析（环境变量 → 同级 checkout → 已安装包）
try:
    _lib = os.path.join(REPO_ROOT, "case", "_lib")
    if os.path.isdir(_lib) and _lib not in sys.path:
        sys.path.insert(0, _lib)
    from hub_root import hub_root as _hub_root
    from akdata_root import akdata_root as _akdata_root
    _HUB_UNIFIED = _hub_root(__file__)
    _AK_UNIFIED = _akdata_root(__file__)
except Exception:  # noqa: BLE001  解析器不可用不致命，下面按显式候选继续找
    _HUB_UNIFIED = ""
    _AK_UNIFIED = ""

_REPO_ENV = tuple((os.environ.get(n) or "").strip() for n in
                  ("EDB_REPO", "DATAHUB_ROOT", "DATA_HUB_PATH", "DATAHUB_DIR"))
_CANDIDATES: List[str] = [p for p in _REPO_ENV if p] + [_HUB_UNIFIED]
for _b in _BASES:
    _CANDIDATES += [
        os.path.join(_b, "datahub-multi-tier"),
        os.path.join(_b, "projects", "AnchorStructor", "datahub-multi-tier"),
        os.path.join(_b, "projects", "datahub-multi-tier"),
        os.path.join(_b, "datahub-three-tier"),
        os.path.join(_b, "projects", "datahub-three-tier"),
    ]

# AK Data 根（EDB 实现的现归属地）
_AK_ENV = tuple((os.environ.get(n) or "").strip() for n in
                ("AK_DATA_ROOT", "AKDATA_ROOT", "AK_DATA_DIR", "EDB_REPO"))
_AK_CANDIDATES: List[str] = [p for p in _AK_ENV if p] + [_AK_UNIFIED]
for _b in _BASES:
    _AK_CANDIDATES += [
        os.path.join(_b, "ak-data"),
        os.path.join(_b, "ak-data-master"),
        os.path.join(_b, "projects", "AnchorStructor", "ak-data"),
        os.path.join(_b, "projects", "ak-data"),
    ]

# 兜底：工作区 / 会话目录下已挂好的部署副本（ses_*/_dh、ses_*/_ak）
for _b in _BASES:
    try:
        for _name in sorted(os.listdir(_b)):
            if _name.startswith("ses_"):
                _p = os.path.join(_b, _name, "_dh")
                if os.path.isdir(os.path.join(_p, "data_hub")):
                    _CANDIDATES.append(_p)
                _p = os.path.join(_b, _name, "_ak")
                if os.path.isdir(os.path.join(_p, "ak_data")):
                    _AK_CANDIDATES.append(_p)
    except OSError:
        pass

EDB_REPO = next((p for p in _CANDIDATES if p and os.path.isdir(os.path.join(p, "data_hub"))), "")
AK_REPO = next((p for p in _AK_CANDIDATES if p and os.path.isdir(os.path.join(p, "ak_data"))), "")
_READY = False
_edb = None
_EDB_PKG = ""


class DataUnavailable(RuntimeError):
    """数据取数失败（上游断供 / 接口无该日数据 / 参数错误）。"""


def _ensure() -> Any:
    """挂上 AK Data / DataHub 根与 py_deps，优先导入 ``ak_data.edb``。

    首选 ``ak_data.edb``（EDB 现归属）；其缺失时回退 ``data_hub.edb``，
    两者都不可用时抛 :class:`DataUnavailable` 并列出已探测的根。
    """
    global _READY, _edb, _EDB_PKG
    if _READY:
        return _edb
    for p in (AK_REPO, EDB_REPO, PY_DEPS):
        if p and os.path.isdir(p) and p not in sys.path:
            sys.path.insert(0, p)
    try:
        from ak_data import edb  # noqa: E402  （必须在路径注入之后导入）
        _EDB_PKG = "ak_data.edb"
    except ModuleNotFoundError:
        try:
            from data_hub import edb  # noqa: E402
            _EDB_PKG = "data_hub.edb"
        except ModuleNotFoundError as exc:
            raise DataUnavailable(
                "未找到 EDB 实现（ak_data.edb 优先，回退 data_hub.edb）："
                f"{exc}；AK Data 根候选 {[p for p in _AK_CANDIDATES if p] or '（空）'}；"
                f"DataHub 根候选 {[p for p in _CANDIDATES if p] or '（空）'}"
            ) from exc
    _edb = edb
    _READY = True
    return edb


def dataset(dataset_id: str, **params) -> pd.DataFrame:
    """取一个 EDB 数据集；失败抛 :class:`DataUnavailable`（带接口原始错误）。

    Args:
        dataset_id: EDB 数据集编号，如 ``CN.MARKET.MARGIN.DETAIL``。
        **params: 数据集参数（``trade_date`` / ``codes`` / ``start_date`` / ``end_date``）。

    Returns:
        pandas.DataFrame: 数据集结果（可能为空表，空表语义见各数据集说明）。
    """
    edb = _ensure()
    r = edb.get_dataset_result(dataset_id, **params)
    if not r["ok"]:
        raise DataUnavailable(f"{dataset_id} 取数失败：{r['error']}")
    return r["data"]


def dataset_result(dataset_id: str, **params) -> Dict[str, Any]:
    """取数据集并返回完整结果字典（不抛异常），供需要记录来源/失败的场景。"""
    edb = _ensure()
    return edb.get_dataset_result(dataset_id, **params)


# ---------------- 业务封装（列名与既有工程保持一致） ----------------
def trade_calendar(start_date: str, end_date: str) -> List[int]:
    """交易日历（开盘日），返回升序 ``int`` 列表。"""
    df = dataset("CN.MARKET.CAL.TRADE", start_date=str(start_date), end_date=str(end_date))
    if df.empty:
        raise DataUnavailable("交易日历为空")
    return [int(x) for x in df["cal_date"]]


def margin_summary(start_date: str, end_date: str) -> pd.DataFrame:
    """两融汇总（分交易所原始行，含 exchange_id）。"""
    return dataset("CN.MARKET.MARGIN.SUMMARY", start_date=str(start_date), end_date=str(end_date))


def margin_detail_day(trade_date: str) -> pd.DataFrame:
    """单日个股两融明细（列：ts_code/trade_date/rzye/rqye/rzmre/rzche/rzrqye/rqyl/rqchl）。"""
    return dataset("CN.MARKET.MARGIN.DETAIL", trade_date=str(trade_date))


def daily_basic_day(trade_date: str) -> pd.DataFrame:
    """单日全市场每日指标（列含 close/circ_mv/total_mv/float_share/turnover_rate）。"""
    return dataset("CN.MARKET.BASIC.DAILY", trade_date=str(trade_date))


def limit_counts_day(trade_date: str) -> Dict[str, Any]:
    """单日涨跌停家数：``{trade_date, up_limit, down_limit, broken, empty}``。"""
    df = dataset("CN.MARKET.LIMIT.COUNTS", trade_date=str(trade_date))
    if df.empty:
        raise DataUnavailable(f"涨跌停家数为空：{trade_date}")
    return df.iloc[0].to_dict()


def stock_basic() -> pd.DataFrame:
    """全市场股票基础信息。"""
    return dataset("CN.MARKET.STOCK.BASIC")


def industry_map() -> pd.DataFrame:
    """申万一级行业映射（ts_code / l1_name / name）。"""
    return dataset("CN.MARKET.INDUSTRY.SW")


def etf_share(codes: Sequence[str], start_date: str, end_date: str) -> pd.DataFrame:
    """多只 ETF 份额（fund_share 口径）。"""
    return dataset("CN.MARKET.ETF.SHARE", codes=list(codes),
                   start_date=str(start_date), end_date=str(end_date))


def etf_price(codes: Sequence[str], start_date: str, end_date: str) -> pd.DataFrame:
    """多只 ETF 行情（fund_daily 优先，缺失退 fund_nav）。"""
    return dataset("CN.MARKET.ETF.PRICE", codes=list(codes),
                   start_date=str(start_date), end_date=str(end_date))


def index_daily(codes: Sequence[str], start_date: str, end_date: str) -> pd.DataFrame:
    """多只指数日线（含 amount 千元）。"""
    return dataset("CN.MARKET.INDEX.DAILY", codes=list(codes),
                   start_date=str(start_date), end_date=str(end_date))


# ---------------- 兼容层：老脚本的 (fields, items) 调用形式 ----------------
_API_TO_DATASET = {
    "trade_cal": "CN.MARKET.CAL.TRADE",
    "margin": "CN.MARKET.MARGIN.SUMMARY",
    "margin_detail": "CN.MARKET.MARGIN.DETAIL",
    "daily_basic": "CN.MARKET.BASIC.DAILY",
    "fund_share": "CN.MARKET.ETF.SHARE",
    "fund_daily": "CN.MARKET.ETF.PRICE",
    "fund_nav": "CN.MARKET.ETF.PRICE",
    "index_daily": "CN.MARKET.INDEX.DAILY",
    "limit_list_d": "CN.MARKET.LIMIT.COUNTS",
    "stock_basic": "CN.MARKET.STOCK.BASIC",
    "index_classify": "CN.MARKET.INDUSTRY.SW",
    "index_member_all": "CN.MARKET.INDUSTRY.SW",
}


def call(api: str, params: Optional[Dict[str, Any]] = None) -> Tuple[List[str], List[list]]:
    """兼容老调用形式：返回 ``(fields, items)``，数据仍来自 DataHub/EDB。

    仅供历史诊断脚本使用，正式流水线请直接调用上面的业务函数。
    接口未映射时报错而不是静默返回空。
    """
    params = dict(params or {})
    did = _API_TO_DATASET.get(api)
    if did is None:
        raise DataUnavailable(f"未映射的取数接口: {api}（请先在 EDB 数据集层登记）")
    # 老参数名差异：fund_share/fund_daily 用 ts_code 单只，数据集用 codes 列表
    if "ts_code" in params and "codes" not in params:
        params["codes"] = [params.pop("ts_code")]
    # trade_cal 多一个 exchange 参数，数据集固定 SSE
    params.pop("exchange", None)
    df = dataset(did, **params)
    return list(df.columns), df.values.tolist()


def probe() -> Dict[str, Any]:
    """连通性自检：返回仓库路径、数据集数量与交易日历最小可用性。"""
    edb = _ensure()
    out = {"repo": EDB_REPO, "datasets": len(edb.list_datasets())}
    try:
        out["calendar_days"] = len(trade_calendar("20261101", "20261114"))
        out["ok"] = True
    except Exception as exc:
        out["ok"] = False
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


if __name__ == "__main__":
    import json

    print(json.dumps(probe(), ensure_ascii=False, indent=1))