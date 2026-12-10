#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公开页私有域隔离的离线回归；不联网、不连真实 DataHub。"""
from __future__ import annotations

import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


class _StubModule(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None


def _load_build():
    saved = {k: sys.modules.get(k) for k in ("data_hub", "data_hub.tech")}
    tech = _StubModule("data_hub.tech")
    tech.INDEX_ORDER = ["000300.SH"]
    tech.SECURITIES = {"000300.SH": "沪深300"}
    tech.FUTURES = {}
    tech.REGISTRY = {}
    pkg = _StubModule("data_hub")
    pkg.tech = tech
    sys.modules.update({"data_hub": pkg, "data_hub.tech": tech})
    try:
        import build
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return build


def main() -> int:
    b = _load_build()
    calls = []

    def fake_latest(keys, sids, asof=None):
        keys = list(keys)
        calls.append((keys, list(sids)))
        assert all(b.public_metric(k) for k in keys), keys
        return {(k, sids[0]): {"obs_date": "2026-12-10", "value_num": 1.0,
                              "quality": "ok"} for k in keys}

    b.read_latest = fake_latest
    b.read_series = lambda *a, **k: []
    latest, series, obs = b.load_all("2026-12-10")
    assert calls and obs == "2026-12-10"
    assert all(b.public_metric(k) for k, _sid in latest)

    risks = [
        {"metric_key": "risk.score_all_a", "security_id": "881001.WI",
         "risk_level": "alert", "risk_note": "私有风险泄漏标记", "obs_date": "2026-12-10"},
        {"metric_key": "macro.pmi", "security_id": "CN.MACRO",
         "risk_level": "risk", "risk_note": "私有宏观泄漏标记", "obs_date": "2026-12-10"},
        {"metric_key": "trend.ma20_slope", "security_id": "000300.SH",
         "risk_level": "alert", "risk_note": "公开趋势告警", "obs_date": "2026-12-10",
         "value_num": 1.0},
        {"metric_key": "option.iv_skew", "security_id": "000300.SH",
         "risk_level": "opportunity", "risk_note": "公开期权提示", "obs_date": "2026-12-10",
         "value_num": 2.0},
    ]
    b.list_risk_points = lambda *a, **k: risks
    b.count_alerts = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("公开页不得采用未过滤的全量告警计数"))
    b.load_risk()
    assert b.risk_of("trend.ma20_slope", "000300.SH") == "alert"
    assert b.risk_of("risk.score_all_a", "881001.WI") is None
    assert b.sec_risk("881001.WI") == "none"
    alerts = b.render_alerts()
    assert "公开趋势告警" in alerts and "公开期权提示" in alerts
    assert "私有风险泄漏标记" not in alerts and "私有宏观泄漏标记" not in alerts
    assert "共 2 条" in alerts and "严重 1" in alerts and "机会 1" in alerts

    # 用临时 HTML 走完整 build 入口；所有外部数据与任务清单均为内存假数据。
    b.stats = lambda: {"db_path": "offline-test.db", "total_points": 4,
                       "n_metrics": 4, "n_securities": 1,
                       "date_min": "2026-12-10", "date_max": "2026-12-10"}
    b._domain_cov = lambda items: [(n, d, 1, 1, "2026-12-10") for n, d in items]
    b.render_etf_fund_card = lambda: ""
    b.render_health_section = lambda: '<section id="health">公开任务健康</section>'
    b.render_option_section = lambda *a: ('<section id="option">公开期权</section>', [])
    b.render_index_card = lambda sid, *a: (
        '<section id="i_000300_SH">公开股票%s</section>' % b.rbadge("trend.ma20_slope", sid))
    b.load_sections = lambda _path: {"sections": [
        {"key": "stock", "title": "股票", "enabled": True, "subs": []},
        {"key": "futures", "title": "期货", "enabled": True, "subs": []},
        {"key": "option", "title": "期权", "enabled": True, "subs": []},
        {"key": "health", "title": "任务健康", "enabled": True, "subs": []},
    ]}
    b._load_workers = lambda _enabled: [{
        "key": "public_worker", "title": "公开任务", "tab": "stock",
        "metrics": [{"key": "tech.consensus", "sec": "000300.SH", "name": "技术共识"},
                    {"key": "house.alerts.n", "sec": "", "name": "私有房价"}],
    }]
    b._case_workers = lambda: []
    b.render_registered_model = lambda w, *a: (
        '<section>公开注册指标</section>' if len(w["metrics"]) == 1 else "私有指标泄漏", [])

    with tempfile.TemporaryDirectory(prefix="public-page-") as td:
        out = os.path.join(td, "index.html")
        assert b.build(out, "2026-12-10") == out
        with open(out, encoding="utf-8") as f:
            doc = f.read()
    for text in ("公开股票", "公开期权", "公开任务健康", "公开注册指标", "公开趋势告警"):
        assert text in doc, text
    for text in ("模块管理", "admMask", "admBtn", "私有风险泄漏标记", "私有宏观泄漏标记",
                 "私有房价", "关键指标快照", "data-sec=\"macro\"", "data-sec=\"liquidity\"",
                 "data-sec=\"bond\"", "data-sec=\"realestate\"", "data-sec=\"risk\""):
        assert text not in doc, text
    for name in ("CSS", "JS_CORE", "load_sections", "mark_stale_refs", "reset_fresh_stats",
                 "render_registered_model", "chart_payload", "fresh_summary_html"):
        assert hasattr(b, name), "build_private.py 复用接口被误删: " + name
    print("ok: 公开取数、侧栏、告警与临时 HTML 均通过离线隔离回归")
    return 0


if __name__ == "__main__":
    sys.exit(main())
