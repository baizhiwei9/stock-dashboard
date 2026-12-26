# -*- coding: utf-8 -*-
"""stock-dashboard #362 代码评审修复回归测试。

覆盖：
- 统一 ``feishu_push.app_post``：文本 payload（dict / JSON 字符串）提取、卡片/裸卡片、
  真实失败返回；
- ``push_card_to_feishu(..., app_only=True)`` 明确走自建应用路由；
- manning_flow 三个脚本模块顶层发送调用不会早于 ``_app_post`` 定义；
- 已迁移 sender 不再保留 webhook 为空前置拦截 / 直发 webhook；
- ``_paths.bootstrap`` 保持候选顺序（环境变量优先）。
"""
import ast
import importlib.util
import os
import sys
import types

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
CASE_LIB = os.path.join(HERE, "case", "_lib")

_MOD = [None]


def _fp():
    if _MOD[0] is None:
        path = os.path.join(CASE_LIB, "feishu_push.py")
        spec = importlib.util.spec_from_file_location("_feishu_push_issue362", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _MOD[0] = mod
    return _MOD[0]


def _install_legacy_stub(monkeypatch, *, ok=True, error=None):
    calls = []
    pkg = types.ModuleType("data_hub")
    pkg.__path__ = []
    notify = types.ModuleType("data_hub.notify")
    notify.__path__ = []
    legacy = types.ModuleType("data_hub.notify.legacy_send")

    def send_text(text):
        if error:
            raise RuntimeError(error)
        calls.append(("text", text))
        return ok, []

    def send_card(payload):
        if error:
            raise RuntimeError(error)
        calls.append(("card", payload))
        return ok, []

    legacy.send_text = send_text
    legacy.send_card = send_card
    notify.legacy_send = legacy
    pkg.notify = notify
    monkeypatch.setitem(sys.modules, "data_hub", pkg)
    monkeypatch.setitem(sys.modules, "data_hub.notify", notify)
    monkeypatch.setitem(sys.modules, "data_hub.notify.legacy_send", legacy)
    return calls


def test_app_post_extracts_dict_text_payload(monkeypatch):
    calls = _install_legacy_stub(monkeypatch)
    resp = _fp().app_post({"msg_type": "text", "content": {"text": "正文内容"}}, timeout=5)
    assert resp.ok is True
    assert resp.status_code == 200
    assert resp.json() == {"code": 0, "msg": "app"}
    assert calls == [("text", "正文内容")]


def test_app_post_extracts_json_string_text_payload(monkeypatch):
    calls = _install_legacy_stub(monkeypatch)
    resp = _fp().app_post(json={"msg_type": "text", "content": "{\"text\": \"字符串正文\"}"})
    assert resp.ok is True
    assert calls == [("text", "字符串正文")]


def test_app_post_card_payload_and_bare_card(monkeypatch):
    calls = _install_legacy_stub(monkeypatch)
    payload = {"msg_type": "interactive", "card": {"elements": [1]}}
    assert _fp().app_post(json=payload).ok is True
    bare = {"elements": [2]}
    assert _fp().app_post(bare).ok is True
    assert calls == [("card", payload), ("card", bare)]


def test_app_post_reports_real_failure(monkeypatch):
    _install_legacy_stub(monkeypatch, ok=False)
    resp = _fp().app_post({"msg_type": "interactive", "card": {}})
    assert resp.ok is False
    assert resp.status_code == 500
    assert resp.json()["code"] == -1


def test_app_post_reports_exception(monkeypatch):
    _install_legacy_stub(monkeypatch, error="boom")
    resp = _fp().app_post({"msg_type": "text", "content": {"text": "x"}})
    assert resp.ok is False
    assert "boom" in resp.json()["msg"]


def test_push_card_app_only_uses_routing_app_only(monkeypatch):
    mod = _fp()
    captured = {}

    class FakeNotify:
        @staticmethod
        def load():
            return {"feishu": {"chat_id": "default-chat", "app_id": "id",
                               "app_secret": "secret", "webhook_url": "https://hook"}}

    class FakeRouting:
        @staticmethod
        def push_card(card, chat_id=None, cfg=None, app_only=False):
            captured.update(card=card, chat_id=chat_id, cfg=cfg, app_only=app_only)
            return [{"ok": True, "chat_id": chat_id or "default-chat"}]

    FakeNotify.routing = FakeRouting
    monkeypatch.setattr(mod, "_notify", FakeNotify)
    monkeypatch.setattr(mod, "default_chat", lambda: "")
    card = {"elements": ["x"]}
    assert mod.push_card_to_feishu({"msg_type": "interactive", "card": card},
                                   chat_id="target-chat", app_only=True) is True
    assert captured["card"] == card
    assert captured["chat_id"] == "target-chat"
    assert captured["app_only"] is True


def test_push_card_app_only_failure_returns_false(monkeypatch):
    mod = _fp()

    class FakeNotify:
        @staticmethod
        def load():
            return {"feishu": {"app_id": "id", "app_secret": "secret"}}

        class routing:
            @staticmethod
            def push_card(card, chat_id=None, cfg=None, app_only=False):
                return [{"ok": False, "msg": "invalid chat"}]

    monkeypatch.setattr(mod, "_notify", FakeNotify)
    monkeypatch.setattr(mod, "default_chat", lambda: "")
    assert mod.push_card_to_feishu({"elements": []}, chat_id="c", app_only=True) is False


@pytest.mark.parametrize("name", ["send_feishu.py", "send_feishu_v2.py", "send_feishu_v3.py"])
def test_manning_top_level_send_after_app_post_definition(name):
    path = os.path.join(HERE, "case", "manning_flow", name)
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=path)
    def_line = None
    calls = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "_app_post":
            def_line = node.lineno
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            fn = node.value.func
            if isinstance(fn, ast.Name) and fn.id in ("_app_post", "send_feishu_card"):
                calls.append((fn.id, node.lineno))
    assert def_line is not None
    for fn, line in calls:
        assert line > def_line, f"{name}:{line} top-level {fn}() runs before _app_post def at {def_line}"


@pytest.mark.parametrize("rel", [
    "case/_shared/limit_up_predictor/daily_runner.py",
    "case/credit_spread_weekly/scripts/credit_monitor.py",
    "case/credit_spread_weekly/scripts/panoramic_monitor.py",
    "case/five_strategy/daily_report.py",
    "case/macro_weekly/weekly_track.py",
    "case/factor_daily/daily_factor_report.py",
    "case/m1_pmi_monthly/pusher.py",
    "case/pmi_export/pusher.py",
    "case/us_treasury_weekly/send_move_card.py",
    "case/cn_us_inventory/build_report.py",
    "case/cn_us_inventory/render_chart.py",
    "case/futures_xsec_hedge/commodity_spread_scanner/run_spread_monitor.py",
    "case/option_risk_cn_us/email_alert.py",
    "case/_shared/liq_lib/liq_credit_weekly.py",
    "tasks/t1f317c6b/market_state_daily.py",
    "tasks/t1f317c6b/rzrq_activity_monitor/rzrq_monitor.py",
])
def test_senders_no_direct_webhook_post_or_empty_gate(rel):
    path = os.path.join(HERE, rel)
    with open(path, encoding="utf-8") as fh:
        src = fh.read()
    for needle in (
        "未配置飞书 Webhook，跳过发送",
        "未配置 webhook，跳过",
        "未配置飞书 webhook",
        "未找到飞书 webhook",
        "requests.post(FEISHU_WEBHOOK",
        "requests.post(hook",
        "requests.post(HOOK",
        "urllib.request.Request(hook",
        "urllib.request.Request(\n        WEBHOOK",
        "urllib.request.Request(WEBHOOK_URL",
    ):
        assert needle not in src, f"{rel} still contains {needle!r}"


def test_etf_paths_bootstrap_preserves_priority(tmp_path, monkeypatch):
    case_dir = os.path.join(HERE, "case", "etf_macd_monitor")
    if case_dir not in sys.path:
        sys.path.insert(0, case_dir)
    import _paths
    env_hub = tmp_path / "env_hub"
    repo_hub = tmp_path / "repo_hub"
    (env_hub / "data_hub").mkdir(parents=True)
    (repo_hub / "data_hub").mkdir(parents=True)
    env_s, repo_s = str(env_hub), str(repo_hub)
    monkeypatch.setattr(_paths, "lib_dirs", lambda: [])
    monkeypatch.setattr(_paths, "hub_dirs", lambda: [env_s, repo_s])
    saved = list(sys.path)
    try:
        for d in (env_s, repo_s):
            while d in sys.path:
                sys.path.remove(d)
        _paths.bootstrap()
        assert sys.path.index(env_s) < sys.path.index(repo_s)
    finally:
        sys.path[:] = saved
