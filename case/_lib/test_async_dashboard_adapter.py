#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""适配层单测：不需要装 Async Dashboard 也能跑（只在函数内部 import）。"""
import base64
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import async_dashboard_adapter as A                              # noqa: E402

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
    "hKmMIQAAAABJRU5ErkJggg==")


def test_native_rows_to_pr237():
    rows = [
        {"obs_date": "2026-12-02", "metric_key": "scale.total",
         "security_id": "510300.SH", "value_num": 12.5, "quality": "ok"},
        {"obs_date": "2026-12-02", "metric_key": "note", "security_id": "_",
         "value_text": "hello"},
        {"obs_date": "2026-12-02", "metric_key": "bad", "security_id": "_"},
    ]
    payload = A._native_rows_to_pr237(rows, "clearance_cycle")
    assert payload["domain"] == "clearance_cycle"
    assert payload["source"] == "case/clearance_cycle"
    assert len(payload["rows"]) == 2
    assert payload["rows"][0]["metric"] == "scale.total"
    assert payload["rows"][0]["entity"] == "510300.SH"


def test_forward_unconfigured_is_noop(monkeypatch):
    monkeypatch.delenv("ASYNC_DASHBOARD_URL", raising=False)
    monkeypatch.delenv("ASYNC_DASHBOARD_STATE", raising=False)
    got = A.forward_after_publish("x", [{"obs_date": "2026-12-02",
                                          "metric_key": "m", "value_num": 1}])
    assert got.get("skipped") == "not configured"


def test_forward_never_raises(monkeypatch):
    monkeypatch.setenv("ASYNC_DASHBOARD_URL", "http://127.0.0.1:1/api")
    got = A.forward_after_publish("x", [{"obs_date": "2026-12-02",
                                          "metric_key": "m", "value_num": 1}],
                                   timeout=0.2)
    # 装了框架但连不上 → 返回 ok=True + resp.ok=False；没装框架 → ok=False + error。
    # 两种都必须"不抛异常"，这才是 publish 依赖的语义。
    assert isinstance(got, dict)
    assert got.get("ok") is False or (got.get("resp") or {}).get("ok") is False


def test_sections_and_tasks_scanned():
    assert A.sections()
    keys = {s.get("key") for s in A.sections()}
    assert "stock" in keys
    assert isinstance(A.tasks(), list)

def test_dash_token_env_then_local_config(tmp_path, monkeypatch):
    """写接口 token：环境变量优先，其次本地 config 的 dashboard_token。"""
    monkeypatch.delenv("ASYNC_DASHBOARD_TOKEN", raising=False)
    conf = tmp_path / "dash.json"
    conf.write_text(json.dumps({"dashboard_token": "654321"}), encoding="utf-8")
    monkeypatch.setenv("ASYNC_DASHBOARD_CONF", str(conf))
    assert A._dash_token() == "654321"
    monkeypatch.setenv("ASYNC_DASHBOARD_TOKEN", "env-token")
    assert A._dash_token() == "env-token"


def test_build_dashboard_uses_local_token(tmp_path, monkeypatch):
    pytest.importorskip("async_dashboard")
    monkeypatch.delenv("ASYNC_DASHBOARD_TOKEN", raising=False)
    conf = tmp_path / "dash.json"
    conf.write_text(json.dumps({"dashboard_token": "654321"}), encoding="utf-8")
    monkeypatch.setenv("ASYNC_DASHBOARD_CONF", str(conf))
    d = A.build_dashboard(storage="memory", role="distributed", server_id="nas")
    assert d.token == "654321"


def test_center_html_renders_limit():
    """中心 tab：日更显示 N/2，分钟级显示不限次。"""
    h = A.center_html({"clients": [
        {"client": "a", "freq": "daily", "ok_today": 2, "limit": 2},
        {"client": "b", "freq": "intraday", "ok_today": 4, "limit": None}]}, "https://x")
    assert "a" in h and "2/2 次" in h
    assert "b" in h and "不限次" in h


def test_task_images_go_into_bundle(tmp_path, monkeypatch):
    """新框架：任务图存进 bundle，panel 用 /files/bundles/...，sync 才会带图。"""
    pytest.importorskip("async_dashboard")
    extra = tmp_path / "extra"
    task = extra / "zz_img_demo"
    (task / "out").mkdir(parents=True)
    (task / "task.json").write_text(json.dumps({
        "key": "zz_img_demo", "title": "图片冒烟", "section": "stock"}),
        encoding="utf-8")
    (task / "out" / "chart.png").write_bytes(PNG)
    monkeypatch.setenv("CASE_EXTRA_DIRS", str(extra))
    monkeypatch.delenv("ASYNC_DASHBOARD_URL", raising=False)
    monkeypatch.setattr(A, "center_stats", lambda *a, **k: (None, "offline"))

    d = A.build_dashboard(storage="file:%s" % (tmp_path / "state.json"),
                          role="distributed", server_id="nas")
    d.bootstrap()
    docs = [x for x in d.bundles.images("sec_stock")
            if str(x.get("name") or "").startswith("zz_img_demo/")]
    assert docs and docs[0]["name"] == "zz_img_demo/chart.png"
    assert docs[0]["server_id"] == "nas"
    panels = [p for p in d.storage.list(d.NS_PANEL)
              if p.get("kind") == "image" and p.get("id") == "zz_img_demo__img1"]
    assert panels and panels[0]["source"] == \
        "/files/bundles/sec_stock/zz_img_demo/chart.png"
    assert panels[0]["meta"].get("pushed") is True
