#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stock-dashboard 服务型中心入口。

    uvicorn center.server:app --host 0.0.0.0 --port 8790

环境变量（都可缺省，缺省时按注释里的默认值走）：

    STOCK_CENTER_HOME         状态库/网页包根目录，默认 /tmp/stock-center
    STOCK_CENTER_STATE_DB     SQLite 路径（显式给定时向后兼容，仍用 SQLite）
    STOCK_CENTER_STATE        存储规格，优先于 STATE_DB：
                              dbman:sqlite://<HOME>/state.db（默认，AK-DBman 管库）|
                              sqlite:<path> | pkl:<path> |
                              dbman:mysql://user:pw@host/db
                              未装 ak_dbman 时 dbman:sqlite 自动回退本地 SQLite；
                              dual: 规格不支持（项目表是 SQLite 方言，启动即拒绝）
    STOCK_CENTER_STATE_KEY    对象存储里的快照 key，默认 stock-dashboard/state.db
    DASHBOARD_TOKEN           管理 token（入库也接受它）；不设则管理接口 503
    INGEST_TOKEN              只入库的 token；不设则复用 DASHBOARD_TOKEN
    ASYNC_DASHBOARD_MACHINE   机器名，默认取 server_id
    STOCK_CENTER_PUBLIC_URL   帮助页里展示的站点地址
    STOCK_INGEST_DAILY_LIMIT  日更 client 每天成功次数上限，默认 2
    STOCK_PAGE_KEEP           日期快照保留份数，默认 60

    stock_* 项目表仍按 SQLite 方言实现；未配置 ``dual:`` 规格时，构造 StockCenter
    会临时放开 AsyncDashboard 的主站双库硬检查（用户显式设
    ``ASYNC_DASHBOARD_REQUIRE_DUAL=1`` 时仍严格失败）。

对象存储走 ``center/bucket.py``：没配 ``COZE_*`` 三项时自动降级成「纯本地」，
状态库不镜像、图片只落盘，服务仍能跑（容器重建会丢，本地开发和测试足够）。
"""
import os
import sys

from . import bucket  # noqa: E402
from ._fw import load_framework  # noqa: E402

load_framework()

from async_dashboard import MirrorSqliteBackend, StateMirror, create_app  # noqa: E402
from async_dashboard.mirror import restore_state_db  # noqa: E402

from .stock_center import StockCenter  # noqa: E402


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or "").strip() or default


def _spec_file_path(spec: str) -> str:
    """从存储规格取出本地文件/目录路径（pkl / sqlite / 裸 .db）；server 库返回空串。"""
    s = str(spec or "").strip()
    low = s.lower()
    if low.startswith("dbman:"):
        s = s.split(":", 1)[1].strip()
        low = s.lower()
    for pre in ("pkl:", "sqlite:"):
        if low.startswith(pre):
            rest = s.split(":", 1)[1].strip()
            if rest.startswith("//"):          # sqlite:///abs/x → /abs/x
                rest = "/" + rest.lstrip("/")
            return os.path.abspath(os.path.expanduser(rest))
    if low.endswith((".db", ".sqlite", ".sqlite3", ".pkl", ".pickle")):
        return os.path.abspath(os.path.expanduser(s))
    return ""


def _backend_for(spec: str):
    """选后端：dbman 走 AK-DBman（缺库时 sqlite 规格回退本地库）；
    显式 sqlite 保持原 MirrorSqliteBackend。"""
    from async_dashboard.storage import backend_from_spec
    low = str(spec or "").strip().lower()
    if low.startswith("dbman:"):
        try:
            return backend_from_spec(spec)
        except (RuntimeError, ImportError):
            path = _spec_file_path(spec)
            if not path:                   # dbman:mysql 等远端规格无法本地回退
                raise
            sys.stderr.write(
                "[center] 未安装 ak_dbman，%s 回退本地 SQLite：%s\n" % (spec, path))
            return MirrorSqliteBackend(path)
    # DualBackend 只双写框架 docs/meta，没有 execute/query/ensure_schema，
    # stock_facts/stock_pages 等项目表跑不了：启动即拒绝，别等到第一次入库才炸。
    if low.startswith("dual:"):
        raise RuntimeError(
            "dual: 规格只双写框架 docs/meta，不代理 stock_facts/stock_pages 等项目表；"
            "stock-center 请用 sqlite:<path> 或 dbman:sqlite://<path> 单库规格")
    if low.startswith("sqlite:") or low.endswith((".db", ".sqlite", ".sqlite3")):
        return MirrorSqliteBackend(_spec_file_path(spec))
    return backend_from_spec(spec)


def build_center(*, home: str = "", state_db: str = "",
                 ingest_token: str = "", admin_token: str = "",
                 title: str = "stock-dashboard · 统一中心",
                 server_id: str = "stock-center", machine: str = "",
                 bucket_get=None, bucket_put=None,
                 start_mirror: bool = True) -> StockCenter:
    """装好一个可服务的 StockCenter：恢复整库 → 建实例 → 拉图 → 起镜像。"""
    home = os.path.abspath(home or _env("STOCK_CENTER_HOME", "/tmp/stock-center"))
    os.makedirs(home, exist_ok=True)
    # 主力数据落库、由 AK-DBman 管；只有显式 STATE=pkl: 才退回文件状态。
    state_db = state_db or _env("STOCK_CENTER_STATE_DB", "")
    state_spec = _env("STOCK_CENTER_STATE", "") or (
        ("sqlite:" + os.path.abspath(state_db)) if state_db
        else ("dbman:sqlite://" + os.path.join(home, "state.db")))
    admin_token = admin_token or _env("DASHBOARD_TOKEN")
    ingest_token = ingest_token or _env("INGEST_TOKEN")
    machine = machine or _env("ASYNC_DASHBOARD_MACHINE", server_id)

    if bucket_get is None and bucket.configured():
        bucket_get = bucket.get
    if bucket_put is None and bucket.configured():
        bucket_put = lambda key, data, ctype: bucket.put(key, data, ctype)  # noqa: E731

    state_key = _env("STOCK_CENTER_STATE_KEY", "stock-dashboard/state.db")
    file_path = _spec_file_path(state_spec)
    if file_path:
        os.makedirs(os.path.dirname(file_path) or ".", exist_ok=True)
        if bucket_get is not None:
            restore_state_db(file_path, bucket_get, state_key=state_key)

    backend = _backend_for(state_spec)
    # #102 把 role=main 的默认策略收紧为 SQLite+MySQL 双库；stock-center 的
    # stock_* 项目表仍是 SQLite 方言、DualBackend 也没有 execute/query 协议，
    # 因此只有显式配置 dual: 规格时才走双库校验。单库规格在没有显式设置
    # ASYNC_DASHBOARD_REQUIRE_DUAL 时临时放开构造期检查，构造完即恢复，避免
    # 影响同进程其他 AsyncDashboard 实例；显式设 1 仍按框架策略拒绝启动。
    previous_require = os.environ.get("ASYNC_DASHBOARD_REQUIRE_DUAL")
    is_dual = str(state_spec or "").strip().lower().startswith("dual:")
    override_require = (not is_dual
                        and not str(previous_require or "").strip())
    if override_require:
        os.environ["ASYNC_DASHBOARD_REQUIRE_DUAL"] = "0"
    try:
        dash = StockCenter(
            backend, role="main", server_id=server_id, machine=machine,
            token=admin_token, title=title, ingest_token=ingest_token, home=home,
            bundle_root=os.path.join(home, "bundles"), files_roots=[home])
    finally:
        if override_require:
            if previous_require is None:
                os.environ.pop("ASYNC_DASHBOARD_REQUIRE_DUAL", None)
            else:
                os.environ["ASYNC_DASHBOARD_REQUIRE_DUAL"] = previous_require
    dash.bucket_get = bucket_get
    dash.bucket_put = bucket_put
    dash.bootstrap()

    mirror = None
    if file_path:
        mirror = StateMirror(backend, file_path, bucket_put, state_key=state_key)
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
