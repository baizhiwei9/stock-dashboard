# -*- coding: utf-8 -*-
"""工作区根目录解析（tc818615e 共用）。

调度环境里 ``DUMATE_WORKSPACE`` 可能指向会话目录（``.../workspace/ses_xxx``），
直接拼接 ``ses_*/pylibs`` 会 ModuleNotFoundError。这里把候选路径统一展开为
「自身 + 全部上级目录」，按 ``ts_config.py`` 锚点定位工作区根；找不到锚点时
去掉 ``ses_*`` 目录层级作为兜底。
"""
import os

CFG_SES = "ses_gffe5f86bdd5bfffeXHo4SFOaOa2sWG"


def _ancestors(path):
    """path 及其全部上级目录（由近到远，含根目录）。"""
    out = []
    p = os.path.abspath(path)
    while True:
        out.append(p)
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return out


def _strip_ses(path):
    """去掉末尾的会话目录层级：``.../workspace/ses_x`` → ``.../workspace``。"""
    p = os.path.abspath(path)
    while os.path.basename(p).startswith("ses_") and os.path.dirname(p) != p:
        p = os.path.dirname(p)
    return p


def pick_ws(here=None, env=None):
    """解析 ``(工作区根, pylibs/凭据目录)``。

    ``env`` 缺省读 ``DUMATE_WORKSPACE``；``here`` 缺省为本文件所在目录。
    """
    here = os.path.abspath(here or os.path.dirname(os.path.abspath(__file__)))
    if env is None:
        env = (os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
    else:
        env = (env or "").rstrip("/")
    cands = []
    if env:
        for c in _ancestors(env):
            if c not in cands:
                cands.append(c)
    for c in _ancestors(os.path.dirname(here)):
        if c not in cands:
            cands.append(c)
    for c in cands:
        for sub in (os.path.join(c, CFG_SES, "pylibs"), os.path.join(c, "pylibs"),
                    os.path.join(c, "projects", "precious-task", "case", "_lib")):
            if os.path.isfile(os.path.join(sub, "ts_config.py")):
                return c, sub
    if env:
        base = _strip_ses(env)
        return base, os.path.join(base, CFG_SES, "pylibs")
    return here, os.path.join(here, CFG_SES, "pylibs")
