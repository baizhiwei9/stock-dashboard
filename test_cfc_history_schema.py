#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CFC 因子历史快照（state/historical_factors.seed.json）的结构与口径守卫。

背景
────
seed 是从旧云盘原样搬来的快照，跨过 v2.4 / v2.5 多个版本，因此有三类遗留：
  · 4 行 cfc 超过缩尾上限 2.1（20260416/17、20260421，早期未做缩尾）
  · 3 行 up50 为 NaN（20260514，当日行情缺列）
  · 中证500 历史起点晚于其他池（20260821）

本用例**不改写 seed**（历史原值保留可追溯），守两件事：
  1. 结构不退化：池名、日期格式、字段集合、日期无重复、末日不早于迁移快照日；
  2. 口径不扩散：除显式白名单外不得再出现越界 cfc / NaN up50，并验证
     `_normalize_history()` 读取时按现行缩尾钳位、幂等、且不改动磁盘上的 seed。
"""
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SEED = os.path.join(HERE, "case", "cfc_structure_factor", "state",
                    "historical_factors.seed.json")
SCRIPTS = os.path.join(HERE, "case", "cfc_structure_factor", "scripts")

#: 现行缩尾口径下 CFC 的理论区间（kurt∈[-2,3]、skew∈[-1.5,1.5]）
CFC_LO, CFC_HI = -1.7, 2.1
#: 迁移快照日：seed 的末日不应早于它
SNAPSHOT_LAST = "20261127"

POOLS = {"沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"}
FIELDS = {"cfc", "cfc_ratio", "cfc_raw", "up50", "top5z", "cdi",
          "weighted_skew", "weighted_kurt"}

#: 已知的越界行（早期未缩尾，读取时由 _normalize_history 钳位）
ALLOW_CFC_OVER = {
    ("沪深300", "20260417"),
    ("沪深300", "20260421"),
    ("科创板", "20260416"),
    ("科创板", "20260417"),
}
#: 已知的 up50 缺失行（当日行情缺列；保留 NaN，不编造）
ALLOW_UP50_NAN = {
    ("中证1000", "20260514"),
    ("科创板", "20260514"),
    ("全市场前2000", "20260514"),
}


def _seed():
    with open(SEED, encoding="utf-8") as f:
        return json.load(f)


def test_seed_structure():
    """池名 / 日期格式 / 字段集合 / 末日，不允许结构退化。"""
    d = _seed()
    assert set(d) == POOLS, f"池名与预期不一致: {set(d) ^ POOLS}"
    for pool, days in d.items():
        assert isinstance(days, dict) and days, f"{pool} 为空"
        for date, row in days.items():
            assert len(date) == 8 and date.isdigit(), f"{pool} 日期格式异常: {date}"
            assert isinstance(row, dict), f"{pool}/{date} 不是对象"
            extra = set(row) - FIELDS
            assert not extra, f"{pool}/{date} 出现未知字段: {extra}"
        last = max(days)
        assert last >= SNAPSHOT_LAST, f"{pool} 末日 {last} 早于迁移快照日 {SNAPSHOT_LAST}"


def test_cfc_within_clip_except_allowlist():
    """越界 cfc 只允许白名单内存在；白名单之外一条都不许有。"""
    d = _seed()
    over = {}
    for pool, days in d.items():
        for date, row in days.items():
            c = row.get("cfc")
            if isinstance(c, (int, float)) and c == c and c > CFC_HI + 1e-9:
                over[(pool, date)] = c
            assert not (isinstance(c, (int, float)) and c == c and c < CFC_LO - 1e-9), \
                f"{pool}/{date} cfc 低于下限: {c}"
    assert set(over) == ALLOW_CFC_OVER, f"越界行与白名单不一致: {set(over) ^ ALLOW_CFC_OVER}"
    for key, v in over.items():
        # 白名单内也应落在合理量级（2.1 < cfc <= 3.0），否则说明数据算坏了
        assert CFC_HI < v <= 3.0, f"{key} cfc 越界幅度异常: {v}"


def test_up50_nan_only_allowlist():
    """up50 为 NaN 的行只能是已知的 20260514 三条。"""
    d = _seed()
    nan = set()
    for pool, days in d.items():
        for date, row in days.items():
            u = row.get("up50")
            if isinstance(u, float) and u != u:
                nan.add((pool, date))
            elif isinstance(u, (int, float)):
                assert -1e-9 <= u <= 1 + 1e-9, f"{pool}/{date} up50 越界: {u}"
    assert nan == ALLOW_UP50_NAN, f"up50 NaN 行与白名单不一致: {nan ^ ALLOW_UP50_NAN}"


def test_normalize_history_clips_idempotent_and_keeps_seed():
    """读取时钳位：越界 4 条被修正、可重复调用、磁盘 seed 不被改写。"""
    pytest.importorskip("data_hub")
    for path in (SCRIPTS, os.path.join(HERE, "case", "_lib")):
        if path not in sys.path:
            sys.path.insert(0, path)
    try:
        import cfc_calculator_v2 as calc
    except Exception as exc:                      # 依赖缺失时不误判为失败
        pytest.skip(f"cfc 模块依赖不可用: {exc}")

    seed = _seed()
    history = json.loads(json.dumps(seed))        # 深拷贝，模拟 load 出来的对象
    fixed = calc._normalize_history(history)
    assert fixed == len(ALLOW_CFC_OVER), f"钳位条数应为 {len(ALLOW_CFC_OVER)}，实际 {fixed}"

    for (pool, date) in ALLOW_CFC_OVER:
        assert history[pool][date]["cfc"] == pytest.approx(CFC_HI, abs=1e-9)

    # 幂等：第二次调用不应再有任何改动
    assert calc._normalize_history(history) == 0

    # 磁盘上的 seed 保持原样（历史原值可追溯）
    assert _seed() == seed
    for (pool, date), v in [(k, seed[k[0]][k[1]]["cfc"]) for k in ALLOW_CFC_OVER]:
        assert v > CFC_HI, "seed 不应被改写"