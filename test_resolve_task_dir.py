#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""同一 key 多处存在时，runner / publish / build 必须选中同一个目录。

背景（2026-12-11 #314 复核）：#313 只改了 runner.load_task，publish 仍按
case/ 优先读 out/latest.json。house_watch 这类任务是「本仓 case/ 旧副本无
pipeline.py、CASE_EXTRA_DIRS 新副本有 pipeline.py」，emit 写新目录、publish
读旧目录，退出 0 但落的还是旧数据（生产链路不闭环）。

同时锁住 #312 的两个依赖解析问题：
  · 显式 AK_DATA_ROOT 不能被「已安装 ak_data」短路忽略；
  · requires 写成字符串不能逐字符迭代、静默失效。
"""
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "case", "_lib")
if LIB not in sys.path:
    sys.path.insert(0, LIB)

import case_registry  # noqa: E402
import publish  # noqa: E402
import runner  # noqa: E402


def _task(tdir, key="dup_key", pipeline=False, points=None):
    os.makedirs(tdir, exist_ok=True)
    with open(os.path.join(tdir, "task.json"), "w", encoding="utf-8") as f:
        json.dump({"key": key, "title": "dup", "cmd": "true",
                   "sched": {"mode": "daily", "at": "22:00"},
                   "timeout": 60}, f)
    if pipeline:
        with open(os.path.join(tdir, "pipeline.py"), "w", encoding="utf-8") as f:
            f.write("def fetch(ctx):\n    return None\n")
    if points is not None:
        out = os.path.join(tdir, "out")
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "latest.json"), "w", encoding="utf-8") as f:
            json.dump({"as_of": "2026-12-11", "points": points}, f)
    return tdir


@pytest.fixture
def dup_layout(tmp_path, monkeypatch):
    local = tmp_path / "repo" / "case"
    ext = tmp_path / "precious-task" / "case"
    stale = _task(str(local / "dup_key"), points=[
        {"key": "old.metric", "sec": "X", "value": 1, "obs_date": "2026-12-11"}])
    fresh = _task(str(ext / "dup_key"), pipeline=True, points=[
        {"key": "new.metric", "sec": "X", "value": 2, "obs_date": "2026-12-11"}])
    monkeypatch.setattr(case_registry, "CASE_DIR", str(local))
    monkeypatch.setenv("CASE_EXTRA_DIRS", str(ext))
    return str(stale), str(fresh)


def test_resolver_prefers_pipeline_copy(dup_layout):
    stale, fresh = dup_layout
    assert case_registry.resolve_task_dir("dup_key") == fresh
    assert runner.load_task("dup_key")["_dir"] == fresh
    assert publish.task_dir("dup_key") == fresh


def test_load_tasks_uses_same_choice(dup_layout):
    stale, fresh = dup_layout
    got = {t["key"]: t["_dir"] for t in case_registry.load_tasks()}
    assert got["dup_key"] == fresh


def test_publish_reads_same_dir_as_emit(dup_layout):
    _stale, fresh = dup_layout
    # emit 阶段写的就是 runner 选中的目录；publish 必须读到同一份 points。
    assert runner.load_task("dup_key")["_dir"] == publish.task_dir("dup_key")
    payload, rows, errs = publish.load_out("dup_key")
    assert errs == []
    assert payload["points"][0]["key"] == "new.metric"
    assert rows[0]["metric_key"] == "new.metric"
    assert rows[0]["value_num"] == 2.0
    assert os.path.isfile(os.path.join(fresh, "out", "latest.json"))


def test_resolver_keeps_local_when_both_have_pipeline(tmp_path, monkeypatch):
    local = tmp_path / "repo" / "case"
    ext = tmp_path / "precious-task" / "case"
    stale = _task(str(local / "dup_key"), pipeline=True)
    _task(str(ext / "dup_key"), pipeline=True)
    monkeypatch.setattr(case_registry, "CASE_DIR", str(local))
    monkeypatch.setenv("CASE_EXTRA_DIRS", str(ext))
    assert case_registry.resolve_task_dir("dup_key") == stale


def test_requires_string_is_not_iterated():
    problems = runner._apply_requires({"requires": "ak_data"}, lambda _m: None)
    assert problems
    assert any("requires 应为数组" in p for p in problems)


def test_case_registry_rejects_requires_string():
    t = {"key": "dup_key", "title": "dup", "cmd": "true",
         "requires": "ak_data",
         "sched": {"mode": "daily", "at": "22:00"}, "timeout": 60}
    errs = case_registry.validate_task(t)
    assert any("requires 必须是字符串数组" in e for e in errs)


def test_explicit_akdata_root_beats_installed(tmp_path, monkeypatch):
    root = tmp_path / "ak-data"
    (root / "ak_data").mkdir(parents=True)
    monkeypatch.setenv("AK_DATA_ROOT", str(root))
    monkeypatch.setattr(runner, "_akdata_installed", lambda: True)
    old_path = list(sys.path)
    old_pp = os.environ.get("PYTHONPATH")
    try:
        src = runner._ensure_akdata_on_path("")
        pp = os.environ.get("PYTHONPATH") or ""
    finally:
        sys.path[:] = old_path
        if old_pp is None:
            os.environ.pop("PYTHONPATH", None)
        else:
            os.environ["PYTHONPATH"] = old_pp
    assert src == str(root)
    assert str(root) in pp


def test_invalid_explicit_akdata_root_fails_instead_of_falling_back(tmp_path, monkeypatch):
    monkeypatch.setenv("AK_DATA_ROOT", str(tmp_path / "missing"))
    monkeypatch.setattr(runner, "_akdata_installed", lambda: True)
    assert runner._ensure_akdata_on_path("") == ""


def test_nested_external_task_is_resolvable_and_enumerated(tmp_path, monkeypatch):
    local = tmp_path / "repo" / "case"
    (local).mkdir(parents=True)
    nested = tmp_path / "precious-task" / "case" / "macro_watch" / "nested_key"
    _task(str(nested), key="nested_key", pipeline=True)
    monkeypatch.setattr(case_registry, "CASE_DIR", str(local))
    monkeypatch.setenv("CASE_EXTRA_DIRS", str(tmp_path / "precious-task" / "case"))
    assert case_registry.resolve_task_dir("nested_key") == str(nested)
    assert "nested_key" in publish.all_keys()


def test_nested_task_akdata_candidate(tmp_path):
    nested = tmp_path / "wt" / "precious-task" / "case" / "macro_watch" / "cds_weekly"
    nested.mkdir(parents=True)
    cands = runner._akdata_candidates(str(nested))
    assert str(tmp_path / "wt" / "ak-data") in cands
