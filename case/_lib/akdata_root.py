#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AK Data 根路径解析（EDB / 宏观等私有数据域的统一入口）。

2026-12 起 EDB 实现已从公开仓 ``datahub-multi-tier``（``data_hub.edb``）
迁到私有包 ``ak_data``（``ak_data.edb``）。公开仓仍保留 ``data_hub`` 的
stock/futures/option 能力，因此运行时需要**两个根同时可导入**：

* DataHub 根：含 ``data_hub/``（``hub_root.py`` / ``datahub_path.py`` 解析）；
* AK Data 根：含 ``ak_data/``（本模块解析）。

优先级：显式环境变量 → 本仓 ``datahub_path.py``/仓库同级 → 已安装包反推。
只解析路径，不猜任意上层目录，避免命中机器上的旧副本。
"""
import os
import sys

ENV_NAMES = ("AK_DATA_ROOT", "AKDATA_ROOT", "AK_DATA_DIR",
             "EDB_REPO", "DATA_HUB_PATH", "DATAHUB_DIR")
SIBLING_DIRS = ("../ak-data", "../ak-data-master",
                "../.repos/ak-data", "../.repos/ak-data-master",
                "ak-data", "ak-data-master")


def _is_akdata(path):
    """AK Data 根的特征：目录下同时有 ak_data/ 与 ak_data/edb/。"""
    return bool(path) and os.path.isdir(os.path.join(path, "ak_data"))


def _installed_akdata_root():
    try:
        import importlib.util as _iu
        spec = _iu.find_spec("ak_data")
    except Exception:                                      # noqa: BLE001
        return ""
    if spec is None:
        return ""
    origin = getattr(spec, "origin", None)
    if origin and origin.endswith(".py"):
        return os.path.dirname(os.path.dirname(os.path.abspath(origin)))
    locs = list(getattr(spec, "submodule_search_locations", None) or [])
    return os.path.dirname(os.path.abspath(locs[0])) if locs else ""


def _ancestors(start):
    cur = os.path.abspath(start or os.path.dirname(os.path.abspath(__file__)))
    for _ in range(8):
        yield cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent


def candidates(start=None):
    """按优先级返回去重后的 AK Data 根候选。"""
    out = [(os.environ.get(n) or "").strip() for n in ENV_NAMES]
    base = os.path.abspath(start or os.path.dirname(os.path.abspath(__file__)))
    # start 本身可能是文件路径
    root = base if os.path.isdir(base) else os.path.dirname(base)
    for cur in _ancestors(root):
        if os.path.isfile(os.path.join(cur, "datahub_path.py")):
            for rel in SIBLING_DIRS:
                out.append(os.path.normpath(os.path.join(cur, rel)))
    for rel in SIBLING_DIRS:
        out.append(os.path.normpath(os.path.join(root, rel)))
    # 常见 workspace 兄弟布局：datahub-multi-tier 同级放 ak-data-master / .repos/ak-data
    hub_env = (os.environ.get("DATAHUB_ROOT") or os.environ.get("DATA_HUB_PATH")
               or os.environ.get("DATAHUB_DIR") or "").strip()
    if hub_env:
        parent = os.path.dirname(os.path.abspath(hub_env))
        for rel in ("ak-data", "ak-data-master", ".repos/ak-data", ".repos/ak-data-master"):
            out.append(os.path.normpath(os.path.join(parent, rel)))
    out.append(_installed_akdata_root())
    seen, uniq = set(), []
    for p in out:
        if p and p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def akdata_root(start=None):
    """第一个真实可用的 AK Data 根；都没有返回空串。"""
    for p in candidates(start):
        if _is_akdata(p):
            return p
    return ""


def ensure_akdata_on_path(start=None):
    """把存在的 AK Data 根前置进 sys.path 并返回它（找不到返回空串）。"""
    root = akdata_root(start)
    if root and root not in sys.path:
        sys.path.insert(0, root)
    return root


def ensure_edb_on_path(start=None):
    """同时挂上 AK Data 根与 DataHub 根（ak_data.edb 依赖 data_hub.core）。

    返回 AK Data 根；找不到时返回空串。DataHub 根尽力解析，找不到不抛异常
    （调用方真正 import 时会给出缺包错误）。
    """
    ak = ensure_akdata_on_path(start)
    try:
        from hub_root import ensure_hub_on_path as _ensure_hub
        _ensure_hub(start)
    except Exception:                                      # noqa: BLE001
        pass
    return ak


if __name__ == "__main__":
    ak = akdata_root()
    print("ak_data:", ak or "(空)")
    print("exists:", bool(ak and os.path.isdir(os.path.join(ak, "ak_data"))))
