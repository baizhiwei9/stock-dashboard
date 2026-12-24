#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ingest_forward 的回归测试（不联网、不落库）

覆盖三件最容易出事的：
1. build_payload 只放 quality=ok 的行，非法 metric/日期被丢掉；
2. domain 被规范化成总服务器可接受的形态（字母开头、小写、≤32）；
3. 任何配置缺失或网络异常都返回 dict，绝不抛异常打断本地落库。

    python3 case/_lib/test_ingest_forward.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ingest_forward as F  # noqa: E402

_OK = {"metric_key": "clearance.days", "security_id": "000300.SH",
       "obs_date": "2026-12-02", "value_num": 84.0, "quality": "ok"}
_MISS = {"metric_key": "clearance.flat_days", "security_id": "000300.SH",
         "obs_date": "2026-12-02", "value_num": None, "quality": "missing"}


def test_only_ok_rows():
    p = F.build_payload("clearance_cycle", [_OK, _MISS])
    assert len(p["rows"]) == 1, p
    assert p["rows"][0]["metric"] == "clearance.days"
    assert p["rows"][0]["value_num"] == 84.0


def test_bad_rows_dropped():
    bad = [{"metric_key": "含 空格", "obs_date": "2026-12-02", "value_num": 1},
           {"metric_key": "ok.metric", "obs_date": "20261202", "value_num": 1},
           {"metric_key": "ok.metric", "obs_date": "2026-12-02"}]
    assert F.build_payload("x", bad) == {}


def test_domain_normalized():
    assert F.build_payload("clearance_cycle", [_OK])["domain"] == "clearance_cycle"
    assert F.build_payload("XQ-Watch", [_OK])["domain"] == "xq_watch"
    d = F.build_payload("3rd", [_OK])["domain"]
    assert F._DOMAIN_OK.match(d), d
    assert len(F.build_payload("a" * 60, [_OK])["domain"]) <= 32


def test_source_tagged():
    assert F.build_payload("clearance_cycle", [_OK])["source"] == "case/clearance_cycle"


def test_never_raises():
    # 关掉 + 空行 + 垃圾输入都必须安静返回
    os.environ["DASH_INGEST_OFF"] = "1"
    try:
        assert F.forward("x", [_OK]).get("skipped") == "off"
    finally:
        os.environ.pop("DASH_INGEST_OFF", None)
    # 假装不是总服务器，确保后面的分支（含 payload 为空）也都安静返回
    orig = F.hub_is_self
    F.hub_is_self = lambda: False
    try:
        assert F.forward("x", []).get("skipped") == "no rows"
        assert F.forward("x", [None, "garbage", {}]).get("skipped") == "no rows"
    finally:
        F.hub_is_self = orig


def test_no_token_skips(monkeypatch):
    """没配 token 就别硬发（public 仓库里绝不能有 token），安静跳过。

    本机 secrets.json 的 center 段可能带真 token（部署机就是这样），只关
    DASHBOARD_ROOT 挡不住，所以这里把三处配置源和网络层一起关掉，保证用例
    既不会真发、也不会因为机器配置不同而一红一绿。
    """
    monkeypatch.setenv("DASH_INGEST_FORCE", "1")
    monkeypatch.setenv("DASHBOARD_ROOT", "/nonexistent-dashboard")
    monkeypatch.setenv("SD_INGEST_CONF", "/nonexistent-ingest.json")
    monkeypatch.delenv("DASH_INGEST_TOKEN", raising=False)
    monkeypatch.setattr(F, "_conf", lambda: {})
    monkeypatch.setattr(F, "_hub_conf", lambda: {})
    monkeypatch.setattr(F, "_secrets_center", lambda: {})
    monkeypatch.setattr(F, "hub_is_self", lambda: False)

    def _no_net(*a, **k):
        raise AssertionError("没 token 时不该联网发送：%r" % (a,))

    monkeypatch.setattr(F, "_post", _no_net)
    r = F.forward("x", [_OK])
    assert r.get("skipped") == "no token", r


def test_task_freq():
    """频率判定：一天多个时间点（>2）算分钟级，其余日更。

    daily 的任务在总服务器每天最多成功 2 次；intraday 不限次但看板不展示。
    """
    assert F._task_freq("clearance_cycle") == "daily", F._task_freq("clearance_cycle")
    assert F._task_freq("etf_fund_watch") == "intraday", F._task_freq("etf_fund_watch")
    assert F._task_freq("no_such_task_xyz") == "daily"   # 读不到按日更，保守


def test_payload_has_freq():
    """payload 必须带 freq，否则总服务器按 daily 卡 2 次，分钟级任务会被误拦。"""
    p = F.build_payload("clearance_cycle", [_OK])
    assert p.get("freq") in ("daily", "intraday"), p


def main() -> int:
    import inspect
    import pytest
    for name, fn in sorted(globals().items()):
        if not (name.startswith("test_") and callable(fn)):
            continue
        if "monkeypatch" in inspect.signature(fn).parameters:
            mp = pytest.MonkeyPatch()
            try:
                fn(mp)
            finally:
                mp.undo()
        else:
            fn()
        print("  ✅", name)
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
