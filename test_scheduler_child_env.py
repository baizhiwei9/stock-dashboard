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
import subprocess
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
        # cwd 用仓库内的目录：只有自家任务才注入 case/_lib（见 child_env 说明）
        assert S.spawn(key, {"cmd": "true", "cwd": S.CASE_DIR},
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
            key, {"cmd": "true", "cwd": S.CASE_DIR, "port": 0}, st) is True
        assert captured["env"]["PYTHONPATH"].split(os.pathsep)[:2] == [
            S.CASE_SHARED, S.CASE_LIB]
    finally:
        rec = S.SERVICES.pop(key, None)
        if rec:
            rec["logf"].close()


# --------------------------------------------------------------------------
# 2026-12-30：私有仓任务不该被注入 case/_shared + case/_lib
#   cron_yangkangping_flow（cwd=/root/work/precious-task）报
#   `No module named 'alert.trigger'; 'alert' is not a package`
#   —— 它要的是 options_utility 的 alert 包，被 case/_lib/alert.py 单文件模块遮住。
# --------------------------------------------------------------------------

def test_is_own_module_only_for_repo_cwd():
    assert S.is_own_module({"cwd": S.CASE_DIR}) is True
    assert S.is_own_module({"cwd": S.HERE}) is True
    assert S.is_own_module({}) is True                 # 缺 cwd → 当自家
    assert S.is_own_module(None) is True               # 老调用无参 → 当自家
    assert S.is_own_module({"cwd": "/tmp/precious-task"}) is False
    assert S.is_own_module({"cwd": os.path.join(S.HERE, "..", "precious-task")}) is False


def test_child_env_skips_foreign_module(monkeypatch, tmp_path):
    """私有仓任务：PYTHONPATH 原样，不写 CASE_SHARED_DIR。"""
    monkeypatch.setenv("PYTHONPATH", "/old/a:/old/b")
    monkeypatch.delenv("CASE_SHARED_DIR", raising=False)
    env = S.child_env({"cwd": str(tmp_path)})
    assert env["PYTHONPATH"] == "/old/a:/old/b"
    assert "CASE_SHARED_DIR" not in env
    assert S.CASE_LIB not in env["PYTHONPATH"].split(os.pathsep)


def test_child_env_keeps_foreign_alert_package(monkeypatch, tmp_path):
    """端到端：私有仓任务里的 `from alert.trigger import trigger` 必须还能过。

    造一个假 options_utility（alert 是包），PYTHONPATH 里已有它；如果 child_env
    还把 case/_lib 前置进来，子进程会先撞上 case/_lib/alert.py 并报
    "'alert' is not a package" —— 正是 yangkangping/flow 的失败形态。
    """
    opt = tmp_path / "options_utility"
    (opt / "alert").mkdir(parents=True)
    (opt / "alert" / "__init__.py").write_text("", encoding="utf-8")
    (opt / "alert" / "trigger.py").write_text(
        "def trigger(*a, **k):\n    return 'ok'\n", encoding="utf-8")
    work = tmp_path / "precious-task"
    work.mkdir()
    monkeypatch.setenv("PYTHONPATH", str(opt))
    monkeypatch.delenv("CASE_SHARED_DIR", raising=False)

    code = "from alert.trigger import trigger; print(trigger())"
    env = S.child_env({"cwd": str(work)})
    ok = subprocess.run([sys.executable, "-c", code], cwd=str(work), env=env,
                        capture_output=True, text=True)
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.strip() == "ok"

    # 反过来确认这个用例真的能复现：把 case/_lib 前置就会炸
    bad = dict(env)
    bad["PYTHONPATH"] = os.pathsep.join([S.CASE_SHARED, S.CASE_LIB, str(opt)])
    if os.path.isfile(os.path.join(S.CASE_LIB, "alert.py")):
        boom = subprocess.run([sys.executable, "-c", code], cwd=str(work), env=bad,
                              capture_output=True, text=True)
        assert boom.returncode != 0
        assert "is not a package" in boom.stderr
