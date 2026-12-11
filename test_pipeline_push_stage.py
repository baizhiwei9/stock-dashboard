# -*- coding: utf-8 -*-
"""框架阶段白名单支持可选的 push 阶段。

背景：market_tech 的六阶段链路是 fetch → check → render → emit → push → dispatch，
push 单独发飞书、排在「指标入库」之后。但 case_registry 的 PIPELINE_STAGES 和
runner 的 STAGES 都只有五阶段，同步 task.json 后任务被判「name 非法：'push'」
直接停用并真实告警（2026-12-11 实测）。这里锁住三件事：

1. 注册表校验接受 push，且顺序在 emit 之后、dispatch 之前；
2. runner 的阶段元数据同样含 push，空转判定不会把 push 当未知阶段；
3. push 钩子走通用分支真的被执行（不是「未配置，跳过」）。
"""
import os
import sys
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "case", "_lib"))

import case_registry as R                                          # noqa: E402
import runner                                                      # noqa: E402


def _task(stages):
    return {"key": "zz_push", "title": "六阶段", "cmd": "python3 -u run.py",
            "timeout": 600, "sched": {"mode": "daily", "at": "20:25"},
            "pipeline": {"stages": stages}}


def _six_stages():
    return [
        {"name": "fetch", "hook": True},
        {"name": "check", "builtin": "artifacts"},
        {"name": "render", "hook": True},
        {"name": "emit", "hook": True, "builtin": "emit"},
        {"name": "push", "hook": True},
        {"name": "dispatch", "hook": True, "optional": True},
    ]


def test_registry_accepts_push_stage():
    assert R.validate_task(_task(_six_stages()), "zz_push") == []


def test_push_sits_between_emit_and_dispatch():
    order = R.PIPELINE_STAGES
    assert order.index("emit") < order.index("push") < order.index("dispatch")
    assert runner.STAGES == ("fetch", "check", "render", "emit", "push", "dispatch")
    assert runner.STAGE_CN["push"] == "推送"


def test_schema_stage_enum_allows_push():
    import json
    p = os.path.join(HERE, "case", "_schema", "task.schema.json")
    with open(p, encoding="utf-8") as f:
        schema = json.load(f)
    enum = schema["properties"]["pipeline"]["properties"]["stages"]["items"][
        "properties"]["name"]["enum"]
    assert "push" in enum
    assert enum.index("emit") < enum.index("push") < enum.index("dispatch")


def test_run_stage_executes_push_hook():
    calls = []
    ctx = SimpleNamespace(dry=False, last_rc=0, log=lambda *a, **k: None)

    def push(c):
        calls.append(c)
        return 0

    r = runner.run_stage("push", ctx, push, {"name": "push", "hook": True}, False)
    assert calls == [ctx]
    assert r["name"] == "push" and r["ok"] is True and not r.get("skipped")
