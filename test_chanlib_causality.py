import sys
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[0]
LIB = ROOT / "case/_shared/chanlib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

try:
    import chan_core as cc
    import chan_fractal as cf
except ModuleNotFoundError as _exc:  # CI 单仓无 techAnly-summary，仅在本地/运行时跑因果回归
    if _exc.name == "chanlun":
        pytest.skip("需要 techAnly-summary（设置 TECH_WS）", allow_module_level=True)
    raise


def _df(seed=1, n=500):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.015, n)))
    high = close * (1 + np.abs(rng.normal(0, 0.008, n)))
    low = close * (1 - np.abs(rng.normal(0, 0.008, n)))
    op = np.roll(close, 1)
    op[0] = close[0]
    return pd.DataFrame({
        'time': pd.date_range('2020-01-01', periods=n),
        'open': op, 'high': high, 'low': low, 'close': close, 'volume': 1000,
    })


def test_normalize_ends_does_not_delete_confirmed_endpoints():
    ends = [(0, 'bottom', 10.0), (4, 'top', 20.0), (5, 'bottom', 15.0)]
    out = cc.normalize_ends(ends)
    assert out == [(0, 'bottom', 10.0), (4, 'top', 20.0)]

    out2 = cc.normalize_ends([(0, 'bottom', 10.0), (4, 'top', 20.0), (6, 'top', 25.0)])
    assert out2 == [(0, 'bottom', 10.0), (6, 'top', 25.0)]

    chain = [(0, 'bottom', 10.0), (4, 'top', 20.0), (8, 'bottom', 15.0),
             (12, 'top', 22.0), (16, 'bottom', 12.0)]
    assert cc.normalize_ends(chain) == chain


def test_confirmation_uses_next_merged_bar_start():
    df = _df()
    ends, merged, _ = cc.bis_from_df(df)
    raw, cmap = cf.get_endpoints_ex(df, 'struct')
    assert len(raw) == len(ends)
    for (raw_row, _tp, _px), e in zip(raw, ends):
        mi = int(e[0])
        if mi + 2 < len(merged):
            assert cmap[raw_row] == int(merged[mi + 2]['start_idx'])
            assert cmap[raw_row] > raw_row
        else:
            assert raw_row not in cmap


def test_analyze_signals_are_confirmed_deduped_and_causal():
    df = _df()
    res = cf.analyze(df, level='day', base='struct', backtest=False)
    assert res['_meta']['MACD'] == '10-20-5'
    sigs = res['交易机会']
    assert sigs
    keys = [(s['确认行号'], s['方向'], s['类型'], s['端点行号']) for s in sigs]
    assert len(keys) == len(set(keys))
    assert all(s['确认行号'] == s['行号'] and s['确认行号'] > s['端点行号'] for s in sigs)

    by_c = {}
    for s in sigs:
        by_c.setdefault(s['确认行号'], set()).add((s['方向'], s['类型'], s['端点行号']))
    for c, expect in by_c.items():
        rr = cf.analyze(df.iloc[:c + 1], level='day', base='struct', backtest=False)
        got = {(s['方向'], s['类型'], s['端点行号'])
               for s in rr['交易机会'] if s['确认行号'] == c}
        assert got == expect, c
        rr0 = cf.analyze(df.iloc[:c], level='day', base='struct', backtest=False)
        got0 = {(s['方向'], s['类型'], s['端点行号']) for s in rr0['交易机会']}
        assert not (got0 & expect), c
