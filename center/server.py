#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stock-dashboard 服务型中心入口。

    uvicorn center.server:app --host 0.0.0.0 --port 8790

环境变量（都可缺省，缺省时按注释里的默认值走）：

    STOCK_CENTER_HOME         状态库/网页包根目录，默认 /tmp/stock-center
    STOCK_CENTER_STATE_DB     SQLite 路径，默认 <HOME>/state.db
    STOCK_CENTER_STATE        存储规格，优先于 STATE_DB：
                              dbman:sqlite://<path>（默认，由 AK-DBman 管库）|
                              sqlite:<path> | dbman:mysql://user:pw@host/db
    STOCK_CENTER_STATE_KEY    对象存储里的库 key，默认 stock-dashboard/state.db
    DASHBOARD_TOKEN           管理 token（入库也接受它）；不设则管理接口 503
    INGEST_TOKEN              只入库的 token；不设则复用 DASHBOARD_TOKEN
    ASYNC_DASHBOARD_MACHINE   机器名，默认取 server_id
    STOCK_CENTER_PUBLIC_URL   帮助页里展示的站点地址
    STOCK_INGEST_DAILY_LIMIT  日更 client 每天成功次数上限，默认 2
    STOCK_PAGE_KEEP           日期快照保留份数，默认 60

对象存储走 ``center/bucket.py``：没配 ``COZE_*`` 三项时自动降级成「纯本地」，
状态库不镜像、图片只落盘，服务仍能跑（容器重建会丢，本地开发和测试足够）。
"""
import os

from . import bucket  # noqa: E402
from ._fw import load_framework  # noqa: E402

load_framework()

from async_dashboard import MirrorSqliteBackend, StateMirror, create_app  # noqa: E402
from async_dashboard.mirror import restore_state_db  # noqa: E402

from .stock_center import StockCenter  # noqa: E402


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or "").strip() or default


def _spec_sqlite_path(spec: str) -> str:
    """从存储规格取出 SQLite 文件路径（dbman: / sqlite: / 裸 .db）；非 sqlite 返回空串。"""
    s = str(spec or "").strip()
    low = s.lower()
    if low.startswith("dbman:"):
        s = s.split(":", 1)[1].strip()
        low = s.lower()
        if not low.startswith("sqlite:"):
            return ""
    if low.startswith("sqlite:"):
        rest = s.split(":", 1)[1].strip()
        if rest.startswith("//"):          # sqlite:///abs/x.db → /abs/x.db
            rest = "/" + rest.lstrip("/")
        return os.path.abspath(os.path.expanduser(rest))
    if low.endswith((".db", ".sqlite", ".sqlite3")):
        return os.path.abspath(os.path.expanduser(s))
    return ""


def _backend_for(state_spec: str, sqlite_path: str):
    """选后端：dbman 走 AK-DBman；显式 sqlite 保持原 MirrorSqliteBackend。"""
    if str(state_spec or "").strip().lower().startswith("dbman:"):
        from async_dashboard.storage import backend_from_spec
        return backend_from_spec(state_spec)
    if sqlite_path:
        return MirrorSqliteBackend(sqlite_path)
    from async_dashboard.storage import backend_from_spec
    return backend_from_spec(state_spec)


def build_center(*, home: str = "", state_db: str = "",
                 ingest_token: str = "", admin_token: str = "",
                 title: str = "stock-dashboard · 统一中心",
                 server_id: str = "stock-center", machine: str = "",
                 bucket_get=None, bucket_put=None,
                 start_mirror: bool = True) -> StockCenter:
    """装好一个可服务的 StockCenter：恢复整库 → 建实例 → 拉图 → 起镜像。"""
    home = os.path.abspath(home or _env("STOCK_CENTER_HOME", "/tmp/stock-center"))
    os.makedirs(home, exist_ok=True)
    state_db = os.path.abspath(state_db or _env(
        "STOCK_CENTER_STATE_DB", os.path.join(home, "state.db")))
    admin_token = admin_token or _env("DASHBOARD_TOKEN")
    ingest_token = ingest_token or _env("INGEST_TOKEN")
    machine = machine or _env("ASYNC_DASHBOARD_MACHINE", server_id)

    if bucket_get is None and bucket.configured():
        bucket_get = bucket.get
    if bucket_put is None and bucket.configured():
        bucket_put = lambda key, data, ctype: bucket.put(key, data, ctype)  # noqa: E731

    state_key = _env("STOCK_CENTER_STATE_KEY", "stock-dashboard/state.db")
    # 默认由 AK-DBman 管同一份 state.db；显式 sqlite:<path> / dbman:mysql:// 都认。
    state_spec = _env("STOCK_CENTER_STATE", "") or ("dbman:sqlite://" + state_db)
    sqlite_path = _spec_sqlite_path(state_spec)
    if sqlite_path:
        os.makedirs(os.path.dirname(sqlite_path) or ".", exist_ok=True)
        if bucket_get is not None:
            restore_state_db(sqlite_path, bucket_get, state_key=state_key)

    backend = _backend_for(state_spec, sqlite_path)
    dash = StockCenter(
        backend, role="main", server_id=server_id, machine=machine,
        token=admin_token, title=title, ingest_token=ingest_token, home=home,
        bundle_root=os.path.join(home, "bundles"), files_roots=[home])
    dash.bucket_get = bucket_get
    dash.bucket_put = bucket_put
    dash.bootstrap()

    # 只有 sqlite 文件库能做「本地快照推桶」；MySQL 交给 ak_dbman backup 的运维窗口。
    mirror = None
    if sqlite_path:
        mirror = StateMirror(backend, sqlite_path, bucket_put, state_key=state_key)
        if bucket_put is not None:
            mirror.flush(force=True)
        if start_mirror:
            mirror.start()
    dash.state_mirror = mirror
    dash.start_image_restore()
    return dash


def create_center_app(**kwargs):
    """返回统一 FastAPI 壳；uvicorn 指到这个工厂或下面的 ``app``。"""
    dash = build_center(**kwargs)
    return create_app(dash, title=dash.title,
                      ingest_token=dash.ingest_token,
                      admin_token=dash.token)


def __getattr__(name):
    """``uvicorn center.server:app`` 也能用，但导入模块不建库（测试友好）。"""
    if name == "app":
        return create_center_app()
    raise AttributeError(name)


__all__ = ["app", "build_center", "create_center_app"]
