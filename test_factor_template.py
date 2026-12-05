#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""因子板块空态模板的回归（不联网、不连真库）

    python3 test_factor_template.py

覆盖：
  1. 没有因子任务时，私有页仍渲染「因子」板块 + 模板卡（不是整块消失）；
  2. 其它空板块仍然跳过，不因为因子模板把所有空板块都带出来；
  3. task.json 契约的 section 枚举包含 factor / misc。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


class _StubModule(types.ModuleType):
    """CI 里没有 data_hub.tech；build.py 顶层 import 的一律给假函数。"""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None


def _import_build_private():
    """在 stub 下导入 build_private，和 test_private_page_link.py 同一套做法。"""
    saved = {k: sys.modules.get(k) for k in ("data_hub", "data_hub.tech")}
    tech = _StubModule("data_hub.tech")
    pkg = _StubModule("data_hub")
    pkg.tech = tech
    sys.modules.update({"data_hub": pkg, "data_hub.tech": tech})
    try:
        import build_private as BP
        return BP
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def test_factor_template_renders_without_factor_tasks(monkeypatch):
    BP = _import_build_private()

    monkeypatch.setattr(BP, "_workers", lambda: [
        {"key": "zz_stock", "title": "股票任务", "sec": "stock", "tab": "stock",
         "dir": "", "metrics": []}])
    monkeypatch.setattr(BP, "_topbottom_section", lambda: ("", "", []))

    with tempfile.TemporaryDirectory(prefix="factor-tpl-") as tmp:
        out = os.path.join(tmp, "private.html")
        BP.build_private(out, with_images=False)
        page = open(out, encoding="utf-8").read()

    assert 'data-sec="p_factor"' in page
    assert "因子页模板" in page
    assert "IC 均值" in page and "拥挤度" in page
    assert "模板占位" in page
    assert 'data-sec="p_stock"' in page
    assert 'data-sec="p_futures"' not in page    # 其它空板块仍然不占位


def test_no_workers_keeps_empty_page_hint(monkeypatch):
    """一个私有任务都没有时仍提示挂载问题，不被因子模板盖住。"""
    BP = _import_build_private()

    monkeypatch.setattr(BP, "_workers", lambda: [])
    monkeypatch.setattr(BP, "_topbottom_section", lambda: ("", "", []))

    with tempfile.TemporaryDirectory(prefix="factor-tpl-empty-") as tmp:
        out = os.path.join(tmp, "private.html")
        BP.build_private(out, with_images=False)
        page = open(out, encoding="utf-8").read()

    assert "暂无私有任务" in page
    assert "因子页模板" not in page


def test_schema_section_enum_has_factor_and_misc():
    path = os.path.join(HERE, "case", "_schema", "task.schema.json")
    schema = json.load(open(path, encoding="utf-8"))
    enum = schema["properties"]["section"]["enum"]
    assert "factor" in enum
    assert "misc" in enum
    # 2026-12-05 财政政策单列：schema 与 case_registry.SECTIONS / 看板 tab 三处
    # 要同一个口径，否则 section=fiscal 的 task.json 在 schema 这层过不去。
    assert "fiscal" in enum


if __name__ == "__main__":
    raise SystemExit("pytest test_factor_template.py")
