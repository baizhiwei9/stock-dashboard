#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看板 ETF 库候选链的回归用例（issue #291）。

背景：``daily-dashboard/build_html.py`` 的 ``EFT_FUND_DB_CANDIDATES`` 原来把
``os.path.join(os.environ.get("STOCK_DASHBOARD_ROOT") or "", "case/...")`` 直接入链，
环境变量没设时会得到**相对路径**；``_etf_fund_db()`` 再 ``os.path.exists`` 它，
CWD 恰好是仓根时就误命中。另外链上缺 ``~/stock-dashboard`` 一档，换机把仓放家目录
（又没 export ``STOCK_DASHBOARD_ROOT``）时只能落到末项历史点。

本用例守四件事：
  1. 候选链里**没有空串、没有相对路径**；
  2. 顺序是 env → ``STOCK_DASHBOARD_ROOT`` → ``~/stock-dashboard`` → 部署目录；
  3. ``STOCK_DASHBOARD_ROOT`` 未设时**不产生**相对路径候选；
  4. 末项仍是 ``/root/work/stock-dashboard``（DEPLOY.md 的部署目录）兜底。

``build_html.py`` 顶层就连 sqlite、读模板文件，不能 import；这里按
``test_case_hub_paths.py`` 的做法，只把 ``_etf_fund_db_candidates`` 单独 exec 出来测。
"""
import ast
import os

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "daily-dashboard", "build_html.py")
REL = os.path.join("case", "etf_fund_watch", "data", "etf_fund_watch.db")


def _load_candidates():
    """从 build_html.py 源码里单独取出 _etf_fund_db_candidates()，不执行整个脚本。"""
    with open(SRC, encoding="utf-8") as fh:
        src = fh.read()
    tree = ast.parse(src)
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "_etf_fund_db_candidates":
            mod = ast.Module(body=[node], type_ignores=[])
            ns = {"os": os}
            exec(compile(mod, SRC, "exec"), ns)  # noqa: S102 —— 只跑这一个函数
            return ns["_etf_fund_db_candidates"]
    raise AssertionError("build_html.py 里找不到 _etf_fund_db_candidates()")


@pytest.fixture()
def cands(monkeypatch):
    monkeypatch.delenv("ETF_FUND_DB", raising=False)
    monkeypatch.delenv("STOCK_DASHBOARD_ROOT", raising=False)
    return _load_candidates()


def test_no_empty_or_relative_entries(cands):
    """空串 / 相对路径不得入链（CWD 是仓根时会误命中）。"""
    got = cands()
    assert got, "候选链不应为空"
    assert all(got), "候选链里不能有空串"
    assert all(os.path.isabs(p) for p in got), "候选链里不能有相对路径：%r" % (got,)


def test_env_first_and_sd_root_second(monkeypatch):
    monkeypatch.setenv("ETF_FUND_DB", "/tmp/explicit.db")
    monkeypatch.setenv("STOCK_DASHBOARD_ROOT", "/srv/sd")
    got = _load_candidates()()
    assert got[0] == "/tmp/explicit.db"
    assert got[1] == os.path.join("/srv/sd", REL)


def test_home_tier_before_deploy_dir(cands):
    """~/stock-dashboard 一档必须在 /root/work/... 之前（与 precious-task env.sh 同口径）。"""
    got = cands()
    home = os.path.expanduser(os.path.join("~", "stock-dashboard", REL))
    assert home in got
    legacy = os.path.join("/root/work/stock-dashboard", REL)
    assert got[-1] == legacy
    assert got.index(home) < got.index(legacy)


def test_unset_sd_root_yields_no_relative_path(cands):
    """STOCK_DASHBOARD_ROOT 未设时，链上不应出现 "case/..." 这种相对路径。"""
    got = cands()
    assert REL not in got
    assert all(os.path.dirname(p) != "" for p in got)