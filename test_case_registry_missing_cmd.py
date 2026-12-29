# -*- coding: utf-8 -*-
"""回归：缺 cmd 且无 pipeline 的 task.json 不该让 case_registry 整批装载失败。

2026-12-29 实测：precious-task 里一个 task.json 既没 cmd 也没 pipeline，
validate_task 明明已把它判成「配置错误」（_errors 有值、调度层会置
enabled=False），但 as_modules 先一步吃了 KeyError('cmd')，被 scheduler
的 try/except 兜住后「装载 case 任务失败」→ 返回空清单，全部 case 任务
从调度里消失。这里锁住：单条坏配置只影响它自己。
"""
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
CASE_LIB = os.path.join(ROOT, "case", "_lib")
if CASE_LIB not in sys.path:
    sys.path.insert(0, CASE_LIB)

import case_registry  # noqa: E402


def _write_task(root, key, payload):
    d = os.path.join(root, key)
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "task.json"), "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)


def test_missing_cmd_does_not_break_batch(tmp_path, monkeypatch):
    monkeypatch.delenv("CASE_EXTRA_DIRS", raising=False)
    _write_task(str(tmp_path), "broken_one", {
        "key": "broken_one",
        "title": "缺 cmd 的空壳",
        "section": "misc",
        "sched": {"mode": "daily", "at": "08:00"},
        "enabled": True,
        "timeout": 600,
    })
    _write_task(str(tmp_path), "healthy_one", {
        "key": "healthy_one",
        "title": "正常任务",
        "section": "misc",
        "sched": {"mode": "daily", "at": "08:00"},
        "enabled": True,
        "timeout": 600,
        "cmd": "echo ok",
    })

    mods = case_registry.as_modules(str(tmp_path))
    by_key = {m["key"]: m for m in mods}

    # 坏配置仍然在清单里（不是悄悄消失），带 _errors，cmd 为空串
    assert "broken_one" in by_key, "缺 cmd 的任务不该让整批装载失败"
    assert by_key["broken_one"]["cmd"] == ""
    assert any("cmd" in e for e in by_key["broken_one"]["_errors"])

    # 同时正常任务照常拿到 cmd
    assert by_key["healthy_one"]["cmd"] == "echo ok"
    assert not by_key["healthy_one"]["_errors"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
