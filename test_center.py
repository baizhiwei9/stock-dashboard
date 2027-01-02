#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stock-center 服务型中心回归测试（不联网、不连对象存储）。

    python -m pytest test_center.py -q

覆盖：
  1 入库：别名 /api、配额 2 次/天、intraday 不占额度、鉴权
  2 读口：stats/facts/machines/health 的字段口径
  3 页面：推送/读取/校验 sha/按保留份数裁剪
  4 图片：原始字节 + JSON 批量 + 列表 + 读取 + 删除 + 拒绝非图
  5 队列：写库失败落队列、/v1/drain 补写或原样交回
  6 迁移：旧 facts.db + ingest_client + 页面 → 新 state.db

没装 fastapi/httpx/async-dashboard 时整文件 skip：日更 CI 不需要它们。
"""
import base64
import json
import os
import sqlite3

import pytest

from center._fw import load_framework

# CI 只装 requirements-ci.txt，没有 async-dashboard：整文件 skip，别把
# collection 弄成 error。本机用同级仓库 ../async-dashboard 跑。
try:
    load_framework()
    import async_dashboard  # noqa: F401
except ImportError:
    pytest.skip("需要 async-dashboard（同级仓库或 ASYNC_DASHBOARD_DIR）",
                allow_module_level=True)

pytest.importorskip("fastapi", reason="服务型部署才装 fastapi")
pytest.importorskip("httpx", reason="fastapi.testclient 需要 httpx")

from fastapi.testclient import TestClient  # noqa: E402

from async_dashboard import create_app  # noqa: E402

from center import bucket  # noqa: E402
from center.migrate import migrate  # noqa: E402
from center.server import build_center  # noqa: E402
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

INGEST = {"X-Ingest-Token": "ing-tok"}
ADMIN = {"X-Dashboard-Token": "admin-tok"}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _rows(date="2026-12-05", entity="沪深300", metric="close", value=3912.3):
    return [{"date": date, "entity": entity, "metric": metric,
             "value_num": value}]


def _push(client, domain="index", rows=None, *, path="/api", headers=None,
          **extra):
    payload = {"domain": domain, "source": "pytest", "rows": rows or _rows()}
    payload.update(extra)
    return client.post(path, json=payload,
                       headers=INGEST if headers is None else headers)


@pytest.fixture()
def center(tmp_path, monkeypatch):
    # 强制纯本地：不碰 Coze 桶，也不因为环境里恰好有 COZE_* 就去连网
    monkeypatch.setattr(bucket, "configured", lambda: False)
    monkeypatch.delenv("STOCK_INGEST_DAILY_LIMIT", raising=False)
    monkeypatch.delenv("STOCK_PAGE_KEEP", raising=False)
    monkeypatch.delenv("STOCK_CENTER_QUEUE", raising=False)
    home = tmp_path / "home"
    state_db = tmp_path / "state.db"
    dash = build_center(home=str(home), state_db=str(state_db),
                        ingest_token="ing-tok", admin_token="admin-tok",
                        title="stock-center-test", server_id="stock-center",
                        machine="test", start_mirror=False)
    app = create_app(dash, title=dash.title, ingest_token="ing-tok",
                     admin_token="admin-tok")
    with TestClient(app) as client:
        yield client, dash


# ── 1. 入库 ──────────────────────────────────────────────────────────
def test_ingest_alias_writes_facts(center):
    client, _ = center
    r = _push(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and body["written"] == 1
    assert body["domain"] == "index"
    assert body["today_count"] == 1
    assert body["daily_limit"] == 2
    # 历史别名都指向同一个入库口，并带 Deprecation 头
    assert r.headers.get("deprecation") == "true"
    # 每个别名换个 domain，免得撞上「日更每天 2 次」的额度
    for i, path in enumerate(("/v1/ingest", "/v2/ingest", "/api/v1/ingest")):
        got = _push(client, domain="alias%d" % i, path=path)
        assert got.status_code == 200, got.text


def test_ingest_daily_quota_and_intraday_exempt(center):
    client, _ = center
    assert _push(client, domain="risk").status_code == 200
    assert _push(client, domain="risk").status_code == 200
    third = _push(client, domain="risk")
    assert third.status_code == 429
    assert third.json()["code"] == "quota_exceeded"
    # 分钟级不占额度，可以一直推
    for _ in range(5):
        got = _push(client, domain="risk", freq="intraday")
        assert got.status_code == 200, got.text
        assert got.json()["daily_limit"] is None


def test_ingest_write_failure_does_not_consume_quota(center, monkeypatch):
    """写库失败只入队、不计次：库里还是空的，当天必须还能再推。

    反向同步守住「重复发照常计次」：写库成功的第二次仍是第 2 次、第三次仍 429。
    """
    client, dash = center

    def boom(rows):
        raise RuntimeError("disk full")

    orig_write = dash._write_rows
    monkeypatch.setattr(dash, "_write_rows", boom)
    bad = _push(client, domain="faildom")
    assert bad.status_code == 200, bad.text
    body = bad.json()
    assert body["written"] == 0 and body["queued"] == 1
    assert body["today_count"] == 0, "写库失败被计次了：%s" % body
    assert body["note"].startswith("写库失败转队列")

    monkeypatch.setattr(dash, "_write_rows", orig_write)
    ok1 = _push(client, domain="faildom")
    assert ok1.status_code == 200, ok1.text
    assert ok1.json()["today_count"] == 1
    ok2 = _push(client, domain="faildom")
    assert ok2.status_code == 200, ok2.text
    assert ok2.json()["today_count"] == 2
    # 幂等重复推送不豁免：这已经是第 3 次，照拦
    assert _push(client, domain="faildom").status_code == 429


def test_ingest_zero_written_does_not_consume_quota(center, monkeypatch):
    """_write_rows 没抛异常但返回 0 行也算没落盘：转队列、不计次。"""
    client, dash = center
    monkeypatch.setattr(dash, "_write_rows", lambda rows: 0)
    bad = _push(client, domain="zerodom")
    assert bad.status_code == 200, bad.text
    body = bad.json()
    assert body["written"] == 0 and body["queued"] == 1
    assert body["today_count"] == 0
    assert body["note"].startswith("写库失败转队列")


def test_ingest_auth_and_validation(center):
    client, _ = center
    assert _push(client, headers={}).status_code == 401
    assert _push(client, headers={"X-Ingest-Token": "nope"}).status_code == 401
    # 管理 token 也能入库
    assert _push(client, headers=ADMIN).status_code == 200
    # 坏 domain / 空 rows / 坏日期都 400
    assert client.post("/api", json={"domain": "Bad-Domain", "rows": _rows()},
                       headers=INGEST).status_code == 400
    assert client.post("/api", json={"domain": "ok", "rows": []},
                       headers=INGEST).status_code == 400
    got = client.post("/api", json={
        "domain": "ok", "rows": [{"date": "2026-13-45", "entity": "x",
                                  "metric": "m", "value_num": 1}]},
        headers=INGEST)
    assert got.status_code == 400
    # 数值字符串照收（旧客户端经 Pydantic 推来的是字符串）
    ok = _push(client, domain="strnum", rows=[{
        "date": "2026-12-05", "entity": "e", "metric": "m",
        "value_num": "3.5"}])
    assert ok.status_code == 200 and ok.json()["written"] == 1


# ── 2. 读口 ──────────────────────────────────────────────────────────
def test_stats_facts_machines_health(center):
    client, dash = center
    _push(client, headers={**INGEST, "X-Dashboard-Server": "nas"})

    stats = client.get("/api/v1/stats").json()
    assert stats["ok"] is True
    assert stats["totals"]["facts"] == 1
    assert stats["totals"]["domains"] == 1
    assert stats["clients"][0]["client"] == "index"
    assert stats["clients"][0]["limit"] == 2
    # 历史别名 + Deprecation 头，顶层字段不变
    old = client.get("/v1/stats")
    assert old.headers.get("deprecation") == "true"
    assert old.json()["totals"]["facts"] == 1

    # facts 需要 token，带 admin 能读；machine 归属按请求头走
    assert client.get("/api/v1/facts").status_code == 401
    facts = client.get("/api/v1/facts?domain=index", headers=ADMIN).json()
    assert facts["count"] == 1
    assert facts["facts"][0]["server_id"] == "nas"

    machines = client.get("/api/v1/machines", headers=ADMIN).json()
    assert machines["machines"][0]["machine"] == "nas"
    assert machines["machines"][0]["facts"] == 1

    health = client.get("/api/v1/health").json()
    assert health["name"] == "stock-center"
    assert health["extra"]["project"] == "stock"
    assert health["extra"]["facts"] == 1
    # 直接调实例也走同一份 SQL
    assert dash.facts(domain="index")[0]["metric"] == "close"


# ── 3. 页面 ──────────────────────────────────────────────────────────
def _page(client, name, html, token=ADMIN, **extra):
    payload = {"name": name, "html_b64": base64.b64encode(
        html.encode("utf-8")).decode("ascii")}
    payload.update(extra)
    return client.post("/api/v1/pages", json=payload, headers=token or {})


def test_pages_push_get_and_prune(center, monkeypatch):
    client, _ = center
    monkeypatch.setenv("STOCK_PAGE_KEEP", "3")

    # 没推页面时 / 是看板渲染，不是 404
    fallback = client.get("/")
    assert fallback.status_code == 200

    assert _page(client, "index.html", "<html>index</html>").status_code == 200
    for day in ("01", "02", "03", "04", "05"):
        got = _page(client, "2026-12-%s.html" % day, "<html>d%s</html>" % day)
        assert got.status_code == 200, got.text

    # 只保留最新 3 个日期页，index 永远在
    names = [p["name"] for p in
             client.get("/api/v1/pages").json()["pages"]]
    assert "index.html" in names
    assert [n for n in names if n != "index.html"] == [
        "2026-12-05.html", "2026-12-04.html", "2026-12-03.html"]

    assert client.get("/").text == "<html>index</html>"
    assert client.get("/index.html").text == "<html>index</html>"
    dated = client.get("/2026-12-05.html")
    assert dated.status_code == 200 and dated.text == "<html>d05</html>"
    # 页面自带 ETag/缓存策略
    assert dated.headers.get("etag")
    assert client.get("/2026-12-01.html").status_code == 404
    assert client.get("/api/v1/pages/2026-12-05.html").text == "<html>d05</html>"

    # 推页面要管理 token；名字和 sha 都要校验
    assert _page(client, "index.html", "<html>x</html>", token=None) \
        .status_code == 401
    assert _page(client, "evil.htm", "<html>x</html>").status_code == 400
    bad_sha = _page(client, "index.html", "<html>x</html>", sha256="deadbeef")
    assert bad_sha.status_code == 409
    # 删除
    got = client.delete("/api/v1/pages/2026-12-03.html", headers=ADMIN)
    assert got.json()["deleted"] is True
    assert client.get("/2026-12-03.html").status_code == 404


def test_pages_main_site_daily_subpaths_and_assets(center, monkeypatch):
    client, _ = center
    monkeypatch.setenv("STOCK_PAGE_KEEP", "2")

    assert _page(client, "index.html", "<html>daily</html>").status_code == 200
    assert _page(client, "main.html", "<html>main</html>").status_code == 200
    assert _page(client, "etf_fund_watch.json",
                 '{"rows":[{"code":"510300"}]}').status_code == 200
    for day in ("03", "04", "05"):
        assert _page(client, "2026-12-%s.html" % day,
                     "<html>d%s</html>" % day).status_code == 200

    # 保留的只有最新 2 个日期页；main/index/etf 资料不参与日期裁剪
    names = [p["name"] for p in
             client.get("/api/v1/pages").json()["pages"]]
    assert "main.html" in names
    assert "index.html" in names
    assert "etf_fund_watch.json" in names
    assert sorted(n for n in names if n.startswith("2026-")) == [
        "2026-12-04.html", "2026-12-05.html"]

    # 主站在根路径，日更在 /daily/ 下；旧日期路径继续兼容
    assert client.get("/").text == "<html>main</html>"
    assert client.get("/index.html").text == "<html>main</html>"
    assert client.get("/main.html").text == "<html>main</html>"
    daily = client.get("/daily/")
    assert daily.status_code == 200 and daily.text == "<html>daily</html>"
    assert client.get("/daily/index.html").text == "<html>daily</html>"
    redir = client.get("/daily", follow_redirects=False)
    assert redir.status_code == 307
    assert redir.headers.get("location") == "/daily/"
    assert client.get("/daily/2026-12-05.html").text == "<html>d05</html>"
    assert client.get("/2026-12-05.html").text == "<html>d05</html>"
    assert client.get("/daily/2026-12-03.html").status_code == 404

    asset = client.get("/etf_fund_watch.json")
    assert asset.status_code == 200
    assert asset.headers.get("content-type", "").startswith("application/json")
    assert asset.json() == {"rows": [{"code": "510300"}]}
    assert asset.headers.get("cache-control") == "no-cache"
    assert _page(client, "foo.json", "{}").status_code == 400


# ── 4. 图片 ──────────────────────────────────────────────────────────
def test_images_raw_json_list_get_delete(center):
    client, _ = center
    # 原始字节 + 查询参数名
    up = client.post("/v1/images/charts?name=shot.png", content=PNG,
                     headers={**INGEST, "Content-Type": "image/png"})
    assert up.status_code == 200, up.text
    assert up.json()["name"] == "shot.png"
    assert up.json()["url"] == "/api/v1/images/charts/shot.png"

    got = client.get("/api/v1/images/charts/shot.png")
    assert got.status_code == 200 and got.content == PNG
    assert got.headers["content-type"] == "image/png"

    # JSON 批量（data_b64），请求头鉴权
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'
    batch = client.post("/api/v1/images/charts", json={"images": [
        {"name": "a.png", "data_b64": base64.b64encode(PNG).decode()},
        {"name": "b.svg", "data_b64": base64.b64encode(svg).decode()},
    ]}, headers=INGEST)
    assert batch.status_code == 200, batch.text
    assert batch.json()["count"] == 2

    listing = client.get("/v1/images/list?tab=charts", headers=ADMIN).json()
    assert listing["count"] == 3
    assert listing["items"][0]["url"].startswith("/api/v1/images/charts/")

    # 非图片内容 / 扩展名不符都拒绝
    assert client.post("/v1/images/charts?name=x.png", content=b"hello",
                       headers=INGEST).status_code == 400
    assert client.post("/v1/images/charts?name=x.jpg", content=PNG,
                       headers=INGEST).status_code == 400

    assert client.delete("/api/v1/images/charts/shot.png",
                         headers=ADMIN).json()["deleted"] is True
    assert client.get("/api/v1/images/charts/shot.png").status_code == 404


# ── 5. 队列兜底 ──────────────────────────────────────────────────────
def test_queue_fallback_then_drain(center, monkeypatch):
    client, dash = center
    orig = dash._write_rows

    def boom(rows):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(dash, "_write_rows", boom)
    r = _push(client, domain="queuedom")
    assert r.status_code == 200
    assert r.json()["queued"] == 1 and r.json()["written"] == 0
    assert client.get("/v1/queue").json()["pending"] == 1

    # 恢复写库后 /v1/drain 自己补写，队列清空
    monkeypatch.setattr(dash, "_write_rows", orig)
    drained = client.get("/v1/drain", headers=INGEST).json()
    assert drained["ok"] is True and drained["count"] == 0
    assert client.get("/v1/queue").json()["pending"] == 0
    facts = client.get("/api/v1/facts?domain=queuedom", headers=ADMIN).json()
    assert facts["count"] == 1


def test_drain_returns_entries_when_write_still_fails(center, monkeypatch):
    client, dash = center

    def boom(rows):
        raise RuntimeError("still locked")

    monkeypatch.setattr(dash, "_write_rows", boom)
    assert _push(client, domain="q2").json()["queued"] == 1
    got = client.get("/v1/drain", headers=INGEST).json()
    assert got["count"] == 1
    assert got["items"][0]["domain"] == "q2"
    # clear=1 后队列交回给调用方（老 pull.py 的语义）
    assert client.get("/v1/queue").json()["pending"] == 0


# ── 6. 迁移 ──────────────────────────────────────────────────────────
def test_migrate_legacy_db_and_pages(tmp_path):
    src = tmp_path / "facts.db"
    con = akdb.connect(src)
    con.executescript("""
        CREATE TABLE facts(date,domain,entity,metric,value_num,value_text,
                           source,ingested_at);
        CREATE TABLE ingest_client(client,freq,day,ok_cnt,last_at);
    """)
    con.executemany("INSERT INTO facts VALUES(?,?,?,?,?,?,?,?)", [
        ("2026-12-01", "index", "沪深300", "close", 3900.5, None,
         "risk", "2026-12-01 15:30:00"),
        ("2026-12-02", "index", "沪深300", "state", None, "偏高",
         "risk", "2026-12-02 15:30:00"),
    ])
    con.execute("INSERT INTO ingest_client VALUES(?,?,?,?,?)",
                ("index", "daily", "2026-12-02", 2, "2026-12-02 15:31:00"))
    con.commit()
    con.close()

    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "index.html").write_bytes(b"<html>old-index</html>")
    (pages / "2026-12-01.html").write_bytes(b"<html>old-d01</html>")
    (pages / "2026-12-02.html").write_bytes(b"<html>old-d02</html>")
    (pages / "notes.txt").write_text("ignored")

    dry_target = tmp_path / "dry.db"
    dry = migrate(str(src), str(dry_target), pages_dir=str(pages),
                  dry_run=True)
    assert dry == {"source": str(src), "target": str(dry_target),
                   "machine": "legacy", "facts": 2, "clients": 1,
                   "pages": 3, "written": 0, "dry_run": True}
    assert not dry_target.exists()

    target = tmp_path / "state.db"
    report = migrate(str(src), str(target), machine="legacy",
                     pages_dir=str(pages))
    assert report["written"] == 2
    assert report["clients_in_db"] == 1
    assert report["pages_in_db"] == 3

    con = akdb.connect(target)
    con.row_factory = sqlite3.Row
    got = {r["metric"]: r for r in con.execute(
        "SELECT date,entity,metric,value_num,value_text,machine"
        " FROM stock_facts")}
    assert got["close"]["value_num"] == 3900.5
    assert got["close"]["machine"] == "legacy"
    assert got["state"]["value_text"] == "偏高"
    assert con.execute("SELECT ok_cnt FROM stock_clients").fetchone()[0] == 2
    page = con.execute("SELECT data FROM stock_pages WHERE name='index.html'"
                       ).fetchone()[0]
    assert bytes(page) == b"<html>old-index</html>"
    assert con.execute("SELECT COUNT(*) FROM stock_pages WHERE name!='index.html'"
                       ).fetchone()[0] == 2
    con.close()

    # 幂等：再跑一次不重复、不报错
    again = migrate(str(src), str(target), machine="legacy",
                    pages_dir=str(pages))
    assert again["written"] == 2 and again["pages_in_db"] == 3


def test_migrate_detects_new_client_table(tmp_path):
    src = tmp_path / "facts.db"
    con = akdb.connect(src)
    con.executescript("""
        CREATE TABLE facts(date,domain,entity,metric,value_num,value_text,
                           source,ingested_at);
        CREATE TABLE stock_clients(client,day,freq,ok_cnt,last_at);
    """)
    con.execute("INSERT INTO stock_clients VALUES(?,?,?,?,?)",
                ("nas", "2026-12-05", "intraday", 7, "2026-12-05 10:00:00"))
    con.commit()
    con.close()
    report = migrate(str(src), str(tmp_path / "state.db"))
    assert report["clients"] == 1 and report["clients_in_db"] == 1


def test_default_spec_falls_back_without_ak_dbman(tmp_path, monkeypatch):
    """默认 dbman:sqlite 在没装 ak_dbman 的机器上也要能起：回退本地 SQLite。"""
    import builtins

    from async_dashboard import MirrorSqliteBackend

    monkeypatch.setattr(bucket, "configured", lambda: False)
    monkeypatch.delenv("STOCK_CENTER_STATE", raising=False)
    monkeypatch.delenv("STOCK_CENTER_STATE_DB", raising=False)
    real_import = builtins.__import__

    def no_dbman(name, *args, **kwargs):
        if name.startswith("ak_dbman"):
            raise ImportError("simulated missing ak_dbman")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_dbman)
    dash = build_center(home=str(tmp_path / "home"), ingest_token="t",
                        admin_token="a", machine="test", start_mirror=False)
    assert isinstance(dash.storage, MirrorSqliteBackend)


def test_single_db_center_works_without_require_dual_env(tmp_path, monkeypatch):
    """未配置 dual: 时 stock-center 默认适配单库，且构造后不污染进程环境。"""
    monkeypatch.setattr(bucket, "configured", lambda: False)
    monkeypatch.delenv("ASYNC_DASHBOARD_REQUIRE_DUAL", raising=False)
    dash = build_center(home=str(tmp_path / "home"), state_db=str(tmp_path / "state.db"),
                        ingest_token="t", admin_token="a", machine="test",
                        start_mirror=False)
    assert not getattr(dash.storage, "supports_dual", False)
    assert "ASYNC_DASHBOARD_REQUIRE_DUAL" not in os.environ


def test_explicit_require_dual_still_rejects_single_db_center(tmp_path, monkeypatch):
    """显式设 ASYNC_DASHBOARD_REQUIRE_DUAL=1 时仍遵守 #102 的双库硬要求。"""
    from async_dashboard import DualBackendError

    monkeypatch.setattr(bucket, "configured", lambda: False)
    monkeypatch.setenv("ASYNC_DASHBOARD_REQUIRE_DUAL", "1")
    with pytest.raises(DualBackendError):
        build_center(home=str(tmp_path / "home"), state_db=str(tmp_path / "state.db"),
                     ingest_token="t", admin_token="a", machine="test",
                     start_mirror=False)


def test_dual_spec_rejected_at_startup(tmp_path, monkeypatch):
    """DualBackend 不代理项目表 SQL：显式配 dual: 时启动就报清楚原因。"""
    monkeypatch.setattr(bucket, "configured", lambda: False)
    monkeypatch.delenv("ASYNC_DASHBOARD_REQUIRE_DUAL", raising=False)
    monkeypatch.setenv(
        "STOCK_CENTER_STATE",
        'dual:{"sqlite":"sqlite:%s","mysql":"mysql://u:p@127.0.0.1:3306/d"}'
        % (tmp_path / "state.db"))
    with pytest.raises(RuntimeError, match="不代理 stock_facts"):
        build_center(home=str(tmp_path / "home"), ingest_token="t",
                     admin_token="a", machine="test", start_mirror=False)
