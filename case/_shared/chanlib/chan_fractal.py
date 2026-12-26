# -*- coding: utf-8 -*-
"""兼容 shim：实现统一在 techAnly-summary ``chanlun/fractal/chan_fractal.py``。"""
import os as _os
import sys as _sys

_CASE = _os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
_LIB = _os.path.join(_CASE, "_lib")
if _LIB not in _sys.path:
    _sys.path.insert(0, _LIB)
try:
    try:
        from tech_root import ensure_chan_on_path as _ensure
    except ImportError:
        from tech_root import ensure_tech_on_path as _ensure
    _ensure(__file__)
except Exception:  # noqa: BLE001
    pass
_HERE = _os.path.dirname(_os.path.abspath(__file__))
if _HERE in _sys.path:
    _sys.path.remove(_HERE)
_sys.path.insert(0, _HERE)
from chanlun.fractal import chan_fractal as _impl  # noqa: E402

for _k, _v in vars(_impl).items():
    if not (_k.startswith("__") and _k.endswith("__")):
        globals()[_k] = _v

if __name__ == "__main__":
    raise SystemExit(_impl.main())
