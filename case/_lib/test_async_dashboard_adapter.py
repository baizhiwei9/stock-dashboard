#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""适配层单测：不需要装 Async Dashboard 也能跑（只在函数内部 import）。"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import async_dashboard_adapter as A                              # noqa: E402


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
