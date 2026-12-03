#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板块统一归并成 5 个：地产 / 股票 / 期货 / 宏观债券 / 其他。

原来 sections.json 有 10 个板块（stock/futures/realestate/macro/liquidity/
bond/option/risk/health/modules），主站上就是十来个标签。这里锁住三件事：

1. 标签固定 5 个，id 为 sec_<canonical>，顺序 地产→股票→期货→宏观债券→其他；
2. 任何历史 section 写法都收进这 5 个之一，认不出来的进「其他」，不丢窗口；
3. 没有真正产出的任务（既无 report 也无图）不上标签。
"""
import json
import os

import pytest

import async_dashboard_adapter as A

PNG = b"\x89PNG\r\n\x1a\n"


def test_canonical_section_aliases():
    cases = {
        "realestate": "realestate", "house": "realestate", "property": "realestate",
        "stock": "stock", "equity": "stock", "factor": "stock",
        "futures": "futures", "commodity": "futures", "basis": "futures",
        "macro": "macro_bond", "liquidity": "macro_bond", "bond": "macro_bond",
        "credit": "macro_bond", "fiscal": "macro_bond",
        "risk": "misc", "option": "misc", "health": "misc", "modules": "misc",
        "": "misc", "认不出来的": "misc", None: "misc",
    }
    for raw, want in cases.items():
        assert A.canonical_section(raw) == want, raw


def test_section_titles_are_fixed_five():
    assert [k for k in A.SECTION_TITLES] == \
        ["realestate", "stock", "futures", "macro_bond", "misc"]
    orders = [A.SECTION_TITLES[k][1] for k in A.SECTION_TITLES]
    assert orders == sorted(orders)                       # 顺序递增
    assert A.SECTION_TITLES["misc"][0] == "其他"


def _build(tmp_path, monkeypatch, tasks):
    extra = tmp_path / "extra"
    for t in tasks:
        d = extra / t["key"]
        (d / "out").mkdir(parents=True, exist_ok=True)
        (d / "task.json").write_text(json.dumps(t), encoding="utf-8")
        for name in t.get("files", []):
            p = d / "out" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(PNG if name.endswith(".png") else b"<html><body>x</body></html>")
    monkeypatch.setenv("CASE_EXTRA_DIRS", str(extra))
    monkeypatch.delenv("ASYNC_DASHBOARD_URL", raising=False)
    monkeypatch.setattr(A, "center_stats", lambda *a, **k: (None, "offline"))
    return A.build_dashboard(storage="file:%s" % (tmp_path / "state.json"),
                             role="distributed", server_id="domate")


def test_labels_are_exactly_five(tmp_path, monkeypatch):
    pytest.importorskip("async_dashboard")
    d = _build(tmp_path, monkeypatch, [
        {"key": "zz_a", "title": "A", "section": "bond", "files": ["a.html"]}])
    d.bootstrap()
    ids = sorted(x["id"] for x in d.storage.list(d.NS_LABEL) if str(x["id"]).startswith("sec_"))
    assert ids == ["sec_futures", "sec_macro_bond", "sec_misc",
                   "sec_realestate", "sec_stock"]
    assert "sec_unsorted" not in ids


def test_unknown_section_lands_in_misc_and_empty_task_hidden(tmp_path, monkeypatch):
    pytest.importorskip("async_dashboard")
    d = _build(tmp_path, monkeypatch, [
        {"key": "zz_bond", "title": "债", "section": "bond", "files": ["b.html"]},
        {"key": "zz_weird", "title": "怪", "section": "认不出来的", "files": ["w.html"]},
        {"key": "zz_empty", "title": "空", "section": "stock", "files": []},
    ])
    d.bootstrap()
    panels = {p["id"]: p for p in d.storage.list(d.NS_PANEL)}
    assert panels["zz_bond__report"]["label_id"] == "sec_macro_bond"
    assert panels["zz_weird__report"]["label_id"] == "sec_misc"
    assert "zz_empty__report" not in panels          # 没产出 → 不上标签
