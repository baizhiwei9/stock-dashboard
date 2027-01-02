#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""sched.mode=idle 回归测试。

根因：physical_research_sync 声明了 sched.mode=idle，但 stock-dashboard 的
case_registry 只认 daily/weekly/monthly，调度器也没有空闲触发分支，导致任务
被当配置错误停用并触发「连续 1 次没跑出来」邮件。
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "case", "_lib"))

import case_registry as R  # noqa: E402
import scheduler as S  # noqa: E402

ORIG_QUEUE_USED = S._queue_used


IDLE_TASK = {
    "key": "physical_research_sync",
    "title": "实物研究站数据同步",
    "enabled": True,
    "sched": {"mode": "idle", "every": 21600, "quiet": 300},
    "cmd": "node ../../standalone/physical_research/scripts/sync-precious.mjs",
    "dashboard": {"collect": False},
}


def _mod(key, sched, **extra):
    m = {"key": key, "enabled": True, "cmd": "true", "sched": sched}
    m.update(extra)
    return m


def _idle_mod():
    return _mod("physical_research_sync", IDLE_TASK["sched"])


def _run_tick(monkeypatch, mods, state, now, queue_used=None):
    spawned = []
    S.PROCS.clear()
    S.ORPHANS.clear()

    class _DT(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(S, "datetime", _DT)
    monkeypatch.setattr(S, "load_state", lambda: state)
    monkeypatch.setattr(S, "save_state", lambda st: None)
    monkeypatch.setattr(S, "all_modules", lambda: list(mods.values()))
    monkeypatch.setattr(S, "log", lambda msg: None)
    monkeypatch.setattr(S, "_health_async", lambda *a, **kw: None)
    monkeypatch.setattr(S, "_queue_conf", lambda: {
        "max_parallel": 1, "groups": {}, "pull_forward": False,
        "pull_from": S.dtime(16, 0), "pull_ahead_sec": 0,
    })
    monkeypatch.setattr(S, "_queue_used", queue_used or ORIG_QUEUE_USED)

    def _spawn(key, m, slot, st, pulled=False):
        spawned.append((key, pulled))
        return True

    monkeypatch.setattr(S, "spawn", _spawn)
    S.tick()
    return spawned


def test_validate_idle_task_without_fixed_at():
    errs = R.validate_task(dict(IDLE_TASK), "physical_research_sync")
    assert errs == [], errs


def test_validate_idle_task_rejects_bad_interval_fields():
    bad_every = dict(IDLE_TASK, sched={"mode": "idle", "every": 30})
    assert any("every" in e for e in R.validate_task(bad_every, IDLE_TASK["key"]))
    bad_quiet = dict(IDLE_TASK, sched={"mode": "idle", "quiet": -1})
    assert any("quiet" in e for e in R.validate_task(bad_quiet, IDLE_TASK["key"]))
    bad_mode = dict(IDLE_TASK, sched={"mode": "cron", "at": "10:00"})
    assert any("sched.mode" in e for e in R.validate_task(bad_mode, IDLE_TASK["key"]))


def test_case_registry_loads_idle_task(tmp_path, monkeypatch):
    monkeypatch.delenv("CASE_EXTRA_DIRS", raising=False)
    d = tmp_path / IDLE_TASK["key"]
    d.mkdir()
    (d / "task.json").write_text(json.dumps(IDLE_TASK, ensure_ascii=False),
                                 encoding="utf-8")
    mods = R.as_modules(str(tmp_path))
    by_key = {m["key"]: m for m in mods}
    assert by_key[IDLE_TASK["key"]]["_errors"] == []
    assert by_key[IDLE_TASK["key"]]["sched"]["mode"] == "idle"


def test_idle_mode_has_no_fixed_slot_even_if_at_present():
    now = datetime(2027, 1, 2, 12, 0)
    sched = dict(IDLE_TASK["sched"], at="12:00")
    assert S.compute_slot(sched, now) is None
    assert S.compute_next(sched, now) is None


def test_idle_ready_respects_quiet_and_every():
    now = datetime(2027, 1, 2, 12, 0)
    m = _idle_mod()
    # 5 分钟内（含正好 300 秒）有普通计划点：避开
    assert not S._idle_ready(m, {}, now, now + timedelta(minutes=5))
    assert S._idle_ready(m, {}, now, now + timedelta(minutes=6))
    # 6 小时内已跑过：不重复跑
    assert not S._idle_ready(m, {"last_run": "2027-01-02 08:00:00"}, now, None)
    assert S._idle_ready(m, {"last_run": "2027-01-02 06:00:00"}, now, None)
    # quiet=0 必须真正放开
    m0 = _mod("physical_research_sync",
              {"mode": "idle", "every": 21600, "quiet": 0})
    assert S._idle_ready(m0, {}, now, now + timedelta(seconds=1))


def test_tick_idle_starts_and_guards(monkeypatch):
    now = datetime(2027, 1, 2, 12, 0)
    idle = _idle_mod()
    # 1) 队列空、无到点/临近普通任务 → 起空闲任务
    state = {"modules": {}, "scheduler": {}}
    assert _run_tick(monkeypatch, {idle["key"]: idle}, state, now) == [
        (idle["key"], False)]
    # 2) 有任务正在跑 → 不起空闲任务
    state = {"modules": {}, "scheduler": {}}
    assert _run_tick(monkeypatch, {idle["key"]: idle}, state, now,
                     queue_used=lambda mods: (1, {"default": 1})) == []
    # 3) 普通任务即将在 5 分钟内到点 → 避开
    soon = _mod("normal_soon",
                {"mode": "daily", "at": "12:03", "weekdays": [6]})
    state = {"modules": {}, "scheduler": {}}
    assert _run_tick(monkeypatch, {idle["key"]: idle, soon["key"]: soon},
                     state, now) == []
    # 4) 普通任务正在到点 → 只起普通任务
    due = _mod("normal_due",
               {"mode": "daily", "at": "12:00", "weekdays": [6]})
    state = {"modules": {}, "scheduler": {}}
    assert _run_tick(monkeypatch, {idle["key"]: idle, due["key"]: due},
                     state, now) == [(due["key"], False)]
    # 5) 距上次启动不足 every → 不起
    state = {"modules": {idle["key"]: {
        "last_run": "2027-01-02 08:00:00"}}, "scheduler": {}}
    assert _run_tick(monkeypatch, {idle["key"]: idle}, state, now) == []
