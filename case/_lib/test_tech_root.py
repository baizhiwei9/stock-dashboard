#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tech_root 与 factor_daily chanlun 转发的回归用例（离线、无网络）。

2026-12-21 起 factor_daily 连续 3 次在 import 阶段失败：
    ModuleNotFoundError: No module named 'chanlun'
根因是 chanlun_backtest 四个 shim 转发 techAnly-summary 正本，但系统 python3
没装 editable 包、源码 checkout 也没进 sys.path。

本用例守三件事：
  1. 显式环境变量优先，且只认带正本模块的目录；
  2. 仓库旁的 ../techAnly-summary 与 ../.repos/techAnly-summary 都能解析；
  3. 通过 chanlun_backtest 包入口 import shim 时真的能把正本挂上。
"""
import os
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import tech_root  # noqa: E402

REPO = os.path.dirname(os.path.dirname(HERE))
FACTOR_DIR = os.path.join(REPO, "case", "factor_daily")


def _make_tech(root):
    p = root / "chanlun" / "multiscale" / "chanlun_backtest"
    p.mkdir(parents=True)
    (p / "index_factors.py").write_text("DUMMY = 1\n", encoding="utf-8")
    return root


@pytest.fixture
def no_installed(monkeypatch):
    monkeypatch.setattr(tech_root, "_chanlun_importable", lambda: False)
    monkeypatch.setattr(tech_root, "_installed_tech_root", lambda: "")


def test_env_override_first(tmp_path, monkeypatch, no_installed):
    root_a = _make_tech(tmp_path / "a")
    root_b = _make_tech(tmp_path / "b")
    for n in tech_root.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("TECHANLY_ROOT", str(root_b))
    monkeypatch.setenv("TECH_WS", str(root_a))
    cands = tech_root.tech_candidates(str(tmp_path / "nowhere"))
    assert cands[0] == str(root_b)
    assert tech_root._is_tech_root(cands[0])


def test_env_override_beats_installed_package(tmp_path, monkeypatch):
    root = _make_tech(tmp_path / "env")
    for n in tech_root.ENV_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("TECHANLY_ROOT", str(root))
    monkeypatch.setattr(tech_root, "_chanlun_importable", lambda: True)
    monkeypatch.setattr(tech_root, "_installed_tech_root", lambda: "/installed/stale")
    old = list(sys.path)
    try:
        got = tech_root.ensure_tech_on_path(str(tmp_path / "nowhere"))
        assert got == str(root)
        assert sys.path[0] == str(root)
    finally:
        sys.path[:] = old


def test_sibling_checkout(tmp_path, monkeypatch, no_installed):
    ws = tmp_path / "ws"
    repo = ws / "stock-dashboard"
    (repo / "case" / "_lib").mkdir(parents=True)
    (repo / "datahub_path.py").write_text("", encoding="utf-8")
    tech = _make_tech(ws / "techAnly-summary")
    for n in tech_root.ENV_NAMES + ("AS_ROOT", "ANCHORSTRUCTOR_ROOT"):
        monkeypatch.delenv(n, raising=False)
    old = list(sys.path)
    try:
        got = tech_root.ensure_tech_on_path(str(repo / "case" / "factor_daily" / "chanlun_backtest"))
        assert got == str(tech)
        assert str(tech) in sys.path
    finally:
        sys.path[:] = old


def test_dot_repos_checkout(tmp_path, monkeypatch, no_installed):
    ws = tmp_path / "ws"
    repo = ws / "stock-dashboard"
    (repo / "case" / "_lib").mkdir(parents=True)
    (repo / "datahub_path.py").write_text("", encoding="utf-8")
    tech = _make_tech(ws / ".repos" / "techAnly-summary")
    for n in tech_root.ENV_NAMES + ("AS_ROOT", "ANCHORSTRUCTOR_ROOT"):
        monkeypatch.delenv(n, raising=False)
    cands = tech_root.tech_candidates(str(repo / "case" / "factor_daily"))
    assert str(tech) in cands
    assert cands.index(str(tech)) < len(cands)


def test_stray_named_dir_not_guessed(tmp_path, monkeypatch, no_installed):
    stray = tmp_path / "stray"
    (stray / "techAnly-summary").mkdir(parents=True)   # 同名但缺正本模块
    for n in tech_root.ENV_NAMES + ("AS_ROOT", "ANCHORSTRUCTOR_ROOT"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert not tech_root._is_tech_root(str(stray / "techAnly-summary"))
    got = tech_root.ensure_tech_on_path(str(stray))
    assert got == ""


def test_chanlun_backtest_shim_bootstraps_tech_root(tmp_path):
    tech = _make_tech(tmp_path / "techAnly")
    env = os.environ.copy()
    for n in tech_root.ENV_NAMES:
        env.pop(n, None)
    env["TECHANLY_ROOT"] = str(tech)
    env["PYTHONPATH"] = FACTOR_DIR
    p = subprocess.run(
        [sys.executable, "-c",
         "from chanlun_backtest.index_factors import DUMMY; print(DUMMY)"],
        cwd=FACTOR_DIR, env=env, capture_output=True, text=True, timeout=30,
    )
    assert p.returncode == 0, p.stdout + p.stderr
    assert p.stdout.strip() == "1"
