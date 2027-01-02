# -*- coding: utf-8 -*-
"""akdb —— 取连接的唯一入口：**一律经 AK-DBman，业务代码不再写 sqlite3.connect**。

2027-01-03 用户口径：除 AK Data / Precious 两仓外，本仓（stock-dashboard）所有
落 SQLite 的地方都改用 AKDB（包名 ``ak_dbman``），AKDB 的默认引擎就是 SQLite，
换库只改 DSN 那一行，业务代码不动。

默认地址
────────
    库文件路径不变（库里看到的就是原来那个 ``.db``）：
        sqlite:///<库的绝对路径>
    可用环境变量覆盖成别的后端（例如 mysql://user:pw@host/db）：

        AKDB_DSN_<库名>        库名 = 文件名的 stem，大写、非字母数字换成 ``_``
                               例：/srv/task/state.db      → AKDB_DSN_STATE
                                   /srv/task/etf_fund_watch.db → AKDB_DSN_ETF_FUND_WATCH
        调用处也可显式指定变量名：``akdb.connect(p, env="ETF_DB_DSN")``

用法
────
    import akdb

    conn = akdb.connect(p)                                  # 读写，事务语义同 sqlite3.connect
    conn = akdb.connect(p, timeout=30)                       # 忙等待 30s
    conn = akdb.connect(p, read_only=True)                  # 只读（等价 file:…?mode=ro）
    conn = akdb.connect(p, read_only=True, timeout=5)
    conn = akdb.connect(p, rows=True)                       # 列名访问（sqlite3.Row）
    conn = akdb.memory()                                     # :memory:

行为约定（照旧，不引入新语义）
──────────────────────────────
* **行工厂**：默认回到元组行（``sqlite3.connect`` 的默认行为），要按列名取值传
  ``rows=True``；存量代码自己写 ``conn.row_factory = sqlite3.Row`` 的照旧生效。
* **事务**：``autocommit=False``（默认）与 Python 默认语义一致，``with conn:``、
  ``conn.commit()`` 行为不变。
* **PRAGMA**：默认不动存量库的 journal / synchronous 语义（``wal=False``，
  ``sync=None``），只把 ``busy_timeout`` 提到 30s（比 sqlite3 的 5s 更能等锁）；
  落 FUSE 云盘的库由 AKDB 强制 rollback journal（WAL 的 -shm 在 FUSE 上会 SIGBUS）。
  想开 WAL：``AKDB_SQLITE_WAL=1``。
* **只读**：走 ``file:…?mode=ro`` + ``PRAGMA query_only``，库不存在直接报错、
  不静默建空库（与原来手写的 ``mode=ro`` 逐条等价）。
"""
from __future__ import annotations

import os
import sqlite3

from ak_dbman.dsn import parse_dsn
from ak_dbman.engine import create_engine

__all__ = ["connect", "connect_dsn", "dsn", "memory", "DEFAULT_TIMEOUT"]

#: 忙等待默认秒数（AKDB 的 SqliteEngine 默认 30s；sqlite3.connect 是 5s）
DEFAULT_TIMEOUT = 30.0

#: 环境变量前缀，见模块文档
ENV_PREFIX = "AKDB_DSN_"

_MEMORY_ALIASES = (":memory:", "memory://", "sqlite://", "sqlite:///:memory:")

#: 同一 DSN 复用引擎实例（引擎只是方言/参数容器，不持有连接）
_ENGINES: dict = {}


def _env_key(path: str) -> str:
    """库文件 → 覆盖用的环境变量名（stem 大写、非字母数字换成 ``_``）。"""
    stem = os.path.splitext(os.path.basename(str(path)))[0]
    return ENV_PREFIX + "".join(ch if ch.isalnum() else "_" for ch in stem).upper()


def _truthy(value: str) -> bool:
    return str(value or "").strip().lower() not in ("", "0", "false", "no", "off")


def dsn(path=None, *, env=None, memory=False) -> str:
    """给一个库文件算 DSN：默认 ``sqlite:///<绝对路径>``，环境变量可覆盖。

    Args:
        path:   库文件路径（``None`` 或 ``:memory:`` 表示内存库）。
        env:    覆盖用的环境变量名；未给则用 ``AKDB_DSN_<库名>``。
        memory: 强制内存库。

    Returns:
        DSN 串（可直接喂给 :func:`ak_dbman.create_engine`）。
    """
    text = "" if path is None else str(path).strip()
    if memory or not text or text in _MEMORY_ALIASES:
        return "sqlite:///:memory:"
    if "://" in text:                       # 调用方直接给了 DSN
        return text
    override = (os.environ.get(env or _env_key(text)) or "").strip()
    if override:
        return override
    return "sqlite:///" + os.path.abspath(os.path.expanduser(text))


def _engine(url: str):
    """按 DSN 取引擎（缓存）；SQLite 用本仓的保守参数，不动存量 PRAGMA 语义。"""
    engine = _ENGINES.get(url)
    if engine is not None:
        return engine
    parsed = parse_dsn(url)
    options = {}
    if parsed.scheme == "sqlite":
        options = {
            "wal": _truthy(os.environ.get("AKDB_SQLITE_WAL", "")),
            "sync": os.environ.get("AKDB_SQLITE_SYNC") or None,
            "busy_timeout": DEFAULT_TIMEOUT,
        }
    engine = create_engine(parsed, **options)
    _ENGINES[url] = engine
    return engine


def connect_dsn(url: str, *, read_only: bool = False, timeout=None,
                autocommit: bool = False, rows: bool = False):
    """按 DSN 直接取一个连接（其余同 :func:`connect`）。"""
    conn = _engine(url).connect(
        timeout=timeout, read_only=bool(read_only), autocommit=bool(autocommit))
    if not rows and hasattr(conn, "row_factory"):
        # 回到 sqlite3.connect 的默认：元组行。要列名访问显式传 rows=True。
        conn.row_factory = None
    return conn


def connect(path=None, *, read_only: bool = False, timeout=None,
            autocommit: bool = False, rows: bool = False, env=None,
            memory: bool = False):
    """打开一个库连接（连接由 AK-DBman 的 SqliteEngine 给出）。

    Args:
        path:      库文件路径；``None`` / ``:memory:`` 为内存库。
        read_only: 只读打开（``mode=ro`` 等价，库不存在就报错）。
        timeout:   忙等待秒数；``None`` 走 AKDB 默认 30s。
        autocommit: ``True`` 走显式事务（isolation_level=None），默认保持 Python 语义。
        rows:      ``True`` 时行工厂用 ``sqlite3.Row``（可按列名取值）。
        env:       自定义覆盖用的环境变量名。
        memory:    强制内存库。

    Returns:
        sqlite3.Connection（AKDB 引擎给出，方言/参数由引擎负责）。
    """
    return connect_dsn(dsn(path, env=env, memory=memory), read_only=read_only,
                       timeout=timeout, autocommit=autocommit, rows=rows)


def memory(**kwargs):
    """内存库连接（``sqlite:///:memory:``）。"""
    kwargs.pop("memory", None)
    return connect(None, memory=True, **kwargs)