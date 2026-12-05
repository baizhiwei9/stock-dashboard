#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板块统一归并成 8 个资产类型：地产 / 股票 / 债券 / 宏观 / 流动性 / 因子 /
期货 / 其他。

原来 sections.json 有 10 个板块（stock/futures/realestate/macro/liquidity/
bond/option/risk/health/modules），主站上就是十来个标签。这里锁住三件事：

1. 标签固定 8 个，id 为 sec_<canonical>，顺序按 SECTION_TITLES 递增；
2. 任何历史 section 写法都收进这 8 个之一，认不出来的进「其他」，不丢窗口；
3. 没有真正产出的任务（既无 report 也无图）不上标签。
"""
import json
import os

import pytest

import async_dashboard_adapter as A

PNG = b"\x89PNG\r\n\x1a\n"


def test_canonical_section_aliases():
    cases = {
        "realestate": "realestate", "house": "realestate", "property": "realestate",
        "stock": "stock", "equity": "stock", "sector": "stock",
        "factor": "factor", "alpha": "factor",
        "futures": "futures", "commodity": "futures", "basis": "futures",
        "macro": "macro", "fiscal": "macro",
        "liquidity": "liquidity", "funding": "liquidity", "margin": "liquidity",
        "bond": "bond", "credit": "bond", "rate": "bond", "macro_bond": "bond",
        "risk": "misc", "option": "misc", "health": "misc", "modules": "misc",
        "": "misc", "认不出来的": "misc", None: "misc",
    }
    for raw, want in cases.items():
        assert A.canonical_section(raw) == want, raw


def test_registry_accepts_factor_section():
    """task.json 写 section=factor 必须是合法配置。

    看板口径早有「因子」（SECTION_TITLES/factor 别名），但 case_registry 的
    SECTIONS 白名单漏了它，私有任务被校验成「section 非法」直接停跑
    （2026-12-05 factor_rotation 告警）。两层口径要锁在同一条测试里。
    """
    import case_registry as R
    base = {"key": "zz_factor", "title": "因子", "cmd": "true", "timeout": 60,
            "sched": {"mode": "daily", "at": "09:00"}}
    for sec in ("factor", "misc"):
        for vis in ("private", "public"):
            t = dict(base, section=sec, visibility=vis)
            assert R.validate_task(t, "zz_factor") == [], (sec, vis)


def test_registry_accepts_fiscal_section():
    """task.json 写 section=fiscal 必须是合法配置，且不再留「未登记」提示。

    2026-12-05 财政政策单列：precious-task 侧 local_debt_weekly / mpa_briefing
    都写 section=fiscal（看板 precious_dashboard 已有「财政政策」tab），但
    case_registry 的 SECTIONS 白名单漏了它 —— 任务照跑，runner 每次多一条
    「section 未登记」的非致命 warning，谁看日志都以为是任务自己的问题。
    """
    import case_registry as R
    base = {"key": "zz_fiscal", "title": "财政", "cmd": "true", "timeout": 60,
            "sched": {"mode": "monthly", "days": [21], "at": "09:00"}}
    for vis in ("private", "public"):
        warns = []
        t = dict(base, section="fiscal", visibility=vis)
        assert R.validate_task(t, "zz_fiscal", warns) == [], vis
        assert warns == [], warns          # 白名单缺项的提示必须消失


def test_section_titles_are_fixed_eight():
    assert [k for k in A.SECTION_TITLES] == \
        ["realestate", "stock", "bond", "macro", "liquidity",
         "factor", "futures", "misc"]
    orders = [A.SECTION_TITLES[k][1] for k in A.SECTION_TITLES]
    assert orders == sorted(orders)                       # 顺序递增
    assert A.SECTION_TITLES["factor"][0] == "因子"
    assert A.SECTION_TITLES["misc"][0] == "其他"


def _build(tmp_path, monkeypatch, tasks):
    extra = tmp_path / "extra"
    for t in tasks:
        d = extra / t["key"]
        (d / "out").mkdir(parents=True, exist_ok=True)
        (d / "task.json").write_text(json.dumps(t), encoding="utf-8")
        for name in t.get("files", []):
            p = d / "out" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(PNG if name.endswith(".png") else b"<html><body>x</body></html>")
    monkeypatch.setenv("CASE_EXTRA_DIRS", str(extra))
    monkeypatch.delenv("ASYNC_DASHBOARD_URL", raising=False)
    monkeypatch.setattr(A, "center_stats", lambda *a, **k: (None, "offline"))
    return A.build_dashboard(storage="file:%s" % (tmp_path / "state.json"),
                             role="distributed", server_id="domate")


def test_labels_are_exactly_eight(tmp_path, monkeypatch):
    pytest.importorskip("async_dashboard")
    d = _build(tmp_path, monkeypatch, [
        {"key": "zz_a", "title": "A", "section": "bond", "files": ["a.html"]}])
    d.bootstrap()
    ids = sorted(x["id"] for x in d.storage.list(d.NS_LABEL) if str(x["id"]).startswith("sec_"))
    assert ids == ["sec_bond", "sec_factor", "sec_futures", "sec_liquidity",
                   "sec_macro", "sec_misc", "sec_realestate", "sec_stock"]
    assert "sec_unsorted" not in ids


def test_unknown_section_lands_in_misc_and_empty_task_hidden(tmp_path, monkeypatch):
    pytest.importorskip("async_dashboard")
    d = _build(tmp_path, monkeypatch, [
        {"key": "zz_bond", "title": "债", "section": "bond", "files": ["b.html"]},
        {"key": "zz_weird", "title": "怪", "section": "认不出来的", "files": ["w.html"]},
        {"key": "zz_empty", "title": "空", "section": "stock", "files": []},
    ])
    d.bootstrap()
    panels = {p["id"]: p for p in d.storage.list(d.NS_PANEL)}
    bond_panels = [p for p in panels.values()
                   if str(p["id"]).startswith("zz_bond__report__")]
    weird_panels = [p for p in panels.values()
                    if str(p["id"]).startswith("zz_weird__report__")]
    assert bond_panels and bond_panels[0]["label_id"] == "sec_bond"
    assert weird_panels and weird_panels[0]["label_id"] == "sec_misc"
    assert not any(str(p["id"]).startswith("zz_empty__report")
                   for p in panels.values())         # 没产出 → 不上标签


def test_unknown_section_warns_but_does_not_block():
    """未登记的 section 只提示、不停跑（2026-12-05）。

    之前 section 不在 SECTIONS 里算致命错误，任务被静默停用：一天之内
    factor_rotation（section=factor）和 dumate_daily_summary（section=misc）
    先后报「section 非法」，业务侧完全看不出是框架白名单的问题，只能一封封
    告警地补白名单、发版、再同步到每台机器。板块只决定页面分栏，不该拦执行。
    """
    import case_registry as R
    base = {"key": "zz_typo", "title": "拼错的板块", "cmd": "true", "timeout": 60,
            "sched": {"mode": "daily", "at": "09:00"}}
    for vis in ("private", "public"):
        t = dict(base, section="futeress", visibility=vis)
        warns = []
        assert R.validate_task(t, "zz_typo", warns) == [], vis
        assert warns and "futeress" in warns[0], vis
        assert "futures" in warns[0]                  # 给出最近邻，拼错能直接看出来


def test_public_task_without_section_warns_only():
    """public 任务漏写 section：同样只提示（会归到「其他」），不拦停。"""
    import case_registry as R
    t = {"key": "zz_nosec", "title": "没写板块", "cmd": "true", "timeout": 60,
         "sched": {"mode": "daily", "at": "09:00"}, "visibility": "public"}
    warns = []
    assert R.validate_task(t, "zz_nosec", warns) == []
    assert warns and "section 留空" in warns[0]


def test_disabled_task_never_alerts():
    """enabled=false 的任务不占告警通道（2026-12-05）。

    dumate_daily_summary / factor_rotation 在 task.json 里都是 enabled=false，
    本来就不跑，却因为 section 校验被当成「配置错误」发了告警。人工关掉的
    任务不该再报错：它连执行都没有，报出来只会让人以为是系统坏了。
    """
    import case_registry as R
    base = {"key": "zz_off", "title": "关掉的", "cmd": "true", "timeout": 60,
            "sched": {"mode": "daily", "at": "09:00"},
            "enabled": False, "visibility": "private", "section": "misc"}
    t = dict(base)
    mods = []
    # 直接走 validate_task + 模拟 as_modules 的字段语义
    warns = []
    errs = R.validate_task(t, "zz_off", warns)
    assert errs == []
    # _enabled_declared 必须如实反映 task.json，而不是「因错被停用」后的值
    t2 = {"key": "zz_on", "title": "开着的", "cmd": "true", "timeout": 60,
          "sched": {"mode": "daily", "at": "09:00"},
          "enabled": True, "visibility": "private", "section": "stock"}
    assert R.validate_task(t2, "zz_on", []) == []


def test_pipeline_with_only_artifacts_is_valid():
    """只声明产物、不声明阶段的 pipeline 是合法写法（2026-12-05）。

    house_watch 的 pipeline 只有 artifacts.report，没有 stages。runner 的
    legacy 分支本来就会把 task.cmd 挂到 fetch 阶段跑一遍（见
    runner._stage_spec），校验器却要求 stages 非空，于是任务被判配置错误
    停跑，11:22 发了「pipeline.stages 必须是非空数组」的告警。
    """
    import case_registry as R
    base = {"key": "zz_art", "title": "只声明产物", "cmd": "python3 -u run.py",
            "timeout": 900, "sched": {"mode": "daily", "at": "18:35"},
            "pipeline": {"artifacts": {"report": ["data/market.json"]}}}
    assert R.validate_task(dict(base), "zz_art") == []

    # 没有 cmd 就不算 legacy，空 stages 仍然该报
    t = dict(base, key="zz_no_cmd")
    t.pop("cmd")
    assert any("stages" in e for e in R.validate_task(t, "zz_no_cmd"))

    # 连 artifacts 都没有的空 pipeline 也该报
    t2 = dict(base, key="zz_empty_pipe", pipeline={})
    assert any("stages" in e for e in R.validate_task(t2, "zz_empty_pipe"))


def test_legacy_duplicate_metrics_are_tolerated():
    """旧版 append 出来的空 sec 副本不该把任务判成配置错误（2026-12-05）。

    commit a041914 的补指标脚本把副本追加到 metrics 尾部（sec 留空、name=key），
    cn_us_inventory / credit_spread_weekly / house_watch 因此翻倍。校验器改成
    按 key 宽匹配：同 key 已有带 sec 的声明时，空 sec 副本视为历史残留，只提示
    不去重停跑；磁盘上的旧文件不清理也能继续跑。
    """
    import case_registry as R
    base = {"key": "zz_dup", "title": "旧版重复指标", "cmd": "python3 run.py",
            "timeout": 900, "sched": {"mode": "daily", "at": "18:35"},
            "visibility": "private"}
    metrics = [
        {"key": "a.x", "sec": "A", "name": "A 指标"},
        {"key": "a.y", "sec": "A", "name": "A 指标二"},
        {"key": "a.x", "sec": "", "name": "a.x"},
        {"key": "a.y", "sec": "", "name": "a.y"},
    ]
    warns = []
    assert R.validate_task(dict(base, metrics=metrics), "zz_dup", warns) == []
    assert any("去重" in w or "重复" in w for w in warns)
    # 读取层给下游的是去重后的列表，不会出现重复格
    assert [m["key"] for m in R.normalize_metrics(metrics)] == ["a.x", "a.y"]

    # 空 sec 且同 key 没有任何带 sec 的声明：依然报错，别把真配错放过去
    bad = [{"key": "a.z", "sec": "", "name": "a.z"}]
    assert any("metrics[0]" in e
               for e in R.validate_task(dict(base, metrics=bad), "zz_dup"))

    # 同一 key 配不同 sec 是合法的分序列（option_feat 按指数声明），不能误删
    series = [
        {"key": "a.x", "sec": "000300.SH", "name": "沪深300"},
        {"key": "a.x", "sec": "000905.SH", "name": "中证500"},
    ]
    assert R.validate_task(dict(base, metrics=series), "zz_dup") == []
    assert len(R.normalize_metrics(series)) == 2

    # 字符串简写：同 key 已有带 sec 声明时同样按重复忽略
    short = [{"key": "a.x", "sec": "A", "name": "A 指标"}, "a.x"]
    assert R.validate_task(dict(base, metrics=short), "zz_dup") == []
