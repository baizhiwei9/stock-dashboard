#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""macro_weekly 刷新结果需与 EDB 历史缓存合并（2026-12-27 PPI 单月回源事故）。"""
import importlib.util
import os

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
TASK_DIR = os.path.join(os.path.dirname(HERE), "macro_weekly")


def _load_wide_merge():
    path = os.path.join(TASK_DIR, "wide_merge.py")
    spec = importlib.util.spec_from_file_location("macro_weekly_wide_merge", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_merge_fills_history_missing_from_single_row_refresh():
    wm = _load_wide_merge()
    cached = pd.DataFrame(
        {"CN.PPI.YOY": [5.0, 5.7, 5.3], "CN.PROFIT.INV.YOY": [11.6, 12.0, float("nan")]},
        index=pd.to_datetime(["2026-09-01", "2026-10-01", "2026-11-01"]),
    )
    fresh = pd.DataFrame(
        {"CN.PPI.YOY": [5.3], "CN.PROFIT.INV.YOY": [float("nan")]},
        index=pd.to_datetime(["2026-11-01"]),
    )
    out = wm.merge_fresh_with_cache(fresh, cached, columns=["CN.PPI.YOY", "CN.PROFIT.INV.YOY"])
    assert len(out) == 3
    assert out.loc["2026-09-01", "CN.PPI.YOY"] == 5.0
    assert out.loc["2026-10-01", "CN.PPI.YOY"] == 5.7
    assert out.loc["2026-11-01", "CN.PPI.YOY"] == 5.3


def test_merge_prefers_fresh_value_on_same_date():
    wm = _load_wide_merge()
    idx = pd.to_datetime(["2026-10-01", "2026-11-01"])
    cached = pd.DataFrame({"CN.PPI.YOY": [5.7, 5.2]}, index=idx)
    fresh = pd.DataFrame({"CN.PPI.YOY": [5.8]}, index=pd.to_datetime(["2026-10-01"]))
    out = wm.merge_fresh_with_cache(fresh, cached)
    assert out.loc["2026-10-01", "CN.PPI.YOY"] == 5.8
    assert out.loc["2026-11-01", "CN.PPI.YOY"] == 5.2


def test_fetch_wide_with_history_falls_back_when_cache_read_raises():
    wm = _load_wide_merge()

    class Api:
        def __init__(self):
            self.calls = []

        def get_wide(self, codes, start=None, force_refresh=False):
            self.calls.append(force_refresh)
            if force_refresh:
                return pd.DataFrame({"CN.PPI.YOY": [5.3]}, index=pd.to_datetime(["2026-11-01"]))
            raise RuntimeError("cache read failed")

    api = Api()
    out = wm.fetch_wide_with_history(api, ["CN.PPI.YOY"], start="2024-01-01")
    assert api.calls == [True, False]
    assert len(out) == 1 and out["CN.PPI.YOY"].iloc[0] == 5.3
