# -*- coding: utf-8 -*-
"""chanlun_backtest 包入口：导入转发 shim 前先把 techAnly-summary 源码根挂进 sys.path。

四个子模块（data/indicators/factors/index_factors）只做一件事：
``from chanlun.multiscale.chanlun_backtest.<mod> import *``。
调度器用系统 python3，没装 editable 的 techAnly-summary 时会直接
``ModuleNotFoundError: No module named 'chanlun'``（2026-12-21 起 factor_daily
连续失败 3 次的根因）。放在包入口里，任意入口 import 任一子模块都会先执行。
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))

# 找 case/_lib/tech_root.py 并挂进 sys.path（直接单跑本目录脚本时也成立）
_cur = _HERE
for _ in range(6):
    _lib = os.path.join(_cur, "_lib")
    if os.path.isfile(os.path.join(_lib, "tech_root.py")):
        if _lib not in sys.path:
            sys.path.insert(0, _lib)
        break
    _parent = os.path.dirname(_cur)
    if _parent == _cur:
        break
    _cur = _parent

try:
    from tech_root import ensure_tech_on_path as _ensure_tech_on_path
except Exception:                                      # noqa: BLE001
    _ensure_tech_on_path = None

if _ensure_tech_on_path is not None:
    TECH_ROOT = _ensure_tech_on_path(_HERE)
else:
    TECH_ROOT = ""
