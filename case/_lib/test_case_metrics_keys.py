#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""case 任务的 metrics 声明与 emit 口径必须一致（2026-12-27 macro_weekly 停跑）。

事故链：macro_weekly 的 task.json 把 12 个指标声明成 ``macro_weekly.key_numbers.*``，
而 pipeline.py emit 的是 ``macro.*``；publish.backfill_metrics 认不出「同一个指标换了
key」，把 9 个已发布但未声明的 key 追加成空 sec 裸条目（sec=""、name=key）。下一次
调度 validate_task 把这些裸条目判成「metrics[12] 缺 key/sec」，整个任务被标配置
错误停跑，看门狗才报「macro_weekly 连续失败」。

锁三件事：
1. 全部 case/*/task.json 都能过 validate_task（裸条目会在这里露出来）；
2. macro_weekly 声明的 key 与 pipeline._KEY_NUMBERS 的目标 key 完全一致；
3. 声明里的 key 都能落库（即 emit 的 key 就是面板读取的 key）。
"""
import importlib.util
import json
import os

import pytest

import case_registry as R

HERE = os.path.dirname(os.path.abspath(__file__))
CASE_DIR = os.path.dirname(HERE)


def _load_pipeline(task_dir):
    spec = importlib.util.spec_from_file_location(
        "case_pipeline_%s" % os.path.basename(task_dir),
        os.path.join(task_dir, "pipeline.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _case_dirs():
    for name in sorted(os.listdir(CASE_DIR)):
        d = os.path.join(CASE_DIR, name)
        if name.startswith(("_", ".")) or not os.path.isdir(d):
            continue
        if os.path.isfile(os.path.join(d, "task.json")):
            yield name, d


def test_all_case_task_json_pass_validation():
    bad = []
    for name, d in _case_dirs():
        t = json.load(open(os.path.join(d, "task.json"), encoding="utf-8"))
        errs = R.validate_task(t, name)
        if errs:
            bad.append((name, errs))
    assert not bad, "task.json 校验不通过：%r" % bad


def test_macro_weekly_metrics_match_emitted_keys():
    d = os.path.join(CASE_DIR, "macro_weekly")
    t = json.load(open(os.path.join(d, "task.json"), encoding="utf-8"))
    pipe = _load_pipeline(d)
    declared = {m["key"] for m in t["metrics"]}
    emitted = {key for _, key in pipe._KEY_NUMBERS}
    assert declared == emitted, (
        "声明与 emit 不一致：只在 task.json=%r，只在 emit=%r"
        % (sorted(declared - emitted), sorted(emitted - declared)))
    assert R.validate_task(t, "macro_weekly") == []


def test_no_repo_task_json_has_bare_appended_metrics():
    """仓库里的 task.json 不该带 publish 回填出来的空 sec 裸条目。"""
    bare = []
    for name, d in _case_dirs():
        t = json.load(open(os.path.join(d, "task.json"), encoding="utf-8"))
        for i, m in enumerate(t.get("metrics") or []):
            if isinstance(m, dict) and m.get("key") and not m.get("sec"):
                bare.append((name, i, m["key"]))
    assert not bare, "存在空 sec 裸条目（多半是补指标脚本 append 留下的）：%r" % bare