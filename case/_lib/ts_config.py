#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ts_config —— case 任务侧统一的 Tushare 初始化入口（2026-11-30）

背景
────
各任务目录历史上各带一份 ``ts_config.py``（接口只有 ``init_tushare()``），
迁仓后 ``case/_lib`` 里没有同名文件，``from ts_config import init_tushare``
在 import 阶段就失败（option_risk_cn_us 7 个接口全挂）。这里在 ``case/_lib``
放一份统一实现：

    init_tushare()  → pro_api 实例（token 走 app_secrets，地址走代理）

两个硬要求（2026-11-30 用户口径）：
  1. **并发收敛**：拿到的 pro 一律装进程级 5 路并发闸门（同一进程内共享），
     避免各任务多线程同时打出 >5 个请求触发「IP 数量超限，最大 10 个」。
  2. **不在 import 阶段崩**：token 缺失时 import 照常成功，真正调用
     ``init_tushare()`` 才因空 token 明确失败——取数早退不该连带模块导入失败。

优先复用 DataHub 的全局单例（``data_hub`` 已在 sys.path 时），否则本地建实例。
"""
from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    import app_secrets as _secrets
except Exception:                                            # noqa: BLE001
    _secrets = None


def _token() -> str:
    tok = os.environ.get("TUSHARE_PROXY_TOKEN") or os.environ.get("TUSHARE_TOKEN") or ""
    if tok:
        return tok
    if _secrets is not None:
        try:
            return _secrets.get("tushare.token", "") or ""
        except Exception:                                    # noqa: BLE001
            return ""
    return ""


def _throttle(pro):
    """装进程级 5 路并发闸门（失败不影响取数，只是少了收敛）。"""
    try:
        from data_hub.core.tushare_dual import _throttle as _t
        return _t(pro)
    except Exception:                                        # noqa: BLE001
        return pro


def init_tushare():
    """初始化 Tushare pro_api，返回已装并发闸门的 pro 对象。

    优先复用 DataHub 全局单例（同一进程内共享连接，出口 IP 不分散）；
    DataHub 不可用时才本地新建，并同样装闸门。
    """
    try:
        from data_hub.core.tushare_config import get_tushare_pro
        pro = get_tushare_pro()
        if pro is not None:
            return _throttle(pro)
    except Exception:                                        # noqa: BLE001
        pass

    import tushare as ts

    tok = _token()
    if not tok:
        raise RuntimeError(
            "tushare token 未配置：请设置 TUSHARE_PROXY_TOKEN 环境变量，"
            "或在 secrets.json 的 tushare.token 写入代理 token")
    pro = ts.pro_api(tok)
    pro._DataApi__http_url = os.environ.get(
        "TUSHARE_PROXY_URL", "https://ttx.dailyfetch.top/")
    return _throttle(pro)


__all__ = ["init_tushare"]