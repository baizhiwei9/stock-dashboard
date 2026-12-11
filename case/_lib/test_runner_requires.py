#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""runner requires=ak_data 的解析与阻断回归测试（不连网 / 不导出）。

背景：precious-task 多个任务声明 ``"requires": ["ak_data"]``，runner 以前只把
它当「未识别」记日志，缺包时要等阶段内 import 才抛裸 ModuleNotFoundError，
甚至被业务代码 try/except 吞成「没数据」。这里锁住：

  1. 显式 AK_DATA_ROOT 优先，命中的源码根要同时进 sys.path / PYTHONPATH；
  2. 同级 ak-data checkout 能被解析；
  3. 都找不到时必须返回硬失败，消息里给出 AK_DATA_ROOT 的修法。

    python3 case/_lib/test_runner_requires.py
"""
from __future__ import annotations

import importlib.util
import os
import sys

LIB = os.path.dirname(os.path.abspath(__file__))
if LIB not in sys.path:
    sys.path.insert(0, LIB)

import runner  # noqa: E402

_ENV_KEYS = ("AK_DATA_ROOT", "AKDATA_ROOT", "AKLIB_AKDATA", "AK_DATA_PATH")


def _clean_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _fake_find_spec(monkeypatch, root=None):
    """ak_data 只在 ``root`` 进 sys.path 后才可见；其余包走真实 find_spec。"""
    real = importlib.util.find_spec

    def fake(name, *args, **kwargs):
        if name == "ak_data":
            return object() if root and str(root) in sys.path else None
        return real(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", fake)


def test_apply_requires_resolves_ak_data_from_env(monkeypatch, tmp_path):
    _clean_env(monkeypatch)
    root = tmp_path / "ak-data"
    (root / "ak_data").mkdir(parents=True)
    monkeypatch.setenv("AK_DATA_ROOT", str(root))
    _fake_find_spec(monkeypatch, root)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delenv("PYTHONPATH", raising=False)

    logs = []
    task = {"requires": ["ak_data"],
            "_dir": str(tmp_path / "precious-task" / "case" / "realestate_daily")}
    problems = runner._apply_requires(task, logs.append)

    assert problems == []
    assert str(root) in sys.path
    assert str(root) in (os.environ.get("PYTHONPATH") or "").split(os.pathsep)
    assert any("ak_data" in line and str(root) in line for line in logs)


def test_apply_requires_blocks_when_ak_data_missing(monkeypatch, tmp_path):
    _clean_env(monkeypatch)
    _fake_find_spec(monkeypatch, None)
    monkeypatch.setattr(runner, "ROOT", str(tmp_path / "stock-dashboard"))
    monkeypatch.setattr(sys, "path", list(sys.path))

    task = {"requires": ["ak_data"],
            "_dir": str(tmp_path / "repo" / "case" / "some_task")}
    problems = runner._apply_requires(task, lambda _msg: None)

    assert len(problems) == 1
    assert "ak_data" in problems[0]
    assert "AK_DATA_ROOT" in problems[0]


def test_akdata_candidates_include_sibling_checkout(monkeypatch, tmp_path):
    _clean_env(monkeypatch)
    repo = tmp_path / "precious-task"
    ak = tmp_path / "ak-data"
    (ak / "ak_data").mkdir(parents=True)

    cands = runner._akdata_candidates(str(repo / "case" / "realestate_daily"))
    assert str(ak) in cands


def test_ensure_akdata_already_installed(monkeypatch):
    monkeypatch.setattr(runner, "_akdata_installed", lambda: True)
    assert runner._ensure_akdata_on_path() == "installed"
