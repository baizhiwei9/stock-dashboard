# -*- coding: utf-8 -*-
"""任务标签告警兜底：收件人默认解析 + 调度命令引号回归（离线）。"""
import importlib.util
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, "scripts", "task_tags_alert_fallback.py")


def _load():
    spec = importlib.util.spec_from_file_location("task_tags_alert_fallback_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_default_to_prefers_env(monkeypatch):
    m = _load()
    monkeypatch.setenv("MAIL_DEFAULT_TO", "a@example.com")
    assert m.default_to() == "a@example.com"


def test_main_dry_run_uses_default_to(monkeypatch, capsys):
    m = _load()
    monkeypatch.setenv("MAIL_DEFAULT_TO", "a@example.com")
    monkeypatch.setattr(m, "pending_alert_rows", lambda days: (2, 1))
    called = []
    monkeypatch.setattr(m.subprocess, "call", lambda cmd: called.append(cmd) or 0)
    assert m.main(["--days", "7", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "a@example.com" in out
    assert "dry-run" in out
    assert called == []


def test_main_skips_when_no_missing(monkeypatch, capsys):
    m = _load()
    monkeypatch.setenv("MAIL_DEFAULT_TO", "a@example.com")
    monkeypatch.setattr(m, "pending_alert_rows", lambda days: (2, 0))
    monkeypatch.setattr(m.subprocess, "call", lambda cmd: (_ for _ in ()).throw(AssertionError("no send")))
    assert m.main(["--days", "7"]) == 0
    assert "跳过兜底" in capsys.readouterr().out


def test_main_fails_without_recipient(monkeypatch, capsys):
    m = _load()
    monkeypatch.delenv("MAIL_DEFAULT_TO", raising=False)
    monkeypatch.setattr(m, "default_to", lambda: "")
    assert m.main(["--days", "7"]) == 1
    assert "未配置收件人" in capsys.readouterr().out


def test_modules_cmd_has_no_nested_quote_bug():
    for name in ("modules.json", "modules.example.json"):
        d = json.load(open(os.path.join(ROOT, name), encoding="utf-8"))
        mod = next(m for m in d["modules"] if m["key"] == "task_tags_notify")
        assert "task_tags_alert_fallback.py" in mod["cmd"]
        assert "get_secret('MAIL_DEFAULT_TO'" not in mod["cmd"]
        assert "bash -c" not in mod["cmd"]
