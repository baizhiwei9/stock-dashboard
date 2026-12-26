# -*- coding: utf-8 -*-
"""etf_macd_monitor 根路径解析回归测试（不联网、不连真库）。

覆盖评审 #354：
- AKDATA_ROOT / AK_DATA_DIR / DATAHUB_ROOT 等统一环境变量被识别；
- 仓库同级 ../ak-data、../datahub-multi-tier 作为候选；
- DUMATE_WORKSPACE 指向会话目录 ses_* 时先剥到工作区根。
"""
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
CASE = os.path.join(HERE, "case", "etf_macd_monitor")
if CASE not in sys.path:
    sys.path.insert(0, CASE)

import _paths  # noqa: E402
import datasource  # noqa: E402

_ENV_KEYS = (
    "PYLIBS_DIR", "DUMATE_WORKSPACE", "WORKSPACE", "AK_RUN_ROOT",
    "AK_DATA_ROOT", "AKDATA_ROOT", "AK_DATA_DIR", "EDB_REPO",
    "DATA_HUB_PATH", "DATAHUB_DIR", "DATAHUB_ROOT",
    "CASE_WORKSPACE", "CASE_SHARED",
)


@pytest.fixture()
def clean_env(monkeypatch):
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    return monkeypatch


def _mk_ak(root):
    (root / "ak_data" / "edb").mkdir(parents=True, exist_ok=True)
    return str(root)


def _mk_hub(root):
    (root / "data_hub").mkdir(parents=True, exist_ok=True)
    return str(root)


def test_akdata_env_aliases_are_recognized(tmp_path, clean_env):
    for name in ("AKDATA_ROOT", "AK_DATA_DIR"):
        root = tmp_path / name.lower()
        clean_env.setenv(name, _mk_ak(root))
        assert os.path.abspath(_mk_ak(root)) in _paths.ak_dirs()
    root = tmp_path / "via_datasource"
    clean_env.setenv("AKDATA_ROOT", _mk_ak(root))
    assert os.path.abspath(_mk_ak(root)) in datasource._ak_roots()


def test_datahub_root_env_is_recognized(tmp_path, clean_env):
    hub = _mk_hub(tmp_path / "hub")
    clean_env.setenv("DATAHUB_ROOT", hub)
    assert os.path.abspath(hub) in _paths.hub_dirs()


def test_sibling_repo_dirs_are_candidates(tmp_path, clean_env, monkeypatch):
    repo = tmp_path / "stock-dashboard"
    repo.mkdir()
    ak = _mk_ak(tmp_path / "ak-data")
    hub = _mk_hub(tmp_path / "datahub-multi-tier")
    monkeypatch.setattr(_paths, "REPO", str(repo))
    assert os.path.abspath(ak) in _paths.ak_dirs()
    assert os.path.abspath(hub) in _paths.hub_dirs()


def test_dumate_workspace_ses_level_is_stripped(tmp_path, clean_env):
    ws = tmp_path / "ws"
    (ws / "pylibs").mkdir(parents=True)
    ses = ws / "ses_abc123"
    ses.mkdir()
    clean_env.setenv("DUMATE_WORKSPACE", str(ses))
    assert os.path.abspath(_paths.workspace()) == os.path.abspath(ws)
