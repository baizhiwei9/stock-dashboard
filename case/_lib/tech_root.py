#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""techAnly-summary 源码根解析（factor_daily / chanlun_backtest 共用）。

2026-12-21 起 factor_daily 连续 3 次失败，日志都是：

    ModuleNotFoundError: No module named 'chanlun'

原因是 ``case/factor_daily/chanlun_backtest`` 的四个模块已改为转发
techAnly-summary 正本（``chanlun.multiscale.chanlun_backtest.*``），但调度器
用的 ``python3`` 里没有 editable 安装 techAnly-summary。仓库旁边其实有源码
checkout，只是没进 ``sys.path``。

这里按统一口径找源码根并前置 ``sys.path``：

1. 显式环境变量 TECHANLY_ROOT / TECHANLY_HOME / TECH_WS / TECHANLY_WS
2. 已安装可 import 的 ``chanlun`` 包（editable 安装时直接用）
3. 本仓库旁边的标准 checkout：``../techAnly-summary``、``../.repos/techAnly-summary``
4. AnchorStructor 大项目根（带 members.toml / bootstrap.sh）下的 techAnly-summary
5. ``~/techAnly-summary``、``~/AnchorStructor/techAnly-summary``

只认带 ``chanlun/multiscale/chanlun_backtest/index_factors.py`` 的目录，
不按目录名是否叫 techAnly-summary 猜 —— 机器上可能有残留旧副本。
"""
import importlib
import importlib.util
import os
import sys

ENV_NAMES = ("TECHANLY_ROOT", "TECHANLY_HOME", "TECH_WS", "TECHANLY_WS")
MARKER = os.path.join("chanlun", "multiscale", "chanlun_backtest", "index_factors.py")
CHAN_MARKER = os.path.join("chanlun", "fractal", "chan_fractal.py")
_STRUCT_MARKERS = ("members.toml", "members.public.toml", "bootstrap.sh")
_SUBMODULE = "chanlun.multiscale.chanlun_backtest.index_factors"
_CHAN_SUBMODULE = "chanlun.fractal.chan_fractal"


def _is_tech_root(path):
    """目录确为 techAnly-summary 源码根（含正本模块），不是同名残留目录。"""
    return bool(path) and os.path.isfile(os.path.join(path, MARKER))


def _is_chan_root(path):
    """目录含 chanlun/fractal 分型正本（缠论分型脚本只需分型库，不要求 multiscale）。"""
    return bool(path) and os.path.isfile(os.path.join(path, CHAN_MARKER))


def _chanlun_importable():
    """当前解释器是否已能解析 chanlun 正本子模块（不真正 import 大模块）。"""
    try:
        return importlib.util.find_spec(_SUBMODULE) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _chan_importable():
    """当前解释器是否已能解析 chanlun.fractal 分型正本。"""
    try:
        return importlib.util.find_spec(_CHAN_SUBMODULE) is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _installed_chan_root():
    """已安装 chanlun 包反推出的源码根（含 chanlun/fractal 正本）。"""
    try:
        spec = importlib.util.find_spec("chanlun")
    except (ImportError, ValueError, AttributeError):
        return ""
    if spec is None:
        return ""
    for loc in list(getattr(spec, "submodule_search_locations", None) or []):
        root = os.path.dirname(os.path.abspath(loc))
        if _is_chan_root(root):
            return root
    origin = getattr(spec, "origin", None)
    if origin and origin.endswith(".py"):
        root = os.path.dirname(os.path.dirname(os.path.abspath(origin)))
        if _is_chan_root(root):
            return root
    return ""


def _installed_tech_root():
    """已安装 chanlun 包反推出的源码根；不是 editable 安装时可能为空串。"""
    try:
        spec = importlib.util.find_spec("chanlun")
    except (ImportError, ValueError, AttributeError):
        return ""
    if spec is None:
        return ""
    for loc in list(getattr(spec, "submodule_search_locations", None) or []):
        root = os.path.dirname(os.path.abspath(loc))
        if _is_tech_root(root):
            return root
    origin = getattr(spec, "origin", None)
    if origin and origin.endswith(".py"):
        root = os.path.dirname(os.path.dirname(os.path.abspath(origin)))
        if _is_tech_root(root):
            return root
    return ""


def _repo_root(start):
    """从 start 向上找 stock-dashboard 仓库根（有 datahub_path.py 或 case/_lib）。"""
    cur = os.path.abspath(start or os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isdir(cur):
        cur = os.path.dirname(cur)
    for _ in range(8):
        if (os.path.isfile(os.path.join(cur, "datahub_path.py"))
                or os.path.isdir(os.path.join(cur, "case", "_lib"))):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return ""


def tech_candidates(start=None):
    """按优先级返回 techAnly-summary 源码根候选（已展开、去重）。"""
    out = []
    for name in ENV_NAMES:
        value = (os.environ.get(name) or "").strip()
        if value:
            out.append(os.path.abspath(os.path.expanduser(value)))

    repo = _repo_root(start)
    if repo:
        parent = os.path.dirname(repo)
        out += [
            os.path.join(parent, "techAnly-summary"),
            os.path.join(parent, ".repos", "techAnly-summary"),
            os.path.join(repo, "techAnly-summary"),
            os.path.join(repo, ".repos", "techAnly-summary"),
        ]

    for name in ("AS_ROOT", "ANCHORSTRUCTOR_ROOT"):
        value = (os.environ.get(name) or "").strip()
        if value:
            out.append(os.path.join(os.path.expanduser(value), "techAnly-summary"))

    # AnchorStructor 布局：成员库都是同一个根下的兄弟目录。
    cur = repo or os.path.abspath(start or os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isdir(cur):
        cur = os.path.dirname(cur)
    for _ in range(8):
        if any(os.path.isfile(os.path.join(cur, m)) for m in _STRUCT_MARKERS):
            out.append(os.path.join(cur, "techAnly-summary"))
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent

    out += [
        os.path.expanduser("~/techAnly-summary"),
        os.path.expanduser("~/AnchorStructor/techAnly-summary"),
    ]
    seen, uniq = set(), []
    for path in out:
        path = os.path.normpath(path)
        if path not in seen:
            seen.add(path)
            uniq.append(path)
    return uniq


def ensure_tech_on_path(start=None):
    """确保 chanlun 正本可 import；返回源码根、``"installed"`` 或空串。"""
    # 显式环境变量最优先：即使解释器里已装了 chanlun，也要允许用户指向
    # 另一份源码 checkout（与 datahub_path.py 的环境变量覆盖口径一致）。
    for name in ENV_NAMES:
        value = (os.environ.get(name) or "").strip()
        if not value:
            continue
        path = os.path.abspath(os.path.expanduser(value))
        if not _is_tech_root(path):
            continue
        if path not in sys.path:
            sys.path.insert(0, path)
        importlib.invalidate_caches()
        return path

    if _chanlun_importable():
        return _installed_tech_root() or "installed"

    for path in tech_candidates(start):
        if not _is_tech_root(path):
            continue
        path = os.path.abspath(path)
        if path not in sys.path:
            sys.path.insert(0, path)
        importlib.invalidate_caches()
        return path
    return ""


def ensure_chan_on_path(start=None):
    """确保 chanlun.fractal 正本可 import（按 techAnly 分型库根校验）。

    与 ``ensure_tech_on_path`` 同一候选顺序，但校验的是
    ``chanlun/fractal/chan_fractal.py`` 而非 multiscale 因子模块：
    缠论分型脚本/chanlib shim 只需分型库。返回源码根、``"installed"`` 或空串。
    """
    for name in ENV_NAMES:
        value = (os.environ.get(name) or "").strip()
        if not value:
            continue
        path = os.path.abspath(os.path.expanduser(value))
        if not _is_chan_root(path):
            continue
        if path not in sys.path:
            sys.path.insert(0, path)
        importlib.invalidate_caches()
        return path

    # 先查源码根再探已安装包：find_spec 会缓存 chanlun/chanlun.fractal 的
    # namespace 路径，若被机器上残留的旧 editable 安装抢先命中，后续即使
    # 找到了正确源码根也仍会导入旧包。
    for path in tech_candidates(start):
        if not _is_chan_root(path):
            continue
        path = os.path.abspath(path)
        if path not in sys.path:
            sys.path.insert(0, path)
        importlib.invalidate_caches()
        return path

    if _chan_importable():
        return _installed_chan_root() or "installed"
    return ""
