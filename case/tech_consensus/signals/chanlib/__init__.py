# -*- coding: utf-8 -*-
"""chanlib · 薄壳（唯一实现在 case/_shared/chanlib/）

2026-12-04 去重：`case/tech_consensus/signals/chanlib/` 与
`case/tech_consensus_daily/signals/chanlib/` 原来是两份**逐字节相同**的拷贝
（chan_core.py 415 行 + chan_fractal.py 213 行），改一处必然漏一处。
现在实现只留一份在 `case/_shared/chanlib/`，两边都通过本文件引用。

本文件做两件事：
  1. 把 `case/_shared/chanlib` 插进 sys.path —— chan_fractal 里有 `import chan_core as cc`
     （顶层绝对导入），必须能直接找到；
  2. 把该目录并入本包的 `__path__` —— 这样 `from chanlib import chan_fractal` 也能命中。
"""
import os
import sys

_SHARED = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "..", "..", "..", "_shared", "chanlib"))
if os.path.isdir(_SHARED):
    if _SHARED not in sys.path:
        sys.path.insert(0, _SHARED)
    if _SHARED not in __path__:
        __path__.append(_SHARED)
