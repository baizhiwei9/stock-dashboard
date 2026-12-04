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


def test_forward_unconfigured_is_noop(monkeypatch, tmp_path):
    monkeypatch.delenv("ASYNC_DASHBOARD_URL", raising=False)
    monkeypatch.delenv("ASYNC_DASHBOARD_STATE", raising=False)
    # 隔离本机真实 secrets（center 段里有 url/token），否则这条用例会真去连中心
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("COZE_SECRETS", "APP_SECRETS_FILE"):
        monkeypatch.delenv(var, raising=False)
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


def test_center_from_shared_secrets(tmp_path, monkeypatch):
    """center 段与飞书同一份文件：url/token/口令都从那里读，不进仓库。"""
    cfg = tmp_path / "secrets.json"
    cfg.write_text(json.dumps({"feishu": {"chat_id": "oc_x"},
                               "center": {"url": "https://center.example",
                                          "token": "t-1", "password": "p-1"}}),
                   encoding="utf-8")
    monkeypatch.setenv("APP_SECRETS_FILE", str(cfg))
    monkeypatch.delenv("COZE_SECRETS", raising=False)   # 别的用例可能留下它，优先级更高
    for var in ("ASYNC_DASHBOARD_URL", "ASYNC_DASHBOARD_TOKEN",
                "ASYNC_DASHBOARD_PASSWORD", "ASYNC_DASHBOARD_CENTER"):
        monkeypatch.delenv(var, raising=False)
    assert A._cfg("ASYNC_DASHBOARD_URL") == "https://center.example"
    assert A._cfg("ASYNC_DASHBOARD_TOKEN") == "t-1"
    assert A._cfg("ASYNC_DASHBOARD_PASSWORD") == "p-1"
    monkeypatch.setenv("ASYNC_DASHBOARD_TOKEN", "env-token")
    assert A._cfg("ASYNC_DASHBOARD_TOKEN") == "env-token"      # 环境变量压过文件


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


def test_collect_is_single_flight():
    """两个线程同时 collect：只能有一个真正进去（issue #41 / #39）。"""
    import threading
    import time

    cls = A.StockDashboardMixin
    dash = object.__new__(cls)
    dash._collect_lock = threading.Lock()
    calls = []
    entered = threading.Event()

    def slow_bootstrap():
        calls.append(1)
        entered.set()
        time.sleep(0.2)

    dash.bootstrap_collect = slow_bootstrap
    t1 = threading.Thread(target=lambda: cls.collect(dash))
    t2 = threading.Thread(target=lambda: cls.collect(dash))
    t1.start()
    assert entered.wait(1.0)
    t2.start()
    t1.join()
    t2.join()
    assert len(calls) == 1, "并发 collect 没有被单飞锁挡住"
    cls.collect(dash)
    assert len(calls) == 2


def test_tab_id_qualified_only_when_owned_by_other_machine():
    """标签 id 归属化：别人占着的加 @machine，自己占的/没人占的用原名（#22）。"""

    class _Storage:
        def __init__(self, docs):
            self.docs = docs

        def get(self, ns, key):
            return self.docs.get(key) or {}

    cls = A.StockDashboardMixin
    dash = object.__new__(cls)
    dash.NS_LABEL = "labels"
    dash.machine = "domate"
    dash.storage = _Storage({"sec_stock": {"machine": "coze"}})
    assert cls._tab_id(dash, "sec_stock") == "sec_stock@domate"
    assert cls._tab_id(dash, "sec_futures") == "sec_futures"
    dash.machine = "coze"
    assert cls._tab_id(dash, "sec_stock") == "sec_stock"
