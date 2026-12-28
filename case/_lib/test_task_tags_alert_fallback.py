# -*- coding: utf-8 -*-
"""任务标签汇总：邮件兜底 + 飞书卡片报告解析/调度回归（离线）。"""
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
    monkeypatch.setattr(m, "resolve_tags_chat", lambda: ("oc_test_tags", "test:tags"))
    called = []
    monkeypatch.setattr(m.subprocess, "call", lambda cmd: called.append(cmd) or 0)
    assert m.main(["--days", "7", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "a@example.com" in out
    assert "dry-run" in out
    assert "oc_test_tags" not in out
    assert called == []


def test_main_still_sends_feishu_when_email_all_sent(monkeypatch, capsys):
    m = _load()
    monkeypatch.setenv("MAIL_DEFAULT_TO", "a@example.com")
    monkeypatch.setattr(m, "pending_alert_rows", lambda days: (2, 0))
    monkeypatch.setattr(m.subprocess, "call", lambda cmd: (_ for _ in ()).throw(AssertionError("no email send")))
    sent = []
    monkeypatch.setattr(m, "send_feishu_report",
                        lambda days, title, prefix: sent.append((days, title, prefix)) or 0)
    assert m.main(["--days", "7"]) == 0
    assert "跳过兜底" in capsys.readouterr().out
    assert sent == [(7, "任务结论标签汇总", "【任务标签】")]


def test_main_no_feishu_flag(monkeypatch):
    m = _load()
    monkeypatch.setenv("MAIL_DEFAULT_TO", "a@example.com")
    monkeypatch.setattr(m, "pending_alert_rows", lambda days: (2, 0))
    monkeypatch.setattr(m, "send_feishu_report",
                        lambda *a: (_ for _ in ()).throw(AssertionError("no feishu send")))
    assert m.main(["--days", "7", "--no-feishu"]) == 0


def test_main_fails_without_recipient(monkeypatch, capsys):
    m = _load()
    monkeypatch.delenv("MAIL_DEFAULT_TO", raising=False)
    monkeypatch.setattr(m, "default_to", lambda: "")
    monkeypatch.setattr(m, "send_feishu_report", lambda *a: 0)
    assert m.main(["--days", "7"]) == 1
    assert "未配置收件人" in capsys.readouterr().out


def test_send_feishu_report_uses_tags_chat_and_alert_level(monkeypatch, capsys):
    m = _load()
    monkeypatch.setattr(m, "resolve_tags_chat", lambda: ("oc_secret_target", "test:tags"))
    got = {}

    class _FakeNotify:
        @staticmethod
        def notify(**kw):
            got.update(kw)
            return {"ok": True, "subject": "【任务标签】★【严重】汇总",
                    "reason": "已发 3 条（跳过 0 条，飞书卡片 2 张）"}

    monkeypatch.setattr(m, "_notify_mod", lambda: _FakeNotify)
    rc = m.send_feishu_report(7, "任务结论标签汇总", "【任务标签】")
    assert rc == 0
    assert got["channel"] == "feishu"
    assert got["level"] == "alert"
    assert got["days"] == 7
    assert got["chat_id"] == "oc_secret_target"
    assert got["title"] == "任务结论标签汇总"
    assert got["subject_prefix"] == "【任务标签】"
    out = capsys.readouterr().out
    assert "test:tags" in out and "oc_secret_target" not in out


def test_send_feishu_report_missing_chat_and_failure(monkeypatch):
    m = _load()
    monkeypatch.setattr(m, "resolve_tags_chat", lambda: ("", "missing"))
    assert m.send_feishu_report(7, "t", "p") == 1
    monkeypatch.setattr(m, "resolve_tags_chat", lambda: ("oc_x", "test:tags"))

    class _FailNotify:
        @staticmethod
        def notify(**kw):
            return {"ok": False, "reason": "feishu 发送失败"}

    monkeypatch.setattr(m, "_notify_mod", lambda: _FailNotify)
    assert m.send_feishu_report(7, "t", "p") == 1


def test_modules_cmd_has_no_nested_quote_bug():
    for name in ("modules.json", "modules.example.json"):
        d = json.load(open(os.path.join(ROOT, name), encoding="utf-8"))
        mod = next(m for m in d["modules"] if m["key"] == "task_tags_notify")
        assert "task_tags_alert_fallback.py" in mod["cmd"]
        assert "get_secret('MAIL_DEFAULT_TO'" not in mod["cmd"]
        assert "bash -c" not in mod["cmd"]
