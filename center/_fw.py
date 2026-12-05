#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""定位 async-dashboard 框架。

和 ``case/_lib/async_dashboard_adapter.py`` 同一口径，只是这里把仓库根放前面：

1. 已安装（``pip install -e async-dashboard``）→ 直接用；
2. ``$ASYNC_DASHBOARD_DIR`` 显式指定；
3. 仓库内的 ``async-dashboard/`` / ``vendor/async-dashboard/``；
4. 与仓库同级的 ``../async-dashboard``（开发机的 .repos 布局）；
5. ``/srv/async-dashboard``（线上放法）。

找不到就把 ``ImportError`` 抛出去，启动时报错比跑到一半再炸清楚。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _candidates():
    return [
        os.environ.get("ASYNC_DASHBOARD_DIR", ""),
        os.path.join(ROOT, "async-dashboard"),
        os.path.join(ROOT, "vendor", "async-dashboard"),
        os.path.join(os.path.dirname(ROOT), "async-dashboard"),
        "/srv/async-dashboard",
    ]


def load_framework():
    try:
        import async_dashboard
        return async_dashboard
    except ImportError:
        pass
    for cand in _candidates():
        if cand and os.path.isdir(os.path.join(cand, "async_dashboard")):
            cand = os.path.abspath(cand)
            if cand not in sys.path:
                sys.path.insert(0, cand)
            break
    import async_dashboard
    return async_dashboard


__all__ = ["ROOT", "load_framework"]
