# -*- coding: utf-8 -*-
"""运行期路径与依赖自举（栏目四引擎共用）
=========================================
本引擎随「市场融资风险扫描日报」工程一起部署，不写死任何机器路径：

- 依赖库（pandas / numpy / matplotlib）优先用调用方已就绪的解释器；若当前解释器
  缺库，按「环境变量 → 工作区候选目录」顺序把 ``pylibs`` / ``py_deps`` 加进 ``sys.path``。
- 中文字体按「工作区 .fonts → 仓库 .fonts → 系统字体文件」顺序找 Noto Sans SC；
  都找不到时退回按字体族注册（Noto Sans CJK SC 等），仍失败由 matplotlib 兜底。

用法（各脚本开头）::

    import _paths
    _paths.bootstrap()

只用标准库，import 本模块不会引入 pandas/matplotlib。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))          # <repo>/case/etf_macd_monitor -> <repo>
LIB = os.path.join(REPO, "case", "_lib")

# 工作区候选：环境变量优先，随后从仓库目录逐级上溯（工作区里一定有 pylibs 目录）
_WS_ENV = ("DUMATE_WORKSPACE", "WORKSPACE", "AK_RUN_ROOT")
_AK_ENV = ("AK_DATA_ROOT", "AKDATA_ROOT", "AK_DATA_DIR", "EDB_REPO",
           "DATA_HUB_PATH", "DATAHUB_DIR")
_HUB_ENV = ("DATAHUB_ROOT", "DATA_HUB_PATH", "DATAHUB_DIR", "EDB_REPO")


def ensure_lib():
    """把 case/_lib 挂进 sys.path（复用统一根解析，重复调用无副作用）。"""
    if os.path.isdir(LIB) and LIB not in sys.path:
        sys.path.insert(0, LIB)
    return LIB


def _strip_ses(path):
    """调度器把 DUMATE_WORKSPACE 指向会话目录（ses_*）时剥到工作区根。"""
    p = os.path.abspath(path)
    while os.path.basename(p).startswith("ses_"):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


def _ws_candidates():
    out = []
    for k in _WS_ENV:
        v = (os.environ.get(k) or "").strip()
        if v:
            if k == "DUMATE_WORKSPACE":
                v = _strip_ses(v)
            out.append(os.path.abspath(v))
    p = REPO
    for _ in range(6):
        p = os.path.dirname(p)
        if p and p not in out:
            out.append(p)
    return out


def workspace():
    """返回含 pylibs 的工作区根；找不到返回 None（调用方自行决定是否报错）。"""
    env = (os.environ.get("PYLIBS_DIR") or "").strip()
    if env:
        return os.path.dirname(os.path.abspath(env))
    for c in _ws_candidates():
        if os.path.isdir(os.path.join(c, "pylibs")):
            return c
    return None


def lib_dirs():
    """可能存放第三方库的目录（存在才返回）。"""
    dirs = []
    env = (os.environ.get("PYLIBS_DIR") or "").strip()
    if env:
        dirs.append(os.path.abspath(env))
    ws = workspace()
    if ws:
        for name in ("pylibs", "py_deps", "py_deps_extra"):
            d = os.path.join(ws, name)
            if os.path.isdir(d):
                dirs.append(d)
    repo_deps = os.path.join(REPO, "py_deps")
    if os.path.isdir(repo_deps):
        dirs.append(repo_deps)
    return dirs


def hub_dirs():
    """DataHub（data_hub 包）所在仓库根：ak_data.edb 的存储层依赖它。

    走统一解析 ``case/_lib/hub_root.py``（含 DATAHUB_ROOT 与仓库同级 checkout），
    再补工作区/仓库同级候选；只返回真实含 data_hub/ 的目录。
    """
    out = []
    ensure_lib()
    try:
        from hub_root import hub_candidates as _hub_candidates
        out += list(_hub_candidates(__file__))
    except Exception:                                      # noqa: BLE001
        pass
    for k in _HUB_ENV:
        v = (os.environ.get(k) or "").strip()
        if v:
            out.append(os.path.abspath(v))
    ws = workspace()
    if ws:
        out += [os.path.join(ws, "projects", "AnchorStructor", "datahub-multi-tier"),
                os.path.join(ws, "projects", "datahub-three-tier"),
                os.path.join(ws, "datahub")]
    parent = os.path.dirname(REPO)
    out += [os.path.join(parent, "datahub-multi-tier"),
            os.path.join(parent, "datahub-three-tier"),
            os.path.join(parent, ".repos", "datahub-multi-tier")]
    return [d for d in dict.fromkeys(out) if d and os.path.isdir(os.path.join(d, "data_hub"))]


def ak_dirs():
    """ak_data（EDB 实现）仓库根候选，复用统一解析并兜底工作区/仓库同级目录。"""
    out = []
    for k in _AK_ENV:
        v = (os.environ.get(k) or "").strip()
        if v:
            out.append(os.path.abspath(v))
    ensure_lib()
    try:
        from akdata_root import candidates as _ak_candidates
        out += list(_ak_candidates(__file__))
    except Exception:                                      # noqa: BLE001
        pass
    ws = workspace()
    if ws:
        out += [os.path.join(ws, "ak-data"), os.path.join(ws, "projects", "ak-data"),
                os.path.join(ws, "projects", "AnchorStructor", "ak-data")]
    parent = os.path.dirname(REPO)
    out += [os.path.join(parent, "ak-data"), os.path.join(parent, "ak-data-master"),
            os.path.join(parent, ".repos", "ak-data"),
            os.path.join(parent, ".repos", "ak-data-master")]
    return [d for d in dict.fromkeys(out)
            if d and os.path.isdir(os.path.join(d, "ak_data", "edb"))]


def bootstrap():
    """把依赖目录与 DataHub 仓库根加进 sys.path（幂等；先列出的候选优先级更高）。"""
    ordered = [d for d in dict.fromkeys(lib_dirs() + hub_dirs()) if d not in sys.path]
    if ordered:
        sys.path[:0] = ordered


def font_files():
    """Noto Sans SC 字体文件候选路径（存在才返回）。"""
    names = ("NotoSansSC-Regular.ttf", "NotoSansSC-VF.ttf")
    roots = []
    ws = workspace()
    if ws:
        roots += [os.path.join(ws, ".fonts"), os.path.join(os.path.dirname(ws), ".fonts")]
    roots += [os.path.join(REPO, ".fonts"), "/usr/share/fonts/truetype/droid"]
    out = []
    for r in roots:
        for n in names + ("DroidSansFallbackFull.ttf",):
            p = os.path.join(r, n)
            if os.path.exists(p) and p not in out:
                out.append(p)
    return out


FONT_FAMILIES = ("Noto Sans SC", "Noto Sans CJK SC", "Source Han Sans SC",
                 "Droid Sans Fallback", "DejaVu Sans")