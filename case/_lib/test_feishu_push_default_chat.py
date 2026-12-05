# -*- coding: utf-8 -*-
"""``feishu_push.default_chat`` 的取值口径（2026-12-05）。

期货 / 宏观任务默认投「债券宏观」群，但**群 id 不写死**：走
``notify_init.resolve_chat("bond_macro")`` 的具名群口径（secrets 的
``feishu.chats.bond_macro`` 或环境变量 ``..._FEISHU_CHAT_ID_BOND_MACRO``）。
具名群没配时回落到默认群并在输出里说明是回落 —— 宁可发错群也要把报告发出去。
其它板块（stock / pick / watch …）行为不变，仍沿用 datahub 默认群。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

_MOD = [None]


def _fp():
    """按文件路径加载 case/_lib/feishu_push.py。

    不能 `import feishu_push`：全量跑时别的用例会把 `case/tech_consensus` 之类
    目录插到 sys.path 前面，同名模块会串到那边的 feishu_push.py；
    也不能在 collection 阶段导入 —— 那会把 `_notify=None` 固化给同进程里
    test_feishu_creds 的 preflight 用例（单跑绿、全量红）。
    """
    if _MOD[0] is None:
        import importlib.util
        path = os.path.join(HERE, "feishu_push.py")
        spec = importlib.util.spec_from_file_location("_feishu_push_under_test", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MOD[0] = mod
    return _MOD[0]


_ENV_BASE = "NOTIFY_APP_STOCK_DASHBOARD_FEISHU_CHAT_ID"

_SEQ = [0]


def _write_secrets(tmp_path, data):
    # 每次换文件名：app_secrets 按 (路径, mtime) 缓存，同一路径连续重写可能读到上一轮
    _SEQ[0] += 1
    p = tmp_path / ("secrets-%d.json" % _SEQ[0])
    p.write_text(json.dumps(data), encoding="utf-8")
    return str(p)


def _isolate(monkeypatch, tmp_path, data):
    """把凭据来源钉到临时 secrets，并关掉部署侧 notify.json 与相关环境变量。"""
    monkeypatch.setenv("APP_SECRETS_FILE", _write_secrets(tmp_path, data))
    monkeypatch.setenv("NOTIFY_CONFIG", str(tmp_path / "no-such-notify.json"))
    monkeypatch.delenv("COZE_SECRETS", raising=False)
    for name in (_ENV_BASE, _ENV_BASE + "_BOND_MACRO"):
        monkeypatch.delenv(name, raising=False)


def _task(monkeypatch, section):
    monkeypatch.setenv("CASE_TASK", "demo_task")
    monkeypatch.setattr(_fp(), "_task_section", lambda key: section)


def test_futures_task_uses_named_bond_macro(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path,
             {"feishu": {"chat_id": "oc_default", "chats": {"bond_macro": "oc_bond"}}})
    _task(monkeypatch, "futures")
    assert _fp().default_chat() == "oc_bond"


def test_macro_task_uses_env_named_group(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path, {"feishu": {"chat_id": "oc_default"}})
    monkeypatch.setenv(_ENV_BASE + "_BOND_MACRO", "oc_bond_env")
    _task(monkeypatch, "macro")
    assert _fp().default_chat() == "oc_bond_env"


def test_missing_named_group_falls_back_with_warning(tmp_path, monkeypatch, capsys):
    """具名群没配：回落默认群，但必须打出「回落」提示，不能静默换群。"""
    _isolate(monkeypatch, tmp_path, {"feishu": {"chat_id": "oc_default"}})
    _task(monkeypatch, "futures")
    assert _fp().default_chat() == "oc_default"
    assert "回落默认群" in capsys.readouterr().out


def test_stock_task_keeps_default_group(tmp_path, monkeypatch):
    """非期货/宏观板块不受影响：返回空串，交给 datahub 默认口径。"""
    _isolate(monkeypatch, tmp_path,
             {"feishu": {"chat_id": "oc_default", "chats": {"bond_macro": "oc_bond"}}})
    _task(monkeypatch, "stock")
    assert _fp().default_chat() == ""


def test_no_configured_chat_returns_empty(tmp_path, monkeypatch):
    _isolate(monkeypatch, tmp_path, {"feishu": {}})
    _task(monkeypatch, "macro")
    assert _fp().default_chat() == ""


def test_explicit_chat_id_still_wins(tmp_path, monkeypatch):
    """调用方显式传 chat_id 时优先级最高（_cfg 不再套用默认群）。"""
    _isolate(monkeypatch, tmp_path,
             {"feishu": {"chat_id": "oc_default", "chats": {"bond_macro": "oc_bond"}}})
    _task(monkeypatch, "futures")
    cfg = _fp()._cfg("oc_explicit")
    assert cfg["feishu"]["chat_id"] == "oc_explicit"