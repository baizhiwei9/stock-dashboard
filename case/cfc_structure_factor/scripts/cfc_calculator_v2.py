# -*- coding: utf-8 -*-
"""
CFC结构因子全自动计算系统 v2.5 (data_hub版)
==================
四大因子：
1. CFC = 0.4×加权超额峰度 + 0.6×加权偏度
2. CFC_Ratio = 加权超额峰度 / |加权偏度|
3. up50 = 股价在50日均线上方的股票占比
4. top5z = 前5%股票的成交额占该标的池总成交额的比例
5. CDI峰度 = 微观结构恶化指数（加仓频率分布峰度，峰度版CDI）

v2.5核心改进：
- 数据采集全面迁移到 data_hub 统一采集层
- 支持四级降级：AKShare → Tushare → Coze数据网关 → Web爬取
- Tushare全局串行≥0.55秒，数据宁慢勿空绝不造假
- 零LLM依赖，纯Python实现

v2.4核心改进：
- 新增CDI峰度微观结构指数（基于资金扩散聚类分析，峰度版CDI）
- CDI峰度 > 3: 结构健康；CDI峰度 <= 3: 结构恶化

数据源：data_hub统一采集层（AKShare/Tushare/Coze网关/Web四级降级）
"""

# 强制使用IPv4
import socket
socket.setdefaulttimeout(15)

import pandas as pd
import numpy as np
from scipy import stats
import time
from datetime import datetime, timedelta
import os
import sys
import json
import shutil
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib import font_manager
import warnings
warnings.filterwarnings('ignore')

# ============ 凭据 / data_hub / 状态目录 ============
# 本脚本位于 <repo>/case/cfc_structure_factor/scripts/。凭据与 DataHub 根统一走
# case/_lib/hub_root.py：TUSHARE_TOKEN 环境变量 → secrets.json，不再写死明文。
_CASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LIB_DIR = os.path.join(os.path.dirname(_CASE_DIR), '_lib')
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)
try:
    from hub_root import ensure_hub_on_path, tushare_token
    ensure_hub_on_path(__file__)
    _tk = tushare_token()
    if _tk:
        os.environ["TUSHARE_TOKEN"] = _tk
except Exception as _e:                                    # noqa: BLE001
    print(f"⚠️ hub_root 加载失败（Tushare 可能不可用）: {_e}")

# 因子历史是运行时状态：默认写 case 的 data/（gitignore）。首跑**不播种** seed（2026-11-29），
# 历史从首次真实计算起累积；确需对旧快照做一次性比对时设 CFC_ALLOW_SEED_BOOTSTRAP=1。
# CFC_FACTORS_PATH 可指到别处（例如线上 主对话/CFC结构因子/historical_factors.json）。
_STATE_DIR = os.path.join(_CASE_DIR, 'data')
_SEED_PATH = os.path.join(_CASE_DIR, 'state', 'historical_factors.seed.json')
_OUT_DIR_ENV = (os.environ.get('CFC_OUT_DIR') or '').strip()
OUT_DIR = _OUT_DIR_ENV or os.path.join(_CASE_DIR, 'out')


def factors_path():
    """因子历史文件路径：CFC_FACTORS_PATH > <case>/data/historical_factors.json"""
    p = (os.environ.get('CFC_FACTORS_PATH') or '').strip()
    if p:
        return os.path.abspath(os.path.expanduser(p))
    return os.path.join(_STATE_DIR, 'historical_factors.json')


from data_hub import (
    get_index_components as dh_get_index_components,
    get_top2000_stocks as dh_get_top2000_stocks,
    get_stock_daily_batch as dh_get_stock_daily_batch,
    get_trade_dates as dh_get_trade_dates,
)

# 导入CDI峰度计算模块
from cdi_calculator import calculate_cdi_from_df, get_cdi_signal

# 设置中文字体
plt.rcParams['font.sans-serif'] = ['WenQuanYi Micro Hei', 'WenQuanYi Zen Hei', 'SimHei', 'DejaVu Sans']
plt.rcParams['axes.unicode_minus'] = False

# 标的池配置
INDEX_CONFIG = {
    "沪深300": "000300.SH",
    "中证500": "000905.SH",
    "中证1000": "000852.SH",
    "创业板": "399006.SZ",
    "科创板": "000688.SH"
}

# 颜色配置
COLORS = {
    "沪深300": "#1f77b4",
    "中证500": "#e377c2",
    "中证1000": "#ff7f0e",
    "创业板": "#2ca02c",
    "科创板": "#d62728",
    "全市场前2000": "#9467bd"
}

def get_trade_dates(days=150):
    """获取过去N个交易日日期（data_hub统一采集层）"""
    end_date = datetime.now().strftime('%Y%m%d')
    start_date = (datetime.now() - timedelta(days=days)).strftime('%Y%m%d')
    # data_hub 返回正序（从早到晚），与原代码逻辑一致
    dates = dh_get_trade_dates(start_date, end_date)
    print(f"  [data_hub] 获取交易日: {len(dates)}天 ({start_date} ~ {end_date})")
    return dates

def get_index_components(index_code):
    """获取指数成分股（data_hub统一采集层，三级降级）"""
    print(f"获取成分股: {index_code}")
    codes = dh_get_index_components(index_code)
    if codes and len(codes) >= 10:
        print(f"  [data_hub] {index_code} 成分股: {len(codes)}只")
        return codes
    print(f"  ❌ {index_code} 所有数据源均失败或数据不足！")
    return []

def get_top2000_stocks(trade_dates=None):
    """获取全市场前2000只股票（data_hub统一采集层，300+500+1000合并去重）"""
    print("获取全市场前2000只股票（300+500+1000合并去重）...")
    codes = dh_get_top2000_stocks()
    print(f"  [data_hub] 最终获取 {len(codes)} 只股票（合并去重后）")
    return codes

_TRADE_DATES_CACHE = []


def _set_trade_dates(dates):
    """主流程注入交易日历，供 get_stock_data 精确切片（避免多拉非交易日）。"""
    global _TRADE_DATES_CACHE
    _TRADE_DATES_CACHE = list(dates or [])


def get_stock_data(stock_list, start_date, end_date):
    """批量获取股票日行情数据（data_hub 统一采集层 + 本地 parquet 按日缓存）

    2026-11-18 修：原先走 get_stock_daily_batch(mode="auto")，区间 >= 45 天会
    落到四源并行路径（multi_source.fetch_stock_close_panel），那条路**只返回
    close**，没有 amount / vol。于是加权偏度/峰度、up50、top5z、CDI 全部算不出来，
    表现为「行情数据缺必需列」→ 整池跳过 → 历史库回写 0 池。

    改走 daily_panel_cache：按交易日拉全市场（完整列），落本地 parquet，
    6 个股票池共享同一份缓存，第二天只补新日期（首次约 15 分钟，之后每天几秒）。
    """
    df = None
    try:
        from data_hub.collectors.stocks.daily_panel_cache import get_daily_panel
        tds = [d for d in _TRADE_DATES_CACHE if start_date <= d <= end_date]
        if not tds:
            # 日历未注入时退化为自然日，缓存层会跳过非交易日（拉不到数据就不写）
            from datetime import timedelta as _td
            _s = datetime.strptime(start_date, '%Y%m%d')
            _e = datetime.strptime(end_date, '%Y%m%d')
            tds = [(_s + _td(days=k)).strftime('%Y%m%d')
                   for k in range((_e - _s).days + 1)]
        df = get_daily_panel(tds, stock_list)
    except Exception as e:
        print(f"  ⚠️ panel_cache 取数异常，回退原接口: {type(e).__name__}: {e}")
        df = None

    if df is None or df.empty:
        df = dh_get_stock_daily_batch(stock_list, start_date, end_date)

    if df is not None and not df.empty:
        _miss = [c for c in ('ts_code', 'trade_date', 'amount', 'vol') if c not in df.columns]
        if _miss:
            print(f"  ⚠️ 行情数据缺必需列 {_miss}，实际列={list(df.columns)}")
        _cov = df['ts_code'].nunique() if 'ts_code' in df.columns else 0
        if _cov < len(stock_list) * 0.8:
            print(f"  ⚠️ 覆盖率不足: 请求{len(stock_list)}只，仅覆盖{_cov}只（数据源可能超时降级）")
        return df
    return df if df is not None else pd.DataFrame()


def warm_stock_cache(pool_codes_list, trade_dates, target_date, lookback=150):
    """一次性把「各池并集 × 回看区间」的行情拉进本地缓存。

    6 个股票池回看区间完全相同，逐个池取数会重复拉 6 遍；先按并集预热，
    后续各池从缓存/内存里筛，首次约 15 分钟、次日起每天几秒。

    Returns:
        预热拿到的长表 DataFrame（无代码或预热失败时 None）。
        调用方用它做当日数据可用性判断，保证「预检」与真实取数同一份缓存。
    """
    union = set()
    for codes in pool_codes_list:
        union.update(codes or [])
    if not union:
        return None
    _start = (datetime.strptime(target_date, '%Y%m%d')
              - timedelta(days=lookback)).strftime('%Y%m%d')
    tds = [d for d in trade_dates if _start <= d <= target_date]
    try:
        from data_hub.collectors.stocks.daily_panel_cache import get_daily_panel, cache_stats
        t0 = time.time()
        df = get_daily_panel(tds, sorted(union))
        _st = cache_stats()
        print(f"  📦 行情缓存：{len(tds)} 个交易日 × {len(union)} 只 → {len(df)} 行 "
              f"（{time.time() - t0:.0f}s；本地共 {_st['days']} 天 / {_st['size_mb']}MB）")
        if df is not None and not df.empty:
            _miss = [c for c in ('amount', 'vol') if c not in df.columns]
            if _miss:
                print(f"  ⚠️ 预热数据仍缺 {_miss}，加权统计会失败")
        return df
    except Exception as e:
        print(f"  ⚠️ 行情缓存预热失败（各池会各自取数）: {type(e).__name__}: {e}")
        return None


def winsorize(data, lower=0.01, upper=0.99):
    """缩尾处理"""
    q_low = np.nanpercentile(data, lower * 100)
    q_high = np.nanpercentile(data, upper * 100)
    return np.clip(data, q_low, q_high)

def calculate_weighted_skew_kurt(values, weights):
    """
    计算加权偏度和加权峰度
    
    参数:
    - values: 标准化后的成交额数组
    - weights: 成交额权重数组
    
    返回:
    - 加权偏度、加权超额峰度
    """
    # 剔除无效值
    valid_mask = ~(np.isnan(values) | (weights <= 0))
    v = values[valid_mask]
    w = weights[valid_mask]
    
    if len(v) < 30 or len(w) < 30 or np.sum(w) <= 0:
        return np.nan, np.nan
    
    # 归一化权重
    w_norm = w / np.sum(w)
    
    # 加权均值
    mean = np.sum(w_norm * v)
    
    # 加权方差
    variance = np.sum(w_norm * (v - mean) ** 2)
    std = np.sqrt(variance)
    
    if std <= 0:
        return np.nan, np.nan
    
    # 加权偏度 (Fisher-Pearson)
    skew = np.sum(w_norm * ((v - mean) / std) ** 3)
    
    # 加权超额峰度
    kurt = np.sum(w_norm * ((v - mean) / std) ** 4) - 3
    
    return skew, kurt

def calculate_up50(stock_df, date, trade_dates):
    """计算up50因子：股价在50日均线上方的股票占比"""
    if stock_df.empty:
        return np.nan
    date_idx = trade_dates.index(date) if date in trade_dates else -1
    if date_idx < 50:
        return np.nan
    start_idx = max(0, date_idx - 49)
    ma50_dates = trade_dates[start_idx:date_idx]
    if len(ma50_dates) < 40:
        return np.nan
    results = []
    for ts_code in stock_df['ts_code'].unique():
        stock_data = stock_df[stock_df['ts_code'] == ts_code].copy()
        stock_data = stock_data.sort_values('trade_date')
        recent_dates = [d for d in ma50_dates if d in stock_data['trade_date'].values]
        if len(recent_dates) >= 40:
            ma50_data = stock_data[stock_data['trade_date'].isin(recent_dates)]
            ma50 = ma50_data['close'].mean()
            today_data = stock_data[stock_data['trade_date'] == date]
            if not today_data.empty:
                close = today_data.iloc[0]['close']
                results.append(1 if close > ma50 else 0)
    if results:
        return sum(results) / len(results)
    return np.nan

def calculate_top5z(stock_df, date):
    """计算top5z因子：前5%股票的成交额占总成交额的比例"""
    if stock_df.empty:
        return np.nan
    date_data = stock_df[stock_df['trade_date'] == date].copy()
    if date_data.empty:
        return np.nan
    if 'amount' not in date_data.columns or 'vol' not in date_data.columns:
        return np.nan
    total_amount = date_data['amount'].sum()
    if total_amount <= 0:
        return np.nan
    date_data = date_data.sort_values('amount', ascending=False)
    n_top = max(1, int(np.ceil(len(date_data) * 0.05)))
    top5_amount = date_data.head(n_top)['amount'].sum()
    return (top5_amount / total_amount) * 100

def calculate_daily_weighted_stats(stock_df, date):
    """
    计算单日加权偏度和加权峰度
    
    步骤:
    1. 获取个股60日成交额序列
    2. 时序Z-score标准化（弱化市值差异）
    3. 以当日成交额占比为权重计算加权统计量
    """
    if stock_df.empty:
        return np.nan, np.nan
    
    # 2026-11-18 修复：数据源降级时可能缺 amount/vol 列（tushare 超时→降级源），
    # 原先直接 row['amount'] 会抛 KeyError 让整个报告崩掉。缺列返回 nan 让上层跳过该池。
    _missing = [c for c in ('ts_code', 'trade_date', 'amount', 'vol') if c not in stock_df.columns]
    if _missing:
        print(f"  ⚠️ 行情数据缺列 {_missing}（实际列: {list(stock_df.columns)[:8]}），加权统计跳过")
        return np.nan, np.nan
    
    date_data = stock_df[stock_df['trade_date'] == date].copy()
    if date_data.empty:
        return np.nan, np.nan
    
    # 获取60日窗口内的所有数据
    all_dates = sorted(stock_df['trade_date'].unique())
    date_idx = all_dates.index(date) if date in all_dates else -1
    
    if date_idx < 60:
        return np.nan, np.nan
    
    # 60日窗口
    window_dates = all_dates[date_idx - 59:date_idx + 1]
    
    # 计算每只股票的60日标准化成交额
    normalized_values = []
    weights = []
    valid_stocks = 0
    
    for _, row in date_data.iterrows():
        ts_code = row['ts_code']
        current_amount = row['amount']
        
        if current_amount <= 0:
            continue
        
        # 获取该股票60日成交额
        stock_window = stock_df[
            (stock_df['ts_code'] == ts_code) & 
            (stock_df['trade_date'].isin(window_dates))
        ][['trade_date', 'amount']].drop_duplicates()
        
        if len(stock_window) < 40:  # 至少40天有效数据
            continue
        
        amounts = stock_window.sort_values('trade_date')['amount'].values
        
        # 时序Z-score标准化
        amt_mean = np.mean(amounts)
        amt_std = np.std(amounts)
        
        if amt_std <= 0:
            continue
        
        # 当日标准化值
        norm_amount = (current_amount - amt_mean) / amt_std
        
        # 数据清洗：剔除极值异常值（超过±4标准差）
        if abs(norm_amount) > 4:
            continue
        
        # 成交额占板块总成交额的比例作为权重
        normalized_values.append(norm_amount)
        weights.append(current_amount)
        valid_stocks += 1
    
    if valid_stocks < 30:
        return np.nan, np.nan
    
    values = np.array(normalized_values)
    weights = np.array(weights)
    
    # 计算加权偏度和峰度
    skew, kurt = calculate_weighted_skew_kurt(values, weights)
    
    return skew, kurt

def _clip_skew_kurt(skew, kurt):
    """缩尾：偏度±1.5，峰度[-2,3]。截断后 CFC 理论区间 [-1.7, 2.1]。"""
    return max(min(skew, 1.5), -1.5), max(min(kurt, 3), -2)


def calculate_cfc_raw(skew, kurt):
    """未截断 CFC（2026-10-23 新增）。

    与 calculate_cfc 同口径（0.4×峰度 + 0.6×偏度），但不做缩尾。
    用于饱和区分度：当多个池子截断 CFC 同被焊在 ±2.1 时，用 raw 真实值区分。
    注意：raw 仅作展示/排序，不参与买/卖信号（信号仍用截断值，阈值 -1/1.5）。
    """
    if np.isnan(skew) or np.isnan(kurt):
        return np.nan
    return 0.4 * kurt + 0.6 * skew


def calculate_cfc(skew, kurt):
    """
    直接使用当日加权偏度和加权峰度计算CFC（无需250日历史）
    CFC = 0.4×加权峰度 + 0.6×加权偏度（缩尾后，区间[-1.7,2.1]）

    注意：未截断的 cfc_raw **不由本函数返回**，由 calculate_cfc_raw() 单独计算
    （2026-11-29 更正旧注释：早期注释称“随返回值附带”与实际不符）。
    """
    if np.isnan(skew) or np.isnan(kurt):
        return np.nan, np.nan
    
    # 缩尾处理
    skewness, kurtosis = _clip_skew_kurt(skew, kurt)
    
    # CFC = 0.4×峰度 + 0.6×偏度（缩尾值）
    cfc = 0.4 * kurtosis + 0.6 * skewness
    # 未截断原始值（饱和区用于区分度，不参与信号）
    cfc_raw = calculate_cfc_raw(skew, kurt)
    
    # CFC_Ratio = 峰度 / |偏度|
    if abs(skewness) > 0.001:
        cfc_ratio = kurtosis / abs(skewness)
    else:
        cfc_ratio = np.nan
    
    return cfc, cfc_ratio

def calculate_all_factors_for_pool(stock_list, trade_dates, target_date, pool_name, lookback=150):
    """计算标的池的所有因子"""
    print(f"\n计算 {pool_name} {target_date} 的因子...")
    
    # 需要至少65天数据（60天窗口 + 5天buffer）
    date_idx = trade_dates.index(target_date) if target_date in trade_dates else -1
    if date_idx < 65:
        print(f"  数据不足（需要65天，只够{date_idx}天），跳过")
        return {}
    
    # 直接用日历日期往前推，不要用负索引
    target_dt = datetime.strptime(target_date, '%Y%m%d')
    start_dt = target_dt - timedelta(days=lookback)
    start_date = start_dt.strftime('%Y%m%d')
    
    # 获取行情数据
    df = get_stock_data(stock_list, start_date, target_date)
    if df.empty:
        print(f"  获取行情数据为空，跳过")
        return {}
    
    df['trade_date'] = df['trade_date'].astype(str)
    
    # 直接计算当日加权偏度和峰度
    current_skew, current_kurt = calculate_daily_weighted_stats(df, target_date)
    
    if np.isnan(current_skew) or np.isnan(current_kurt):
        print(f"  加权统计计算失败")
        return {}
    
    # 计算CFC（截断值，用于信号）+ 未截断 cfc_raw（饱和区分度，不参与信号）
    cfc, cfc_ratio = calculate_cfc(current_skew, current_kurt)
    cfc_raw = calculate_cfc_raw(current_skew, current_kurt)
    
    # 计算up50和top5z
    up50 = calculate_up50(df, target_date, trade_dates)
    top5z = calculate_top5z(df, target_date)
    
    # 计算CDI峰度微观结构指数（复用已获取的df数据）
    cdi, cdi_signal = calculate_cdi_from_df(df, target_date, n_clusters=30, condition='A')
    cdi_str = f"{cdi:.2f}" if not np.isnan(cdi) else "N/A"
    print(f"  CDI峰度: {cdi_str} ({cdi_signal})")
    
    print(f"  加权偏度: {current_skew:.4f}, 加权峰度: {current_kurt:.4f}")
    ratio_str = f"{cfc_ratio:.4f}" if not np.isnan(cfc_ratio) else "N/A"
    print(f"  CFC: {cfc:.4f}, CFC_Ratio: {ratio_str}")
    
    return {
        'cfc': cfc,
        'cfc_ratio': cfc_ratio,
        'cfc_raw': cfc_raw,
        'up50': up50,
        'top5z': top5z,
        'cdi': cdi,
        'weighted_skew': current_skew,
        'weighted_kurt': current_kurt
    }

def get_signal_cfc(cfc):
    """CFC信号判断"""
    if pd.isna(cfc):
        return "N/A"
    if cfc < -1:
        return "买入"
    elif cfc > 1.5:
        return "卖出"
    else:
        return "中性"

def interpret_w_skew(skew):
    """
    加权偏度(w_skew)阈值解读
    偏度衡量成交额分布的不对称性：
    - 正偏 = 右偏 = 少数个股成交额远超平均 → 资金向头部集中
    - 负偏 = 左偏 = 多数个股成交额偏低，少数冷门股更冷
    
    阈值体系：
    |w_skew| < 0.3  → 正常
    0.3~0.8         → 轻度偏移
    0.8~1.5         → 显著偏移（进入CFC贡献区）
    ≥1.5            → 极端偏移（CFC缩尾上界）
    """
    if skew is None or (isinstance(skew, float) and np.isnan(skew)):
        return "N/A", ""
    
    abs_s = abs(skew)
    direction = "正偏→资金向头部集中" if skew > 0 else "负偏→多数个股成交偏低"
    
    if abs_s < 0.3:
        level = "🟢正常"
        advice = "成交额分布基本对称，无明显偏移"
    elif abs_s < 0.8:
        level = "🟡轻度偏移"
        advice = f"成交额轻微{direction}，关注是否持续恶化"
    elif abs_s < 1.5:
        level = "🟠显著偏移"
        advice = f"成交额显著{direction}，已进入CFC贡献区，注意结构分化加剧"
    else:
        level = "🔴极端偏移"
        advice = f"成交额极度{direction}，触发CFC缩尾上界(1.5)，结构极端分化风险高"
    
    return level, advice

def interpret_w_kurt(kurt):
    """
    加权超额峰度(w_kurt)阈值解读
    峰度衡量成交额分布的尾部厚度：
    - 高峰度 = 尖峰厚尾 = 极端成交额事件频发 → 尾部风险集中
    - 低峰度 = 平坦薄尾 = 成交额分布均匀，极端事件少
    
    阈值体系：
    w_kurt < -1.0  → 极端平坦（罕见，分布过度均匀）
    -1.0 ~ -0.5    → 轻度平坦
    -0.5 ~ 0.5     → 正常
    0.5 ~ 1.5      → 轻度尖峰
    1.5 ~ 3.0      → 显著尖峰（进入CFC贡献区）
    ≥3.0           → 极端尖峰（CFC缩尾上界）
    """
    if kurt is None or (isinstance(kurt, float) and np.isnan(kurt)):
        return "N/A", ""
    
    if kurt < -1.0:
        level = "🔵极端平坦"
        advice = "成交额分布过度均匀，市场缺乏领涨/领跌标的，可能处于方向迷茫期"
    elif kurt < -0.5:
        level = "🟢轻度平坦"
        advice = "成交额分布略均匀，极端成交事件少，结构风险低"
    elif kurt < 0.5:
        level = "🟢正常"
        advice = "成交额尾部厚度接近正态，无明显尾部风险"
    elif kurt < 1.5:
        level = "🟡轻度尖峰"
        advice = "极端成交额事件略多于正态，尾部风险开始累积"
    elif kurt < 3.0:
        level = "🟠显著尖峰"
        advice = "极端成交额事件频发，尾部风险集中，已进入CFC贡献区，注意黑天鹅"
    else:
        level = "🔴极端尖峰"
        advice = "触发CFC缩尾上界(3.0)，极端成交事件过度集中，尾部风险极高"
    
    return level, advice

def get_signal_up50(up50):
    """up50信号判断"""
    if pd.isna(up50):
        return "N/A"
    if up50 < 0.15:
        return "过冷"
    elif up50 > 0.75:
        return "过热"
    else:
        return "中性"

def get_signal_top5z(top5z):
    """top5z信号判断"""
    if pd.isna(top5z):
        return "N/A"
    if top5z < 35:
        return "分散"
    elif top5z > 45:
        return "集中"
    else:
        return "中性"

def get_signal_cdi(cdi):
    """CDI峰度信号判断（峰度版CDI）"""
    if pd.isna(cdi):
        return "N/A"
    if cdi > 3:
        return "健康"
    else:
        return "恶化"

def get_risk_assessment(cfc, up50, top5z):
    """综合风险评估"""
    signals = []
    cfc_sig = get_signal_cfc(cfc)
    up50_sig = get_signal_up50(up50)
    top5z_sig = get_signal_top5z(top5z)
    
    if cfc_sig == "买入" or up50_sig == "过冷" or top5z_sig == "分散":
        signals.append("买入信号")
    if cfc_sig == "卖出" or up50_sig == "过热" or top5z_sig == "集中":
        signals.append("卖出信号")
    
    if "买入信号" in signals and "卖出信号" not in signals:
        return "低"
    elif "卖出信号" in signals and "买入信号" not in signals:
        return "高"
    else:
        return "中"

def save_historical_data(history, filename=None):
    """保存历史数据（原子写；默认写 factors_path()）"""
    filename = filename or factors_path()
    dir_name = os.path.dirname(filename)
    if dir_name:
        os.makedirs(dir_name, exist_ok=True)
    tmp = filename + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(history, f, ensure_ascii=False, indent=2)
    os.replace(tmp, filename)

# 现行口径下 CFC 的理论区间：kurt∈[-2,3]、skew∈[-1.5,1.5]
# → 0.4×kurt + 0.6×skew ∈ [-1.7, 2.1]（与 _clip_skew_kurt 一致）
CFC_CLIP_BOUNDS = (-1.7, 2.1)


def _normalize_history(history):
    """把历史行按现行缩尾口径钳位；返回被修正条数（就地修改，幂等）。

    2026-11-29：`state/historical_factors.seed.json` 是从旧云盘原样搬来的快照，
    跨过 v2.4/v2.5 多个版本，早期行没做缩尾，有 4 行 cfc 超过上限 2.1。
    这里只在**读取时**按现行区间钳位，保证与当日新算值同一口径；seed 文件
    本身不改写，历史原值仍可追溯（差异清单见 README「历史数据口径说明」）。
    """
    lo, hi = CFC_CLIP_BOUNDS
    fixed = 0
    for days in (history or {}).values():
        if not isinstance(days, dict):
            continue
        for row in days.values():
            if not isinstance(row, dict):
                continue
            c = row.get("cfc")
            if not isinstance(c, (int, float)) or c != c:      # 跳过 None / NaN
                continue
            cc = max(min(float(c), hi), lo)
            if cc != c:
                row["cfc"] = cc
                fixed += 1
    if fixed:
        print(f"  ℹ️ 历史口径统一：{fixed} 条 cfc 按现行缩尾钳到 [{lo}, {hi}]（不改 seed）")
    return fixed


def load_historical_data(filename=None):
    """加载历史数据（只读运行态文件；**默认不再从 state/ 的 seed 播种**）

    2026-11-29 用户要求：首跑不得把 `state/historical_factors.seed.json` 复制成运行态
    `data/historical_factors.json` —— 那等于拿旧快照充当「本机已有历史」，是造假。
    历史就该从首次真实计算开始累积，空就是空（趋势/分位类展示按无历史处理）。
    确需一次性对旧快照做比对时，显式设 `CFC_ALLOW_SEED_BOOTSTRAP=1`。
    """
    filename = filename or factors_path()
    if not os.path.exists(filename):
        _allow_seed = (os.environ.get('CFC_ALLOW_SEED_BOOTSTRAP') or '').strip() == '1'
        if _allow_seed and os.path.exists(_SEED_PATH):
            dir_name = os.path.dirname(filename)
            if dir_name:
                os.makedirs(dir_name, exist_ok=True)
            shutil.copyfile(_SEED_PATH, filename)
            print(f"  ℹ️ 已按 CFC_ALLOW_SEED_BOOTSTRAP=1 从 seed 复制因子历史: {filename}")
        else:
            print("  ℹ️ 运行态历史为空：从今日真实计算结果开始累积（不播种 seed）")
    if os.path.exists(filename):
        with open(filename, 'r', encoding='utf-8') as f:
            history = json.load(f)
        _normalize_history(history)
        return history
    return {}

def emoji_for_signal(signal):
    """将信号转换为emoji"""
    emoji_map = {
        "买入": "🟢",
        "卖出": "🔴",
        "中性": "⚖️",
        "过冷": "🟢",
        "过热": "🔴",
        "分散": "🔵",
        "集中": "🔴",
        "健康": "🟢",
        "恶化": "🔴",
        "低": "🟢",
        "中": "🟡",
        "高": "🔴",
    }
    return emoji_map.get(signal, signal)

def generate_feishu_report(factors, target_date, history=None, data_available=True):
    """生成飞书推送版报告：完整因子 + 关键解读，零token消耗"""
    date_str = f"{target_date[:4]}-{target_date[:4]}-{target_date[4:6]}-{target_date[6:]}"
    date_display = f"{target_date[:4]}-{target_date[4:6]}-{target_date[6:]}"
    
    lines = []
    lines.append(f"📊 **CFC结构因子日报 (v2.5) - {date_display}**")
    lines.append("")
    
    # 数据缺失警告
    if not data_available:
        lines.append("⚠️ **数据缺失警告**：日线数据未发布，因子汇总表可能为空，请稍后重试")
        lines.append("")
    elif not factors:
        lines.append("⚠️ **数据缺失警告**：所有标的池因子计算失败，可能原因：数据延迟或API异常")
        lines.append("")
    
    # 完整因子表（移动端精简列名）
    lines.append("**完整因子表**")
    lines.append("")
    lines.append("| 标的池 | CFC | 信号 | Ratio | w_skew | w_kurt | up50 | up50信号 | top5z | top5z信号 | CDI峰度 | CDI峰度信号 | 风险 |")
    lines.append("|--------|-----|------|-------|--------|--------|------|----------|-------|-----------|---------|-------------|------|")
    
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name not in factors or not factors[pool_name]:
            continue
        f = factors[pool_name]
        cfc_sig = get_signal_cfc(f.get('cfc'))
        up50_sig = get_signal_up50(f.get('up50'))
        top5z_sig = get_signal_top5z(f.get('top5z'))
        cdi_sig = get_signal_cdi(f.get('cdi'))
        risk = get_risk_assessment(f.get('cfc'), f.get('up50'), f.get('top5z'))
        
        def sf(val, fmt='.4f', pct=False, ratio_pct=False):
            """格式化数值。pct: up50小数比例→百分比(×100); ratio_pct: top5z已是百分比直接显示"""
            if val is None or (isinstance(val, float) and np.isnan(val)): return "N/A"
            if pct: return f"{val*100:.1f}%"       # up50: 0.3278 → 32.8%
            if ratio_pct: return f"{val:.1f}%"     # top5z: 36.56 → 36.6%
            return f"{val:{fmt}}"
        
        cfc_emoji = emoji_for_signal(cfc_sig)
        up50_emoji = emoji_for_signal(up50_sig)
        top5z_emoji = emoji_for_signal(top5z_sig)
        cdi_emoji = emoji_for_signal(cdi_sig)
        risk_emoji = emoji_for_signal(risk)
        
        # CFC卖出加粗
        cfc_str = sf(f.get('cfc'))
        if cfc_sig == "卖出":
            cfc_str = f"**{sf(f.get('cfc'))}**"
        
        lines.append(f"| {pool_name} | {cfc_str} | {cfc_emoji}{cfc_sig} | {sf(f.get('cfc_ratio'))} | {sf(f.get('weighted_skew'))} | {sf(f.get('weighted_kurt'))} | {sf(f.get('up50'), pct=True)} | {up50_emoji}{up50_sig} | {sf(f.get('top5z'), ratio_pct=True)} | {top5z_emoji}{top5z_sig} | {sf(f.get('cdi'), '.2f')} | {cdi_emoji}{cdi_sig} | {risk_emoji}{risk} |")
    
    lines.append("")
    
    # ---- 关键解读（代码化，不依赖LLM）----
    lines.append("**关键信号解读**：")
    
    # 0. CDI峰度恶化报警（最醒目，放在最前面）
    cdi_deteriorate_all = []
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name in factors and factors[pool_name]:
            cdi_val = factors[pool_name].get('cdi')
            cdi_sig = get_signal_cdi(cdi_val)
            if cdi_sig == "恶化":
                cdi_deteriorate_all.append((pool_name, cdi_val))
    
    if cdi_deteriorate_all:
        cdi_det_str = "、".join([
            f"🔴 **{p}({v:.2f})**" if v is not None and not np.isnan(v) else f"🔴 **{p}(N/A)**"
            for p, v in cdi_deteriorate_all
        ])
        lines.append(f"🚨 **CDI峰度恶化报警**：{cdi_det_str} — 加仓资金高度集中，微观结构脆弱，一旦抱团瓦解普跌风险大 ⚠️")
    
    # 1. CFC卖出信号
    sell_pools = []
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name in factors and factors[pool_name]:
            cfc_sig = get_signal_cfc(factors[pool_name].get('cfc'))
            if cfc_sig == "卖出":
                sell_pools.append((pool_name, factors[pool_name]))
    
    if sell_pools:
        for pool_name, f in sell_pools:
            w_skew = f.get('weighted_skew', 0)
            w_kurt = f.get('weighted_kurt', 0)
            ratio = f.get('cfc_ratio', 0)
            up50 = f.get('up50', 0)
            top5z = f.get('top5z', 0)
            
            detail = f"⚠️ **{pool_name}CFC={f.get('cfc',0):.2f}** → 触发卖出阈值(>1.5)"
            # 驱动力分析
            if abs(w_skew) > 1.0 and abs(w_kurt) > 1.0:
                detail += f"，w_skew={w_skew:.2f}+w_kurt={w_kurt:.2f}双高，成交极度偏向少数头部股+分布极端尖峰"
            elif abs(w_kurt) > abs(w_skew):
                detail += f"，主要由w_kurt={w_kurt:.2f}驱动（峰度极端），尾部风险集中"
            else:
                detail += f"，主要由w_skew={w_skew:.2f}驱动（偏度极端），方向性偏移明显"
            
            # Ratio解读
            if not np.isnan(ratio) if ratio is not None else False:
                if abs(ratio) > 2.0:
                    detail += f"；CFC_Ratio={ratio:.2f}→{'峰度远大于偏度，尾部风险集中' if abs(ratio) > 2 else '偏度主导'}"
            
            # up50与CFC矛盾
            if up50 and up50 > 50 and f.get('cfc', 0) > 1.5:
                detail += f"；up50={up50:.0f}%>50%但CFC触发卖出，说明少数头部股拉抬掩盖了多数股疲弱"
            
            lines.append(detail)
    else:
        lines.append("• CFC全线中性，暂无极端信号")
    
    # 2. w_skew/w_kurt阈值解读（逐池分析）
    skew_kurt_lines = []
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name not in factors or not factors[pool_name]:
            continue
        f = factors[pool_name]
        w_skew = f.get('weighted_skew')
        w_kurt = f.get('weighted_kurt')
        if (w_skew is None or (isinstance(w_skew, float) and np.isnan(w_skew))) and \
           (w_kurt is None or (isinstance(w_kurt, float) and np.isnan(w_kurt))):
            continue
        parts = [f"**{pool_name}**"]
        if w_skew is not None and not (isinstance(w_skew, float) and np.isnan(w_skew)):
            sk_level, sk_advice = interpret_w_skew(w_skew)
            parts.append(f"w_skew={w_skew:.2f}({sk_level})：{sk_advice}")
        if w_kurt is not None and not (isinstance(w_kurt, float) and np.isnan(w_kurt)):
            kt_level, kt_advice = interpret_w_kurt(w_kurt)
            parts.append(f"w_kurt={w_kurt:.2f}({kt_level})：{kt_advice}")
        skew_kurt_lines.append(" | ".join(parts))
    if skew_kurt_lines:
        lines.append("")
        lines.append("**w_skew/w_kurt阈值解读**：")
        for l in skew_kurt_lines:
            lines.append(f"• {l}")
    
    # 3. CDI峰度分析
    cdi_deteriorate = []
    cdi_healthy = []
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name in factors and factors[pool_name]:
            cdi_val = factors[pool_name].get('cdi')
            cdi_sig = get_signal_cdi(cdi_val)
            if cdi_sig == "恶化":
                cdi_deteriorate.append((pool_name, cdi_val))
            else:
                cdi_healthy.append((pool_name, cdi_val))
    
    cdi_added = False
    if cdi_deteriorate:
        if not cdi_added:
            lines.append("")
            lines.append("**CDI峰度微观结构**：")
            cdi_added = True
        cdi_str = "、".join([f"{p}({v:.2f})" if v is not None and not np.isnan(v) else f"{p}(N/A)" for p, v in cdi_deteriorate])
        lines.append(f"• 🔴恶化：{cdi_str}，微观结构偏弱")
    if cdi_healthy:
        if not cdi_added:
            lines.append("")
            lines.append("**CDI峰度微观结构**：")
            cdi_added = True
        cdi_str = "、".join([f"{p}({v:.1f})" for p, v in cdi_healthy])
        lines.append(f"• 🟢健康：{cdi_str}")
    
    # 4. up50分化
    up50_vals = {}
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name in factors and factors[pool_name]:
            up50_v = factors[pool_name].get('up50')
            if up50_v is not None and not np.isnan(up50_v):
                up50_vals[pool_name] = up50_v
    
    if len(up50_vals) >= 2:
        max_pool = max(up50_vals, key=up50_vals.get)
        min_pool = min(up50_vals, key=up50_vals.get)
        spread = up50_vals[max_pool] - up50_vals[min_pool]
        if spread > 0.20:
            lines.append(f"• up50分化明显：{max_pool}{up50_vals[max_pool]*100:.0f}%（偏强）vs {min_pool}{up50_vals[min_pool]*100:.0f}%（偏弱），大小盘分化{spread*100:.0f}个百分点")
        # 过冷/过热
        for p, v in up50_vals.items():
            if v < 0.15:
                lines.append(f"• 🔵 {p} up50={v*100:.0f}% < 15% 过冷，可能超跌反弹")
            elif v > 0.75:
                lines.append(f"• 🔴 {p} up50={v*100:.0f}% > 75% 过热，注意回调风险")
    
    # 5. top5z分析
    top5z_vals = {}
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name in factors and factors[pool_name]:
            t5 = factors[pool_name].get('top5z')
            if t5 is not None and not np.isnan(t5):
                top5z_vals[pool_name] = t5
    
    if top5z_vals:
        max_t5_pool = max(top5z_vals, key=top5z_vals.get)
        max_t5 = top5z_vals[max_t5_pool]
        if max_t5 > 45:
            lines.append(f"• 🔴 {max_t5_pool} top5z={max_t5:.1f}% > 45% 集中，资金高度抱团")
        elif max_t5 > 40:
            lines.append(f"• {max_t5_pool} top5z={max_t5:.1f}% 接近集中阈值(>45%)，资金抱团倾向增强")
        
        min_t5_pool = min(top5z_vals, key=top5z_vals.get)
        min_t5 = top5z_vals[min_t5_pool]
        if min_t5 < 35:
            lines.append(f"• 🔵 {min_t5_pool} top5z={min_t5:.1f}% < 35% 分散，成交分布均匀")
    
    # 6. 近5日趋势（如果有历史数据）
    if history:
        trend_parts = []
        for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
            if pool_name in history and len(history[pool_name]) >= 2:
                dates = sorted(history[pool_name].keys())
                if len(dates) >= 2:
                    prev_date = dates[-2]
                    curr_date = dates[-1]
                    prev = history[pool_name][prev_date]
                    curr = history[pool_name][curr_date]
                    if 'cfc' in prev and 'cfc' in curr:
                        cfc_diff = curr['cfc'] - prev['cfc']
                        arrow = "↑" if cfc_diff > 0.05 else ("↓" if cfc_diff < -0.05 else "→")
                        trend_parts.append(f"{pool_name}：CFC{arrow}{abs(cfc_diff):.2f}")
        if trend_parts:
            lines.append("")
            lines.append("**近1日趋势**：" + " | ".join(trend_parts))
    
    lines.append("")
    lines.append("📌 案例分析学习材料，不构成投资建议")
    
    return '\n'.join(lines)


def generate_report(factors, target_date, data_available=True):
    """生成Markdown报告"""
    date_str = f"{target_date[:4]}-{target_date[4:6]}-{target_date[6:]}"
    
    # 数据缺失警告
    data_warn = ""
    if not data_available:
        data_warn = f"\n> ⚠️ **数据缺失警告**：{date_str} 日线数据未发布，因子汇总表可能为空，请稍后重试。\n"
    elif not factors:
        data_warn = f"\n> ⚠️ **数据缺失警告**：{date_str} 所有标的池因子计算失败，可能原因：数据延迟或API异常。\n"
    
    rows = []
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name not in factors or not factors[pool_name]:
            continue
        f = factors[pool_name]
        cfc_sig = get_signal_cfc(f.get('cfc'))
        up50_sig = get_signal_up50(f.get('up50'))
        top5z_sig = get_signal_top5z(f.get('top5z'))
        cdi_sig = get_signal_cdi(f.get('cdi'))
        risk = get_risk_assessment(f.get('cfc'), f.get('up50'), f.get('top5z'))
        
        cfc_str = f"{f.get('cfc', 0):.4f}" if not pd.isna(f.get('cfc')) else "N/A"
        ratio_str = f"{f.get('cfc_ratio', 0):.4f}" if not pd.isna(f.get('cfc_ratio')) else "N/A"
        skew_str = f"{f.get('weighted_skew', 0):.4f}" if not pd.isna(f.get('weighted_skew')) else "N/A"
        kurt_str = f"{f.get('weighted_kurt', 0):.4f}" if not pd.isna(f.get('weighted_kurt')) else "N/A"
        up50_str = f"{f.get('up50', 0):.2%}" if not pd.isna(f.get('up50')) else "N/A"
        top5z_str = f"{f.get('top5z', 0):.2f}%" if not pd.isna(f.get('top5z')) else "N/A"
        cdi_str = f"{f.get('cdi', 0):.2f}" if not pd.isna(f.get('cdi')) else "N/A"
        
        # 转换为emoji
        cfc_emoji = emoji_for_signal(cfc_sig)
        up50_emoji = emoji_for_signal(up50_sig)
        top5z_emoji = emoji_for_signal(top5z_sig)
        cdi_emoji = emoji_for_signal(cdi_sig)
        risk_emoji = emoji_for_signal(risk)
        
        rows.append(f"| {pool_name} | {cfc_str} | {cfc_emoji}{cfc_sig} | {ratio_str} | {skew_str} | {kurt_str} | {up50_str} | {up50_emoji}{up50_sig} | {top5z_str} | {top5z_emoji}{top5z_sig} | {cdi_str} | {cdi_emoji}{cdi_sig} | {risk_emoji}{risk} |")
    
    # w_skew/w_kurt阈值解读
    skew_kurt_section = ""
    skew_kurt_lines = []
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name not in factors or not factors[pool_name]:
            continue
        f = factors[pool_name]
        w_skew = f.get('weighted_skew')
        w_kurt = f.get('weighted_kurt')
        parts = [f"**{pool_name}**"]
        if w_skew is not None and not (isinstance(w_skew, float) and np.isnan(w_skew)):
            sk_level, sk_advice = interpret_w_skew(w_skew)
            parts.append(f"w_skew={w_skew:.2f}({sk_level})：{sk_advice}")
        if w_kurt is not None and not (isinstance(w_kurt, float) and np.isnan(w_kurt)):
            kt_level, kt_advice = interpret_w_kurt(w_kurt)
            parts.append(f"w_kurt={w_kurt:.2f}({kt_level})：{kt_advice}")
        if len(parts) > 1:
            skew_kurt_lines.append("- " + " | ".join(parts))
    if skew_kurt_lines:
        skew_kurt_section = "\n## w_skew/w_kurt 阈值解读\n\n" + "\n".join(skew_kurt_lines) + "\n"
    
    markdown = f"""# CFC结构因子日报 (v2.5)

**报告日期**：{date_str}
**数据来源**：data_hub统一采集层（AKShare/Tushare/Coze网关/Web四级降级）
**计算说明**：基于时序标准化成交额的加权偏度和峰度，CFC = 0.4×峰度 + 0.6×偏度
**v2.5改进**：data_hub 统一取数层；读取历史时按现行缩尾口径钳位
{data_warn}
## 因子汇总表

| 标的池 | CFC | CFC信号 | CFC_Ratio | w_skew | w_kurt | up50 | up50信号 | top5z | top5z信号 | CDI峰度 | CDI峰度信号 | 风险评估 |
|--------|-----|---------|-----------|--------|--------|------|----------|-------|-----------|---------|-------------|----------|
{chr(10).join(rows)}
{skew_kurt_section}
## 近10日因子变化趋势

![近10日因子变化趋势](factor_trends.png)

---
*案例分析学习材料，不构成投资建议*
"""
    
    return markdown

def plot_factor_trends(history, output_path):
    """绘制近10日因子变化趋势图"""
    # 获取最近10个有数据的日期
    all_dates = set()
    for pool_data in history.values():
        all_dates.update(pool_data.keys())
    recent_dates = sorted(all_dates)[-10:]
    
    if len(recent_dates) < 5:
        print("  数据不足，跳过绘图")
        return
    
    fig, axes = plt.subplots(3, 2, figsize=(14, 12))
    
    # 左上：CFC
    ax1 = axes[0, 0]
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name not in history:
            continue
        values = [history[pool_name].get(d, {}).get('cfc', np.nan) for d in recent_dates]
        ax1.plot(range(len(recent_dates)), values, label=pool_name, color=COLORS[pool_name], marker='o')
    ax1.axhline(y=-1, color='green', linestyle='--', alpha=0.7, label='买入阈值(-1)')
    ax1.axhline(y=1.5, color='red', linestyle='--', alpha=0.7, label='卖出阈值(1.5)')
    ax1.set_title('CFC因子变化趋势')
    ax1.set_xticks(range(len(recent_dates)))
    ax1.set_xticklabels([d[-4:] for d in recent_dates], rotation=45)
    ax1.legend(loc='upper right', fontsize=8)
    ax1.grid(True, alpha=0.3)
    
    # 右上：CFC_Ratio
    ax2 = axes[0, 1]
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name not in history:
            continue
        values = [history[pool_name].get(d, {}).get('cfc_ratio', np.nan) for d in recent_dates]
        ax2.plot(range(len(recent_dates)), values, label=pool_name, color=COLORS[pool_name], marker='o')
    ax2.set_title('CFC_Ratio因子变化趋势')
    ax2.set_xticks(range(len(recent_dates)))
    ax2.set_xticklabels([d[-4:] for d in recent_dates], rotation=45)
    ax2.legend(loc='upper right', fontsize=8)
    ax2.grid(True, alpha=0.3)
    
    # 中左：up50
    ax3 = axes[1, 0]
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name not in history:
            continue
        values = [history[pool_name].get(d, {}).get('up50', np.nan) for d in recent_dates]
        ax3.plot(range(len(recent_dates)), values, label=pool_name, color=COLORS[pool_name], marker='o')
    ax3.axhline(y=0.15, color='green', linestyle='--', alpha=0.7, label='过冷阈值(0.15)')
    ax3.axhline(y=0.75, color='red', linestyle='--', alpha=0.7, label='过热阈值(0.75)')
    ax3.set_title('up50因子变化趋势')
    ax3.set_xticks(range(len(recent_dates)))
    ax3.set_xticklabels([d[-4:] for d in recent_dates], rotation=45)
    ax3.legend(loc='upper right', fontsize=8)
    ax3.grid(True, alpha=0.3)
    
    # 中右：top5z
    ax4 = axes[1, 1]
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name not in history:
            continue
        values = [history[pool_name].get(d, {}).get('top5z', np.nan) for d in recent_dates]
        ax4.plot(range(len(recent_dates)), values, label=pool_name, color=COLORS[pool_name], marker='o')
    ax4.axhline(y=35, color='green', linestyle='--', alpha=0.7, label='分散阈值(35%)')
    ax4.axhline(y=45, color='red', linestyle='--', alpha=0.7, label='集中阈值(45%)')
    ax4.set_title('top5z因子变化趋势')
    ax4.set_xticks(range(len(recent_dates)))
    ax4.set_xticklabels([d[-4:] for d in recent_dates], rotation=45)
    ax4.legend(loc='upper right', fontsize=8)
    ax4.grid(True, alpha=0.3)
    
    # 下左：CDI峰度
    ax5 = axes[2, 0]
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name not in history:
            continue
        values = [history[pool_name].get(d, {}).get('cdi', np.nan) for d in recent_dates]
        ax5.plot(range(len(recent_dates)), values, label=pool_name, color=COLORS[pool_name], marker='o')
    ax5.axhline(y=3, color='red', linestyle='--', alpha=0.7, label='恶化阈值(3)')
    ax5.set_title('CDI峰度微观结构指数变化趋势')
    ax5.set_xticks(range(len(recent_dates)))
    ax5.set_xticklabels([d[-4:] for d in recent_dates], rotation=45)
    ax5.legend(loc='upper right', fontsize=8)
    ax5.grid(True, alpha=0.3)
    ax5.set_ylim(bottom=0)  # CDI峰度最小值为0
    
    # 下右：加权偏度 & 峰度
    ax6 = axes[2, 1]
    for pool_name in ["沪深300", "中证500", "中证1000", "创业板", "科创板", "全市场前2000"]:
        if pool_name not in history:
            continue
        skew_vals = [history[pool_name].get(d, {}).get('weighted_skew', np.nan) for d in recent_dates]
        kurt_vals = [history[pool_name].get(d, {}).get('weighted_kurt', np.nan) for d in recent_dates]
        # 只画沪深300和全市场前2000的偏度/峰度，避免线条太多
        if pool_name in ["沪深300", "全市场前2000"]:
            ax6.plot(range(len(recent_dates)), skew_vals, label=f'{pool_name}_偏度', color=COLORS[pool_name], marker='o', linestyle='-')
            ax6.plot(range(len(recent_dates)), kurt_vals, label=f'{pool_name}_峰度', color=COLORS[pool_name], marker='s', linestyle='--')
    ax6.axhline(y=0, color='gray', linestyle=':', alpha=0.5)
    ax6.set_title('加权偏度(实线)&峰度(虚线)趋势')
    ax6.set_xticks(range(len(recent_dates)))
    ax6.set_xticklabels([d[-4:] for d in recent_dates], rotation=45)
    ax6.legend(loc='upper right', fontsize=7)
    ax6.grid(True, alpha=0.3)
    
    plt.suptitle('近10日市场结构因子变化趋势', fontsize=14, fontweight='bold')
    plt.tight_layout()
    plt.savefig(output_path, dpi=150, bbox_inches='tight')
    plt.close()
    print(f"  图表已保存: {output_path}")

def main(target_date=None, no_push=False):
    """主函数
    
    Args:
        target_date: 目标日期 YYYYMMDD，默认当天
        no_push: True 时跳过飞书推送，仅生成数据文件
    """
    if target_date is None:
        target_date = datetime.now().strftime('%Y%m%d')
    
    print(f"\n{'='*60}")
    print(f"CFC结构因子计算 v2.5 (data_hub + CDI峰度) {target_date}")
    print(f"{'='*60}")
    
    # 获取交易日列表
    trade_dates = get_trade_dates(320)
    if target_date not in trade_dates:
        print(f"错误: {target_date} 不是交易日")
        return
    
    # 加载历史数据
    history = load_historical_data()
    
    # 计算各标的池因子
    factors = {}

    # 先把 6 个池的代码全部收集齐：回看区间完全相同，按并集预热一次行情缓存，
    # 避免每个池重复拉一遍（也保证拿到 amount/vol 完整列）
    _set_trade_dates(trade_dates)
    pool_codes = {
        "沪深300": get_index_components("000300.SH"),
        "中证500": get_index_components("000905.SH"),
        "中证1000": get_index_components("000852.SH"),
        "创业板": get_index_components("399006.SZ"),
        "科创板": get_index_components("000688.SH"),
        "全市场前2000": get_top2000_stocks(trade_dates),
    }
    warm_df = warm_stock_cache(list(pool_codes.values()), trade_dates, target_date)

    # 数据可用性检查：直接用预热返回的同一份面板缓存判断。
    # 2026-11-29 再修：原先调 dh_get_market_daily 并不可行 —— 它走
    # StockDailyCollector 的「全市场单日」路径，data_hub 内没有任何代码读
    # daily_panel_cache（只有 CFC 自己用），所以预热完再调也命不中缓存，
    # 仍是单日 3~5 分钟，还会把「没取到」误报成「数据未发布」。
    if warm_df is None or getattr(warm_df, 'empty', True):
        data_available = False
        print(f"⚠️ {target_date} 行情缓存为空（预热失败或无当日数据），因子可能为空")
    else:
        _days = set()
        if 'trade_date' in getattr(warm_df, 'columns', []):
            _days = {str(x).replace('-', '')[:8]
                     for x in warm_df['trade_date'].dropna().unique()}
        data_available = target_date in _days
        if data_available:
            print(f"  ✅ {target_date} 行情就绪：{len(warm_df)} 行（面板缓存）")
        else:
            print(f"⚠️ {target_date} 数据未发布，因子可能为空")

    for _pool_name, _codes in pool_codes.items():
        if not _codes:
            continue
        result = calculate_all_factors_for_pool(_codes, trade_dates, target_date, _pool_name)
        if result:
            factors[_pool_name] = result
    
    # 保存历史数据
    for pool_name, factor_data in factors.items():
        if pool_name not in history:
            history[pool_name] = {}
        history[pool_name][target_date] = factor_data
    save_historical_data(history)
    
    # 生成报告（out/，已 gitignore）
    os.makedirs(OUT_DIR, exist_ok=True)
    report_md = generate_report(factors, target_date, data_available=data_available)
    report_path = os.path.join(OUT_DIR, f'{target_date}_CFC报告.md')
    with open(report_path, 'w', encoding='utf-8') as f:
        f.write(report_md)
    print(f"\n报告已生成: {report_path}")
    
    # 生成飞书推送版（完整因子+关键解读，日程直接读此文件推送）
    feishu_md = generate_feishu_report(factors, target_date, history=history, data_available=data_available)
    feishu_path = os.path.join(OUT_DIR, f'{target_date}_CFC报告_飞书推送.md')
    with open(feishu_path, 'w', encoding='utf-8') as f:
        f.write(feishu_md)
    print(f"飞书推送版已生成: {feishu_path}")
    
    # 飞书推送（交互式卡片）—— 当日幂等保护
    date_display = f"{target_date[:4]}-{target_date[4:6]}-{target_date[6:]}"
    os.makedirs(_STATE_DIR, exist_ok=True)
    flag_file = os.path.join(_STATE_DIR, f'{target_date}_cfc_pushed.flag')
    
    if no_push:
        print(f"  ⏭️  跳过飞书推送（--no-push）")
    elif os.path.exists(flag_file):
        # 读取标记文件中的时间戳
        try:
            with open(flag_file, 'r', encoding='utf-8') as f:
                ts = f.read().strip()
            print(f"  ℹ️  今日({date_display})已推送过（{ts}），跳过重复推送")
        except:
            print(f"  ℹ️  今日({date_display})已推送过，跳过重复推送")
    elif not (os.environ.get('CFC_PUSH_DIR') or '').strip():
        print("  ⏭️  未配置 CFC_PUSH_DIR，跳过飞书推送（数据与报告已生成）")
    else:
        import sys as _sys
        _sys.path.insert(0, os.environ['CFC_PUSH_DIR'].strip())
        from feishu_card_utils import build_cfc_card
        from feishu_push import push_card_to_feishu
        
        card = build_cfc_card(date_display, factors, data_available=data_available)
        push_ok = push_card_to_feishu(card_dict=card)
        if push_ok:
            # 推送成功，写入标记文件
            try:
                from datetime import datetime as _dt
                with open(flag_file, 'w', encoding='utf-8') as f:
                    f.write(_dt.now().strftime('%Y-%m-%d %H:%M:%S'))
                print(f"  ✅ 推送成功，已写入幂等标记: {flag_file}")
            except Exception as e:
                print(f"  ⚠️  写入幂等标记失败: {e}")
        else:
            print(f"  ⚠️  推送失败，不写入幂等标记（下次可重试）")
    
    # 绘制图表
    chart_path = os.path.join(OUT_DIR, 'factor_trends.png')
    plot_factor_trends(history, chart_path)
    
    return factors

if __name__ == "__main__":
    import sys
    import re
    import argparse
    
    parser = argparse.ArgumentParser(description='CFC结构因子计算')
    parser.add_argument('date', nargs='?', default=None, help='交易日期 YYYYMMDD')
    parser.add_argument('--no-push', action='store_true', help='只生成数据，不推送飞书')
    args = parser.parse_args()
    
    date = args.date if (args.date and re.match(r'^\d{8}$', args.date)) else None
    main(target_date=date, no_push=args.no_push)
