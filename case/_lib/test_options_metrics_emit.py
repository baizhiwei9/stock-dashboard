#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""期权任务 emit 走统一三档兜底（2026-12-30 options_pcr_close 连败 3 次退出码 3）。

事故链：上游 options_utility 取不到数时，oi_pcr.py 仍写一份 items 为空的
``outputs/<date>_oi_pcr.json``（退出码 0）。options_pcr_close/pipeline.py 当时直接调
``points_for`` 返回 []，没写 degraded 标记；runner 收尾校验（require_metrics=true）
发现 out/latest.json 无指标点 → check_fail → 退出码 3。同批 5 个期权任务在
2026-12-01 已改走 ``emit_for``，唯独 options_pcr_close 与 options_basis_daily 漏了。

锁三件事：
1. 全部 options_* 任务的 emit 都走 emit_for（上游缺失时落 degraded 而不是静默 0 点）；
2. _MISSING_HINT 覆盖 _PARSERS 里的全部任务键；
3. 当日空壳 items 文件不再让任务报错，而是 degraded + missing 指明缺哪份产物。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CASE_DIR = os.path.dirname(HERE)
SHARED = os.path.join(CASE_DIR, "_shared")
if SHARED not in sys.path:
    sys.path.insert(0, SHARED)

import options_metrics  # noqa: E402


class _Ctx:
    def __init__(self, out_dir):
        self.out_dir = out_dir
        self.logs = []
        self.warns = []

    def log(self, msg):
        self.logs.append(msg)

    def warn(self, msg, detail=None, level="warn"):
        self.warns.append((msg, detail, level))


def _options_tasks():
    out = []
    for name in sorted(os.listdir(CASE_DIR)):
        if not name.startswith("options_"):
            continue
        d = os.path.join(CASE_DIR, name)
        if os.path.isfile(os.path.join(d, "task.json")) and \
                os.path.isfile(os.path.join(d, "pipeline.py")):
            out.append((name, d))
    return out


def _load_pipeline(task_dir):
    spec = importlib.util.spec_from_file_location(
        "case_pipeline_%s" % os.path.basename(task_dir),
        os.path.join(task_dir, "pipeline.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_all_options_pipelines_degrade_when_upstream_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(options_metrics, "points_for", lambda task_key: [])
    monkeypatch.setattr(options_metrics, "_store_points", lambda task_key: [])
    tasks = _options_tasks()
    assert tasks, "没找到任何 options_* 任务"
    for name, d in tasks:
        out_dir = str(tmp_path / name)
        os.makedirs(out_dir, exist_ok=True)
        mod = _load_pipeline(d)
        ctx = _Ctx(out_dir)
        assert mod.emit(ctx) == [], "%s 上游缺失应返回空点" % name
        latest = json.load(open(os.path.join(out_dir, "latest.json"), encoding="utf-8"))
        assert latest.get("status") == "degraded", "%s 应落 degraded latest.json" % name
        assert latest.get("missing"), "%s degraded 应写明缺哪份产物" % name
        assert latest.get("points") == []
        assert any("降级" in w[0] for w in ctx.warns), "%s 应发降级告警" % name


def test_missing_hint_covers_all_parsers():
    missing = set(options_metrics._PARSERS) - set(options_metrics._MISSING_HINT)
    assert not missing, "这些任务缺 _MISSING_HINT：%r" % sorted(missing)


def test_pcr_close_empty_shell_degrades_not_stale(tmp_path, monkeypatch):
    root = tmp_path / "options_utility"
    (root / "alert").mkdir(parents=True)
    (root / "alert" / "engine.py").write_text("", encoding="utf-8")
    outputs = root / "outputs"
    outputs.mkdir()
    (outputs / "20261229_oi_pcr.json").write_text(json.dumps(
        {"task": "oi_pcr", "date": "2026-12-29", "items": {"300ETF": 0.75}},
        ensure_ascii=False), encoding="utf-8")
    # 当日跑过但链里没数据：items 为空壳
    (outputs / "20261230_oi_pcr.json").write_text(json.dumps(
        {"task": "oi_pcr", "date": "2026-12-30", "items": {}},
        ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(options_metrics, "_options_root", lambda: str(root))
    out_dir = str(tmp_path / "out")
    os.makedirs(out_dir)
    ctx = _Ctx(out_dir)
    assert options_metrics.emit_for("options_pcr_close", ctx) == []
    latest = json.load(open(os.path.join(out_dir, "latest.json"), encoding="utf-8"))
    assert latest["status"] == "degraded"
    assert "oi_pcr" in latest["missing"][0]
