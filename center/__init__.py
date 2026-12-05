#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stock-dashboard 服务型中心：日更页面 + 外部推送 + 看板管理，一个进程。

子模块按需导入（``center/bucket.py`` 只依赖标准库，测试不必装 FastAPI）：

    center.stock_center   StockCenter 子类与历史兼容路由
    center.server         build_center / create_center_app / uvicorn 的 app
    center.migrate        旧 facts.db 与页面 → 新 state.db
"""

__all__ = ["StockCenter", "build_center", "create_center_app"]


def __getattr__(name):
    if name == "StockCenter":
        from .stock_center import StockCenter
        return StockCenter
    if name in ("build_center", "create_center_app"):
        from . import server
        return getattr(server, name)
    raise AttributeError(name)
