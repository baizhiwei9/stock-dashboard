# -*- coding: utf-8 -*-
"""缠论分型库根解析回归测试。

缠论分型脚本/chanlib shim 只需 techAnly-summary 的 chanlun/fractal 正本，
不能用 factor_daily 的 chanlun/multiscale 因子标记来校验根。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "case", "_lib")
if LIB not in sys.path:
    sys.path.insert(0, LIB)

import tech_root  # noqa: E402


def _make_chan(root):
    p = root / "chanlun" / "fractal"
    p.mkdir(parents=True)
    (p / "chan_fractal.py").write_text("DUMMY = 1\n", encoding="utf-8")
    return root


def _make_factor(root):
    p = root / "chanlun" / "multiscale" / "chanlun_backtest"
    p.mkdir(parents=True)
    (p / "index_factors.py").write_text("DUMMY = 1\n", encoding="utf-8")
    return root


def _clean(monkeypatch):
    for n in tech_root.ENV_NAMES + ("AS_ROOT", "ANCHORSTRUCTOR_ROOT"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setattr(tech_root, "_chan_importable", lambda: False)
    monkeypatch.setattr(tech_root, "_installed_chan_root", lambda: "")


def test_env_fractal_root_is_accepted(tmp_path, monkeypatch):
    _clean(monkeypatch)
    root = _make_chan(tmp_path / "tech")
    monkeypatch.setenv("TECHANLY_ROOT", str(root))
    old = list(sys.path)
    try:
        got = tech_root.ensure_chan_on_path(str(tmp_path / "nowhere"))
        assert got == str(root)
        assert sys.path[0] == str(root)
    finally:
        sys.path[:] = old


def test_multiscale_only_root_is_not_accepted_for_chan(tmp_path, monkeypatch):
    _clean(monkeypatch)
    root = _make_factor(tmp_path / "tech")
    monkeypatch.setenv("TECHANLY_ROOT", str(root))
    monkeypatch.setattr(tech_root, "tech_candidates", lambda start=None: [])
    assert tech_root._is_chan_root(str(root)) is False
    assert tech_root.ensure_chan_on_path(str(tmp_path / "nowhere")) == ""
