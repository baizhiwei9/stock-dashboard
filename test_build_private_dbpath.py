#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_private._resolve_daily_db() 回归测试（不联网、不连真库）

    python3 -m pytest test_build_private_dbpath.py

覆盖 #302 第 5 条：`build_private` 曾自己复刻了一份 dbpath 解析，少了三步
（``abspath`` / 目录以 ``/`` 结尾 / FUSE 重定向），特定 ``DB_PATH`` 配置下页面会
打开旧库。这里按两条路径验证：

  1 能 import ``data_hub.core.dbpath``  → 直接用它的 ``DB_PATH``（唯一真源）
  2 不能 import（构建机没装 data_hub） → 自己补齐三条规则
    - 相对路径展开成本机绝对路径
    - ``DB_PATH`` 以 ``/`` 结尾（目录还没创建）时落到目录下 ``datahub.db``
    - 路径在 FUSE 云盘上时改回本地统一库（照 ``_redirect_off_fuse``）
"""
from __future__ import annotations

import importlib.util
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


class _StubModule(types.ModuleType):
    """build.py 顶层 `from data_hub.tech import 一堆名字`：一律返回假函数。"""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None


_HUB_KEYS = ("data_hub", "data_hub.tech", "data_hub.tech.store",
             "data_hub.core", "data_hub.core.localdb",
             "data_hub.core.dbpath", "data_hub.core.lock")


def _install_hub_stub(db_path=None, fuse=False):
    """塞入 data_hub 骨架；``db_path`` 给了就模拟「能 import dbpath」。"""
    saved = {k: sys.modules.get(k) for k in _HUB_KEYS}

    store = types.ModuleType("data_hub.tech.store")
    store.DB_NAME = "tech_metrics.db"
    store.cloud_dir = lambda: "/tmp/none"

    localdb = types.ModuleType("data_hub.core.localdb")
    localdb.snapshot_path = lambda name, cloud: os.path.join(cloud, name + ".gz")

    dbpath = types.ModuleType("data_hub.core.dbpath")
    dbpath.DEFAULT_NAME = "datahub.db"
    if db_path is not None:
        dbpath.DB_PATH = db_path

    lock = types.ModuleType("data_hub.core.lock")
    lock.is_fuse_path = lambda p: fuse

    core = _StubModule("data_hub.core")
    core.__path__ = []
    core.localdb = localdb
    core.dbpath = dbpath
    core.lock = lock
    tech = _StubModule("data_hub.tech")
    tech.store = store
    pkg = _StubModule("data_hub")
    pkg.tech = tech
    pkg.core = core

    sys.modules.update({"data_hub": pkg, "data_hub.tech": tech,
                        "data_hub.tech.store": store, "data_hub.core": core,
                        "data_hub.core.localdb": localdb,
                        "data_hub.core.dbpath": dbpath,
                        "data_hub.core.lock": lock})
    return saved


def _restore(saved):
    for k, v in saved.items():
        if v is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v


def _fresh_build_private():
    """按本仓库路径重新加载 build_private（连 build 一起，避免被别的用例污染）。"""
    for name in ("build_private", "build"):
        sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location(
        "build_private", os.path.join(HERE, "build_private.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules["build_private"] = mod
    spec.loader.exec_module(mod)
    return mod


def _call_resolve(tmp_path, env_value, extra_env=None, **stub_kwargs):
    """在 ``tmp_path`` 作 cwd、``DB_PATH=env_value`` 下调用 _resolve_daily_db()。"""
    extra_env = extra_env or {}
    keys = ("DB_PATH", "DB_Path", "DATAHUB_DB_PATH", "TOP_BOTTOM_DB",
            "DATAHUB_HOME")
    old = {k: os.environ.get(k) for k in keys}
    cwd = os.getcwd()
    for k in keys:
        os.environ.pop(k, None)
    os.environ["DB_PATH"] = env_value
    for k, v in extra_env.items():
        os.environ[k] = v
    saved = _install_hub_stub(**stub_kwargs)
    try:
        os.chdir(tmp_path)
        mod = _fresh_build_private()
        return mod._resolve_daily_db()
    finally:
        os.chdir(cwd)
        sys.modules.pop("build_private", None)
        sys.modules.pop("build", None)
        _restore(saved)
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_prefers_dbpath_db_path_when_importable(tmp_path):
    """能 import dbpath 就直接问它要（abspath/FUSE 那几条它已经处理过）。"""
    got = _call_resolve(tmp_path, "whatever/old.db",
                        db_path="/srv/datahub/datahub.db")
    assert got == "/srv/datahub/datahub.db", got


def test_relative_db_path_becomes_abspath(tmp_path):
    got = _call_resolve(str(tmp_path), os.path.join("rel", "my.db"))
    assert got == os.path.join(str(tmp_path), "rel", "my.db"), got
    assert os.path.isabs(got), got


def test_trailing_sep_dir_gets_default_name(tmp_path):
    """目录还没创建、但路径以 ``/`` 结尾 → 仍按目录处理，落到 datahub.db。"""
    got = _call_resolve(str(tmp_path), "not_created_yet" + os.sep)
    assert got == os.path.join(str(tmp_path), "not_created_yet", "datahub.db"), got


def test_existing_dir_gets_default_name(tmp_path):
    d = os.path.join(str(tmp_path), "dbfolder")
    os.makedirs(d)
    got = _call_resolve(str(tmp_path), d)
    assert got == os.path.join(d, "datahub.db"), got


def test_fuse_path_redirects_to_local_unified_db(tmp_path):
    """FUSE 云盘上的库改回本地统一库（照 _redirect_off_fuse 的口径）。"""
    home = os.path.join(str(tmp_path), "datahub_home")
    got = _call_resolve(tmp_path, "/fuse/cloud/datahub.db", fuse=True,
                        extra_env={"DATAHUB_HOME": home})
    assert got == os.path.join(home, "datahub.db"), got