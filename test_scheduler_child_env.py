#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scheduler.child_env()：scheduler 直投的子进程必须能 import case/_lib / case/_shared。

回归背景（2026-12-28 起 five_strategy 连败）：
  scheduler 自己的 sys.path 里有 case/_lib，但子进程不继承 sys.path；
  只有经 runner 启动的任务能拿到 _lib/_shared，直投 cmd 的任务会
  `from trading_day_check import ...` ModuleNotFoundError。
"""
from __future__ import annotations

import os
import sys
import types
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import scheduler as S  # noqa: E402


def test_child_env_prepends_shared_and_lib_and_keeps_old(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/old/a:/old/b")
    monkeypatch.delenv("CASE_SHARED_DIR", raising=False)
    env = S.child_env()
    assert env["PYTHONPATH"] == os.pathsep.join(
        [S.CASE_SHARED, S.CASE_LIB, "/old/a:/old/b"])
    assert env["CASE_SHARED_DIR"] == S.CASE_SHARED


def test_child_env_without_old_pythonpath(monkeypatch):
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.delenv("CASE_SHARED_DIR", raising=False)
    env = S.child_env()
    assert env["PYTHONPATH"] == os.pathsep.join([S.CASE_SHARED, S.CASE_LIB])


def test_child_env_honors_case_shared_dir(monkeypatch, tmp_path):
    shared = str(tmp_path / "custom_shared")
    monkeypatch.setenv("CASE_SHARED_DIR", shared)
    monkeypatch.setenv("PYTHONPATH", "/old")
    env = S.child_env()
    assert env["PYTHONPATH"].split(os.pathsep)[:3] == [shared, S.CASE_LIB, "/old"]
    assert env["CASE_SHARED_DIR"] == shared


class _FakeProc:
    pid = 424242

    def poll(self):
        return None


def _stub_spawn_env(monkeypatch, tmp_path):
    captured = {}

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env")
        return _FakeProc()

    monkeypatch.setattr(S, "LOG_DIR", str(tmp_path))
    monkeypatch.setattr(S, "STATE_PATH", str(tmp_path / "state.json"))
    monkeypatch.setattr(S, "log", lambda *a, **k: None)
    monkeypatch.setattr(S, "app_secrets", types.SimpleNamespace(export_env=lambda: None))
    monkeypatch.setattr(S.subprocess, "Popen", fake_popen)
    monkeypatch.setenv("PYTHONPATH", "/old")
    monkeypatch.delenv("CASE_SHARED_DIR", raising=False)
    return captured


def test_spawn_passes_child_env(monkeypatch, tmp_path):
    captured = _stub_spawn_env(monkeypatch, tmp_path)
    st = {"modules": {}}
    key = "t_child_env_spawn"
    try:
        assert S.spawn(key, {"cmd": "true", "cwd": str(tmp_path)},
                       datetime.now(), st) is True
        assert captured["env"]["PYTHONPATH"].split(os.pathsep)[:2] == [
            S.CASE_SHARED, S.CASE_LIB]
    finally:
        rec = S.PROCS.pop(key, None)
        if rec:
            rec["logf"].close()


def test_svc_start_passes_child_env(monkeypatch, tmp_path):
    captured = _stub_spawn_env(monkeypatch, tmp_path)
    monkeypatch.setattr(S, "_port_busy", lambda port: False)
    st = {"services": {}}
    key = "t_child_env_svc"
    try:
        assert S._svc_start(
            key, {"cmd": "true", "cwd": str(tmp_path), "port": 0}, st) is True
        assert captured["env"]["PYTHONPATH"].split(os.pathsep)[:2] == [
            S.CASE_SHARED, S.CASE_LIB]
    finally:
        rec = S.SERVICES.pop(key, None)
        if rec:
            rec["logf"].close()
