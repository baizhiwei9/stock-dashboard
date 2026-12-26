# -*- coding: utf-8 -*-
"""etf_macd_monitor.build_series 缺失 ETF 代码处理回归测试。

覆盖评审 #354：单只 ETF 缺份额/行情时不再整只宽基丢弃；audit 记录
missing_codes/coverage；序列不足时错误写清缺失代码而不是只报 0 行。
"""
import json
import os
import shutil
import sys

import pandas as pd
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
CASE = os.path.join(HERE, "case", "etf_macd_monitor")
if CASE not in sys.path:
    sys.path.insert(0, CASE)

import build_series  # noqa: E402


def _fake_panel(codes, n_days=40):
    """只返回第一只 ETF，模拟其余代码缺份额/行情（fetch_panel 只在全失败时抛错）。"""
    avail = list(codes[:1])
    dates = list(range(20260101, 20260101 + n_days))
    rows = []
    for j, code in enumerate(avail):
        for d in dates:
            rows.append({"trade_date": d, "ts_code": code,
                         "nav": 1.0 + j * 0.1, "share": 1000.0 + j})
    panel = pd.DataFrame(rows)
    meta = {
        "codes": avail,
        "missing_codes": [c for c in codes if c not in set(avail)],
        "rows": int(len(panel)),
        "first": int(panel["trade_date"].min()),
        "last": int(panel["trade_date"].max()),
    }
    return {"panel": panel, "meta": meta}


@pytest.fixture()
def isolated_build(tmp_path, monkeypatch):
    src_cfg = os.path.join(HERE, "case", "etf_macd_monitor", "config", "etfs.json")
    os.makedirs(os.path.join(tmp_path, "config"), exist_ok=True)
    shutil.copyfile(src_cfg, os.path.join(tmp_path, "config", "etfs.json"))
    monkeypatch.setattr(build_series, "HERE", str(tmp_path))
    monkeypatch.setattr(build_series, "SER", os.path.join(tmp_path, "data", "series"))
    monkeypatch.setattr(build_series.ds, "save_audit", lambda name, meta: None)
    return tmp_path


def test_single_missing_etf_keeps_base_and_records_coverage(isolated_build, monkeypatch):
    cfg = json.load(open(os.path.join(isolated_build, "config", "etfs.json"), encoding="utf-8"))
    monkeypatch.setattr(build_series.ds, "fetch_panel",
                        lambda codes, start, end: _fake_panel(codes, 40))
    audit = build_series.build(start=20260101, end=20260210)
    assert all(v.get("ok") for v in audit["indices"].values())
    first_name = next(iter(cfg["indices"]))
    entry = audit["indices"][first_name]
    assert entry["n_etf"] == 1
    assert entry["n_etf_configured"] == len(cfg["indices"][first_name]["etfs"])
    assert entry["coverage"] == pytest.approx(1 / len(cfg["indices"][first_name]["etfs"]))
    assert len(entry["missing_codes"]) == len(cfg["indices"][first_name]["etfs"]) - 1
    assert os.path.exists(os.path.join(build_series.SER, first_name + ".csv"))


def test_insufficient_rows_error_lists_missing_codes(isolated_build, monkeypatch):
    cfg = json.load(open(os.path.join(isolated_build, "config", "etfs.json"), encoding="utf-8"))
    first_name = next(iter(cfg["indices"]))
    first_code = cfg["indices"][first_name]["etfs"][0]

    def fake(codes, start, end):
        return _fake_panel(codes, 10 if codes[0] == first_code else 40)

    monkeypatch.setattr(build_series.ds, "fetch_panel", fake)
    audit = build_series.build(start=20260101, end=20260210)
    entry = audit["indices"][first_name]
    assert entry["ok"] is False
    assert "缺失 ETF 代码" in entry["error"]
    assert first_code not in entry["error"]
    assert cfg["indices"][first_name]["etfs"][1] in entry["error"]
    assert not entry["error"].startswith("有效交易日不足（0 行）")


def test_index_frame_uses_available_codes_only():
    idx = ["A", "B"]
    panel = pd.DataFrame([
        {"trade_date": d, "ts_code": "A", "nav": 1.0, "share": 100.0 + i}
        for i, d in enumerate(range(20260101, 20260141))
    ])
    out = build_series._index_frame(panel, idx)
    assert out is not None
    assert int(out["n_etf"].iloc[0]) == 1
    assert out["trade_date"].iloc[-1] == 20260140
