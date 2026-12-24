#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""转发失败的本地待发队列（outbox）：失败存下来、下次补发、同一天不重复发。"""
from __future__ import annotations

import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ingest_forward as F  # noqa: E402

ROWS = [{"metric_key": "re.listing", "obs_date": "2026-12-24",
         "value_num": 241309, "quality": "ok"},
        {"metric_key": "re.price", "obs_date": "2026-12-24",
         "value_num": 52814.0, "quality": "ok"}]


@pytest.fixture()
def stub(tmp_path, monkeypatch):
    """把网络层换成桩：fake.fail 控制成功/429，calls 记录真正发出去的 payload。"""
    monkeypatch.setenv("DASH_INGEST_URL", "http://stub/api")
    monkeypatch.setenv("DASH_INGEST_TOKEN", "tok")
    monkeypatch.setenv("DASH_INGEST_OUTBOX", str(tmp_path / "outbox.jsonl"))
    monkeypatch.setattr(F, "_hub_conf", lambda: {})
    monkeypatch.setattr(F, "hub_is_self", lambda: False)
    calls = []

    def fake_post(payload, url, tok, srv, timeout):
        calls.append(payload)
        if fake_post.fail:
            return False, "HTTP 429 quota_exceeded", True
        return True, '{"ok": true}', False

    fake_post.fail = False
    monkeypatch.setattr(F, "_post", fake_post)
    return fake_post, calls, tmp_path / "outbox.jsonl"


def _outbox(path):
    try:
        with open(path, encoding="utf-8") as f:
            return [json.loads(ln) for ln in f.read().splitlines() if ln.strip()]
    except OSError:
        return []


def test_success_leaves_no_outbox(stub):
    fake, calls, ob = stub
    r = F.forward("realestate_daily", ROWS)
    assert r["ok"] is True
    assert r["rows"] == 2
    assert len(calls) == 1
    assert _outbox(ob) == []


def test_failure_queues_then_next_run_flushes(stub):
    fake, calls, ob = stub
    fake.fail = True
    r = F.forward("realestate_daily", ROWS)
    assert r["ok"] is False
    assert r["outbox"] == {"sent": 0, "failed": 0, "pending": 1, "skipped": 0}
    entries = _outbox(ob)
    assert len(entries) == 1
    assert entries[0]["attempts"] == 1
    assert entries[0]["payload"]["domain"] == "realestate_daily"

    # 下一次运行：先补发队列里的旧条目，再发本次——本次 payload 与队列同一天，
    # 合并成一条发出去，不会重复发同一天两份。
    fake.fail = False
    calls.clear()
    r2 = F.forward("realestate_daily", ROWS)
    assert r2["ok"] is True
    assert len(calls) == 1
    assert r2["outbox"]["sent"] == 1 and r2["outbox"]["pending"] == 0
    assert _outbox(ob) == []


def test_same_day_retry_failure_still_reports_not_ok(stub):
    """同一天已在队列里，补发仍失败时不能误报 ok=True。"""
    fake, calls, ob = stub
    fake.fail = True
    r1 = F.forward("realestate_daily", ROWS)
    assert r1["ok"] is False
    r2 = F.forward("realestate_daily", ROWS)
    assert r2["ok"] is False
    assert r2["outbox"]["pending"] == 1
    entries = _outbox(ob)
    assert len(entries) == 1 and entries[0]["attempts"] == 2


def test_same_day_failures_stay_single_entry(stub):
    fake, calls, ob = stub
    fake.fail = True
    F.forward("realestate_daily", ROWS)
    F.forward("realestate_daily", ROWS)
    entries = _outbox(ob)
    assert len(entries) == 1, entries
    assert entries[0]["attempts"] == 2


def test_expired_entry_dropped(stub, monkeypatch):
    fake, calls, ob = stub
    fake.fail = True
    F.forward("realestate_daily", ROWS)
    # 把条目时间推到 30 天前，下次读取应丢弃
    entries = _outbox(ob)
    entries[0]["queued_ts"] = 1.0
    ob.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n",
                  encoding="utf-8")
    fake.fail = False
    calls.clear()
    r = F.forward("realestate_daily", ROWS)
    assert r["ok"] is True
    assert len(calls) == 1          # 只发本次，过期那条不再补
    assert _outbox(ob) == []
