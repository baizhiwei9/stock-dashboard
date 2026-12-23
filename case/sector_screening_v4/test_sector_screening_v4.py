# -*- coding: utf-8 -*-
"""板块筛选 v4 离线回归（取数函数全打桩，不联网）。"""
import importlib.util
import os

import pandas as pd


def _load():
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location(
        "sector_screening_v4_fast_test", os.path.join(here, "板块筛选v4_fast.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _df(closes):
    return pd.DataFrame({"date": pd.date_range("2026-01-01", periods=len(closes)),
                         "close": closes})


def test_output_lands_in_out_dir():
    m = _load()
    assert os.path.dirname(m.OUTPUT) == m.OUT_DIR
    assert os.path.basename(m.OUTPUT).startswith("板块筛选v4_")
    assert m.OUTPUT.endswith(".md")


def test_aggregate_flow_sums_last_3_dates_and_takes_latest_leader():
    m = _load()
    raw = pd.DataFrame([
        {"trade_date": "20261218", "ts_code": "881101.TI", "net_amount": 100.0, "lead_stock": "old"},
        {"trade_date": "20261221", "ts_code": "881101.TI", "net_amount": 1.0, "lead_stock": "a"},
        {"trade_date": "20261222", "ts_code": "881101.TI", "net_amount": 2.0, "lead_stock": "b"},
        {"trade_date": "20261223", "ts_code": "881101.TI", "net_amount": 3.0, "lead_stock": "new"},
    ])
    flow, dates = m._aggregate_flow(raw)
    assert dates == ["20261221", "20261222", "20261223"]
    assert flow["881101"]["m3"] == 6.0
    assert flow["881101"]["lead"] == "new"


def test_check_block_qualified():
    m = _load()
    m._board_kline = lambda code: _df([100.0] * 100 + [120.0])
    flow = {"881101": {"m3": 5.0, "lead": "龙头"}}
    r = m.check_block({"code": "881101", "name": "银行", "kind": "行业"}, flow)
    assert r is not None
    assert r["marked"] is False
    assert r["m3"] == 5.0
    assert r["g5"] > 2


def test_check_block_marked_when_trend_not_ok():
    m = _load()
    # 均线持续下行：MA40/MA80 向下
    m._board_kline = lambda code: _df([200.0 - i for i in range(100)])
    flow = {"881101": {"m3": 5.0, "lead": ""}}
    r = m.check_block({"code": "881101", "name": "银行", "kind": "行业"}, flow)
    assert r is not None
    assert r["marked"] is True


def test_check_block_skips_no_inflow_or_short_kline():
    m = _load()
    m._board_kline = lambda code: _df([100.0] * 100)
    assert m.check_block({"code": "1", "name": "x", "kind": "行业"},
                         {"1": {"m3": 0.0}} ) is None
    assert m.check_block({"code": "2", "name": "x", "kind": "行业"}, {}) is None
    m._board_kline = lambda code: _df([100.0] * 50)
    assert m.check_block({"code": "3", "name": "x", "kind": "行业"},
                         {"3": {"m3": 1.0}}) is None


def test_build_report_marks_fallback_caliber():
    m = _load()
    m.TODAY = "2026-12-23"
    txt = m.build_report([{"code": "1"}], [{"code": "1"}], [],
                         [{"name": "板块A", "type": "概念", "top": "龙头",
                           "m3": 3.2, "g5": -1.0}],
                         "当日净流入(回退)", ["2026-12-23"])
    assert "当日净流入(回退)" in txt
    assert "资金背离板块" in txt
    assert "板块A" in txt


def test_board_kline_fallback_forces_previous_year_fetch():
    import sys
    import types
    m = _load()
    short = _df([100.0] * 30)
    long = _df([100.0] * 150)
    calls = []

    def fake_kline(code, years_back=0, force=False):
        calls.append((code, years_back, force))
        return short if years_back == 0 else long

    mods = {}
    for name in ("data_hub", "data_hub.collectors", "data_hub.collectors.stocks",
                 "data_hub.collectors.stocks.sector"):
        mod = types.ModuleType(name)
        mods[name] = mod
    mods["data_hub.collectors.stocks.sector"].get_sector_kline = fake_kline
    old = {k: sys.modules.get(k) for k in mods}
    sys.modules.update(mods)
    try:
        out = m._board_kline("881101")
    finally:
        for k, v in old.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    assert len(out) == len(long)
    assert calls == [("881101", 0, False), ("881101", 1, True)]


def test_fetch_flows_keeps_one_api_when_other_fails():
    import sys
    import types
    m = _load()
    calls = []

    class FakeTS:
        def query(self, api, **kwargs):
            calls.append(api)
            if api == "moneyflow_cnt_ths":
                raise RuntimeError("concept api down")
            return pd.DataFrame([
                {"trade_date": "20261223", "ts_code": "881101.TI",
                 "net_amount": 2.5, "lead_stock": "龙头"},
            ])

    mods = {}
    for name in ("data_hub", "data_hub.core", "data_hub.core.sources",
                 "data_hub.core.sources.tushare_source"):
        mods[name] = types.ModuleType(name)
    mods["data_hub.core.sources.tushare_source"].TushareSource = FakeTS
    old = {k: sys.modules.get(k) for k in mods}
    sys.modules.update(mods)
    try:
        flow, dates, label = m.fetch_flows()
    finally:
        for k, v in old.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    assert calls == ["moneyflow_ind_ths", "moneyflow_cnt_ths"]
    assert flow["881101"]["m3"] == 2.5
    assert dates == ["20261223"]
    assert "净流入" in label
