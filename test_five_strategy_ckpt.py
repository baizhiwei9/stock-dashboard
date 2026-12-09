#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""five_strategy 训练断点的回归测试（#302 第 2/3/4 条）

    python3 -m pytest test_five_strategy_ckpt.py

为什么要用 AST 抽函数、而不是 ``import daily_report``：
``case/five_strategy/daily_report.py`` 的模块体里有 ``check_trading_day()``（非交易日
``sys.exit(0)``，还会试 akshare/tushare 日历），并在顶层 import akshare / xgboost。
pytest 收集时 import 它既可能直接退出，也要联网。

覆盖：
  1 ``_save_ckpt_atomic``  原子写：目录自建、tmp 不残留、内容可读
  2 ``_load_ckpt_blob``    半截 pkl / 维度不符 → 删文件 + 返回 None（从零训练，不打中止）
  3 ``_ckpt_progress``     asof 不同只记录、不拒绝续训；rounds 递增
  4 ``_aklib_models_root`` ``AKLIB_HOME`` / ``aklib.ml.assets.home()`` / ``~/.aklib`` 三级
"""
from __future__ import annotations

import ast
import os
import sys

import pytest

torch = pytest.importorskip("torch", reason="five_strategy 训练链路依赖 torch（CI 装的是 requirements-ci.txt，不含 torch）")

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "case", "five_strategy", "daily_report.py")
_WANT = ("_aklib_models_root", "_save_ckpt_atomic", "_load_ckpt_blob", "_ckpt_progress")


def _helpers():
    """把断点辅助函数从源码里抽出来执行，返回 {名字: 函数}。"""
    with open(SRC, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    ns = {"os": os, "torch": torch, "__name__": "_five_strategy_ckpt_probe"}
    found = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in _WANT:
            mod = ast.Module(body=[node], type_ignores=[])
            exec(compile(mod, SRC, "exec"), ns)          # noqa: S102 只跑这几个函数体
            found.add(node.name)
    missing = set(_WANT) - found
    assert not missing, "daily_report.py 里找不到这些函数：%s" % sorted(missing)
    return {k: ns[k] for k in _WANT}


def _model(dim=8):
    import torch.nn as nn

    class _M(nn.Module):
        def __init__(self, d):
            super().__init__()
            self.fc = nn.Linear(d, 1)

    return _M(dim)


def test_atomic_save_leaves_no_tmp(tmp_path):
    save = _helpers()["_save_ckpt_atomic"]
    ckpt = str(tmp_path / "a" / "latest" / "state.pkl")
    save(ckpt, {"model": _model().state_dict(), "epochs_done": 30,
                "input_dim": 8, "asof": "2026-12-08", "rounds": 1})
    assert os.path.isfile(ckpt)
    left = os.listdir(os.path.dirname(ckpt))
    assert left == ["state.pkl"], left               # 没有 .tmp.<pid> 残留
    blob = torch.load(ckpt, map_location="cpu", weights_only=False)
    assert blob["asof"] == "2026-12-08" and blob["rounds"] == 1


def test_truncated_ckpt_is_dropped_not_raised(tmp_path):
    """进程被杀留下的半截 pkl：删掉、返回 None，调用方从零训练。"""
    h = _helpers()
    good = str(tmp_path / "good.pkl")
    h["_save_ckpt_atomic"](good, {"model": _model().state_dict(), "epochs_done": 30})
    half = str(tmp_path / "half.pkl")
    with open(good, "rb") as src, open(half, "wb") as dst:
        dst.write(src.read()[:200])
    got = h["_load_ckpt_blob"](half, _model(), "TCN")
    assert got is None
    assert not os.path.exists(half), "坏断点必须删掉，否则每天都会再炸一次"


def test_dim_mismatch_ckpt_is_dropped(tmp_path):
    """特征列 23 维换成增强版后，旧断点 load_state_dict 抛错 → 同样兜住。"""
    h = _helpers()
    p = str(tmp_path / "dim.pkl")
    h["_save_ckpt_atomic"](p, {"model": _model(16).state_dict(), "epochs_done": 5, "rounds": 2})
    got = h["_load_ckpt_blob"](p, _model(8), "TCN")
    assert got is None and not os.path.exists(p)


def test_progress_logs_asof_change_but_resumes(capsys):
    """跨交易日照常续训（只打一行日志），rounds 递增。"""
    h = _helpers()
    start_ep, rounds, ckpt_asof = h["_ckpt_progress"](
        {"epochs_done": 60, "rounds": 2, "asof": "2026-12-05"}, "TCN", "2026-12-08")
    assert (start_ep, rounds, ckpt_asof) == (60, 3, "2026-12-05")
    out = capsys.readouterr().out
    assert "续训" in out and "不同" in out, out
    assert "仅记录" in out, out


def test_model_root_env_fallback(monkeypatch, tmp_path):
    root = _helpers()["_aklib_models_root"]
    monkeypatch.delenv("AKLIB_HOME", raising=False)
    assert root() == os.path.join(os.path.expanduser("~"), ".aklib",
                                 "models", "five_strategy")
    monkeypatch.setenv("AKLIB_HOME", str(tmp_path))
    assert root() == os.path.join(str(tmp_path), "models", "five_strategy")