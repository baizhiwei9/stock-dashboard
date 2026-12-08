#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""index_factors.py —— 转发 techAnly-summary 正本（shim，不再保留实现）

历史：本文件原来是从 techAnly-summary `chanlun/multiscale/chanlun_backtest/index_factors.py`
复制进 case 的旧快照。2026-12-08 逐模块核对：副本对外公开的名字全部包含在正本里
（正本是超集，例如 data 多一个 `_sina_sym`），因此按「库代码不复制进 case，只 import」
的约定改为转发。

正本位置：techAnly-summary/chanlun/multiscale/chanlun_backtest/index_factors.py
依赖：techAnly-summary 需以 editable 方式装进同一解释器（AnchorStructor members 清单）。
"""
from chanlun.multiscale.chanlun_backtest.index_factors import *  # noqa: F401,F403
