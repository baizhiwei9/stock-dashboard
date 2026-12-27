# -*- coding: utf-8 -*-
"""issue #370 回归测试（自包含、离线）。

覆盖：
1. case/tech_consensus(_daily)/feishu_push.py 的 _app_post 自引用导入；
2. tasks/tf0becb2c 四个脚本的 _resolve_paths 会话目录回溯；
3. tasks/tc818615e 工作区根解析（ws_paths / run_weekly / push_card）；
4. tasks/tf0becb2c/weekly_push.py upload 与 _app_post 的模块名污染；
5. case/_lib/feishu_push.app_post 按 default_chat 路由到 section 群；
6. tasks/tc818615e/run_report.py 无 config.json 且取不到交易日时不 KeyError。
"""
import datetime
import importlib.util
import json
import os
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.abspath(__file__))
CASE_LIB = os.path.join(ROOT, "case", "_lib")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _install_legacy_stub(monkeypatch, *, ok=True, error=None, calls=None):
    if calls is None:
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


# ── 1. tech_consensus(_daily) _app_post 自引用导入 ──────────────────────
@pytest.mark.parametrize("rel", [
    "case/tech_consensus/feishu_push.py",
    "case/tech_consensus_daily/feishu_push.py",
])
def test_shim_app_post_survives_same_named_module(rel, monkeypatch):
    monkeypatch.delenv("CASE_TASK", raising=False)
    monkeypatch.delenv("FEISHU_ROUTE", raising=False)
    calls = _install_legacy_stub(monkeypatch)
    path = os.path.join(ROOT, rel)
    mod = _load("_issue370_shim_%s" % rel.replace("/", "_").replace(".", "_"), path)
    # 模拟脚本目录在 sys.path 前部：import feishu_push 会命中本文件（无 app_post）
    old_path = list(sys.path)
    try:
        monkeypatch.syspath_prepend(os.path.dirname(path))
        monkeypatch.setitem(sys.modules, "feishu_push", mod)
        monkeypatch.delitem(sys.modules, "_case_lib_feishu_push_app_post", raising=False)
        resp = mod._app_post(json={"msg_type": "text",
                                   "content": {"text": "来自 %s" % rel}})
    finally:
        sys.path[:] = old_path
    assert resp.ok is True
    assert resp.json()["code"] == 0
    assert calls == [("text", "来自 %s" % rel)]


# ── 2. tf0becb2c _resolve_paths 会话目录回溯 ────────────────────────────
_DATA_SES = "ses_gffe5e6ceeb364ffeNZ3DY2SCHDLO20"


@pytest.mark.parametrize("name", [
    "weekly_screen.py", "weekly_chart.py",
    "weekly_list_image.py", "weekly_push.py",
])
def test_tf0becb2c_resolve_paths_from_session_dir(name, tmp_path, monkeypatch):
    path = os.path.join(ROOT, "tasks", "tf0becb2c", name)
    old_env = os.environ.get("DUMATE_WORKSPACE")
    old_path = list(sys.path)
    try:
        monkeypatch.delenv("DUMATE_WORKSPACE", raising=False)
        mod = _load("_issue370_%s" % name.replace(".", "_"), path)
    finally:
        if old_env is None:
            os.environ.pop("DUMATE_WORKSPACE", None)
        else:
            os.environ["DUMATE_WORKSPACE"] = old_env
        sys.path[:] = old_path

    ws = tmp_path / "workspace"
    (ws / "ses_other").mkdir(parents=True)
    env_ses = str(ws / "ses_other")

    # a) 数据目录存在：按父目录候选选中 workspace 根
    (ws / _DATA_SES).mkdir()
    root, data_ws = mod._resolve_paths(env_ses)
    assert root == str(ws)
    assert data_ws == str((ws / _DATA_SES).resolve())

    # b) 仅锚点存在（.fonts）
    (ws / _DATA_SES).rmdir()
    (ws / ".fonts").mkdir()
    root, data_ws = mod._resolve_paths(env_ses)
    assert root == str(ws)
    assert data_ws == str((ws / _DATA_SES).resolve())

    # c) 无数据目录/锚点：fallback 去掉 ses_* 层级
    (ws / ".fonts").rmdir()
    root, data_ws = mod._resolve_paths(env_ses)
    assert root == str(ws)
    assert data_ws == str(ws / _DATA_SES)


# ── 3. tc818615e 工作区根解析 ──────────────────────────────────────────
def _ws_paths():
    return _load("_issue370_ws_paths",
                 os.path.join(ROOT, "tasks", "tc818615e", "ws_paths.py"))


def test_pick_ws_anchor_and_strip(tmp_path):
    wp = _ws_paths()
    ws = tmp_path / "workspace"
    cfg_dir = ws / wp.CFG_SES / "pylibs"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "ts_config.py").write_text("TS_TOKEN=''\nTS_HTTP_URL=''\n",
                                          encoding="utf-8")
    env_ses = ws / "ses_other"
    env_ses.mkdir()
    root, cfg = wp.pick_ws(here=str(tmp_path / "here"), env=str(env_ses))
    assert root == str(ws)
    assert cfg == str(cfg_dir)

    # 锚点缺失时 fallback 去掉 ses_*
    ws2 = tmp_path / "workspace2"
    (ws2 / "ses_other").mkdir(parents=True)
    root, cfg = wp.pick_ws(here=str(tmp_path / "here"),
                           env=str(ws2 / "ses_other"))
    assert root == str(ws2)
    assert cfg == str(ws2 / wp.CFG_SES / "pylibs")


def test_push_card_resolves_session_workspace(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    (ws / "ses_x").mkdir(parents=True)
    (ws / "skills" / "user" / "momentum-risk-control").mkdir(parents=True)
    (ws / "feishu_router").mkdir()
    (ws / "feishu_router" / "feishu_router.py").write_text("GROUPS = {}\n",
                                                          encoding="utf-8")
    monkeypatch.setenv("DUMATE_WORKSPACE", str(ws / "ses_x"))
    monkeypatch.delenv("FEISHU_ROUTER_DIR", raising=False)
    old_path = list(sys.path)
    old_router = sys.modules.pop("feishu_router", None)
    try:
        mod = _load("_issue370_push_card",
                    os.path.join(ROOT, "tasks", "tc818615e", "push_card.py"))
        assert mod.WS == str(ws)
        assert mod.ROUTER_DIR == str(ws / "feishu_router")
        assert mod.CONFIG_CANDIDATES[0] == str(
            ws / "skills" / "user" / "momentum-risk-control" / "feishu_config.py")
    finally:
        sys.path[:] = old_path
        sys.modules.pop("feishu_router", None)
        if old_router is not None:
            sys.modules["feishu_router"] = old_router


def test_run_weekly_passes_normalized_workspace(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    pylibs = ws / "pylibs"
    pylibs.mkdir(parents=True)
    (pylibs / "ts_config.py").write_text("TS_TOKEN=''\nTS_HTTP_URL=''\n",
                                         encoding="utf-8")
    task = tmp_path / "task"
    task.mkdir()
    (task / "config.json").write_text(json.dumps({"asof": "2026-12-26"}),
                                      encoding="utf-8")
    gap_dir = task / "data" / "gap"
    gap_dir.mkdir(parents=True)
    (gap_dir / "summary.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("DUMATE_WORKSPACE", str(ws / "ses_x"))
    mod = _load("_issue370_run_weekly",
                os.path.join(ROOT, "tasks", "tc818615e", "run_weekly.py"))
    seen = []

    def fake_run(cmd, cwd, env=None, label=""):
        seen.append((label, cmd, env))
        return 0

    monkeypatch.setattr(mod, "run", fake_run)
    monkeypatch.setattr(sys, "argv", ["run_weekly.py", "--task-dir", str(task),
                                      "--skip-gap"])
    rc = mod.main()
    assert rc == 0
    assert len(seen) == 2
    for _label, _cmd, env in seen:
        assert env["DUMATE_WORKSPACE"] == str(ws)


# ── 4. weekly_push upload/_app_post 不串模块 ────────────────────────────
def test_weekly_push_upload_does_not_shadow_feishu_push(tmp_path, monkeypatch):
    monkeypatch.delenv("DUMATE_WORKSPACE", raising=False)
    old_path = list(sys.path)
    old_mod = sys.modules.pop("feishu_push", None)
    try:
        mod = _load("_issue370_weekly_push",
                    os.path.join(ROOT, "tasks", "tf0becb2c", "weekly_push.py"))
        legacy_dir = tmp_path / "tech_consensus_daily"
        legacy_dir.mkdir()
        (legacy_dir / "feishu_push.py").write_text(
            "def _tenant_token(a, b):\n    return 'tk'\n"
            "def upload_image(tok, path):\n    return 'img_key:' + tok\n",
            encoding="utf-8")
        cfg_path = tmp_path / "feishu_config.py"
        cfg_path.write_text("APP_ID='id'\nAPP_SECRET='sec'\n", encoding="utf-8")
        monkeypatch.setattr(mod, "PUSH_MOD", str(legacy_dir))
        monkeypatch.setattr(mod, "FEISHU_CFG", str(cfg_path))
        png = tmp_path / "a.png"
        png.write_bytes(b"x")
        assert mod.upload(str(png)) == "img_key:tk"
        assert "feishu_push" not in sys.modules

        # upload 之后再走 _app_post shim 不再命中同名旧模块
        fake_alias = types.ModuleType("_case_lib_feishu_push_app_post")
        fake_alias.app_post = lambda *a, **kw: ("ok", a, kw)
        monkeypatch.setitem(sys.modules, "_case_lib_feishu_push_app_post",
                            fake_alias)
        assert mod._app_post(json={"x": 1})[0] == "ok"
    finally:
        sys.path[:] = old_path
        sys.modules.pop("feishu_push", None)
        if old_mod is not None:
            sys.modules["feishu_push"] = old_mod


# ── 5. app_post 按 default_chat 路由到 section 群 ───────────────────────
def test_app_post_routes_to_default_chat(monkeypatch):
    mod = _load("_issue370_feishu_push", os.path.join(CASE_LIB, "feishu_push.py"))
    calls = []
    legacy_calls = _install_legacy_stub(monkeypatch, calls=[])

    class FakeRouting:
        @staticmethod
        def push_text(text, chat_id=None, cfg=None, app_only=False):
            calls.append(("text", text, chat_id, cfg, app_only))
            return [{"ok": True, "chat_id": chat_id, "msg": "ok"}]

        @staticmethod
        def push_card(card, chat_id=None, cfg=None, app_only=False):
            calls.append(("card", card, chat_id, cfg, app_only))
            return [{"ok": False, "chat_id": chat_id, "error": "bad"}]

    class FakeNotify:
        routing = FakeRouting

        @staticmethod
        def load():
            return {"feishu": {"chat_id": "oc_default"}}

    monkeypatch.setattr(mod, "_notify", FakeNotify)
    monkeypatch.setattr(mod, "default_chat", lambda: "oc_bond")

    resp = mod.app_post({"msg_type": "text", "content": {"text": "宏观周报"}})
    assert resp.ok is True
    assert calls[0][0] == "text"
    assert calls[0][1] == "宏观周报"
    assert calls[0][2] == "oc_bond"
    assert calls[0][3]["feishu"]["chat_id"] == "oc_bond"
    assert calls[0][4] is True
    assert legacy_calls == []

    resp2 = mod.app_post(json={"msg_type": "interactive",
                               "card": {"elements": [1]}})
    assert resp2.ok is False
    assert resp2.status_code == 500
    assert "bad" in resp2.json()["msg"]
    assert calls[1][0] == "card"
    assert calls[1][1] == {"elements": [1]}
    assert calls[1][2] == "oc_bond"
    assert calls[1][4] is True
    assert legacy_calls == []


# ── 6. run_report 无 config.json 且无交易日不 KeyError ──────────────────
def test_run_report_seeds_asof_without_config(tmp_path, monkeypatch):
    ws = tmp_path / "workspace"
    pylibs = ws / "pylibs"
    pylibs.mkdir(parents=True)
    (pylibs / "ts_config.py").write_text(
        "TS_TOKEN=''\nTS_HTTP_URL='http://127.0.0.1:9'\n", encoding="utf-8")
    task = tmp_path / "task"
    task.mkdir()
    monkeypatch.setenv("DUMATE_WORKSPACE", str(ws))
    old_path = list(sys.path)
    old_env = os.environ.get("DUMATE_WORKSPACE")
    try:
        mod = _load("_issue370_run_report",
                    os.path.join(ROOT, "tasks", "tc818615e", "run_report.py"))
    finally:
        sys.path[:] = old_path
        if old_env is None:
            os.environ.pop("DUMATE_WORKSPACE", None)
        else:
            os.environ["DUMATE_WORKSPACE"] = old_env
    monkeypatch.setattr(mod, "latest_trade_date", lambda: None)
    ran = []
    monkeypatch.setattr(mod, "run_script",
                        lambda *a, **kw: ran.append((a, kw)) or 0)
    monkeypatch.setattr(sys, "argv", ["run_report.py", "--task-dir", str(task),
                                      "--no-push", "--skip-fetch"])
    mod.main()
    cfg = json.loads((task / "config.json").read_text(encoding="utf-8"))
    today = datetime.date.today()
    assert cfg["asof"] == "%s-%s-%s" % (today.strftime("%Y"), today.strftime("%m"),
                                        today.strftime("%d"))
    assert cfg["table_asof"] == cfg["asof"]
    assert cfg["report_name"] == "将军成长股拓扑选股"
