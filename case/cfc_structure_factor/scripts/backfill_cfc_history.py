#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CFC 历史库批量回补脚本 v3
=====================
回补 2026-08-21 ~ 2026-10-21 的 CFC 结构因子到 historical_factors.json。

策略：
- 使用 data_hub 的 get_stock_daily_batch（内置12并发逐只K线回退）
- 每个池只获取一次全量行情，逐日切片计算因子
- 强制跳过 Tushare 避免IP限制无效等待
- 幂等 / 原子写 / 坏文件自愈 / 可恢复

用法：
  python3 backfill_cfc_history.py                    # 回补全部
  python3 backfill_cfc_history.py --pools 沪深300    # 指定池
  python3 backfill_cfc_history.py --dry-run          # 只检查
"""

import sys
import os
import json
import time
import tempfile
import shutil
import warnings
import logging
import numpy as np
import pandas as pd
from datetime import datetime, timedelta

warnings.filterwarnings('ignore')

# ============ 路径配置 ============
CFC_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, CFC_DIR)

# DataHub 根统一走 case/_lib/hub_root.py（不再写死旧沙箱的脚本目录）
_LIB_DIR = os.path.join(os.path.dirname(os.path.dirname(CFC_DIR)), '_lib')
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)
from hub_root import ensure_hub_on_path
ensure_hub_on_path(__file__)

# 强制跳过 Tushare（避免IP限制时无效等待，直接走web逐只K线并发模式）
import data_hub.tushare_config as _ts_cfg
_ts_cfg._pro_mode = 'dead'
_ts_cfg._pro_probed = True
print("ℹ️  Tushare: dead mode (跳过IP限制等待)")

# ============ 导入模块 ============
from data_hub import get_stock_daily_batch
from cfc_calculator_v2 import (
    get_trade_dates,
    get_index_components,
    get_top2000_stocks,
    calculate_daily_weighted_stats,
    calculate_cfc,
    calculate_cfc_raw,
    calculate_up50,
    calculate_top5z,
)
from cdi_calculator import calculate_cdi_from_df
from cfc_calculator_v2 import factors_path, load_historical_data as _load_factors_history

# ============ 配置 ============
HISTORY_FILE = factors_path()
START_DATE = '20260821'
END_DATE = '20261021'
LOOKBACK = 150

POOL_CONFIGS = [
    ("沪深300",   "000300.SH"),
    ("中证500",   "000905.SH"),
    ("中证1000",  "000852.SH"),
    ("创业板",    "399006.SZ"),
    ("科创板",    "000688.SH"),
    ("全市场前2000", None),
]


def load_history():
    """加载历史数据（坏文件自愈）"""
    if not os.path.exists(HISTORY_FILE):
        return _load_factors_history()   # 只读运行态（默认不播种；需一次性比对时设 CFC_ALLOW_SEED_BOOTSTRAP=1）
    try:
        with open(HISTORY_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (json.JSONDecodeError, IOError) as e:
        backup = HISTORY_FILE + f'.bak_corrupt_{datetime.now().strftime("%Y%m%d_%H%M%S")}'
        print(f"  ⚠️ 历史文件损坏: {e}，备份到 {backup}")
        shutil.copy2(HISTORY_FILE, backup)
    return {}


def save_history(data):
    """原子写入"""
    dir_name = os.path.dirname(HISTORY_FILE)
    os.makedirs(dir_name, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=dir_name, suffix='.json.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        shutil.move(tmp_path, HISTORY_FILE)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _isnan(v):
    try:
        return np.isnan(v)
    except (TypeError, ValueError):
        return v is None


def _to_float(v):
    if v is None:
        return None
    try:
        if isinstance(v, (np.floating, np.integer)):
            return float(v)
    except (ImportError, TypeError):
        pass
    return v


def compute_factors_from_df(df, trade_dates, target_date):
    """从已获取的 DataFrame 计算单日全部因子"""
    if df.empty:
        return {}
    if target_date not in df['trade_date'].values:
        return {}

    current_skew, current_kurt = calculate_daily_weighted_stats(df, target_date)
    if _isnan(current_skew) or _isnan(current_kurt):
        return {}

    cfc, cfc_ratio = calculate_cfc(current_skew, current_kurt)
    cfc_raw = calculate_cfc_raw(current_skew, current_kurt)
    up50 = calculate_up50(df, target_date, trade_dates)
    top5z = calculate_top5z(df, target_date)
    cdi, _ = calculate_cdi_from_df(df, target_date, n_clusters=30, condition='A')

    return {
        'cfc': _to_float(cfc),
        'cfc_ratio': _to_float(cfc_ratio),
        'cfc_raw': _to_float(cfc_raw),
        'up50': _to_float(up50),
        'top5z': _to_float(top5z),
        'cdi': _to_float(cdi),
        'weighted_skew': _to_float(current_skew),
        'weighted_kurt': _to_float(current_kurt),
    }


def main():
    import argparse
    parser = argparse.ArgumentParser(description='CFC历史库批量回补 v3')
    parser.add_argument('--dry-run', action='store_true', help='只检查不计算')
    parser.add_argument('--pools', nargs='*', help='只回补指定池')
    args = parser.parse_args()

    print("=" * 60)
    print(f"CFC 历史库批量回补 v3: {START_DATE} ~ {END_DATE}")
    print("=" * 60)

    # 1. 加载历史库
    history = load_history()
    print(f"历史库已加载，包含 {len(history)} 个池")

    # 2. 获取交易日
    trade_dates = get_trade_dates(320)
    target_dates = [d for d in trade_dates if START_DATE <= d <= END_DATE]
    print(f"目标交易日: {len(target_dates)} 天 ({target_dates[0]} ~ {target_dates[-1]})")

    # 3. 确定要处理的池
    pools_to_process = POOL_CONFIGS
    if args.pools:
        pools_to_process = [(n, c) for n, c in POOL_CONFIGS if n in args.pools]

    # 4. 筛选缺失日期
    missing_dates = []
    for d in target_dates:
        all_present = all(
            pool_name in history and d in history[pool_name]
            for pool_name, _ in pools_to_process
        )
        if not all_present:
            missing_dates.append(d)

    if not missing_dates:
        print("✅ 所有日期数据已完整，无需回补")
        return

    print(f"需要回补: {len(missing_dates)} 天")

    if args.dry_run:
        for d in missing_dates[:5]:
            missing_pools = [n for n, _ in pools_to_process if d not in history.get(n, {})]
            print(f"  {d}: 缺 {','.join(missing_pools)}")
        if len(missing_dates) > 5:
            print(f"  ... 还有 {len(missing_dates) - 5} 天")
        return

    # 5. 全量数据获取范围
    earliest_dt = datetime.strptime(missing_dates[0], '%Y%m%d')
    latest_dt = datetime.strptime(missing_dates[-1], '%Y%m%d')
    fetch_start = (earliest_dt - timedelta(days=LOOKBACK)).strftime('%Y%m%d')
    fetch_end = latest_dt.strftime('%Y%m%d')
    print(f"数据获取范围: {fetch_start} ~ {fetch_end}")

    # 6. 逐池处理
    stats = {'success': 0, 'fail': 0}
    total_start = time.time()

    for pool_idx, (pool_name, index_code) in enumerate(pools_to_process):
        print(f"\n{'='*60}")
        print(f"[{pool_idx+1}/{len(pools_to_process)}] {pool_name}")
        print(f"{'='*60}")

        if pool_name not in history:
            history[pool_name] = {}

        pool_missing = [d for d in missing_dates if d not in history.get(pool_name, {})]
        if not pool_missing:
            print(f"  ✅ 数据已完整，跳过")
            continue

        print(f"  需回补 {len(pool_missing)} 天")

        # 获取成分股
        t0 = time.time()
        if index_code is not None:
            stock_list = get_index_components(index_code)
        else:
            stock_list = get_top2000_stocks(trade_dates)

        if not stock_list:
            print(f"  ❌ 成分股获取失败")
            stats['fail'] += len(pool_missing)
            continue
        print(f"  成分股: {len(stock_list)} 只 ({time.time()-t0:.1f}s)")

        # 使用 data_hub 的批量获取（内置12并发 + 逐只K线回退）
        t0 = time.time()
        print(f"  批量获取行情数据 ({fetch_start} ~ {fetch_end})...")
        print(f"  ⏳ 预计耗时: {len(stock_list)//12 * 2}~{len(stock_list)//12 * 5} 分钟...")
        df = get_stock_daily_batch(stock_list, fetch_start, fetch_end)
        fetch_time = time.time() - t0

        if df is None or df.empty:
            print(f"  ❌ 行情数据为空 ({fetch_time:.0f}s)")
            stats['fail'] += len(pool_missing)
            continue

        df['trade_date'] = df['trade_date'].astype(str)
        n_stocks = df['ts_code'].nunique() if 'ts_code' in df.columns else 0
        print(f"  ✅ 行情: {len(df)} 条, {n_stocks} 只股票 ({fetch_time:.0f}s)")

        # 逐日计算
        for day_idx, target_date in enumerate(pool_missing):
            t1 = time.time()
            factors = compute_factors_from_df(df, trade_dates, target_date)
            calc_time = time.time() - t1

            if factors:
                history[pool_name][target_date] = factors
                stats['success'] += 1
                cfc_val = factors.get('cfc', 0)
                print(f"  [{day_idx+1}/{len(pool_missing)}] ✅ {target_date} CFC={cfc_val:.4f} ({calc_time:.1f}s)")
            else:
                stats['fail'] += 1
                print(f"  [{day_idx+1}/{len(pool_missing)}] ❌ {target_date} 失败 ({calc_time:.1f}s)")

            save_history(history)

        elapsed_total = time.time() - total_start
        print(f"  📦 {pool_name} 完成 (累计 {elapsed_total:.0f}s)")

    # 7. 汇总
    total_time = time.time() - total_start
    print(f"\n{'='*60}")
    print(f"回补完成！成功: {stats['success']}, 失败: {stats['fail']}, 耗时: {total_time:.0f}s")
    print(f"{'='*60}")

    # 8. 校验
    history = load_history()
    print("\n抽样校验:")
    sample_dates = [missing_dates[0]]
    if len(missing_dates) > 1:
        sample_dates.append(missing_dates[len(missing_dates)//2])
    if len(missing_dates) > 2:
        sample_dates.append(missing_dates[-1])

    for d in sample_dates:
        print(f"\n  {d}:")
        for pool_name, _ in pools_to_process:
            if d in history.get(pool_name, {}):
                f = history[pool_name][d]
                cfc = f.get('cfc', 'N/A')
                raw = f.get('cfc_raw', 'N/A')
                cfc_s = f"{cfc:.4f}" if isinstance(cfc, (int, float)) else str(cfc)
                raw_s = f"{raw:.4f}" if isinstance(raw, (int, float)) else str(raw)
                print(f"    {pool_name}: CFC={cfc_s}, raw={raw_s}")
            else:
                print(f"    {pool_name}: ❌ 缺失")

    print(f"\n历史库最终状态:")
    for pool_name, _ in POOL_CONFIGS:
        dates = sorted(history.get(pool_name, {}).keys())
        gap_dates = [d for d in dates if START_DATE <= d <= END_DATE]
        print(f"  {pool_name}: {len(dates)}条, 8/21~10/21覆盖{len(gap_dates)}天")


if __name__ == '__main__':
    main()
