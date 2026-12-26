# -*- coding: utf-8 -*-
"""缠论信号字段口径消费方回归测试（不依赖上游真实数据）。

上游 PR #351/#352 后：价格=端点行收盘（结构买/卖点价）、确认价=确认行收盘、
行号/确认行号=确认行、端点行号=分型端点行。消费方应：
- 用 价格 做买/卖点有效性/结构价；
- 用 端点行号 做结构行号匹配/去重排序；
- 用 确认行号/行号 判信号新鲜度。
"""
import importlib.util
import os
import sys

import pandas as pd
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
TECH = os.path.join(HERE, "case", "tech_consensus")
SIG = os.path.join(TECH, "signals")
DAILY_TECH = os.path.join(HERE, "case", "tech_consensus_daily")
DAILY_SIG = os.path.join(DAILY_TECH, "signals")
for p in (TECH, SIG, DAILY_TECH, DAILY_SIG):
    if p not in sys.path:
        sys.path.insert(0, p)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except ImportError as exc:  # 远程仓薄壳依赖 techAnly-summary；无该仓时跳过
        sys.modules.pop(name, None)
        if "chanlun" in str(exc) or getattr(exc, "name", "").startswith("chanlun"):
            pytest.skip("需要 techAnly-summary（设置 TECH_WS）")
        raise
    return mod


def teardown_module(module):
    """清掉本用例可能缓存的旧 chanlib 模块，避免影响 test_chanlib_causality。"""
    for name in ("chan_core", "chan_fractal", "chanlib"):
        sys.modules.pop(name, None)


def _df(n=30, last=103.0):
    close = [100.0] * n
    close[-1] = last
    return pd.DataFrame({
        "date": pd.date_range("2026-01-01", periods=n),
        "open": close, "high": close, "low": close,
        "close": close, "volume": 1000,
    })


def _op(end_row, confirm_row, price, confirm_price=106.0,
        direction="买入", kind="B1"):
    return {"行号": confirm_row, "确认行号": confirm_row, "端点行号": end_row,
            "时间": "2026-01-20", "价格": price, "确认价": confirm_price,
            "方向": direction, "类型": kind, "说明": kind}


def _fake(opps):
    return lambda *a, **k: {"交易机会": opps}


def _chan():
    return _load("chan_tech_under_test", os.path.join(SIG, "chan.py"))


def _daily_views():
    return _load("daily_views_tech_under_test", os.path.join(SIG, "daily_views.py"))


def test_signal_uses_endpoint_price_not_confirm_price(monkeypatch):
    # 端点 100、确认 106、现价 103：按端点价仍有效（多），按确认价会被误判跌破
    m = _chan()
    monkeypatch.setattr(m.cf, "analyze", _fake([_op(5, 25, 100.0)]))
    view, detail = m.signal(_df(last=103.0))
    assert view == "多"
    assert "100.0000" in detail


def test_signal_freshness_uses_confirm_row(monkeypatch):
    # 端点行 5 距今 24 根（>15）但确认行 25 距今仅 4 根：应有效
    m = _chan()
    monkeypatch.setattr(m.cf, "analyze", _fake([_op(5, 25, 100.0)]))
    view, _ = m.signal(_df(last=103.0))
    assert view == "多"


def test_signal_dedup_keeps_distinct_endpoint_rows(monkeypatch):
    # 同一确认行/方向/类型，不同端点行不合并；排序取端点行较新的信号价 101
    m = _chan()
    opps = [_op(5, 25, 100.0), _op(8, 25, 101.0)]
    monkeypatch.setattr(m.cf, "analyze", _fake(opps))
    view, detail = m.signal(_df(last=103.0))
    assert view == "多"
    assert "101.0000" in detail


def test_signal_tolerates_old_signal_shape(monkeypatch):
    # 仅有旧字段时也不崩（端点=确认=行号，价格仍为端点价）
    m = _chan()
    old = {"行号": 5, "时间": "2026-01-06", "价格": 100.0,
           "方向": "买入", "类型": "B1", "说明": "B1"}
    monkeypatch.setattr(m.cf, "analyze", _fake([old]))
    view, _ = m.signal(_df(last=103.0))
    assert view == "震荡"       # 旧口径下 行号=端点，距末根 24 > 15


def test_daily_views_uses_endpoint_price_and_confirm_row(monkeypatch):
    m = _daily_views()
    monkeypatch.setattr(m.cf, "analyze", _fake([_op(5, 25, 100.0)]))
    s = m.chan_daily(_df(last=103.0))
    assert int(s.iloc[-1]) == 1


def test_daily_chan_same_endpoint_and_confirm_semantics(monkeypatch):
    m = _load("chan_daily_under_test", os.path.join(DAILY_SIG, "chan.py"))
    monkeypatch.setattr(m.cf, "analyze", _fake([_op(5, 25, 100.0)]))
    view, detail = m.signal(_df(last=103.0))
    assert view == "多"
    assert "100.0000" in detail

    # 同一确认行、不同端点行不合并；取端点较新者
    monkeypatch.setattr(m.cf, "analyze", _fake([_op(5, 25, 100.0), _op(8, 25, 101.0)]))
    view, detail = m.signal(_df(last=103.0))
    assert view == "多"
    assert "101.0000" in detail


def test_daily_views_chan_uses_endpoint_price_and_confirm_row(monkeypatch):
    m = _load("daily_views_daily_under_test", os.path.join(DAILY_SIG, "daily_views.py"))
    monkeypatch.setattr(m.cf, "analyze", _fake([_op(5, 25, 100.0)]))
    s = m.chan_daily(_df(last=103.0))
    assert int(s.iloc[-1]) == 1


def test_tf0becb2c_pool_scripts_use_endpoint_row():
    checks = {
        "tasks/tf0becb2c/chan_pool_enrich.py": [
            'end_ln = op.get("端点行号", ln)', "bottoms.get(end_ln)",
        ],
        "tasks/tf0becb2c/chan_pool_run.py": [
            'end_ln = op.get("端点行号", ln)', "end_ln in bottoms",
        ],
        "tasks/tf0becb2c/weekly_screen.py": [
            'o.get("端点行号", o.get("行号"))', "bots[end_ln]",
        ],
        "tasks/tf0becb2c/fix_and_reanalyze.py": [
            'op.get("端点行号", op["行号"])',
            'drop_duplicates(["ts_code", "行号", "类型", "端点行号"])',
        ],
    }
    for rel, needles in checks.items():
        src = open(os.path.join(HERE, rel), encoding="utf-8").read()
        for needle in needles:
            assert needle in src, (rel, needle)
