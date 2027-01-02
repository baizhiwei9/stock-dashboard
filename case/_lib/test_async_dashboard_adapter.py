#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""适配层单测：不需要装 Async Dashboard 也能跑（只在函数内部 import）。"""
import base64
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import async_dashboard_adapter as A                              # noqa: E402

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
    "hKmMIQAAAABJRU5ErkJggg==")


def test_native_rows_to_pr237():
    rows = [
        {"obs_date": "2026-12-02", "metric_key": "scale.total",
         "security_id": "510300.SH", "value_num": 12.5, "quality": "ok"},
        {"obs_date": "2026-12-02", "metric_key": "note", "security_id": "_",
         "value_text": "hello"},
        {"obs_date": "2026-12-02", "metric_key": "bad", "security_id": "_"},
    ]
    payload = A._native_rows_to_pr237(rows, "clearance_cycle")
    assert payload["domain"] == "clearance_cycle"
    assert payload["source"] == "case/clearance_cycle"
    assert len(payload["rows"]) == 2
    assert payload["rows"][0]["metric"] == "scale.total"
    assert payload["rows"][0]["entity"] == "510300.SH"


def test_forward_unconfigured_is_noop(monkeypatch, tmp_path):
    monkeypatch.delenv("ASYNC_DASHBOARD_URL", raising=False)
    monkeypatch.delenv("ASYNC_DASHBOARD_STATE", raising=False)
    # 隔离本机真实 secrets（center 段里有 url/token），否则这条用例会真去连中心
    monkeypatch.setenv("HOME", str(tmp_path))
    for var in ("COZE_SECRETS", "APP_SECRETS_FILE"):
        monkeypatch.delenv(var, raising=False)
    got = A.forward_after_publish("x", [{"obs_date": "2026-12-02",
                                          "metric_key": "m", "value_num": 1}])
    assert got.get("skipped") == "not configured"


def test_forward_never_raises(monkeypatch):
    monkeypatch.setenv("ASYNC_DASHBOARD_URL", "http://127.0.0.1:1/api")
    got = A.forward_after_publish("x", [{"obs_date": "2026-12-02",
                                          "metric_key": "m", "value_num": 1}],
                                   timeout=0.2)
    # 装了框架但连不上 → 返回 ok=True + resp.ok=False；没装框架 → ok=False + error。
    # 两种都必须"不抛异常"，这才是 publish 依赖的语义。
    assert isinstance(got, dict)
    assert got.get("ok") is False or (got.get("resp") or {}).get("ok") is False


def test_sections_and_tasks_scanned():
    assert A.sections()
    keys = {s.get("key") for s in A.sections()}
    assert "stock" in keys
    assert isinstance(A.tasks(), list)

def test_dash_token_env_then_local_config(tmp_path, monkeypatch):
    """写接口 token：环境变量优先，其次本地 config 的 dashboard_token。"""
    monkeypatch.delenv("ASYNC_DASHBOARD_TOKEN", raising=False)
    conf = tmp_path / "dash.json"
    conf.write_text(json.dumps({"dashboard_token": "654321"}), encoding="utf-8")
    monkeypatch.setenv("ASYNC_DASHBOARD_CONF", str(conf))
    assert A._dash_token() == "654321"
    monkeypatch.setenv("ASYNC_DASHBOARD_TOKEN", "env-token")
    assert A._dash_token() == "env-token"


def test_build_dashboard_uses_local_token(tmp_path, monkeypatch):
    pytest.importorskip("async_dashboard")
    monkeypatch.delenv("ASYNC_DASHBOARD_TOKEN", raising=False)
    conf = tmp_path / "dash.json"
    conf.write_text(json.dumps({"dashboard_token": "654321"}), encoding="utf-8")
    monkeypatch.setenv("ASYNC_DASHBOARD_CONF", str(conf))
    d = A.build_dashboard(storage="memory", role="distributed", server_id="nas")
    assert d.token == "654321"


def test_center_html_renders_limit():
    """中心 tab：日更显示 N/2，分钟级显示不限次。"""
    h = A.center_html({"clients": [
        {"client": "a", "freq": "daily", "ok_today": 2, "limit": 2},
        {"client": "b", "freq": "intraday", "ok_today": 4, "limit": None}]}, "https://x")
    assert "a" in h and "2/2 次" in h
    assert "b" in h and "不限次" in h


def test_center_from_shared_secrets(tmp_path, monkeypatch):
    """center 段与飞书同一份文件：url/token/口令都从那里读，不进仓库。"""
    cfg = tmp_path / "secrets.json"
    cfg.write_text(json.dumps({"feishu": {"chat_id": "oc_x"},
                               "center": {"url": "https://center.example",
                                          "token": "t-1", "password": "p-1"}}),
                   encoding="utf-8")
    monkeypatch.setenv("APP_SECRETS_FILE", str(cfg))
    monkeypatch.delenv("COZE_SECRETS", raising=False)   # 别的用例可能留下它，优先级更高
    for var in ("ASYNC_DASHBOARD_URL", "ASYNC_DASHBOARD_TOKEN",
                "ASYNC_DASHBOARD_PASSWORD", "ASYNC_DASHBOARD_CENTER"):
        monkeypatch.delenv(var, raising=False)
    assert A._cfg("ASYNC_DASHBOARD_URL") == "https://center.example"
    assert A._cfg("ASYNC_DASHBOARD_TOKEN") == "t-1"
    assert A._cfg("ASYNC_DASHBOARD_PASSWORD") == "p-1"
    monkeypatch.setenv("ASYNC_DASHBOARD_TOKEN", "env-token")
    assert A._cfg("ASYNC_DASHBOARD_TOKEN") == "env-token"      # 环境变量压过文件


def test_task_images_go_into_bundle(tmp_path, monkeypatch):
    """新框架：任务图存进 bundle，panel 用 /files/bundles/...，sync 才会带图。"""
    pytest.importorskip("async_dashboard")
    extra = tmp_path / "extra"
    task = extra / "zz_img_demo"
    (task / "out").mkdir(parents=True)
    (task / "task.json").write_text(json.dumps({
        "key": "zz_img_demo", "title": "图片冒烟", "section": "stock"}),
        encoding="utf-8")
    from datetime import datetime
    today = datetime.now().strftime("%Y-%m-%d")
    day = today.replace("-", "")
    (task / "out" / ("chart_%s.png" % day)).write_bytes(PNG)
    monkeypatch.setenv("CASE_EXTRA_DIRS", str(extra))
    monkeypatch.delenv("ASYNC_DASHBOARD_URL", raising=False)
    monkeypatch.setattr(A, "center_stats", lambda *a, **k: (None, "offline"))

    d = A.build_dashboard(storage="file:%s" % (tmp_path / "state.json"),
                          role="distributed", server_id="nas")
    d.bootstrap()
    docs = [x for x in d.bundles.images("sec_stock")
            if str(x.get("name") or "").startswith("zz_img_demo/")]
    # 图按日期目录存：同名的日更图第二天不会覆盖昨天那张（用户要求存一个月）。
    assert docs and docs[0]["name"] == "zz_img_demo/%s/chart_%s.png" % (day, day)
    assert docs[0]["server_id"] == "nas"
    panels = [p for p in d.storage.list(d.NS_PANEL)
              if p.get("kind") == "image"
              and p.get("id") == "zz_img_demo__img1__%s" % day]
    assert panels and panels[0]["source"] == \
        "/files/bundles/sec_stock/zz_img_demo/%s/chart_%s.png" % (day, day)
    assert panels[0]["meta"].get("pushed") is True
    assert panels[0]["meta"].get("date") == today


def test_collect_is_single_flight():
    """两个线程同时 collect：只能有一个真正进去（issue #41 / #39）。"""
    import threading
    import time

    cls = A.StockDashboardMixin
    dash = object.__new__(cls)
    dash._collect_lock = threading.Lock()
    calls = []
    entered = threading.Event()

    def slow_bootstrap():
        calls.append(1)
        entered.set()
        time.sleep(0.2)

    dash.bootstrap_collect = slow_bootstrap
    t1 = threading.Thread(target=lambda: cls.collect(dash))
    t2 = threading.Thread(target=lambda: cls.collect(dash))
    t1.start()
    assert entered.wait(1.0)
    t2.start()
    t1.join()
    t2.join()
    assert len(calls) == 1, "并发 collect 没有被单飞锁挡住"
    cls.collect(dash)
    assert len(calls) == 2


def test_tab_id_qualified_only_when_owned_by_other_machine():
    """标签 id 归属化：别人占着的加 @machine，自己占的/没人占的用原名（#22）。"""

    class _Storage:
        def __init__(self, docs):
            self.docs = docs

        def get(self, ns, key):
            return self.docs.get(key) or {}

    cls = A.StockDashboardMixin
    dash = object.__new__(cls)
    dash.NS_LABEL = "labels"
    dash.machine = "domate"
    dash.storage = _Storage({"sec_stock": {"machine": "coze"}})
    assert cls._tab_id(dash, "sec_stock") == "sec_stock@domate"
    assert cls._tab_id(dash, "sec_futures") == "sec_futures"
    dash.machine = "coze"
    assert cls._tab_id(dash, "sec_stock") == "sec_stock"


# ── 中心栏（与 precious #254/#255 同一口径）──

def _fake_dash(monkeypatch, *, tombstone=False, local_delete_embed=False,
               label_doc=None):
    """不装框架也能测 collect_center：注入假的 Label/Panel + 记录调用的假 dash。

    ``tombstone``：模拟 origin/main 框架，同时有 ``delete_embed`` 和
    ``_delete_with_tombstone``；``local_delete_embed``：模拟过渡版本，只有
    本地版 ``delete_embed``（不会写墓碑）。
    """
    import types

    class _L:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    fake = types.ModuleType("async_dashboard")
    fake.Label = _L
    fake.Panel = _L
    monkeypatch.setitem(sys.modules, "async_dashboard", fake)

    class _Storage:
        def __init__(self):
            self.deleted = []
            self.doc = label_doc

        def get(self, ns, key):
            return self.doc

        def delete(self, ns, key):
            self.deleted.append((ns, key))
            self.doc = None
            return True

    dash = object.__new__(A.StockDashboardMixin)
    dash.NS_LABEL = "labels"
    dash.server_id = "node"
    dash.storage = _Storage()
    dash.labels = []
    dash.panels = []
    dash.dropped = []
    dash.embeds_deleted = []
    dash.tombstones = []
    dash.register_label = lambda lab: dash.labels.append(lab) or lab
    dash.register_panel = lambda pan: dash.panels.append(pan) or pan
    dash._drop_panel = lambda tab, pid: dash.dropped.append((tab, pid))
    if tombstone or local_delete_embed:
        dash.delete_embed = lambda tab, pid: dash.embeds_deleted.append((tab, pid))
    if tombstone:
        dash._delete_with_tombstone = (
            lambda ns, doc, kind, base, **kw:
            dash.tombstones.append((ns, kind, base)))
    return dash


def test_center_unreachable_hidden_by_default(monkeypatch):
    """中心读不到：默认不推「中心不可达」卡片，整栏撤掉。"""
    monkeypatch.delenv("STOCK_SHOW_CENTER_ERR", raising=False)
    dash = _fake_dash(monkeypatch, label_doc={"id": "center"})
    monkeypatch.setattr(A, "center_stats", lambda *a, **k: (None, "connection refused"))
    A.StockDashboardMixin.collect_center(dash)
    assert dash.panels == [], "读不到时不应注册任何窗口"
    assert dash.labels == [], "读不到时中心标签也要撤"
    assert ("center", "center__err") in dash.dropped
    assert dash.storage.deleted, "标签文档要从存储里删掉"


def test_center_unreachable_can_be_shown_by_env(monkeypatch):
    """排查开关打开时保留旧行为：推「中心不可达」卡片。"""
    monkeypatch.setenv("STOCK_SHOW_CENTER_ERR", "1")
    dash = _fake_dash(monkeypatch)
    monkeypatch.setattr(A, "center_stats", lambda *a, **k: (None, "boom"))
    A.StockDashboardMixin.collect_center(dash)
    assert [p.id for p in dash.panels] == ["center__err"]
    assert [lab.id for lab in dash.labels] == ["center"]


def test_center_reachable_drops_stale_error_panel(monkeypatch):
    """中心恢复：撤掉残留的错误卡片，挂机器清单。"""
    monkeypatch.delenv("STOCK_SHOW_CENTER_ERR", raising=False)
    dash = _fake_dash(monkeypatch)
    monkeypatch.setattr(A, "center_stats", lambda *a, **k: ({"machines": []}, ""))
    A.StockDashboardMixin.collect_center(dash)
    assert ("center", "center__err") in dash.dropped
    assert [p.id for p in dash.panels] == ["center__stats"]


def test_center_unreachable_uses_tombstone_delete(monkeypatch):
    """框架支持墓碑时，隐藏中心栏走 delete_embed（删除能同步到主站）。"""
    monkeypatch.delenv("STOCK_SHOW_CENTER_ERR", raising=False)
    dash = _fake_dash(monkeypatch, tombstone=True, label_doc={"id": "center"})
    monkeypatch.setattr(A, "center_stats", lambda *a, **k: (None, "timeout"))
    A.StockDashboardMixin.collect_center(dash)
    assert dash.panels == []
    assert dash.embeds_deleted == [("center", "center__err")]
    assert ("center", "center__err") not in dash.dropped
    assert dash.tombstones and dash.tombstones[0][:2] == ("labels", "label")


def test_center_recovery_uses_tombstone_delete(monkeypatch):
    """中心恢复：残留错误卡片也要走墓碑删除，否则主站一直挂着旧卡片。"""
    monkeypatch.delenv("STOCK_SHOW_CENTER_ERR", raising=False)
    dash = _fake_dash(monkeypatch, tombstone=True)
    monkeypatch.setattr(A, "center_stats", lambda *a, **k: ({"machines": []}, ""))
    A.StockDashboardMixin.collect_center(dash)
    assert dash.embeds_deleted == [("center", "center__err")]
    assert ("center", "center__err") not in dash.dropped
    assert [p.id for p in dash.panels] == ["center__stats"]


def test_center_recovery_ignores_local_only_delete_embed(monkeypatch):
    """过渡版框架的 delete_embed 只删本地、不写墓碑，不能当成已同步删除。"""
    monkeypatch.delenv("STOCK_SHOW_CENTER_ERR", raising=False)
    dash = _fake_dash(monkeypatch, local_delete_embed=True)
    monkeypatch.setattr(A, "center_stats", lambda *a, **k: ({"machines": []}, ""))
    A.StockDashboardMixin.collect_center(dash)
    assert dash.embeds_deleted == []
    assert ("center", "center__err") in dash.dropped
    assert [p.id for p in dash.panels] == ["center__stats"]


def test_center_html_prefers_machines_list():
    """新版主站给 machines：按机器列 tab/窗口/最后写入。"""
    h = A.center_html({"machines": [
        {"machine": "nas", "tabs": 3, "panels": 9,
         "last_seen": "2026-12-04 15:00"}]}, "https://x")
    assert "已接入的机器" in h
    assert "nas" in h and "2026-12-04 15:00" in h


def test_center_html_falls_back_to_stats_clients():
    """老中心只有 /v1/stats：仍按客户端配额展示，口径不变。"""
    h = A.center_html({"clients": [
        {"client": "a", "freq": "daily", "ok_today": 2, "limit": 2}]}, "https://x")
    assert "2/2 次" in h and "日更" in h


def test_center_stats_prefers_machines_then_stats(monkeypatch):
    """接口选择：machines 拿得到就用它，拿不到退回 /v1/stats。"""
    calls = []

    def fake_fetch(url, token="", timeout=3.0):
        calls.append(url)
        if url.endswith("/api/v1/machines"):
            return None, "HTTP 404"
        return {"clients": []}, ""

    monkeypatch.setattr(A, "_fetch_json", fake_fetch)
    got, err = A.center_stats("https://c")
    assert got == {"clients": []} and err == ""
    assert calls[0].endswith("/api/v1/machines")
    assert calls[1].endswith("/v1/stats")


# ── 存储：默认 memory（显示数据不落副本），pkl 只作可选状态 ──
def test_state_spec_defaults_to_memory(monkeypatch):
    monkeypatch.delenv("ASYNC_DASHBOARD_STATE", raising=False)
    assert A._state_spec() == "memory"


def test_state_spec_env_wins(monkeypatch):
    monkeypatch.setenv("ASYNC_DASHBOARD_STATE", "sqlite:/tmp/x.db")
    assert A._state_spec() == "sqlite:/tmp/x.db"
    monkeypatch.setenv("ASYNC_DASHBOARD_STATE", "file:/tmp/x.json")
    assert A._state_spec() == "file:/tmp/x.json"


def test_spec_db_path():
    assert A._spec_db_path("sqlite:/tmp/a.db") == "/tmp/a.db"
    assert A._spec_db_path("sqlite:///tmp/a.db") == "/tmp/a.db"
    assert A._spec_db_path("dbman:sqlite:///tmp/a.db") == "/tmp/a.db"
    assert A._spec_db_path("dbman:mysql://u:p@h/app") == ""
    assert A._spec_db_path("/tmp/b.db") == "/tmp/b.db"
    assert A._spec_db_path("memory") == ""
    assert A._spec_db_path("file:/tmp/c.json") == ""


def test_ensure_storage_accepts_dbman_sqlite_and_passes_mysql(tmp_path):
    db = str(tmp_path / "state.db")
    assert A.ensure_storage("dbman:sqlite://" + db) == "dbman:sqlite://" + db
    assert A.ensure_storage("dbman:mysql://u:p@h:3306/app") == "dbman:mysql://u:p@h:3306/app"


def test_migrate_json_to_sqlite_is_idempotent(tmp_path):
    pytest.importorskip("async_dashboard.backends.sqlite")
    src = tmp_path / "state.json"
    src.write_text(json.dumps({"version": 1, "revision": 3, "data": {
        "labels": {"sec_stock": {"id": "sec_stock", "title": "股票"}},
        "panels": {"sec_stock/a": {"id": "a", "label_id": "sec_stock"}},
    }}), encoding="utf-8")
    dst = tmp_path / "state.db"
    got = A.migrate_json_to_sqlite(str(src), str(dst))
    assert got["ok"] and got["total"] == 2
    assert got["written"] == {"labels": 1, "panels": 1}
    assert (tmp_path / "state.json.migrated").is_file()
    assert src.is_file()                      # 不删原文件，回滚用得上
    again = A.migrate_json_to_sqlite(str(src), str(dst))
    assert again.get("skipped") == "target not empty"


def test_ensure_storage_migrates_legacy_snapshot(tmp_path, monkeypatch):
    pytest.importorskip("async_dashboard.backends.sqlite")
    monkeypatch.delenv("ASYNC_DASHBOARD_STATE", raising=False)
    (tmp_path / "state.json").write_text(json.dumps({"data": {
        "labels": {"sec_stock": {"id": "sec_stock"}}}}), encoding="utf-8")
    db = str(tmp_path / "state.db")
    assert A.ensure_storage("sqlite:%s" % db) == "sqlite:%s" % db
    assert os.path.isfile(db)
    # 已有库就不再迁（返回同一规格，不重复写）
    assert A.ensure_storage("sqlite:%s" % db) == "sqlite:%s" % db


def test_ensure_storage_passes_through_memory(monkeypatch):
    monkeypatch.delenv("ASYNC_DASHBOARD_STATE", raising=False)
    assert A.ensure_storage("memory") == "memory"


def test_facts_panel_html_keeps_latest_day_only():
    rows = [
        {"date": "2026-12-03", "metric": "old", "entity": "_", "value_num": 1},
        {"date": "2026-12-04", "metric": "scale.total", "entity": "510300.SH",
         "value_num": 12.5, "quality": "ok"},
        {"date": "2026-12-04", "metric": "note", "entity": "_",
         "value_text": "hello"},
    ]
    body = A.facts_panel_html(rows)
    assert "2026-12-04" in body and "scale.total" in body and "hello" in body
    assert ">old<" not in body
    assert A.facts_panel_html([]) == ""


def test_embed_bundles_inlines_bundle(tmp_path):
    pytest.importorskip("async_dashboard.webpage")
    root = tmp_path / "bundles" / "sec_stock" / "demo__report"
    root.mkdir(parents=True)
    (root / "index.html").write_text(
        '<html><body><h1>报告</h1><img src="chart.png"></body></html>',
        encoding="utf-8")
    (root / "chart.png").write_bytes(PNG)

    class FakeDash:
        def bundle_file(self, tab, rel, key2="", origin=""):
            full = root / rel
            return (str(full), "") if full.is_file() else ("", "missing")

    html = ('<iframe src="/files/bundles/sec_stock/demo__report/index.html" '
            'style="height:520px"></iframe>')
    out = A.embed_bundles(html, FakeDash())
    assert "srcdoc=" in out and "报告" in out
    assert "/files/bundles/" not in out
    assert "data:image/png;base64," in out


def test_dated_image_day_prefers_name_then_mtime(tmp_path):
    """图片归日：文件名里的日期优先，否则按文件修改时间。"""
    from datetime import datetime as _dt
    name_day = tmp_path / "SPD行业旋转轨迹_截至20261124.png"
    name_day.write_bytes(PNG)
    ts = _dt(2026, 12, 3, 9, 30).timestamp()
    os.utime(name_day, (ts, ts))
    assert A._file_day(str(name_day)) == "2026-11-24"
    plain = tmp_path / "chart.png"
    plain.write_bytes(PNG)
    os.utime(plain, (ts, ts))
    assert A._file_day(str(plain)) == "2026-12-03"
    assert A._norm_day("20261203") == "2026-12-03"
    assert A._norm_day("2026-12-03") == "2026-12-03"
    assert A._norm_day("bad") == ""
    # task.json 显式日期优先于文件名日期
    assert A._output_day(str(name_day), {"data_date": "2026-12-01"}) == "2026-12-01"
    assert A._output_day(str(name_day), {}) == "2026-11-24"


def test_prune_old_panels_keeps_recent_and_undated():
    """只撤超过保留期的按日窗口；最近的和无日期的旧窗口不动。"""
    from datetime import datetime as _dt, timedelta as _td
    old = (_dt.now() - _td(days=40)).strftime("%Y%m%d")
    new = (_dt.now() - _td(days=1)).strftime("%Y%m%d")

    class _D:
        machine = "m"

        def __init__(self):
            self.dropped = []
            self.deleted = []

        def panels_of(self, tab, scope="all", include_expired=True):
            return [
                {"id": "foo__img1__%s" % old, "meta": {"image": "foo/%s/a.png" % old}},
                {"id": "foo__report__%s" % old, "meta": {}},
                {"id": "foo__img1__%s" % new, "meta": {"image": "foo/%s/a.png" % new}},
                {"id": "foo__img1", "meta": {}},
                {"id": "other__img1__%s" % old, "meta": {}},
            ]

        def _drop_panel(self, tab, pid):
            self.dropped.append(pid)

        def delete_image(self, tab, name, machine=""):
            self.deleted.append(name)
            return True

    d = _D()
    A.StockDashboardMixin._prune_old_panels(d, "sec_stock", "foo", 30)
    assert d.deleted == ["foo/%s/a.png" % old]
    assert d.dropped == ["foo__report__%s" % old]
