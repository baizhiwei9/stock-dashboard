# -*- coding: utf-8 -*-
"""迁移遗留副本选择回归（house_watch，2026-12-11）。

生产 case/ 里残留迁移前任务，CASE_EXTRA_DIRS 里才是新实现；旧副本没有
pipeline.py，若继续按 case/ 优先会 emit 0 条、任务 exit=3。这里锁住兼容规则：
仅当本地副本没有 pipeline.py、外部副本有 pipeline.py 时改选外部。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import case_registry as CR  # noqa: E402
import runner  # noqa: E402


def _task(root: Path, key: str, *, pipeline: bool) -> Path:
    d = root / key
    d.mkdir(parents=True)
    (d / "task.json").write_text(json.dumps({
        "key": key,
        "title": key,
        "cmd": "true",
        "pipeline": {"artifacts": {"report": ["data/market.json"]}},
    }), encoding="utf-8")
    if pipeline:
        (d / "pipeline.py").write_text("def emit(ctx):\n    return []\n", encoding="utf-8")
    return d


def test_prefers_external_migrated_task_when_local_has_no_pipeline(tmp_path, monkeypatch):
    local = tmp_path / "case"
    external = tmp_path / "precious-task" / "case"
    _task(local, "house_watch", pipeline=False)
    ext = _task(external, "house_watch", pipeline=True)
    monkeypatch.setattr(runner, "CASE_DIR", str(local))
    monkeypatch.setattr(CR, "CASE_DIR", str(local))
    monkeypatch.setenv("CASE_EXTRA_DIRS", str(external))

    got = runner.load_task("house_watch")

    assert got["_dir"] == str(ext)
    assert got["source"] == "case-external"


def test_local_pipeline_still_wins_when_present(tmp_path, monkeypatch):
    local = tmp_path / "case"
    external = tmp_path / "precious-task" / "case"
    local_task = _task(local, "house_watch", pipeline=True)
    _task(external, "house_watch", pipeline=True)
    monkeypatch.setattr(runner, "CASE_DIR", str(local))
    monkeypatch.setattr(CR, "CASE_DIR", str(local))
    monkeypatch.setenv("CASE_EXTRA_DIRS", str(external))

    got = runner.load_task("house_watch")

    assert got["_dir"] == str(local_task)
    assert got["source"] == "case"


def test_local_task_wins_when_external_has_no_pipeline(tmp_path, monkeypatch):
    local = tmp_path / "case"
    external = tmp_path / "precious-task" / "case"
    local_task = _task(local, "house_watch", pipeline=False)
    _task(external, "house_watch", pipeline=False)
    monkeypatch.setattr(runner, "CASE_DIR", str(local))
    monkeypatch.setattr(CR, "CASE_DIR", str(local))
    monkeypatch.setenv("CASE_EXTRA_DIRS", str(external))

    got = runner.load_task("house_watch")

    assert got["_dir"] == str(local_task)
    assert got["source"] == "case"
