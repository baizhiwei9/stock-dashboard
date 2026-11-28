#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
两融风险与机会监控引擎（库模式）
=================================
纯 Python 零 LLM，被 risk_forecast_daily.py 导入调用，不独立推送。
所有数据统一走 data_hub 公共接口，禁止直连 Tushare/AKShare。

公共入口：
    from margin_risk_monitor import compute_margin_signals
    signals = compute_margin_signals(trade_date='20261022')

signals dict 包含全部 8 个模块的结果：
  risk_level / advice / signal_227 / stress_stocks / rebound_candidates /
  acceleration / accel_triggered / margin_circ_ratio / rzye_chg /
  consecutive_decline_days / total_circ_mv_yi / data_warnings

数据来源（全部通过 data_hub）：
  - 全市场两融汇总 → data_hub.margin_db
  - 个股两融明细   → data_hub.margin_detail_db
  - 流通市值/收盘价 → data_hub.margin_detail_db
  - 指数日线       → data_hub (get_index_daily)
  - 股票列表       → data_hub.margin_detail_db
"""

import os
import sys
import time
from datetime import datetime, timedelta

import pandas as pd

# ===================== 路径 =====================
# 本模块被 risk_forecast_daily.py 导入，不独立运行。DataHub 根统一走
# case/_lib/hub_root.py（与 datahub_path.py 同一口径），代码里不再写死云盘路径。
# _lib 找不到时（例如被拷贝到临时目录）不致命：调用方通常已把 data_hub 加入
# sys.path，各取数函数内部都是延迟 import。
def _bootstrap_hub_lib(_start=__file__):
    """向上找 _lib/hub_root.py 并挂进 sys.path，返回目录或空串。"""
    _d = os.path.dirname(os.path.abspath(_start))
    for _ in range(8):
        _lib = os.path.join(_d, "_lib")
        if os.path.isfile(os.path.join(_lib, "hub_root.py")):
            if _lib not in sys.path:
                sys.path.insert(0, _lib)
            return _lib
        _parent = os.path.dirname(_d)
        if _parent == _d:
            break
        _d = _parent
    return ""

_LIB_DIR = _bootstrap_hub_lib()
try:
    from hub_root import ensure_hub_on_path as _ensure_hub_on_path
    _ensure_hub_on_path(__file__)
except Exception as _e:                                     # noqa: BLE001
    print(f"⚠️ hub_root 未加载（data_hub 由调用方加入 sys.path）: {_e}")

# ===================== 常量 =====================
RISK_THRESHOLDS = {
    'high_margin_ratio': 0.08,       # 个股融资余额/流通市值 > 8% → 高杠杆
    'leverage_exit_prev': 0.09,      # 融资买入/成交额 之前 > 9%
    'leverage_exit_cur': 0.06,       # 融资买入/成交额 当前 < 6% → 杠杆撤退
    'margin_ratio_weak': 0.022,      # 融资/流通市值 弱势中枢 2.2%
    'oversold_price_drop': -0.30,    # 股价距高点跌幅 > 30%
    'oversold_margin_drop': -0.20,   # 融资余额距高点回落 > 20%
    'accel_threshold': -0.003,       # 227%等效信号: 3日加速度 < -0.3%
    'consecutive_decline': -0.003,   # 连续日环比 < -0.3%
}

MARGIN_DETAIL_DATES = 6  # 拉取个股两融明细的天数


# ===================== 工具函数 =====================
def _get_trade_dates_ago(margin_df, n):
    """从全市场两融 DataFrame 获取 n 个交易日前的日期字符串。"""
    if margin_df is None or margin_df.empty:
        return None
    dates = sorted(margin_df['trade_date'].unique())
    if n >= len(dates):
        return dates[0]
    return dates[-(n + 1)]


def _f(val, default=None):
    """安全转 float。"""
    if val is None:
        return default
    try:
        v = float(val)
        return default if (v != v) else v  # NaN → default
    except (TypeError, ValueError):
        return default


def _safe_pct(cur, prev):
    if cur is None or prev is None or prev == 0:
        return None
    return (cur - prev) / abs(prev)


def _arrow(val, threshold=0):
    if val is None:
        return "→"
    return "↑" if val > threshold else ("↓" if val < -threshold else "→")


# ===================== 数据获取（全部走 data_hub） =====================
def _sync_and_query_margin(trade_date=None):
    """同步并查询全市场两融历史。
    
    如果指定了 trade_date，则确保同步覆盖该日期的数据（向前回溯足够远）。
    否则默认取最近90个自然日。
    """
    from data_hub.margin_db import sync_margin_history, query_margin
    if trade_date:
        # 计算从 trade_date 到今天的自然日差，确保同步覆盖
        try:
            td_dt = datetime.strptime(str(trade_date).replace('-', '')[:8], '%Y%m%d')
            days_back = (datetime.now() - td_dt).days + 90
            sync_margin_history(lookback_days=min(days_back, 3650))  # 最多10年
        except Exception:
            sync_margin_history(lookback_days=90)
    else:
        sync_margin_history(lookback_days=90)
    # 查询全部可用数据（不限制），由调用方过滤
    df = query_margin()
    if df is not None and not df.empty:
        df = df.sort_values('trade_date').reset_index(drop=True)
    return df


def _fetch_margin_detail_via_datahub(trade_date):
    """通过 data_hub 获取某日个股两融明细。"""
    from data_hub.margin_detail_db import get_margin_detail
    return get_margin_detail(trade_date)


def _fetch_daily_basic_via_datahub(trade_date):
    """通过 data_hub 获取某日全市场 daily_basic。"""
    from data_hub.margin_detail_db import get_daily_basic
    return get_daily_basic(trade_date)


def _fetch_stock_list_via_datahub():
    """通过 data_hub 获取 A 股股票列表。"""
    from data_hub.margin_detail_db import get_stock_list
    return get_stock_list()


def _fetch_total_circ_mv_via_datahub(trade_date):
    """通过 data_hub 获取全市场流通市值（元）。"""
    from data_hub.margin_detail_db import get_total_circ_mv
    return get_total_circ_mv(trade_date)


def _fetch_index_daily_via_datahub(ts_code, start_date, end_date):
    """通过 data_hub 获取指数日线。"""
    from data_hub import get_data
    return get_data('index_daily', ts_code=ts_code, start_date=start_date, end_date=end_date)


def _fetch_stock_daily_via_datahub(ts_code, days=60):
    """通过 data_hub 获取个股日线（用于超跌扫描）。"""
    from data_hub import get_data
    end = datetime.now().strftime('%Y%m%d')
    start = (datetime.now() - timedelta(days=days * 2)).strftime('%Y%m%d')
    return get_data('stock_daily', ts_code=ts_code, start_date=start, end_date=end)


def _fetch_total_turnover_via_datahub(trade_date):
    """通过 data_hub 获取某日两市总成交额（元）。
    
    使用 stock_daily trade_date 模式一次拉全市场，sum(amount)。
    Tushare 的 amount 单位是千元，需 ×1000 转为元。
    """
    from data_hub import get_data
    df = get_data('stock_daily', trade_date=str(trade_date))
    if df is None or df.empty or 'amount' not in df.columns:
        return None
    total = float(df['amount'].dropna().sum())
    # Tushare amount 单位：千元 → 元
    total_yuan = total * 1000.0
    return total_yuan if total_yuan > 0 else None


_KLINE_FALLBACK_LIMIT = 20  # 批量缺口逐只补拉的硬上限，避免再次拖垮日终任务


def _high_prices_from_panel(panel):
    """把 fetch_stock_panel 的长表聚合成 {ts_code: {high_60d, bar_count}}。"""
    result = {}
    if panel is None or getattr(panel, 'empty', True):
        return result
    if 'ts_code' not in panel.columns or 'high' not in panel.columns:
        return result
    for code, g in panel.groupby('ts_code'):
        highs = g['high'].dropna()
        if highs.empty:
            continue
        result[code] = {
            'high_60d': float(highs.max()),
            'bar_count': int(len(highs)),
        }
    return result


def _fetch_high_prices_batch(ts_codes, trade_date='', lookback_days=120):
    """批量获取多只股票的近期最高价（区间最高 + K线根数）。

    2026-11-28 改造：原实现最多对 80 只候选逐只调
    ``get_data('stock_daily', ts_code=...)``，首源失败重试导致单只 11~17s，
    合计 30 分钟以上，是 20:50 日终任务被 health_run 1200s 超时杀掉的主因。
    改为一次 ``get_stock_daily_batch``（四源并行，80 只 × 120 天约 40~80s），
    仅对批量结果里缺失的代码做有限次逐只补拉。

    Args:
        ts_codes: 候选股票代码
        trade_date: 分析日 YYYYMMDD；为空时用当天（历史回补必须传，否则会取到未来数据）
        lookback_days: 回看自然日数（沿用原实现：60 交易日 ≈ 120 自然日）

    Returns:
        dict: {ts_code: {'high_60d': float, 'bar_count': int}}
    """
    from data_hub import get_data, get_stock_daily_batch

    codes = [c for c in (ts_codes or []) if c]
    if not codes:
        return {}

    td = str(trade_date or '').strip()
    try:
        end_dt = datetime.strptime(td, '%Y%m%d') if len(td) == 8 and td.isdigit() else datetime.now()
    except ValueError:
        end_dt = datetime.now()
    start = (end_dt - timedelta(days=lookback_days)).strftime('%Y%m%d')
    end = end_dt.strftime('%Y%m%d')

    result = {}
    try:
        panel = get_stock_daily_batch(codes, start, end, mode='auto')
        result = _high_prices_from_panel(panel)
        print(f"    批量K线: {len(result)}/{len(codes)} 只（{start}~{end}）")
    except Exception as e:                                  # noqa: BLE001
        print(f"    ⚠️ 批量K线获取失败，改走逐只兜底: {e}")

    missing = [c for c in codes if c not in result]
    if missing:
        print(f"    逐只补拉缺口: {len(missing[: _KLINE_FALLBACK_LIMIT])} 只（共缺 {len(missing)}）")
    for ts_code in missing[:_KLINE_FALLBACK_LIMIT]:
        try:
            sdf = get_data('stock_daily', ts_code=ts_code, start_date=start, end_date=end)
            if sdf is not None and not sdf.empty and 'high' in sdf.columns:
                result[ts_code] = {
                    'high_60d': float(sdf['high'].max()),
                    'bar_count': len(sdf),
                }
        except Exception:                                   # noqa: BLE001
            pass
    return result


# ===================== 信号计算 =====================
def _compute_all_signals(
    margin_hist_df,
    md_today,
    md_prev_list,
    db_today,
    stock_list_df,
    index_df,
    total_circ_mv_yuan,
    total_turnover_yuan=None,
    circ_mv_history=None,
    trade_date=None,
):
    """计算所有风险 + 机会信号。返回 dict。"""
    T = RISK_THRESHOLDS
    sig = {}
    sig['data_warnings'] = []

    # 最新交易日
    sig['trade_date'] = margin_hist_df['trade_date'].iloc[-1]

    # 当前 / 前日数据
    cur = margin_hist_df.iloc[-1]
    prev1 = margin_hist_df.iloc[-2] if len(margin_hist_df) >= 2 else None

    rzye = _f(cur['rzye'])
    rqye = _f(cur['rqye'])
    rzrqye = _f(cur['rzrqye'])
    rzmre = _f(cur['rzmre'])

    # 流通市值
    sig['total_circ_mv_yi'] = round(total_circ_mv_yuan / 1e8, 2) if total_circ_mv_yuan else None

    # ---------- 信号 1: 融资余额滚动变化率 + 加速 ----------
    chg = {}
    for n in (1, 5, 10, 20):
        d_str = _get_trade_dates_ago(margin_hist_df, n)
        if d_str:
            row = margin_hist_df[margin_hist_df['trade_date'] == d_str]
            if not row.empty:
                base = _f(row.iloc[0]['rzye'])
                if base and rzye:
                    chg[n] = (rzye - base) / base
    sig['rzye_chg'] = chg

    # 连续日环比 < -0.3%
    consec = 0
    for i in range(len(margin_hist_df) - 1, max(len(margin_hist_df) - 11, 0), -1):
        c = _f(margin_hist_df.iloc[i]['rzye'])
        p = _f(margin_hist_df.iloc[i - 1]['rzye'])
        if c and p and (c - p) / p < T['consecutive_decline']:
            consec += 1
        else:
            break
    sig['consecutive_decline_days'] = consec

    # 加速度 = 近5日变化率 − 前5日变化率
    d10_str = _get_trade_dates_ago(margin_hist_df, 10)
    d5_str = _get_trade_dates_ago(margin_hist_df, 5)
    accel = None
    if d10_str and d5_str:
        r10_row = margin_hist_df[margin_hist_df['trade_date'] == d10_str]
        r5_row = margin_hist_df[margin_hist_df['trade_date'] == d5_str]
        r10 = _f(r10_row.iloc[0]['rzye']) if not r10_row.empty else None
        r5 = _f(r5_row.iloc[0]['rzye']) if not r5_row.empty else None
        if r10 and r5 and rzye:
            accel = (rzye - r5) / r5 - (r5 - r10) / r10
    sig['acceleration'] = accel
    sig['accel_triggered'] = bool(
        accel is not None and accel < T['accel_threshold']
    )

    # ---------- 信号 2: 融资余额/流通市值比例 ----------
    if total_circ_mv_yuan and rzye:
        ratio = rzye / total_circ_mv_yuan
        sig['margin_circ_ratio'] = round(ratio * 100, 3)

        # 【修复】用每个历史日期自己的流通市值作分母，而非当天常量
        hist_ratios = []
        if circ_mv_history:
            for _, row in margin_hist_df.iterrows():
                d = str(row['trade_date']).replace('-', '')[:8]
                rzye_val = _f(row['rzye'])
                mv = circ_mv_history.get(d)
                if rzye_val and mv and mv > 0:
                    hist_ratios.append(rzye_val / mv * 100)
        else:
            # 兜底：无历史流通市值时，仅用当天值（旧逻辑，分位无意义）
            sig['data_warnings'].append('⚠️ 流通市值历史数据不足，历史分位使用当天值近似')
            for _, row in margin_hist_df.iterrows():
                rzye_val = _f(row['rzye'])
                if rzye_val:
                    hist_ratios.append(rzye_val / total_circ_mv_yuan * 100)

        hist_ratios = [r for r in hist_ratios if r is not None]
        if hist_ratios:
            sig['ratio_trend'] = '↑' if ratio * 100 > hist_ratios[-1] else '↓'
            sig['ratio_percentile'] = round(
                sum(1 for r in hist_ratios if r <= ratio * 100) / len(hist_ratios) * 100, 1
            )
            sig['ratio_hist_count'] = len(hist_ratios)
        else:
            sig['ratio_trend'] = '→'
    else:
        sig['data_warnings'].append('⚠️ 流通市值数据缺失，融资/流通市值比例未计算')

    # ---------- 信号 3: 高杠杆个股强平连锁风险 ----------
    stress_list = []
    name_map = {}
    if stock_list_df is not None and not stock_list_df.empty:
        name_map = dict(zip(stock_list_df['ts_code'], stock_list_df['name']))
    
    if md_today is not None and not md_today.empty and db_today is not None and not db_today.empty:
        m = md_today.merge(
            db_today[['ts_code', 'close', 'circ_mv']].dropna(),
            on='ts_code', how='inner',
        )
        m['circ_mv_yuan'] = m['circ_mv'] * 1e4
        m['ratio'] = m['rzye'] / m['circ_mv_yuan']
        high = m[m['ratio'] > T['high_margin_ratio']].copy()

        if not high.empty and len(md_prev_list) > 0:
            prev = md_prev_list[0]
            prev_cols = ['ts_code', 'rzche'] if 'rzche' in prev.columns else ['ts_code']
            if 'rzche' in prev.columns:
                prev = prev[prev_cols].rename(columns={'rzche': 'prev_rzche'})
                high = high.merge(prev, on='ts_code', how='left')
                high['repay_accel'] = high['rzche'].fillna(0) - high['prev_rzche'].fillna(0)

        for _, s in high.sort_values('ratio', ascending=False).head(10).iterrows():
            stress_list.append({
                'ts_code': s['ts_code'],
                'name': name_map.get(s['ts_code'], s['ts_code'].split('.')[0]),
                'rzye': s['rzye'],
                'ratio_pct': round(s['ratio'] * 100, 2),
                'rzche': _f(s.get('rzche')),
                'repay_accel': _f(s.get('repay_accel')),
                'close': _f(s.get('close')),
            })
    elif md_today is None or (md_today is not None and md_today.empty):
        sig['data_warnings'].append('⚠️ 个股两融明细数据缺失，高杠杆扫描未执行')

    sig['stress_stocks'] = stress_list

    # 强平风险判定
    has_accel_repay = False
    if stress_list:
        accels = [s['repay_accel'] for s in stress_list if s['repay_accel'] is not None]
        if accels and sum(1 for a in accels if a > 0) > len(accels) * 0.5:
            has_accel_repay = True
    sig['chain_risk'] = has_accel_repay

    # ---------- 信号 4: 杠杆资金撤退 ----------
    # 【修正】口径：融资买入额 / 两市成交额（非流通市值）
    if rzmre and total_turnover_yuan and total_turnover_yuan > 0:
        vol_ratio = rzmre / total_turnover_yuan
        sig['rz_buy_ratio'] = round(vol_ratio * 100, 3)
        sig['total_turnover_yi'] = round(total_turnover_yuan / 1e8, 0)  # 亿元
        if prev1 is not None:
            prev_rzmre = _f(prev1['rzmre'])
            if prev_rzmre and total_turnover_yuan > 0:
                prev_vol = prev_rzmre / total_turnover_yuan
                sig['rz_buy_prev'] = round(prev_vol * 100, 3)
                sig['leverage_exit'] = (
                    prev_vol > T['leverage_exit_prev'] and vol_ratio < T['leverage_exit_cur']
                )
            else:
                sig['leverage_exit'] = False
        else:
            sig['leverage_exit'] = False
    else:
        sig['data_warnings'].append('⚠️ 两市成交额数据缺失，融资买入/成交额未计算')

    # ========== 机会信号 ==========

    # ---------- 信号 5: 融资出清接近尾声 ----------
    sig['near_clearing'] = False
    sig['net_repay_narrowing_days'] = 0
    if sig.get('margin_circ_ratio') is not None and sig['margin_circ_ratio'] < T['margin_ratio_weak'] * 100:
        net_repays = []
        for i in range(len(margin_hist_df) - 1, max(len(margin_hist_df) - 5, 0), -1):
            c = _f(margin_hist_df.iloc[i]['rzye'])
            p = _f(margin_hist_df.iloc[i - 1]['rzye'])
            if c and p:
                net_repays.append(p - c)
        if len(net_repays) >= 3:
            if all(nr > 0 for nr in net_repays[:3]):
                if net_repays[0] < net_repays[1] < net_repays[2]:
                    sig['near_clearing'] = True
                    sig['net_repay_narrowing_days'] = 3

    # ---------- 信号 6: 超跌反弹候选池 ----------
    rebound = []
    if md_today is not None and not md_today.empty and len(md_prev_list) >= 3 and db_today is not None:
        today = md_today.copy()
        today = today.merge(
            db_today[['ts_code', 'close']].dropna(),
            on='ts_code', how='left',
        )
        today = today[today['rzye'] > 0]

        # 【修正】过滤北交所新股（上市时间短，K线不足，假跌幅）
        # 只保留沪深 A 股（.SH / .SZ）
        today = today[today['ts_code'].str.endswith(('.SH', '.SZ'))].copy()

        # 【修正】过滤融资余额过小的股票（< 1000万元 = 假信号）
        today = today[today['rzye'] >= 1e7].copy()

        # 个股融资余额历史高点 & 降幅
        peak_map = {}
        for md in md_prev_list:
            for _, r in md.iterrows():
                code = r['ts_code']
                bal = _f(r['rzye'])
                if bal and bal > 0:
                    peak_map[code] = max(peak_map.get(code, 0), bal)

        today['margin_peak'] = today['ts_code'].map(peak_map)
        today['margin_drop'] = (today['rzye'] - today['margin_peak']) / today['margin_peak']

        # 近 3 日偿还收敛
        if len(md_prev_list) >= 3:
            c1 = md_prev_list[0][['ts_code', 'rzche']].rename(columns={'rzche': 'rc1'}) if 'rzche' in md_prev_list[0].columns else None
            c2 = md_prev_list[1][['ts_code', 'rzche']].rename(columns={'rzche': 'rc2'}) if 'rzche' in md_prev_list[1].columns else None
            c3 = md_prev_list[2][['ts_code', 'rzche']].rename(columns={'rzche': 'rc3'}) if 'rzche' in md_prev_list[2].columns else None
            if c1 is not None:
                today = today.merge(c1, on='ts_code', how='left')
            if c2 is not None:
                today = today.merge(c2, on='ts_code', how='left')
            if c3 is not None:
                today = today.merge(c3, on='ts_code', how='left')
            today['converge'] = (
                (today['rc1'].fillna(0).abs() <= today['rc2'].fillna(0).abs()) &
                (today['rc2'].fillna(0).abs() <= today['rc3'].fillna(0).abs())
            )
        else:
            today['converge'] = True

        # 筛选: 融资降幅 > 20%
        cands = today[
            (today['margin_drop'] < T['oversold_margin_drop']) &
            (today['close'] > 0)
        ].copy()

        if not cands.empty:
            if not name_map:
                name_map = {}
                if stock_list_df is not None and not stock_list_df.empty:
                    name_map = dict(zip(stock_list_df['ts_code'], stock_list_df['name']))

            # 【修正】先收集候选代码，批量获取K线，减少API调用
            cand_codes = cands.sort_values('margin_drop').head(80)['ts_code'].tolist()
            print(f"  超跌候选预筛: {len(cand_codes)} 只待检查K线...")
            
            # 批量获取K线数据（按分析日截断，回补历史时避免取到未来数据）
            kline_data = _fetch_high_prices_batch(cand_codes, trade_date or '')
            
            for _, s in cands.sort_values('margin_drop').head(80).iterrows():
                ts_code = s['ts_code']
                kline_info = kline_data.get(ts_code)
                
                if kline_info is None:
                    continue
                
                # 【修正】过滤K线样本不足的股票（< 40 根 = 上市时间短）
                if kline_info['bar_count'] < 40:
                    print(f"    跳过 {ts_code}: K线仅 {kline_info['bar_count']} 根")
                    continue
                
                high_60d = kline_info['high_60d']
                if high_60d and high_60d > 0:
                    price_drop = (s['close'] - high_60d) / high_60d
                    if price_drop < T['oversold_price_drop']:
                        rebound.append({
                            'ts_code': ts_code,
                            'name': name_map.get(ts_code, ts_code.split('.')[0]),
                            'close': round(s['close'], 2),
                            'high_60d': round(high_60d, 2),
                            'price_drop_pct': round(price_drop * 100, 1),
                            'margin_drop_pct': round(s['margin_drop'] * 100, 1),
                            'rzye_yi': round(s['rzye'] / 1e8, 2),
                        })
                if len(rebound) >= 10:
                    break

        rebound.sort(key=lambda x: x['margin_drop_pct'])
    elif md_today is None or (md_today is not None and md_today.empty):
        sig['data_warnings'].append('⚠️ 个股两融明细缺失，超跌反弹候选池未生成')

    sig['rebound_candidates'] = rebound

    # ---------- 信号 7: 底部确认背离 ----------
    sig['bottom_divergence'] = False
    sig['divergence_type'] = ''
    if index_df is not None and not index_df.empty and len(margin_hist_df) >= 6:
        idx = index_df.sort_values('trade_date')
        ic = float(idx.iloc[-1]['close'])
        ip = float(idx.iloc[-2]['close']) if len(idx) >= 2 else ic
        i5 = float(idx.iloc[-min(6, len(idx))]['close'])

        mc = _f(margin_hist_df.iloc[-1]['rzye'])
        m5 = _f(margin_hist_df.iloc[-min(6, len(margin_hist_df))]['rzye'])
        mp = _f(margin_hist_df.iloc[-2]['rzye']) if len(margin_hist_df) >= 2 else mc

        if mc and m5 and mp:
            if (ic <= ip * 1.001) and (mc >= mp):
                sig['bottom_divergence'] = True
                sig['divergence_type'] = '指数横盘/微跌但融资余额止降'
            elif ic < i5 and mc > m5 * 0.998:
                sig['bottom_divergence'] = True
                sig['divergence_type'] = '指数新低但融资余额不再新低'

    # ---------- 信号 8: 风格切换 ----------
    sig['style_switch'] = False
    if accel is not None and accel > 0 and chg.get(5) is not None and chg[5] > -0.005 and rzye and rzye > 1e12:
        sig['style_switch'] = True

    # ---------- 综合 ----------
    sig['signal_227'] = bool(
        sig.get('accel_triggered') or
        (consec >= 3 and accel is not None and accel < T['accel_threshold'])
    )

    # 风险等级
    risk_score = 0
    if sig.get('accel_triggered'):
        risk_score += 2
    if consec >= 3:
        risk_score += 1
    if sig.get('chain_risk'):
        risk_score += 2
    if sig.get('leverage_exit'):
        risk_score += 1
    if sig.get('near_clearing'):
        risk_score -= 1

    if risk_score >= 4:
        sig['risk_level'] = 'high'
    elif risk_score >= 2:
        sig['risk_level'] = 'medium'
    else:
        sig['risk_level'] = 'low'

    # 操作建议
    if sig['risk_level'] == 'high':
        sig['advice'] = '🔴 防守：降低杠杆仓位，关注强平连锁风险'
    elif sig['risk_level'] == 'medium':
        sig['advice'] = '🟡 观望：融资加速流出中，等待企稳信号'
    elif sig.get('near_clearing') or sig.get('bottom_divergence'):
        sig['advice'] = '🟢 左侧布局：出清接近尾声或出现底部背离'
    elif sig.get('style_switch'):
        sig['advice'] = '🟢 反弹参与：关注微盘股/低杠杆/高换手风格'
    else:
        sig['advice'] = '⚖️ 中性：融资数据平稳，维持现有策略'

    return sig


# ===================== 公共入口 =====================
def compute_margin_signals(trade_date: str = None) -> dict:
    """
    计算全部 8 个两融风险与机会信号。

    Args:
        trade_date: YYYYMMDD 格式，默认使用最新可用交易日

    Returns:
        dict: 包含全部信号的结果字典
    """
    warnings = []
    print("\n========== 两融风险监控（8模块） ==========")

    # ---- 1) 全市场两融汇总 ----
    print("[1/6] 同步全市场两融...")
    margin_hist = _sync_and_query_margin(trade_date)
    if margin_hist is None or margin_hist.empty:
        return {
            'data_warnings': ['⚠️ 全市场两融数据获取失败'],
            'risk_level': 'unknown',
            'advice': '⚪ 数据缺失，无法判断',
            'trade_date': trade_date or '',
        }

    latest_db_date = margin_hist['trade_date'].iloc[-1]
    analyze_date = trade_date if trade_date else latest_db_date
    print(f"  分析日期: {analyze_date}")

    # 截取到分析日期
    margin_hist = margin_hist[margin_hist['trade_date'] <= analyze_date].reset_index(drop=True)
    if margin_hist.empty:
        return {
            'data_warnings': ['⚠️ 全市场两融数据在分析日期前为空'],
            'risk_level': 'unknown',
            'advice': '⚪ 数据缺失',
            'trade_date': analyze_date,
        }

    # ---- 2) 个股两融明细（多日） ----
    print("[2/6] 获取个股两融明细...")
    dates_needed = []
    for i in range(MARGIN_DETAIL_DATES):
        d = _get_trade_dates_ago(margin_hist, i)
        if d:
            dates_needed.append(d)

    md_map = {}
    for d in dates_needed:
        df = _fetch_margin_detail_via_datahub(d)
        if df is not None and not df.empty:
            md_map[d] = df
            print(f"  {d}: {len(df)} 只")
        else:
            print(f"  {d}: 无数据")

    md_today = md_map.get(dates_needed[0]) if dates_needed else None
    md_prevs = [md_map[d] for d in dates_needed[1:] if d in md_map]

    # ---- 3) 流通市值 / 收盘价 ----
    print("[3/6] 获取流通市值...")
    today_str = dates_needed[0] if dates_needed else analyze_date
    db_today = _fetch_daily_basic_via_datahub(today_str)

    total_circ_mv_yuan = 0.0
    if db_today is not None and not db_today.empty:
        a_share = db_today[db_today['ts_code'].str.endswith(('.SH', '.SZ'))]
        total_circ_mv_yuan = float(a_share['circ_mv'].sum()) * 1e4  # 万→元
        print(f"  全市场流通市值: {total_circ_mv_yuan / 1e12:.2f}万亿")
    else:
        warnings.append('⚠️ daily_basic 流通市值数据缺失')
        print("  ⚠️ daily_basic 无数据")

    # ---- 3.5) 流通市值历史（用于分位计算）----
    print("[3.5/6] 加载流通市值历史...")
    circ_mv_history = {}  # dict: YYYYMMDD -> total_circ_mv_yuan
    try:
        from data_hub.margin_detail_db import (
            get_total_circ_mv_history_df,
            ensure_total_circ_mv_for_date,
        )
        # 确保今天的 circ_mv 已入库
        mv_today = ensure_total_circ_mv_for_date(today_str)
        if mv_today:
            circ_mv_history[today_str] = mv_today
            # 如果 db_today 没取到，用历史表的值
            if not total_circ_mv_yuan:
                total_circ_mv_yuan = mv_today

        # 加载全部历史
        hist_df = get_total_circ_mv_history_df()
        if hist_df is not None and not hist_df.empty:
            for _, r in hist_df.iterrows():
                d = str(r['trade_date']).replace('-', '')[:8]
                circ_mv_history[d] = float(r['total_circ_mv'])
            print(f"  流通市值历史: {len(circ_mv_history)} 个交易日 "
                  f"({hist_df['trade_date'].iloc[0]} ~ {hist_df['trade_date'].iloc[-1]})")
        else:
            print("  ⚠️ 流通市值历史为空，分位计算将使用当天值近似")
    except Exception as e:
        print(f"  ⚠️ 加载流通市值历史失败: {e}")

    # ---- 4) 指数日线 ----
    print("[4/6] 获取上证指数...")
    start_idx = (datetime.strptime(today_str, '%Y%m%d') - timedelta(days=90)).strftime('%Y%m%d')
    index_df = _fetch_index_daily_via_datahub('000001.SH', start_idx, today_str)

    # ---- 4.5) 两市成交额 ----
    print("[4.5/6] 获取两市成交额...")
    # 两融数据通常 T+1 发布，实际可用日期可能比 trade_date 早一天
    actual_margin_date = latest_db_date  # 两融余额实际数据日期
    # 用两融数据日期获取成交额（而非请求的 trade_date）
    turnover_date = actual_margin_date
    total_turnover_yuan = _fetch_total_turnover_via_datahub(turnover_date)
    if total_turnover_yuan:
        print(f"  两市成交额({turnover_date}): {total_turnover_yuan / 1e8:.0f} 亿元")
    else:
        print(f"  ⚠️ 两市成交额获取失败")

    # ---- 5) 股票列表 ----
    print("[5/6] 获取股票列表...")
    stock_list = _fetch_stock_list_via_datahub()

    # ---- 6) 计算信号 ----
    print("[6/6] 计算信号...")
    signals = _compute_all_signals(
        margin_hist, md_today, md_prevs, db_today, stock_list, index_df,
        total_circ_mv_yuan, total_turnover_yuan,
        circ_mv_history=circ_mv_history,
        trade_date=today_str,
    )

    # 注入数据日期信息（两融数据通常 T+1，实际数据日期可能与请求日期不同）
    signals['actual_data_date'] = actual_margin_date
    signals['requested_date'] = trade_date
    if actual_margin_date != (trade_date or latest_db_date):
        signals['data_warnings'].insert(0,
            f'⚠️ 两融数据日期: {actual_margin_date}（T+1延迟，{trade_date or latest_db_date} 当日数据尚未发布）')

    # 注入原始值
    cur = margin_hist.iloc[-1]
    signals['_rzye_raw'] = _f(cur['rzye'])
    signals['_rzrqye_raw'] = _f(cur['rzrqye'])

    # 合并额外警告
    if warnings:
        signals['data_warnings'] = warnings + signals.get('data_warnings', [])

    print(f"  风险等级: {signals.get('risk_level')}")
    print(f"  建议: {signals.get('advice')}")
    print(f"  227%信号: {signals.get('signal_227')}")
    print(f"  压力股: {len(signals.get('stress_stocks', []))}")
    print(f"  超跌候选: {len(signals.get('rebound_candidates', []))}")
    print("========== 两融风险监控完成 ==========\n")

    return signals
