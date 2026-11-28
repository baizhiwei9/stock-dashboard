# -*- coding: utf-8 -*-
"""
CDI峰度（微观结构指数）计算器 v2（优化版）
====================
基于国泰君安《从资金扩散识别微观结构恶化》研报逻辑
（峰度版CDI，命名为"CDI峰度"，与聚类离散度版"CDI聚类"区分）

核心逻辑：
1. 获取目标板块全部成分股
2. 提取日线数据，计算周收益率、周累计成交额
3. 对周收益率做K-Means聚类，分为30个单元
4. 判定加仓单元：周成交额环比增量 > 0
5. 统计各聚类单元加仓频率分布，计算峰度值作为CDI峰度指数
6. 判定：CDI峰度 > 3 = 结构健康；CDI峰度 <= 3 = 微观结构恶化

优化：复用已获取的日线数据，避免重复网络请求
数据源：tushare（需socket强制IPv4）
"""

import socket
socket.setdefaulttimeout(15)

import pandas as pd
import numpy as np
from scipy import stats
from sklearn.cluster import KMeans
import warnings
warnings.filterwarnings('ignore')

# 全局变量：聚类器缓存
_cluster_cache = {}


def calculate_cdi_from_df(stock_df, end_date='20260427', n_clusters=30, condition='A'):
    """
    从已获取的日线数据计算CDI（不重复请求网络）
    
    参数:
    - stock_df: DataFrame, 已获取的日线数据（包含ts_code, trade_date, open, close, amount, vol）
    - end_date: 截止日期字符串
    - n_clusters: 聚类数量，默认30
    - condition: 加仓判定条件，默认'A'（环比增量>0）
    
    返回:
    - cdi: float
    - signal: str ('健康'/'恶化'/'N/A')
    """
    if stock_df is None or stock_df.empty:
        return np.nan, 'N/A'
    
    df = stock_df.copy()
    df['trade_date'] = df['trade_date'].astype(str)
    
    # 样本检查
    unique_stocks = df['ts_code'].unique()
    if len(unique_stocks) < 30:
        return np.nan, 'N/A'
    
    # 数据清洗：剔除amount<=0的停牌记录
    df = df[df['amount'] > 0].copy()
    if df.empty:
        return np.nan, 'N/A'
    
    # 计算周收益率和周成交额
    df['trade_date_dt'] = pd.to_datetime(df['trade_date'])
    df['year_week'] = (df['trade_date_dt'].dt.isocalendar().year.astype(str) + '-W' +
                       df['trade_date_dt'].dt.isocalendar().week.astype(str).str.zfill(2))
    
    # 按股票+周聚合
    weekly_stats = []
    for (ts_code, week_id), group in df.groupby(['ts_code', 'year_week']):
        if len(group) < 2:  # 周内少于2天跳过
            continue
        group = group.sort_values('trade_date')
        first_close = group.iloc[0]['close']
        last_close = group.iloc[-1]['close']
        if first_close > 0:
            week_return = (last_close / first_close - 1)
        else:
            week_return = np.nan
        week_amount = group['amount'].sum()
        weekly_stats.append({
            'ts_code': ts_code,
            'week_id': week_id,
            'return': week_return,
            'amount': week_amount,
            'last_date': group['trade_date'].max()
        })
    
    if not weekly_stats:
        return np.nan, 'N/A'
    
    weekly_df = pd.DataFrame(weekly_stats)
    
    # 至少需要4周数据
    if weekly_df['week_id'].nunique() < 4:
        return np.nan, 'N/A'
    
    # 计算周成交额环比变化（组内）
    weekly_df = weekly_df.sort_values(['ts_code', 'week_id'])
    weekly_df['amount_prev'] = weekly_df.groupby('ts_code')['amount'].shift(1)
    weekly_df['amount_change'] = (weekly_df['amount'] - weekly_df['amount_prev']) / weekly_df['amount_prev'].replace(0, np.nan)
    
    # 获取最近4周的数据用于聚类
    all_weeks = sorted(weekly_df['week_id'].unique())
    recent_weeks = all_weeks[-4:]  # 最近4周
    
    recent_df = weekly_df[weekly_df['week_id'].isin(recent_weeks)].copy()
    if recent_df.empty or recent_df['week_id'].nunique() < 2:
        return np.nan, 'N/A'
    
    # 对最新一周的收益率做K-Means聚类
    latest_week = all_weeks[-1]
    latest_data = recent_df[recent_df['week_id'] == latest_week].copy()
    
    if len(latest_data) < n_clusters:
        return np.nan, 'N/A'
    
    returns = latest_data[['return']].values
    returns = np.nan_to_num(returns, nan=0)
    
    cache_key = f"kmeans_{n_clusters}_{len(unique_stocks)}"
    if cache_key not in _cluster_cache:
        kmeans = KMeans(n_clusters=n_clusters, random_state=42, n_init=10)
        kmeans.fit(returns)
        _cluster_cache[cache_key] = kmeans
    else:
        kmeans = _cluster_cache[cache_key]
    
    latest_data['cluster'] = kmeans.predict(returns)
    
    # 合并聚类标签回全部数据
    recent_df = recent_df.merge(
        latest_data[['ts_code', 'week_id', 'cluster']],
        on=['ts_code', 'week_id'],
        how='left'
    )
    
    # 判定加仓单元（条件A：周成交额环比增量 > 0）
    if condition == 'A':
        recent_df['is_accum'] = recent_df['amount_change'] > 0
    else:
        recent_df['is_accum'] = recent_df['amount_change'] > 0  # 默认条件A
    
    # 计算每个聚类单元的加仓频率
    # 对于最新一周的每个单元，计算有多少比例的股票是加仓的
    latest_accum = recent_df[recent_df['week_id'] == latest_week].copy()
    accum_rate = latest_accum.groupby('cluster')['is_accum'].mean()
    
    if len(accum_rate) < 5:
        return np.nan, 'N/A'
    
    # 计算加仓频率分布的峰度作为CDI
    accum_values = accum_rate.values
    # 峰度计算（使用scipy的excess kurtosis）
    cdi = stats.kurtosis(accum_values, fisher=True)
    
    # 判定信号
    if np.isnan(cdi):
        signal = 'N/A'
    elif cdi > 3:
        signal = '健康'
    else:
        signal = '恶化'
    
    return round(cdi, 2), signal


def get_cdi_signal(cdi):
    """CDI信号判断"""
    if pd.isna(cdi):
        return 'N/A'
    if cdi > 3:
        return '健康'
    else:
        return '恶化'
