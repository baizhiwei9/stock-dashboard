#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
A股相变风险探测与邮件告警系统 v2.0
Phase Transition Risk Detector & Email Alert System

v2.0 新增：
  1. 双向探测 — 风险相变(有序→无序) + 机会相变(无序→有序)
  2. 动态聚类 — 基于滚动相关矩阵的层次聚类，自动识别主题组(如AI组)
  3. 聚类级告警 — 对每个聚类分别做相变探测，输出"哪个组在发生相变"

核心架构：
  数据层 → 动态聚类 → 日频探测层(双向) → 周频探测层(双向) → 双重确认 → 邮件告警(风险/机会)

序参量：
  ψ (序参量强度) = 前5特征值之和 / 总特征值之和  [Ledoit-Wolf收缩去噪]
  ξ (关联长度)   = 相关矩阵中 >0.3 的配对占比 × 股票数
  χ (涨落幅度)   = 特征值分布的标准差

风险相变（有序→无序）：ψ↓ + ξ↑ + χ↑  → "旧秩序瓦解，建议降仓"
机会相变（无序→有序）：ψ↑ + ξ↓ + χ↓  → "新秩序建立，关注布局"

作者: DuMate Quant Architecture
版本: 2.0.0
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# ============================================================================
# 依赖路径解析（2026-11-17 改造）：只服务于“让 DataHub 能 import 到它的层级依赖”，
# 脚本自身不直连任何数据源，取数一律经 DataHub 统一入口由其多源降级决定用哪一级。
# ============================================================================
_HERE = os.path.dirname(os.path.abspath(__file__))
_WS_ROOT = os.path.dirname(_HERE)


def _dep_dirs():
    """按优先级返回候选依赖目录：环境变量 > 会话内 _asdata > workspace/py_deps 等。"""
    cands = []
    env_dirs = os.environ.get('DATAHUB_DEP_DIRS', '')
    for _p in env_dirs.split(os.pathsep):
        if _p.strip():
            cands.append(_p.strip())
    cands.extend([
        os.path.join(_HERE, '_asdata'),
        os.path.join(_WS_ROOT, '_asdata'),
        os.path.join(_WS_ROOT, 'datahub_deps'),
        os.path.join(_HERE, 'py_deps'),
        os.path.join(_WS_ROOT, 'py_deps'),
    ])
    return cands


def _ensure_datahub_paths():
    """把依赖目录与 DataHub 代码库注入 sys.path（幂等）。"""
    if _HERE not in sys.path:
        sys.path.insert(0, _HERE)
    for _p in reversed([p for p in _dep_dirs() if os.path.isdir(p)]):
        if _p not in sys.path:
            sys.path.insert(0, _p)
    hub_cands = []
    env_hub = os.environ.get('DATAHUB_HOME', '')
    if env_hub:
        hub_cands.append(env_hub)
    hub_cands.extend([
        os.path.join(_HERE, 'datahub-three-tier'),
        os.path.join(_WS_ROOT, 'projects', 'datahub-three-tier'),
    ])
    for _p in reversed([p for p in hub_cands if os.path.isdir(p)]):
        if _p not in sys.path:
            sys.path.insert(0, _p)
    _existing = [p for p in hub_cands if os.path.isdir(p)]
    return _existing[0] if _existing else ''


_ensure_datahub_paths()


def _tune_datahub_degradation():
    """调 DataHub 单源超时/重试，让坏源快速失败并降级到下一级（不锁定任何数据源）。

    只动“每源最多等多久”，不改源优先级：用哪一级仍由 DataHub 自己按
    tushare > akshare > web 的降级体系决定。全部可用环境变量覆盖。
    """
    try:
        from data_hub.core import config as _dh_cfg
        _timeout = int(os.environ.get('DH_HTTP_TIMEOUT', '10'))
        _retries = int(os.environ.get('DH_MAX_RETRIES', '1'))
        _dh_cfg.TIMEOUT_CONFIG.http_timeout = _timeout
        _dh_cfg.TIMEOUT_CONFIG.max_retries = _retries
        return {'http_timeout': _timeout, 'max_retries': _retries}
    except Exception as _e:
        print(f"  [WARN] DataHub 超时调优跳过: {str(_e)[:60]}")
        return {}


def _merge_basic_info(daily, basic):
    """合并基础信息；缺 name/industry 列时按可用列降级，绝不因列缺失抛 KeyError。"""
    cols = ['ts_code'] + [c for c in ('name', 'industry') if c in getattr(basic, 'columns', [])]
    if 'name' not in cols:
        print("  [WARN] DataHub 基础信息缺 name 列，改用行情侧代码作为名称占位（不做 ST 过滤）")
    merged = daily.merge(basic[cols], on='ts_code', how='left')
    if 'name' not in merged.columns:
        merged['name'] = merged['ts_code']
    if 'industry' not in merged.columns:
        merged['industry'] = ''
    return merged


import warnings
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.header import Header
from datetime import datetime, timedelta
from typing import Optional, Tuple, List, Dict, Any
import json
import os
import re
import urllib.request
import requests
import time

import numpy as np
import pandas as pd
from scipy.linalg import eigh
from scipy.cluster.hierarchy import linkage, fcluster
from scipy.spatial.distance import squareform


# [baseline-stats] 基线组合统计栏（fail-safe，任何异常返回空值）
def _bs(key, kind='text'):
    try:
        import sys as _b
        _d = '/home/work/dumate/5eaa88f7d2d5403f9ae855f5fcfd7f34/workspace/shared'
        if _d not in _b.path:
            _b.path.insert(0, _d)
        import report_stats as _r
        return _r.segment(key, kind)
    except Exception:
        return [] if kind in ('card', 'lines') else ''


warnings.filterwarnings('ignore')


# ============================================================================
# 第一部分：Ledoit-Wolf 收缩协方差估计
# ============================================================================

class LedoitWolfShrinkage:
    """
    Ledoit-Wolf 收缩协方差估计器

    将样本协方差矩阵向单位矩阵（缩放后）收缩，抑制小样本噪声。
    用于去噪相关矩阵，使特征值谱更接近真实信号结构。
    """

    @staticmethod
    def estimate(cov_matrix: np.ndarray, n_samples: int) -> np.ndarray:
        """
        执行 Ledoit-Wolf 收缩，返回去噪后的相关矩阵。

        Parameters
        ----------
        cov_matrix : np.ndarray, shape (N, N)
            样本协方差矩阵
        n_samples : int
            用于估计 cov_matrix 的样本数（T）

        Returns
        -------
        np.ndarray, shape (N, N)
            收缩后的相关矩阵
        """
        N = cov_matrix.shape[0]
        if N == 0:
            return cov_matrix

        cov_matrix = (cov_matrix + cov_matrix.T) / 2.0
        mu = np.trace(cov_matrix) / N
        target = mu * np.eye(N)

        diff = cov_matrix - target
        pi_hat = np.sum(diff ** 2)
        rho_hat = np.sum(np.diag(diff) ** 2)
        gamma_hat = pi_hat

        if gamma_hat == 0:
            delta = 0.0
        else:
            kappa = (pi_hat - rho_hat) / gamma_hat / max(n_samples, 1)
            delta = max(0.0, min(1.0, kappa))

        shrunk_cov = delta * target + (1.0 - delta) * cov_matrix
        d = np.sqrt(np.diag(shrunk_cov))
        d[d == 0] = 1e-10
        corr_shrunk = shrunk_cov / np.outer(d, d)
        np.fill_diagonal(corr_shrunk, 1.0)
        return np.clip(corr_shrunk, -1.0, 1.0)


# ============================================================================
# 第二部分：相变序参量计算
# ============================================================================

class OrderParameters:
    """
    三个序参量的计算器

    ψ (psi)   - 序参量强度：前5特征值之和 / 总特征值之和
    ξ (xi)    - 关联长度：相关矩阵中 |corr| > 0.3 的配对占比 × 股票数
    χ (chi)   - 涨落幅度：特征值分布的标准差
    """

    PSI_TOP_K = 5
    XI_THRESHOLD = 0.3

    @classmethod
    def compute_all(cls, returns: np.ndarray) -> Tuple[float, float, float]:
        """
        一次性计算三个序参量。

        Parameters
        ----------
        returns : np.ndarray, shape (T, N)
            过去 T 期的收益率矩阵

        Returns
        -------
        (psi, xi, chi) : Tuple[float, float, float]
        """
        T, N = returns.shape
        if T < 2 or N < 2:
            return 0.0, 0.0, 0.0

        # 处理 NaN/Inf：删除含缺失值的列（停牌个股窗口内可能缺数据）
        valid_mask = ~np.any(np.isnan(returns) | np.isinf(returns), axis=0)
        returns = returns[:, valid_mask]
        T, N = returns.shape
        if T < 2 or N < 2:
            return 0.0, 0.0, 0.0

        cov = np.cov(returns, rowvar=False)
        if cov.ndim == 0:
            cov = cov.reshape(1, 1)

        corr_shrunk = LedoitWolfShrinkage.estimate(cov, T)

        # 特征值分解
        eigenvalues = np.sort(eigh(corr_shrunk, eigvals_only=True))[::-1]
        total = np.sum(eigenvalues)
        if total <= 0:
            return 0.0, 0.0, 0.0

        # ψ = 前5特征值占比
        top_k = min(cls.PSI_TOP_K, len(eigenvalues))
        psi = float(np.sum(eigenvalues[:top_k]) / total)

        # ξ = >0.3 配对占比 × N
        upper_tri = corr_shrunk[np.triu_indices(N, k=1)]
        strong_pairs = np.sum(np.abs(upper_tri) > cls.XI_THRESHOLD)
        total_pairs = len(upper_tri)
        xi = float(strong_pairs / total_pairs * N) if total_pairs > 0 else 0.0

        # χ = 特征值标准差
        chi = float(np.std(eigenvalues))

        return psi, xi, chi


# ============================================================================
# 第三部分：动态聚类模块（基于价格相关性的层次聚类）
# ============================================================================

class DynamicClusterer:
    """
    动态聚类器

    基于滚动相关矩阵的层次聚类，自动识别主题组。
    不依赖申万行业标签，纯由价格相关性驱动。

    例如：AI相关股票可能分布在计算机、电子、通信等多个申万行业中，
    但它们的价格相关性高，会自动聚到一组。

    聚类方法：
      1. 计算过去 cluster_window 日的去噪相关矩阵
      2. 将相关矩阵转换为距离矩阵: dist = 1 - |corr|
      3. 层次聚类（Ward linkage）
      4. 按距离阈值切割，得到聚类组

    每隔 recluster_freq 日重新聚类一次（避免每日重算开销）。
    """

    def __init__(self, cluster_window: int = 120, n_clusters: int = 8,
                 recluster_freq: int = 20, min_cluster_size: int = 5):
        """
        Parameters
        ----------
        cluster_window : int
            聚类用的滚动窗口长度（日频交易日数）
        n_clusters : int
            目标聚类数
        recluster_freq : int
            重新聚类的频率（每隔多少个交易日）
        min_cluster_size : int
            最小聚类大小，小于此数的聚类合并到"其他"组
        """
        self.cluster_window = cluster_window
        self.n_clusters = n_clusters
        self.recluster_freq = recluster_freq
        self.min_cluster_size = min_cluster_size

    def cluster(self, returns: np.ndarray, stock_codes: List[str]) -> Dict[str, List[str]]:
        """
        对给定收益率矩阵做层次聚类。

        Parameters
        ----------
        returns : np.ndarray, shape (T, N)
            收益率矩阵
        stock_codes : List[str]
            股票代码列表

        Returns
        -------
        Dict[str, List[str]]
            {cluster_name: [stock_codes]}，如 {"cluster_0": ["600000", ...], ...}
        """
        N = returns.shape[1]
        if N < self.n_clusters:
            return {'cluster_0': stock_codes.copy()}

        # 数据清洗（真实行情会含停牌/新股导致的 NaN/Inf）：
        # 窗口内有效样本占比 <60% 的股票剔除；残留非有限值用列中位数填充，确保相关矩阵有限
        returns = np.asarray(returns, dtype=float)
        finite_mask = np.isfinite(returns)
        valid_frac = finite_mask.sum(axis=0) / max(returns.shape[0], 1)
        keep = valid_frac >= 0.6
        if keep.sum() < self.n_clusters:
            keep = valid_frac >= 0.5
        if keep.sum() < self.n_clusters:
            keep = valid_frac >= 0.3
        returns = returns[:, keep]
        stock_codes = [c for c, k in zip(stock_codes, keep) if k]
        for j in range(returns.shape[1]):
            col = returns[:, j]
            med = np.nanmedian(col[np.isfinite(col)])
            if not np.isfinite(med):
                med = 0.0
            col = np.where(np.isfinite(col), col, med)
            returns[:, j] = col

        # 去噪相关矩阵
        cov = np.cov(returns, rowvar=False)
        if cov.ndim == 0:
            cov = cov.reshape(1, 1)
        corr = LedoitWolfShrinkage.estimate(cov, returns.shape[0])

        # 距离矩阵: dist = 1 - |corr|
        dist_matrix = 1.0 - np.abs(corr)
        np.fill_diagonal(dist_matrix, 0.0)
        dist_matrix = (dist_matrix + dist_matrix.T) / 2.0
        dist_matrix = np.clip(dist_matrix, 0, 2)

        # 层次聚类
        condensed = squareform(dist_matrix, checks=False)
        Z = linkage(condensed, method='ward')
        labels = fcluster(Z, t=self.n_clusters, criterion='maxclust')

        # 组织聚类结果
        clusters: Dict[int, List[str]] = {}
        for i, label in enumerate(labels):
            if label not in clusters:
                clusters[label] = []
            clusters[label].append(stock_codes[i])

        # 合并小聚类到"其他"组
        result: Dict[str, List[str]] = {}
        others: List[str] = []
        cluster_idx = 0
        for label, codes in sorted(clusters.items(), key=lambda x: -len(x[1])):
            if len(codes) >= self.min_cluster_size:
                result[f'cluster_{cluster_idx}'] = codes
                cluster_idx += 1
            else:
                others.extend(codes)

        if others:
            result[f'cluster_{cluster_idx}'] = others

        return result

    def run_rolling(self, price_df: pd.DataFrame) -> Dict[pd.Timestamp, Dict[str, List[str]]]:
        """
        滚动聚类：每隔 recluster_freq 日重新聚类一次。

        Parameters
        ----------
        price_df : pd.DataFrame
            日频复权收盘价

        Returns
        -------
        Dict[pd.Timestamp, Dict[str, List[str]]]
            {日期: {cluster_name: [stocks]}}
        """
        returns = np.log(price_df / price_df.shift(1)).dropna(how='all')
        dates = price_df.index.tolist()
        stock_codes = list(price_df.columns)
        cluster_history: Dict[pd.Timestamp, Dict[str, List[str]]] = {}

        last_cluster: Optional[Dict[str, List[str]]] = None
        for i, dt in enumerate(dates):
            if i < self.cluster_window:
                continue
            if i % self.recluster_freq != 0 and last_cluster is not None:
                cluster_history[dt] = last_cluster
                continue

            window_returns = returns.iloc[i - self.cluster_window:i].values
            last_cluster = self.cluster(window_returns, stock_codes)
            cluster_history[dt] = last_cluster

        return cluster_history

    def describe_clusters(self, price_df: pd.DataFrame,
                         clusters: Dict[str, List[str]],
                         stock_labels: Optional[Dict[str, str]] = None,
                         stock_names: Optional[Dict[str, str]] = None,
                         daily_results: Optional[Dict[str, pd.DataFrame]] = None) -> Dict[str, dict]:
        """
        为每个聚类生成语义描述。

        Parameters
        ----------
        price_df : pd.DataFrame
            日频复权收盘价（用于计算聚类内部相关性）
        clusters : Dict[str, List[str]]
            {cluster_name: [stock_codes]} 聚类结果
        stock_labels : Optional[Dict[str, str]]
            {stock_code: label} 股票标签映射（如申万行业、主题分类）。
            如果提供，会统计聚类内各标签分布，生成"AI:15, 新能源:5"这样的描述。
            如果不提供（真实部署时），纯靠统计特征描述。

        Returns
        -------
        Dict[str, dict]
            {cluster_name: {
                'n_stocks': int,
                'avg_corr': float,         # 聚类内部平均相关系数
                'top_stocks': list,         # 代表性成分股（前5个）
                'label_distribution': str,  # 标签分布描述
                'description': str,         # 完整可读描述
                'cohesion': str,            # 内聚度等级：高/中/低
                'risk_score': float,        # 相变风险评分 0-100
                'opportunity_score': float, # 相变机会评分 0-100
                'action': str,              # 操作建议：回避/观望/关注/布局
                'weight': str,              # 建议权重：如 "0%", "20%", "50%"
            }}
        """
        returns = np.log(price_df / price_df.shift(1)).dropna(how='all')
        descriptions = {}

        for cname, stocks in clusters.items():
            n = len(stocks)
            if n == 0:
                continue

            # 计算聚类内部平均相关系数
            if n >= 2 and all(s in returns.columns for s in stocks):
                sub_returns = returns[stocks].dropna()
                if len(sub_returns) > 30:
                    corr_matrix = sub_returns.corr().values
                    # 取上三角（不含对角线）
                    upper_indices = np.triu_indices(n, k=1)
                    avg_corr = float(np.mean(np.abs(corr_matrix[upper_indices])))
                else:
                    avg_corr = 0.0
            else:
                avg_corr = 0.0

            # 内聚度等级
            if avg_corr > 0.5:
                cohesion = '高'
            elif avg_corr > 0.3:
                cohesion = '中'
            else:
                cohesion = '低'

            # 代表性成分股（前5个，优先展示中文证券名）
            if stock_names:
                top_stocks = [stock_names.get(s, s) for s in stocks[:min(5, n)]]
            else:
                top_stocks = stocks[:min(5, n)]

            # 完整成分股名单（优先展示中文证券名，用于风险/预警卡片展示）
            if stock_names:
                member_names = [stock_names.get(s, s) for s in stocks]
            else:
                member_names = list(stocks)

            # 标签分布
            label_dist = {}
            if stock_labels:
                for s in stocks:
                    lbl = stock_labels.get(s, '其他')
                    label_dist[lbl] = label_dist.get(lbl, 0) + 1
                # 按数量排序，取前3
                sorted_labels = sorted(label_dist.items(), key=lambda x: -x[1])
                label_str = ', '.join(f'{lbl}:{cnt}' for lbl, cnt in sorted_labels[:3])
                # 生成主题中文名（如"电子+医药组"，供卡片直接展示，不含 cluster 代码）
                if len(sorted_labels) == 1:
                    theme = f'{sorted_labels[0][0]}组'
                elif sorted_labels[0][1] / n > 0.7:
                    theme = f'{sorted_labels[0][0]}主导组'
                else:
                    top2 = [sorted_labels[0][0], sorted_labels[1][0]] if len(sorted_labels) > 1 else [sorted_labels[0][0]]
                    theme = f'{top2[0]}+{top2[1]}组' if len(top2) > 1 else f'{top2[0]}组'
            else:
                label_str = '无标签'
                # 纯统计特征命名
                if avg_corr > 0.6:
                    theme = f'高内聚组(ρ={avg_corr:.2f})'
                elif avg_corr > 0.3:
                    theme = f'中关联组(ρ={avg_corr:.2f})'
                else:
                    theme = f'松散组(ρ={avg_corr:.2f})'

            # 完整描述
            desc = f'{theme} | {n}只 | 内聚{cohesion}(ρ={avg_corr:.2f}) | 代表: {", ".join(top_stocks)}'

            # ---- 相变评分与操作建议 ----
            risk_score = 0.0
            opp_score = 0.0
            action = '观望'
            weight = '0%'
            data_sufficient = True

            if daily_results and cname in daily_results:
                ddf = daily_results[cname]
                if len(ddf) > 0:
                    row = ddf.iloc[-1]
                    # 数据充分性：z-score 三值任一为 NaN（标定窗口不足）→ 标记"数据不足"
                    z_insufficient = any(pd.isna(row.get(k)) for k in ('z_psi', 'z_xi', 'z_chi'))
                    data_sufficient = not z_insufficient
                    # NaN 安全读取：仅当数据不足时按 0 兜底展示，方向不据此下结论
                    _raw_psi = row.get('z_psi', np.nan)
                    _raw_xi = row.get('z_xi', np.nan)
                    _raw_chi = row.get('z_chi', np.nan)
                    z_psi = float(_raw_psi) if pd.notna(_raw_psi) else 0.0
                    z_xi = float(_raw_xi) if pd.notna(_raw_xi) else 0.0
                    z_chi = float(_raw_chi) if pd.notna(_raw_chi) else 0.0
                    delta_z_psi = float(row.get('delta_z_psi', 0) or 0)

                    # 风险评分 (0-100): psi下降 + xi上升 + chi上升 → 高风险
                    # 乘数 ×20：1σ 偏差 = 20 分，使中等信号即可触发有效建议
                    risk_psi = max(0, min(40, -z_psi * 20))       # z_psi 越负越危险
                    risk_xi = max(0, min(30, z_xi * 20))           # z_xi 越正越危险
                    risk_chi = max(0, min(30, z_chi * 20))         # z_chi 越正越危险
                    risk_score = min(100, risk_psi + risk_xi + risk_chi)

                    # 机会评分 (0-100): psi上升 + xi下降 + chi下降 → 高机会
                    opp_psi = max(0, min(40, z_psi * 20))          # z_psi 越正越有机会
                    opp_xi = max(0, min(30, -z_xi * 20))           # z_xi 越负越有机会
                    opp_chi = max(0, min(30, -z_chi * 20))         # z_chi 越负越有机会
                    opp_score = min(100, opp_psi + opp_xi + opp_chi)

                    # 操作建议与权重（门槛下调：关注 25 / 布局 45）
                    # 数据不足时不冒充"观望"，明确标记，避免误导方向判断
                    if z_insufficient:
                        action = '数据不足'
                        weight = '—'
                    elif risk_score >= 60:
                        action = '回避'
                        weight = '0%'
                    elif risk_score >= 30:
                        action = '减仓'
                        weight = '10%'
                    elif opp_score >= 45:
                        action = '布局'
                        weight = '50-70%'
                    elif opp_score >= 25:
                        action = '关注'
                        weight = '20-30%'
                    else:
                        action = '观望'
                        weight = '0%'

            descriptions[cname] = {
                'n_stocks': n,
                'avg_corr': avg_corr,
                'top_stocks': top_stocks,
                'member_names': member_names,
                'label_distribution': label_str,
                'theme': theme,
                'cohesion': cohesion,
                'description': desc,
                'risk_score': round(risk_score, 1),
                'opportunity_score': round(opp_score, 1),
                'action': action,
                'weight': weight,
                'data_sufficient': data_sufficient,
            }

        return descriptions


# ============================================================================
# 第四部分：双向日频探测层
# ============================================================================

class DailyDetector:
    """
    双向日频相变探测器

    【风险提前发现 — 现役口径，状态质地层增强】
    原 z-score 三条件（delta_z_psi<-2σ & z_xi>2 & z_chi>2）对重大回撤全程 0 触发，
    经 2025-01~2026-10 两板 16 个重大回撤事件（板块等权指数连续 dd>=3% 且深度>=8%）
的质地面板实证标定后，改用"强趋势后记忆走弱 + 量能异动 + 仍处近峰"的质地信号。
    两档分工明确，强信号档恒为预警档子集：
       warn_risk  = drift20 > 5% 且 ac_slope < 0 且 idx_dd >= -3% 且 vol_ratio > 1.0
                    （预警档：保覆盖，要求指数仍处近峰区，避免下跌途中追认）
       alert_risk = warn_risk 且 ac_primary >= 0.5
                    （强信号档：保精确，长窗 AC 仍处强记忆，即"拐头"而非"已崩塌"）
    含义：20 日累计涨幅已高（趋势拥挤）后，状态记忆 AC 由增强转为走弱、指数尚未跌破近峰
    （idx_dd >= -3%），同时成交放量（分歧放大/资金撤离），即"涨着涨着记忆断了"——是回撤
    前的典型质地。近峰约束确保信号带提前量而非下跌途中追认；强信号档再要求长窗 AC 仍强，
    把"拐头"与"已崩塌"分开保精确。无成交量数据时量能条件自动放行，无指数信息时近峰
    条件放行，保证信号在缺列场景仍可用。

    机会相变（无序→有序，次级目标）：记忆重建 + 量能配合 + 处于混沌/形成期
      alert_opportunity = ac_slope > 0.15 且 vol_ratio > 1.05 且 stage ∈ {混沌期, 形成中}
      含义：新秩序只能从"混沌/形成"中长出来（成熟期 AC 回升是趋势中继而非新秩序），
      叠加 AC 明显回升与放量（前向 20 日收益优于板块基准）。

    兼容说明：原 z-score 版信号保留在 alert_risk_z / warn_risk_z /
    alert_opportunity_z 三列，便于对照与审计；主列 alert_risk / warn_risk /
    alert_opportunity 的列名与 dtype(bool) 保持不变，下游卡片、邮件、回测无需改动。
    """

    WINDOW = 60
    # 滚动z-score标定窗口。252日需 WINDOW+2*ZSCORE=564 个交易日才出非NaN值，
    # 远超当前数据深度(约464日)导致评分恒为0；下调至120日（约半年基准，
    # 需 300 个交易日即可出值），使风险评分真正参与计算。
    ZSCORE_WINDOW = 120

    # 风险强信号阈值（三条件AND）
    RISK_Z_XI = 2.0
    RISK_Z_CHI = 2.0
    # 风险预警阈值：z_xi > 1.5 即触发预警（联动卡片状态与聚类风险评分）
    WARN_Z_XI = 1.5
    # 机会阈值 — 宽于风险阈值，因为z-score基线包含有序态数据使均值偏高
    OPP_Z_XI = 0.0    # z_xi < 0 (从高位开始下降)
    OPP_Z_CHI = 0.0   # z_chi < 0 (从高位开始下降)

    # ---- 质地增强风险/机会阈值（现役口径，2025-01~2026-10 两板 16 事件标定）----
    # 口径与四指标（覆盖率>=2/3、中位领先>=3日、精确率>=0.5、信号日占比<=20%）见
    # verify_risk_lead.py / rule_search.py。两档分工：预警档保覆盖（不漏），
    # 强信号档保精确（记忆拐头/断裂确认，恒为预警档子集）。
    # 阈值基于单一样本标定，并做过分年度稳定性检验；更长历史二次校验仍是上线前建议项。
    RISK_DRIFT_WARN = 5.0        # 预警档：20日漂移下限(%)
    RISK_AC_SLOPE_WARN = 0.0     # 预警档：AC 走弱阈值（ac_slope < 0 即记忆回落）
    RISK_IDX_DD_MIN = -0.03      # 预警档：等权指数距峰值回撤下限（仍处近峰区才预警）
    RISK_AC_PRIMARY_MIN = 0.5    # 强信号档：长窗 AC 仍处强记忆（走弱=拐头而非已崩塌）
    RISK_VOL_MIN = 1.0           # 放量下限（量比）
    OPP_AC_SLOPE_MIN = 0.15      # 机会档：AC 上升下限
    OPP_VOL_MIN = 1.05           # 机会档：放量下限
    OPP_STAGES = ('混沌期', '形成中')  # 机会档：新秩序只从混沌/形成期长出来

    @classmethod
    def run(cls, price_df: pd.DataFrame,
            param_override: Optional[pd.DataFrame] = None,
            volume_df: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        """
        执行双向日频探测。

        Parameters
        ----------
        price_df : pd.DataFrame
            日频复权收盘价
        param_override : Optional[pd.DataFrame]
            如果提供，直接使用其中的 psi/xi/chi 列（index须与price_df对齐），
            跳过协方差计算。用于回测验证。
        volume_df : Optional[pd.DataFrame]
            与 price_df 同口径的日频成交量（可选）。提供时叠加"状态质地"层
            （量能维度），否则量能列标为"无数据"，其余质地维度仍可计算。

        Returns
        -------
        pd.DataFrame
            在原有序参量/z-score/告警列基础上，追加状态质地层列：
            dz_psi_5 / stage / order_state / ac*_l* / ac_primary / ac_fast /
            ac_slope / ac_level / ac_trend / vol_ratio / vol_state /
            disp / disp_z / disp_slope / disp_state / drift20 / drift_state /
            signal / state_action / state_weight / state_reason / texture
        """
        all_dates = price_df.index.tolist()
        records = []

        if param_override is not None:
            # 使用覆盖的序参量
            for dt in all_dates:
                if dt in param_override.index:
                    row = param_override.loc[dt]
                    records.append({
                        'date': dt,
                        'psi': float(row['psi']), 'xi': float(row['xi']), 'chi': float(row['chi']),
                        'z_psi': np.nan, 'z_xi': np.nan, 'z_chi': np.nan,
                        'delta_z_psi': np.nan,
                        'alert_risk': False, 'alert_opportunity': False
                    })
                else:
                    records.append({
                        'date': dt,
                        'psi': np.nan, 'xi': np.nan, 'chi': np.nan,
                        'z_psi': np.nan, 'z_xi': np.nan, 'z_chi': np.nan,
                        'delta_z_psi': np.nan,
                        'alert_risk': False, 'alert_opportunity': False
                    })
        else:
            returns = np.log(price_df / price_df.shift(1)).dropna(how='all')
            for i, dt in enumerate(all_dates):
                if i < cls.WINDOW + cls.ZSCORE_WINDOW:
                    records.append({
                        'date': dt,
                        'psi': np.nan, 'xi': np.nan, 'chi': np.nan,
                        'z_psi': np.nan, 'z_xi': np.nan, 'z_chi': np.nan,
                        'delta_z_psi': np.nan,
                        'alert_risk': False, 'alert_opportunity': False
                    })
                    continue
                window_returns = returns.iloc[i - cls.WINDOW:i].values
                psi, xi, chi = OrderParameters.compute_all(window_returns)
                records.append({
                    'date': dt,
                    'psi': psi, 'xi': xi, 'chi': chi,
                    'z_psi': np.nan, 'z_xi': np.nan, 'z_chi': np.nan,
                    'delta_z_psi': np.nan,
                    'alert_risk': False, 'alert_opportunity': False
                })

        df = pd.DataFrame(records).set_index('date')

        # 滚动 z-score
        for col, zcol in [('psi', 'z_psi'), ('xi', 'z_xi'), ('chi', 'z_chi')]:
            rm = df[col].rolling(cls.ZSCORE_WINDOW).mean()
            rs = df[col].rolling(cls.ZSCORE_WINDOW).std()
            df[zcol] = (df[col] - rm) / rs.replace(0, np.nan)

        df['delta_z_psi'] = df['z_psi'].diff()
        delta_std = df['delta_z_psi'].rolling(60).std()

        # 原 z-score 风险强信号：ψ↓ + ξ↑ + χ↑（三条件AND），保留为 *_z 列用于对照/审计
        df['alert_risk_z'] = (
            (df['delta_z_psi'] < -2.0 * delta_std) &
            (df['z_xi'] > cls.RISK_Z_XI) &
            (df['z_chi'] > cls.RISK_Z_CHI)
        )

        # 原 z-score 风险预警：ξ 快速放大（z_xi > WARN_Z_XI），保留为 *_z 列
        df['warn_risk_z'] = (df['z_xi'] > cls.WARN_Z_XI)

        # 原 z-score 机会相变：ψ↑ + ξ↓ + χ↓，保留为 *_z 列
        df['alert_opportunity_z'] = (
            (df['delta_z_psi'] > 2.0 * delta_std) &
            (df['z_xi'] < cls.OPP_Z_XI) &
            (df['z_chi'] < cls.OPP_Z_CHI)
        )

        # 主列先以 z-score 结果占位（质地层成功时随后被质地信号覆盖），
        # 保证任何路径下 alert_risk / warn_risk / alert_opportunity 三列都存在且为 bool。
        df['alert_risk'] = df['alert_risk_z'].fillna(False).astype(bool)
        df['warn_risk'] = df['warn_risk_z'].fillna(False).astype(bool)
        df['alert_opportunity'] = df['alert_opportunity_z'].fillna(False).astype(bool)

        # ---- 状态质地层：四阶段 + AC/量能/离散度 + 决策矩阵（不改动上方既有列）----
        texture_ok = True
        try:
            df = StateTextureJudge.augment(df, price_df=price_df, volume_df=volume_df)
        except Exception as e:
            texture_ok = False
            print(f"  [StateTexture] 质地判定失败，跳过（不影响原聚/散输出）: {str(e)[:80]}")

        # ---- 质地增强风险信号：仅在质地层可用时覆盖主列（列名/dtype 不变，下游零改动）----
        if texture_ok:
            try:
                df = cls.apply_texture_signals(df)
            except Exception as e:
                print(f"  [TextureSignal] 质地信号计算失败，回退原 z-score 信号: {str(e)[:80]}")

        return df

    # ------------------------------------------------------------------
    # 质地增强信号（现役口径）
    # ------------------------------------------------------------------
    @classmethod
    def apply_texture_signals(cls, df: pd.DataFrame) -> pd.DataFrame:
        """用状态质地层（趋势漂移 drift20 / AC 记忆 ac_slope+ac_primary / 近峰 idx_dd /
        量能 vol_ratio）重定义风险与机会主列，实现"提前发现风险"。两档分工：

        - warn_risk  = drift20 > 5% & ac_slope < 0 & idx_dd >= -3% & vol_ratio > 1.0
                       （预警档：保覆盖，指数仍在峰值附近时给出，是"提前"而非事后追认）
        - alert_risk = warn_risk & ac_primary >= 0.5
                       （强信号档：长窗 AC 仍处强记忆——即"拐头"而非已崩塌，保精确且
                        领先天数更长；恒为 warn 的子集，两级不会自相矛盾）
        - alert_opportunity = ac_slope > 0.15 & vol_ratio > 1.05 & stage ∈ {混沌期, 形成中}

        缺失量能数据（vol_ratio 全为 NaN）时量能条件自动放行，保证无成交量场景仍可用；
        idx_dd 缺失时近峰条件放行。质地列完全不可用（drift20/ac_slope 全 NaN）时不做覆盖，
        保留调用方写入的信号。追加审计列：risk_lead_score(0/1/2)、risk_reason、opp_reason。
        """
        drift = df.get('drift20')
        acs = df.get('ac_slope')
        if drift is None or acs is None:
            return df
        drift = drift.astype(float)
        acs = acs.astype(float)
        if drift.isna().all() and acs.isna().all():
            return df
        vr = df.get('vol_ratio')
        vr = vr.astype(float) if vr is not None else pd.Series(np.nan, index=df.index)
        acp = df.get('ac_primary')
        acp = acp.astype(float) if acp is not None else pd.Series(np.nan, index=df.index)
        idd = df.get('idx_dd')
        idd = idd.astype(float) if idd is not None else pd.Series(np.nan, index=df.index)
        stage = df.get('stage')
        if stage is None:
            stage = pd.Series('数据不足', index=df.index)

        vol_ok = (vr > cls.RISK_VOL_MIN) | vr.isna()          # 无成交量时放行
        near_peak = (idd >= cls.RISK_IDX_DD_MIN) | idd.isna()  # 无指数信息时放行
        warn = (drift > cls.RISK_DRIFT_WARN) & (acs < cls.RISK_AC_SLOPE_WARN) & vol_ok & near_peak
        alert = warn & (acp >= cls.RISK_AC_PRIMARY_MIN)
        opp = ((acs > cls.OPP_AC_SLOPE_MIN) & ((vr > cls.OPP_VOL_MIN) | vr.isna())
               & stage.isin(cls.OPP_STAGES))

        df['alert_risk'] = alert.fillna(False).astype(bool)
        df['warn_risk'] = warn.fillna(False).astype(bool)
        df['alert_opportunity'] = opp.fillna(False).astype(bool)

        df['risk_lead_score'] = np.where(
            df['alert_risk'], 2, np.where(df['warn_risk'], 1, 0)).astype(int)
        df['risk_reason'] = [
            cls._risk_reason(dr, sc, ac, vv)
            for dr, sc, ac, vv in zip(drift, df['risk_lead_score'], acs, vr)]
        df['opp_reason'] = [cls._opp_reason(ac, vv, st)
                            for ac, vv, st in zip(acs, vr, stage)]
        return df

    @staticmethod
    def _risk_reason(drift, score, ac_slope, vol_ratio) -> str:
        """生成风险触发说明（供卡片/日志审计）。"""
        if score <= 0 or pd.isna(drift) or pd.isna(ac_slope):
            return ''
        tag = '强信号' if score == 2 else '预警'
        txt = f'{tag}｜20日漂移{drift:+.1f}%｜AC斜率{ac_slope:+.2f}'
        if not pd.isna(vol_ratio):
            txt += f'｜量比{vol_ratio:.2f}'
        tail = ('（高位涨幅后记忆拐头/断裂 + 量能异动 → 瓦解风险确认）' if score == 2
                else '（高位涨幅后记忆走弱 + 量能异动 → 瓦解风险升温）')
        return txt + tail

    @staticmethod
    def _opp_reason(ac_slope, vol_ratio, stage='') -> str:
        """生成机会触发说明（供卡片/日志审计）。"""
        if pd.isna(ac_slope) or ac_slope <= DailyDetector.OPP_AC_SLOPE_MIN:
            return ''
        if stage and stage not in DailyDetector.OPP_STAGES:
            return ''
        txt = f'机会｜AC斜率{ac_slope:+.2f}'
        if not pd.isna(vol_ratio):
            txt += f'｜量比{vol_ratio:.2f}'
        if stage:
            txt += f'｜阶段{stage}'
        return txt + '（记忆重建+量能配合 → 新秩序酝酿）'


# ============================================================================
# 第五部分：双向周频探测层
# ============================================================================

class WeeklyDetector:
    """
    双向周频相变探测器

    风险确认：z_psi_w < -1.0 且 z_xi_w > 1.5 且 z_chi_w > 1.5
    机会确认：z_psi_w > +1.0 且 z_xi_w < -1.5 且 z_chi_w < -1.5
    """

    WINDOW = 60
    ZSCORE_WINDOW = 20  # 周频z-score窗口（总数据约135周，60周窗口过大）

    RISK_Z_PSI_W = -1.0
    RISK_Z_XI_W = 1.5
    RISK_Z_CHI_W = 1.5
    OPP_Z_PSI_W = 1.0
    OPP_Z_XI_W = 0.0   # z_xi_w < 0 (从高位下降)
    OPP_Z_CHI_W = 0.0  # z_chi_w < 0 (从高位下降)

    @classmethod
    def run(cls, price_df: pd.DataFrame,
            param_override: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        """
        执行双向周频探测。

        Parameters
        ----------
        price_df : pd.DataFrame
            周频（周五收盘）复权收盘价
        param_override : Optional[pd.DataFrame]
            如果提供，直接使用其中的 psi_w/xi_w/chi_w 列。

        Returns
        -------
        pd.DataFrame
        """
        all_dates = price_df.index.tolist()
        records = []

        if param_override is not None:
            for dt in all_dates:
                if dt in param_override.index:
                    row = param_override.loc[dt]
                    records.append({
                        'date': dt,
                        'psi_w': float(row['psi_w']), 'xi_w': float(row['xi_w']), 'chi_w': float(row['chi_w']),
                        'z_psi_w': np.nan, 'z_xi_w': np.nan, 'z_chi_w': np.nan,
                        'confirm_risk': False, 'confirm_opportunity': False
                    })
                else:
                    records.append({
                        'date': dt,
                        'psi_w': np.nan, 'xi_w': np.nan, 'chi_w': np.nan,
                        'z_psi_w': np.nan, 'z_xi_w': np.nan, 'z_chi_w': np.nan,
                        'confirm_risk': False, 'confirm_opportunity': False
                    })
        else:
            returns = np.log(price_df / price_df.shift(1)).dropna(how='all')
            for i, dt in enumerate(all_dates):
                if i < cls.WINDOW + cls.ZSCORE_WINDOW:
                    records.append({
                        'date': dt,
                        'psi_w': np.nan, 'xi_w': np.nan, 'chi_w': np.nan,
                        'z_psi_w': np.nan, 'z_xi_w': np.nan, 'z_chi_w': np.nan,
                        'confirm_risk': False, 'confirm_opportunity': False
                    })
                    continue
                window_returns = returns.iloc[i - cls.WINDOW:i].values
                psi, xi, chi = OrderParameters.compute_all(window_returns)
                records.append({
                    'date': dt,
                    'psi_w': psi, 'xi_w': xi, 'chi_w': chi,
                    'z_psi_w': np.nan, 'z_xi_w': np.nan, 'z_chi_w': np.nan,
                    'confirm_risk': False, 'confirm_opportunity': False
                })

        df = pd.DataFrame(records).set_index('date')

        for col, zcol in [('psi_w', 'z_psi_w'), ('xi_w', 'z_xi_w'), ('chi_w', 'z_chi_w')]:
            rm = df[col].rolling(cls.ZSCORE_WINDOW).mean()
            rs = df[col].rolling(cls.ZSCORE_WINDOW).std()
            df[zcol] = (df[col] - rm) / rs.replace(0, np.nan)

        # 风险确认
        df['confirm_risk'] = (
            (df['z_psi_w'] < cls.RISK_Z_PSI_W) &
            (df['z_xi_w'] > cls.RISK_Z_XI_W) &
            (df['z_chi_w'] > cls.RISK_Z_CHI_W)
        )

        # 机会确认
        df['confirm_opportunity'] = (
            (df['z_psi_w'] > cls.OPP_Z_PSI_W) &
            (df['z_xi_w'] < cls.OPP_Z_XI_W) &
            (df['z_chi_w'] < cls.OPP_Z_CHI_W)
        )

        return df


# ============================================================================
# 第五点四部分：状态质地判定层（State Texture）—— 四阶段状态机 + 质地 + 决策矩阵
# ----------------------------------------------------------------------------
# 目的：原相变层只输出"聚/散"二值，涨也聚、跌也聚，无区分度。
#       本层在相变序参量之上追加三个"质地"维度（AC 记忆 / 量能 / 内部离散度），
#       输出四阶段标签（形成中/成熟期/瓦解期/混沌期）与可交易决策。
#
# 口径来源：基于 464 个交易日、200 只代表股的市场级序列实证标定
#   - z_psi 近 5 日变化 dz5：p10=-0.65 / p90=0.94  → DZ_TH=0.5
#   - AC(lag1) 近饱和（40 日 lag1 均值 0.93、标准差 0.09）区分度低
#     → lag1 仅作确认，主判据用 lag5（40 日 lag5 均值 0.63、标准差 0.37）
#   - disp_z：p10=-1.24 / p90=1.66 → DISP_EXTREME=-1.5（约 8% 分位）
#   - drift20：p10=-4.9% / p50=5.9% / p90=14.8% → DRIFT_FLAT=3%
#   所有阈值均带 [待回测] 标注，可据自身数据分位调整。
# ============================================================================


class StateTextureConfig:
    """状态质地判定配置。所有阈值均可在回测中按分位调整（标注 [待回测]）。"""

    # ---- AC 自相关窗口（硬约束：<= 40 个交易日）----
    AC_WINDOW_MAX = 40           # 硬上限，超过则抛错（用户明确要求 <= 40 日）
    AC_WINDOWS = (20, 40)        # 短窗管 timing，长窗管 regime
    AC_LAGS = (1, 5)             # lag1 作确认，lag5 作主判据
    AC_TARGET = 'z_psi'          # 默认对相变序参量 z_psi 取 AC（'ret' 可切收益序列）

    # ---- AC 导数分档 [待回测] ----
    AC_HIGH = 0.60               # AC 高位阈值
    AC_LOW = 0.20                # AC 低位阈值
    AC_SLOPE_LOOKBACK = 5        # AC 导数回看天数（<= 40）
    AC_SLOPE_UP = 0.15           # 导数 >= 此值 → 上升
    AC_SLOPE_DOWN = -0.15        # 导数 <= 此值 → 拐头
    AC_SLOPE_BREAK = -0.40       # 导数 <= 此值 → 断裂

    # ---- 相变四阶段状态机 [待回测] ----
    Z_HI = 1.00                  # 聚 阈值（z_psi >= 此值视为聚）
    Z_LO = 0.00                  # 散 阈值（z_psi <  此值视为散）
    DZ_WINDOW = 5                # 序参量变化窗口
    DZ_TH = 0.50                 # 变化显著阈值

    # ---- 量能 [待回测] ----
    VOL_MA = 20                  # 相对均量基准（20 日均量）
    VOL_SMOOTH = 5               # 量比平滑
    VOL_HEAVY = 1.20             # 放量阈值
    VOL_LIGHT = 0.80             # 缩量阈值

    # ---- 聚类内部离散度 [待回测] ----
    DISP_BASE_WINDOW = 60        # 离散度 z-score 标定窗口
    DISP_SLOPE_LOOKBACK = 5      # 离散度变化回看天数
    DISP_SLOPE_TH = 0.50         # 收窄/扩张判定阈值
    DISP_EXTREME = -1.5          # 极低阈值（"窒息"）

    # ---- 漂移（区分涨的聚 / 跌的聚）[待回测] ----
    DRIFT_WINDOW = 20            # 等权指数累计收益窗口
    DRIFT_FLAT = 3.0             # 横盘带（%）


# 四阶段标签
STAGE_FORMING = '形成中'    # 散 -> 聚 的过渡（启动意义）
STAGE_MATURE = '成熟期'     # 聚且稳定（追高风险）
STAGE_DECAY = '瓦解期'      # 聚 -> 散 的过渡（风险信号）
STAGE_CHAOS = '混沌期'      # 持续散（无主线）
STAGE_NA = '数据不足'


def _rolling_autocorr(series: pd.Series, window: int, lag: int) -> pd.Series:
    """滚动自相关系数 AC(window, lag)。窗口硬约束 <= 40。"""
    if window > StateTextureConfig.AC_WINDOW_MAX:
        raise ValueError(
            f"AC 窗口 window={window} 超过硬上限 "
            f"{StateTextureConfig.AC_WINDOW_MAX} 个交易日")
    if lag < 1 or lag >= window:
        raise ValueError(f"lag={lag} 必须满足 1 <= lag < window={window}")
    x = pd.Series(series).astype(float).values
    n = len(x)
    out = np.full(n, np.nan)
    for i in range(n):
        if i + 1 < window:
            continue
        seg = x[i + 1 - window: i + 1]
        if np.isnan(seg).any():
            continue
        a = seg[:-lag]
        b = seg[lag:]
        if a.std() == 0 or b.std() == 0:
            continue
        out[i] = np.corrcoef(a, b)[0, 1]
    return pd.Series(out, index=series.index)


def _volume_ratio_series(volume_df: pd.DataFrame,
                         ma: int = StateTextureConfig.VOL_MA,
                         smooth: int = StateTextureConfig.VOL_SMOOTH) -> pd.Series:
    """量比序列：全样本成交量之和 / 其 ma 日均量（分子分母同口径），再平滑。"""
    total = volume_df.sum(axis=1, min_count=1)
    base = total.rolling(ma, min_periods=max(3, ma // 2)).mean()
    ratio = total / base.replace(0, np.nan)
    return ratio.rolling(smooth, min_periods=1).mean()


def _dispersion_series(price_df: pd.DataFrame,
                       base_window: int = StateTextureConfig.DISP_BASE_WINDOW,
                       slope_lookback: int = StateTextureConfig.DISP_SLOPE_LOOKBACK):
    """聚类内部离散度：横截面日收益标准差，及其相对自身历史的 z 分数与斜率。"""
    returns = np.log(price_df / price_df.shift(1))
    disp = returns.std(axis=1, ddof=1)
    mp = max(10, base_window // 3)
    base_m = disp.rolling(base_window, min_periods=mp).mean()
    base_s = disp.rolling(base_window, min_periods=mp).std()
    disp_z = (disp - base_m) / base_s.replace(0, np.nan)
    disp_slope = disp_z - disp_z.shift(slope_lookback)
    return disp, disp_z, disp_slope


def _drift_series(price_df: pd.DataFrame,
                  window: int = StateTextureConfig.DRIFT_WINDOW) -> pd.Series:
    """等权指数漂移：window 日累计收益（%），用于区分涨的聚 / 跌的聚。"""
    returns = np.log(price_df / price_df.shift(1))
    ew = returns.mean(axis=1)
    cum = ew.rolling(window, min_periods=window).sum()
    return (np.exp(cum) - 1.0) * 100.0


def _index_dd_series(price_df: pd.DataFrame) -> pd.Series:
    """等权指数距历史峰值的回撤（<=0 的小数），用于“近峰”判定：
    风险预警只在指数仍处峰值附近（尚未确认下跌）时给出，保证是“提前”而非事后追认。"""
    r = price_df.pct_change().mean(axis=1, skipna=True).fillna(0.0)
    idx = (1.0 + r).cumprod()
    return idx / idx.cummax() - 1.0


class StateTextureJudge:
    """第三层：状态质地判定与决策矩阵。"""

    # ---------------- 分档工具 ----------------
    @staticmethod
    def classify_ac_trend(slope) -> str:
        if slope is None or pd.isna(slope):
            return 'NA'
        cfg = StateTextureConfig
        if slope <= cfg.AC_SLOPE_BREAK:
            return '断裂'
        if slope <= cfg.AC_SLOPE_DOWN:
            return '拐头'
        if slope >= cfg.AC_SLOPE_UP:
            return '上升'
        return '平稳'

    @staticmethod
    def classify_ac_level(ac) -> str:
        if ac is None or pd.isna(ac):
            return 'NA'
        cfg = StateTextureConfig
        if ac >= cfg.AC_HIGH:
            return '高位'
        if ac <= cfg.AC_LOW:
            return '低位'
        return '中位'

    @staticmethod
    def classify_vol(v) -> str:
        if v is None or pd.isna(v):
            return '无数据'
        cfg = StateTextureConfig
        if v >= cfg.VOL_HEAVY:
            return '放量'
        if v <= cfg.VOL_LIGHT:
            return '缩量'
        return '常量'

    @staticmethod
    def classify_disp(disp_z, disp_slope) -> str:
        if disp_z is None or pd.isna(disp_z):
            return 'NA'
        cfg = StateTextureConfig
        if disp_z <= cfg.DISP_EXTREME:
            return '极低'
        if disp_slope is not None and pd.notna(disp_slope):
            if disp_slope <= -cfg.DISP_SLOPE_TH:
                return '收窄'
            if disp_slope >= cfg.DISP_SLOPE_TH:
                return '扩张'
        return '平稳'

    @staticmethod
    def classify_drift(d) -> str:
        if d is None or pd.isna(d):
            return 'NA'
        cfg = StateTextureConfig
        if d >= cfg.DRIFT_FLAT:
            return '上涨'
        if d <= -cfg.DRIFT_FLAT:
            return '下跌'
        return '横盘'

    # ---------------- 第一层：四阶段状态机（带滞回） ----------------
    @classmethod
    def stage_series(cls, z_psi: pd.Series, dz: pd.Series) -> pd.Series:
        """基于 z_psi 水平 + 5 日变化，带滞回记忆地生成四阶段标签。"""
        cfg = StateTextureConfig
        labels = []
        prev = STAGE_CHAOS
        for z, d in zip(z_psi.values, dz.values):
            if pd.isna(z):
                labels.append(STAGE_NA)
                prev = STAGE_CHAOS
                continue
            if pd.isna(d):
                d = 0.0
            if prev == STAGE_CHAOS:
                if z >= cfg.Z_HI:
                    stage = STAGE_MATURE
                elif z >= cfg.Z_LO and d > cfg.DZ_TH:
                    stage = STAGE_FORMING
                else:
                    stage = STAGE_CHAOS
            elif prev == STAGE_FORMING:
                if z >= cfg.Z_HI and d <= cfg.DZ_TH:
                    stage = STAGE_MATURE
                elif z < cfg.Z_LO or d < -cfg.DZ_TH:
                    stage = STAGE_CHAOS
                else:
                    stage = STAGE_FORMING
            elif prev == STAGE_MATURE:
                if z < cfg.Z_LO:
                    stage = STAGE_CHAOS
                elif z < cfg.Z_HI and d < -cfg.DZ_TH:
                    stage = STAGE_DECAY
                else:
                    stage = STAGE_MATURE
            elif prev == STAGE_DECAY:
                if z < cfg.Z_LO and d >= -cfg.DZ_TH:
                    stage = STAGE_CHAOS
                elif d > cfg.DZ_TH:
                    stage = STAGE_FORMING
                else:
                    stage = STAGE_DECAY
            else:
                stage = STAGE_CHAOS
            labels.append(stage)
            prev = stage
        return pd.Series(labels, index=z_psi.index)

    # ---------------- 第三层：决策矩阵 ----------------
    @staticmethod
    def decide(row) -> dict:
        """依据 (stage, ac_trend, ac_level, vol_state, disp_state, drift_state) 输出决策。"""
        stage = row.get('stage', STAGE_NA)
        ac_trend = row.get('ac_trend', 'NA')
        ac_level = row.get('ac_level', 'NA')
        vol_state = row.get('vol_state', '无数据')
        disp_state = row.get('disp_state', 'NA')
        drift_state = row.get('drift_state', 'NA')

        def out(signal, action, weight, reason):
            return {'signal': signal, 'state_action': action,
                    'state_weight': weight, 'state_reason': reason}

        if stage == STAGE_NA:
            return out('⚪数据不足', '—', '0%',
                       '相变序参量或质地指标尚不足窗口')

        if stage == STAGE_DECAY:
            if ac_trend in ('拐头', '断裂') and vol_state == '放量':
                return out('🔴加速瓦解', '减仓/回避', '0%',
                           '瓦解期+AC拐头/断裂+放量：记忆断裂且资金撤离，风险释放')
            if disp_state == '扩张':
                return out('🟠瓦解扩散', '减仓', '10%',
                           '瓦解期+内部离散扩张：板块分化加剧，风险外溢')
            return out('🟠瓦解中', '减仓/回避', '0-10%',
                       '瓦解期：聚类结构松动，优先降低暴露')

        if stage == STAGE_CHAOS:
            if ac_trend == '上升' and vol_state == '放量':
                return out('🔵酝酿新聚', '关注/潜伏', '10-20%',
                           '混沌期+AC抬升+放量：新聚类可能孕育，小仓位试错')
            return out('⚪无主线', '回避/空仓', '0%',
                       '混沌期：持续分散、无结构性主线')

        if stage == STAGE_FORMING:
            if drift_state == '下跌':
                return out('🟠下跌抱团', '回避', '0%',
                           '形成中但漂移向下：下跌抱团（避险式聚），非启动')
            if ac_trend == '上升' and vol_state == '放量' and disp_state in ('收窄', '极低'):
                return out('🟢启动确认', '机会/进场', '40-60%',
                           '形成中+AC上升+放量+离散收窄：资金真进场且结构收敛')
            if ac_trend == '上升' and vol_state == '缩量':
                return out('🔵无量初聚', '观察/试探', '10-20%',
                           '形成中+AC上升但缩量：存量博弈式初聚，需量能确认')
            if ac_trend in ('拐头', '断裂'):
                return out('⚪假启动', '观望', '0%',
                           '形成中但AC拐头/断裂：聚类未获记忆支撑，易夭折')
            return out('🔵形成中', '观察', '10%',
                       '形成中：散->聚过渡，等待 AC 与量能共振')

        if stage == STAGE_MATURE:
            if ac_level == '高位' and disp_state == '极低':
                return out('🔴窒息尾段', '减仓/回避', '0-10%',
                           '成熟期+AC高位+离散极低：共识过度一致，尾声"窒息"状态')
            if vol_state == '缩量' and ac_trend in ('平稳', '拐头'):
                return out('🟠存量博弈', '持有观察/逐步减仓', '20-30%',
                           '成熟期+缩量+AC平稳/拐头：增量资金退潮，转为存量')
            if vol_state == '放量' and ac_trend == '上升':
                return out('🟢强势成熟', '持有', '40-50%',
                           '成熟期+放量+AC上升：健康趋势中段，仍可持有')
            if ac_trend == '断裂':
                return out('🔴记忆断裂', '减仓', '10%',
                           '成熟期+AC断裂：聚类记忆突然消失，防结构断裂')
            return out('🔵成熟稳定', '持有观察', '30%',
                       '成熟期：聚类稳定维持，跟踪量能与 AC 是否恶化')

        return out('⚪数据不足', '—', '0%', '未识别阶段')

    # ---------------- 主入口：为日频结果追加质地列 ----------------
    @classmethod
    def augment(cls, daily_df: pd.DataFrame,
                price_df: Optional[pd.DataFrame] = None,
                volume_df: Optional[pd.DataFrame] = None) -> pd.DataFrame:
        """在 DailyDetector 输出上追加 dz_psi_5/stage/质地/决策列（不改动既有列）。"""
        cfg = StateTextureConfig
        df = daily_df.copy()

        # ---- 第一层：四阶段状态机 ----
        if 'z_psi' in df.columns:
            z = df['z_psi']
        else:
            z = pd.Series(np.nan, index=df.index)
        dz5 = z - z.shift(cfg.DZ_WINDOW)
        df['dz_psi_5'] = dz5
        df['stage'] = cls.stage_series(z, dz5)
        df['order_state'] = [
            'NA' if pd.isna(v) else ('聚' if v >= cfg.Z_HI else ('散' if v < cfg.Z_LO else '过渡'))
            for v in z]

        # ---- 第二层 A：AC 记忆 ----
        if price_df is not None:
            if cfg.AC_TARGET == 'ret':
                ac_src = np.log(price_df / price_df.shift(1)).mean(axis=1)
            else:
                ac_src = z
        else:
            ac_src = None
        for w in cfg.AC_WINDOWS:
            for l in cfg.AC_LAGS:
                col = f'ac{w}_l{l}'
                if ac_src is not None:
                    df[col] = _rolling_autocorr(ac_src, w, l)
                else:
                    df[col] = np.nan
        primary = f'ac{cfg.AC_WINDOWS[-1]}_l{cfg.AC_LAGS[-1]}'
        fast = f'ac{cfg.AC_WINDOWS[0]}_l{cfg.AC_LAGS[-1]}'
        df['ac_primary'] = df.get(primary, pd.Series(np.nan, index=df.index))
        df['ac_fast'] = df.get(fast, pd.Series(np.nan, index=df.index))
        df['ac_slope'] = df['ac_primary'] - df['ac_primary'].shift(cfg.AC_SLOPE_LOOKBACK)
        df['ac_level'] = [cls.classify_ac_level(v) for v in df['ac_primary']]
        df['ac_trend'] = [cls.classify_ac_trend(v) for v in df['ac_slope']]

        # ---- 第二层 B：量能 ----
        if volume_df is not None and not volume_df.empty:
            vr = _volume_ratio_series(volume_df, cfg.VOL_MA, cfg.VOL_SMOOTH)
            vr = vr.reindex(df.index)
            df['vol_ratio'] = vr
            df['vol_state'] = [cls.classify_vol(v) for v in vr]
        else:
            df['vol_ratio'] = np.nan
            df['vol_state'] = '无数据'

        # ---- 第二层 C：内部离散度 + 漂移 ----
        if price_df is not None:
            disp, disp_z, disp_slope = _dispersion_series(price_df)
            df['disp'] = disp.reindex(df.index)
            df['disp_z'] = disp_z.reindex(df.index)
            df['disp_slope'] = disp_slope.reindex(df.index)
            df['disp_state'] = [
                cls.classify_disp(zz, ss)
                for zz, ss in zip(df['disp_z'], df['disp_slope'])]
            drift = _drift_series(price_df, cfg.DRIFT_WINDOW)
            df['drift20'] = drift.reindex(df.index)
            df['drift_state'] = [cls.classify_drift(v) for v in df['drift20']]
            df['idx_dd'] = _index_dd_series(price_df).reindex(df.index)
        else:
            for c in ('disp', 'disp_z', 'disp_slope', 'drift20', 'idx_dd'):
                df[c] = np.nan
            df['disp_state'] = 'NA'
            df['drift_state'] = 'NA'

        # ---- 第三层：决策矩阵 ----
        decisions = [cls.decide(r) for _, r in df.iterrows()]
        df['signal'] = [d['signal'] for d in decisions]
        df['state_action'] = [d['state_action'] for d in decisions]
        df['state_weight'] = [d['state_weight'] for d in decisions]
        df['state_reason'] = [d['state_reason'] for d in decisions]
        df['texture'] = [
            f"AC{tr}|{vs}|{ds}"
            for tr, vs, ds in zip(df['ac_trend'], df['vol_state'], df['disp_state'])]

        return df


# ============================================================================
# 第五点五部分：飞书通知器（交互卡片推送）
# ============================================================================

class FeishuNotifier:
    """
    飞书群机器人通知器

    每日收盘后推送交互卡片到飞书群，卡片标题末尾标注「来自 DoMate」。
    正常状态用绿色卡片，风险用红色，机会用蓝色。
    """

    WEBHOOK_URL = 'https://open.feishu.cn/open-apis/bot/v2/hook/6d34534a-af18-48ba-be77-a30c524734a8'

    # 卡片模板
    TEMPLATE_GREEN = 'green'   # 正常
    TEMPLATE_RED = 'red'       # 风险
    TEMPLATE_BLUE = 'blue'     # 机会

    @classmethod
    def send_card(cls, title: str, elements: list, template: str = 'green') -> bool:
        """
        发送交互卡片到飞书群。

        Parameters
        ----------
        title : str
            卡片标题
        elements : list
            卡片内容元素列表（飞书 card JSON 格式）
        template : str
            卡片颜色模板：green/red/blue
        """
        # 署名「来自 DoMate」统一挂在卡片标题末尾，正文内容前置
        title_full = f"{title} | 来自 DoMate"

        payload = {
            'msg_type': 'interactive',
            'card': {
                'config': {'wide_screen_mode': True},
                'header': {
                    'title': {
                        'tag': 'plain_text',
                        'content': title_full
                    },
                    'template': template
                },
                'elements': elements
            }
        }

        try:
            data = json.dumps(payload).encode('utf-8')
            req = urllib.request.Request(
                cls.WEBHOOK_URL,
                data=data,
                headers={'Content-Type': 'application/json'}
            )
            resp = urllib.request.urlopen(req, timeout=10)
            result = json.loads(resp.read().decode('utf-8'))
            if result.get('StatusCode') == 0 or result.get('code') == 0:
                return True
            else:
                print(f"[飞书发送失败] {result}")
                return False
        except Exception as e:
            print(f"[飞书发送失败] {e}")
            return False

    @classmethod
    def send_daily_report(cls, date_str: str, weekday: str,
                          daily_results: dict, cluster_info: dict,
                          cluster_descriptions: Optional[dict] = None,
                          small_cap_clusters: Optional[List[dict]] = None,
                          small_cap_failed: bool = False,
                          scope_sizes: Optional[dict] = None,
                          key_index_results: Optional[List[dict]] = None) -> bool:
        """
        发送每日探测报告卡片。

        Parameters
        ----------
        date_str : str
            日期字符串，如 '2026-08-04'
        weekday : str
            星期几，如 '周一'
        daily_results : dict
            {scope: daily_df} 每个探测范围的日频结果
        cluster_info : dict
            {cluster_name: [stock_codes]} 聚类信息
        cluster_descriptions : Optional[dict]
            {cluster_name: {description, avg_corr, ...}} 聚类语义描述
        small_cap_clusters : Optional[List[dict]]
            小市值看多聚类列表，每项含 name, biz, n, today_avg, cum_20d,
            avg_corr, trend, members
        small_cap_failed : bool
            小市值聚类获取失败标记，为True时卡片显示"获取失败"
        scope_sizes : Optional[dict]
            {scope: n_stocks} 每个探测范围的真实股票数（日频结果表列数为指标列，
            非成分股数，故由调用方传入真实数量）
        """
        # 检查是否有信号
        has_risk = False
        has_opportunity = False
        scope_details = []

        # 聚类中文名称映射：cluster_N → 中文主题名（如"电子+医药组"），无描述时保留原键
        scope_name = {}
        if cluster_descriptions:
            for cname, desc in cluster_descriptions.items():
                scope_name[cname] = desc.get('theme', '') or cname

        for scope, daily_df in daily_results.items():
            if len(daily_df) == 0:
                continue
            today_row = daily_df.iloc[-1]
            risk_flag = bool(today_row.get('alert_risk', False))
            opp_flag = bool(today_row.get('alert_opportunity', False))
            warn_flag = bool(today_row.get('warn_risk', False))

            if risk_flag or warn_flag:
                has_risk = True
            if opp_flag:
                has_opportunity = True

            psi = today_row.get('psi', 0)
            xi = today_row.get('xi', 0)
            chi = today_row.get('chi', 0)

            status = '✅ 正常'
            if risk_flag:
                status = '⚠️ 风险信号'
            elif warn_flag:
                status = '🟡 风险预警'
            elif opp_flag:
                status = '🔵 机会信号'

            n_stocks = scope_sizes.get(scope, daily_df.shape[1]) if scope_sizes else daily_df.shape[1]
            scope_display = scope_name.get(scope, scope)
            detail = f'**{scope_display}** ({n_stocks}只)\nψ={psi:.3f}  ξ={xi:.0f}  χ={chi:.2f}  → {status}'
            if risk_flag or warn_flag:
                _reason = today_row.get('risk_reason', '')
                if _reason:
                    detail += f'\n　↳ {_reason}'
                # 风险/预警聚类附完整成分股列表
                _members = []
                if cluster_descriptions and scope in cluster_descriptions:
                    _members = cluster_descriptions[scope].get('member_names', [])
                elif scope in cluster_info:
                    _members = cluster_info.get(scope, [])
                if _members:
                    detail += '\n　成分股: ' + '、'.join(str(m) for m in _members)
            elif opp_flag:
                _reason = today_row.get('opp_reason', '')
                if _reason:
                    detail += f'\n　↳ {_reason}'
            scope_details.append(detail)

        # 检测到风险时：聚类板块内风险最优置顶（风险 → 机会 → 正常）
        scope_details.sort(key=lambda _s: (
            0 if '风险' in _s else (1 if '机会' in _s else 2), _s))

        # 决定卡片颜色和标题
        if has_risk:
            title = f'【相变探测日报】⚠️ 检测到风险信号 - {date_str} | 注意风险'
            template = cls.TEMPLATE_RED
        elif has_opportunity:
            title = f'【相变探测日报】🔵 检测到机会信号 - {date_str} | 注意机会'
            template = cls.TEMPLATE_BLUE
        else:
            title = f'【相变探测日报】✅ 系统状态正常 - {date_str}'
            template = cls.TEMPLATE_GREEN

        # 构建卡片内容
        fields = [
            {
                'is_short': True,
                'text': {'tag': 'lark_md', 'content': f'**日期**\n{date_str} ({weekday})'}
            },
            {
                'is_short': True,
                'text': {'tag': 'lark_md', 'content': f'**探测范围**\n{len(daily_results)} 个'}
            }
        ]

        elements = [
            {'tag': 'div', 'fields': fields},
            {'tag': 'hr'},
            {'tag': 'div', 'text': {'tag': 'lark_md',
                'content': f'📅 **数据日期**: {date_str}（{weekday}当日收盘，非旧数据）\n'
                           '⚙️ **因子窗口**: 相变序参量60日 | z-score标定120日 | 聚类价格相关性120日 | 小市值动量24根K线(≈1个月)'}},
        ]

        # 5 大关键指数判定（相变 + AC 状态 + 成交量）—— 置顶展示
        # 用户要求：宽基指数分析放在最前，聚类/组合类内容后置。
        if key_index_results:
            try:
                import key_index_judge as _kij
                _ki_text = _kij.card_lines(key_index_results)
            except Exception as _e:
                _ki_text = f'**🧭 5 大关键指数判定**\n⚠️ 渲染失败：{str(_e)[:60]}'
            if _ki_text:
                elements.append({'tag': 'hr'})
                elements.append({
                    'tag': 'div',
                    'text': {'tag': 'lark_md', 'content': _ki_text}
                })

        # 全市场 + 各聚类相变状态（组合类内容，置于宽基指数之后）
        elements.append({'tag': 'div', 'text': {'tag': 'lark_md',
                                                'content': '\n'.join(scope_details)}})

        # 检测到风险时：把风险聚类/风险指数置顶到卡片最前（用户要求）
        if has_risk:
            risk_scope_names = []
            for _s in scope_details:
                if '风险' in _s:
                    _nm = _s.split('\n')[0].strip('* ')  # 提取 scope 显示名
                    risk_scope_names.append(_nm)
            risk_index_names = []
            for _r in (key_index_results or []):
                if _r.get('alert_risk') or _r.get('warn_risk'):
                    risk_index_names.append(f"{_r.get('名称','')}({_r.get('signal','')})")
            _top_lines = ['⚠️ **风险置顶**: 本次检测到风险的板块/指数如下，建议优先处理：']
            if risk_scope_names:
                _top_lines.append('　▪ 板块/聚类: ' + '、'.join(risk_scope_names))
            if risk_index_names:
                _top_lines.append('　▪ 宽基指数: ' + '、'.join(risk_index_names))
            if len(_top_lines) > 1:
                elements.insert(0, {'tag': 'div',
                                    'text': {'tag': 'lark_md',
                                             'content': '\n'.join(_top_lines)}})

        # 聚类信息 — 带语义描述 + 评分 + 建议
        if cluster_info:
            cluster_lines = []
            for cname, stocks in cluster_info.items():
                if cluster_descriptions and cname in cluster_descriptions:
                    desc = cluster_descriptions[cname]
                    theme = desc.get('theme', '')
                    n = desc.get('n_stocks', len(stocks))
                    cohesion = desc.get('cohesion', '')
                    avg_corr = desc.get('avg_corr', 0)
                    top_stocks = desc.get('top_stocks', [])
                    label_dist = desc.get('label_distribution', '')
                    risk_score = desc.get('risk_score', 0)
                    opp_score = desc.get('opportunity_score', 0)
                    action = desc.get('action', '观望')
                    weight = desc.get('weight', '0%')

                    # 操作建议前缀图标
                    if action == '回避':
                        action_icon = '🔴'
                    elif action == '减仓':
                        action_icon = '🟠'
                    elif action == '布局':
                        action_icon = '🟢'
                    elif action == '关注':
                        action_icon = '🔵'
                    elif action == '数据不足':
                        action_icon = '❔'
                    else:
                        action_icon = '⚪'

                    line = f'{action_icon} **{theme}** | {n}只 | 内聚{cohesion}(ρ={avg_corr:.2f})'
                    if desc.get('data_sufficient', True):
                        line += f'\n  风险评分: {risk_score:.0f}/100  机会评分: {opp_score:.0f}/100  → **{action}** (建议权重: {weight})'
                    else:
                        line += '\n  ⚠️ z-score标定数据不足（需≥300个交易日），暂不给出评分与建议'
                    if label_dist and label_dist != '无标签':
                        line += f'\n  成分(行业): {label_dist}'
                    if top_stocks:
                        line += f'\n  代表: {", ".join(top_stocks[:3])}'
                    cluster_lines.append(line)
                else:
                    cluster_lines.append(f'• {scope_name.get(cname, cname)} ({len(stocks)}只)')
            elements.append({'tag': 'hr'})
            elements.append({
                'tag': 'div',
                'text': {'tag': 'lark_md', 'content': '**聚类概览**（基于价格相关性自动聚类，非买入推荐）\n\n评分说明：风险评分越高=越可能相变瓦解需回避；机会评分越高=越可能形成新主线可关注\n\n' + '\n'.join(cluster_lines)}
            })

        # 操作建议
        elements.append({'tag': 'hr'})
        if has_risk:
            advice = ('⚠️ **风险提前预警**：检测到「强趋势后记忆拐头 + 量能异动」质地'
                      '（20日涨幅已高、AC 自相关回落、放量），为回撤前的典型结构，'
                      '历史口径下可提前 3~6 个交易日发出。建议先行降仓/收紧止损，'
                      '关注本周五周频双重确认。')
        elif has_opportunity:
            advice = ('🔵 **机会提示**：检测到「记忆重建 + 量能配合」质地（AC 回升叠加放量），'
                      '新秩序正在酝酿，历史口径下前向收益优于板块基准。可关注本周五周频确认后逐步建仓。')
        else:
            advice = '✅ 市场运行正常，无相变信号。继续每日监测。'
        elements.append({'tag': 'div', 'text': {'tag': 'lark_md', 'content': advice}})

        # 小市值看多聚类板块
        if small_cap_failed:
            elements.append({'tag': 'hr'})
            elements.append({
                'tag': 'div',
                'text': {'tag': 'lark_md', 'content':
                    '**🔍 小市值看多聚类**\n'
                    '⚠️ 今日数据获取失败（已重试），小市值聚类板块暂缺。'
                }
            })
        elif small_cap_clusters:
            elements.append({'tag': 'hr'})
            elements.append({
                'tag': 'div',
                'text': {'tag': 'lark_md', 'content':
                    '**🔍 小市值看多聚类**\n'
                    f'基于 {date_str} 当日收盘行情：小市值今日涨幅前150只，按近24个交易日\n'
                    '(≈1个月)价格相关性Ward聚类→8组，取期间累计涨幅TOP4作为看多候选。\n'
                    '注：动量口径含前期涨幅，短期可能已回落，请结合最新行情判断，勿盲目追高。'
                }
            })

            medals = ['🥇', '🥈', '🥉', '4️⃣']
            for i, cl in enumerate(small_cap_clusters):
                medal = medals[i] if i < 4 else f'{i+1}️⃣'
                name = cl.get('name', f'聚类{cl.get("label", "?")}')
                n = cl.get('n', 0)
                today_avg = cl.get('today_avg', 0)
                cum_20d = cl.get('cum_20d', 0)
                avg_corr = cl.get('avg_corr', 0)
                biz = cl.get('biz', '')
                trend = cl.get('trend', '')
                members = cl.get('members', [])

                # 成员列表
                member_strs = []
                for m in members[:6]:
                    member_strs.append(f'{m["name"]}({m["pct"]:+.1f}%)')
                members_line = '、'.join(member_strs)
                if n > 6:
                    members_line += f'  ...及{n-6}只'

                elements.append({
                    'tag': 'div',
                    'text': {'tag': 'lark_md', 'content':
                        f'{medal} **{name}** | {n}只 | {trend}\n'
                        f'今日均涨 {today_avg:+.2f}%  |  24日累计 {cum_20d:+.2f}%  |  ρ={avg_corr:.2f}\n'
                        f'**成分股**: {members_line}'
                    }
                })

        # 瓦解扩散/瓦解期 持续时长历史参考（非预测；面板缺失或样本不足时不渲染）
        _dur_text = None
        try:
            _dur_text = _decay_duration_reference()
        except Exception:
            _dur_text = None
        if _dur_text:
            elements.append({'tag': 'hr'})
            elements.append({'tag': 'div', 'text': {'tag': 'lark_md', 'content': _dur_text}})

        # 底部
        elements.append({'tag': 'hr'})
        elements.append({
            'tag': 'note',
            'elements': [{
                'tag': 'plain_text',
                'content': '相变风险探测系统 v2.0 | 每日15:15自动推送'
            }]
        })

        # 供校验：保存卡片核心文本内容（不参与推送，仅便于核对）
        try:
            _dump = {
                'date': date_str,
                'title': title,
                'date_window_note': elements[2]['text']['content'] if len(elements) > 2 else '',
                'scopes': scope_details,
                'clusters': locals().get('cluster_lines', []),
                'small_cap_names': [c.get('name', '') for c in (small_cap_clusters or [])],
                'key_index': [
                    {'名称': r.get('名称'), 'signal': r.get('signal'),
                     'state_action': r.get('state_action'),
                     'state_weight': r.get('state_weight'),
                     'stage': r.get('stage'), 'texture': r.get('texture')}
                    for r in (key_index_results or [])
                ],
                'decay_duration': locals().get('_dur_text'),
            }
            _dump_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'last_daily_card_dump.json')
            with open(_dump_path, 'w', encoding='utf-8') as f:
                json.dump(_dump, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

        elements += _bs('phase_transition', 'card')
        return cls.send_card(title, elements, template)

    @classmethod
    def send_alert_card(cls, alert: dict) -> bool:
        """
        发送告警卡片（周五双重确认触发时）。

        Parameters
        ----------
        alert : dict
            告警记录，包含 alert_type, date, scope, daily_alert_days,
            z_psi_w, xi_w, z_xi_w, z_chi_w, email_body
        """
        alert_type = alert.get('alert_type', 'RISK')
        date_str = alert.get('date', '')
        scope = alert.get('scope', '全市场')
        n_days = alert.get('daily_alert_days', 0)
        z_psi_w = alert.get('z_psi_w', 0)
        xi_w_val = alert.get('xi_w', 0)
        z_xi_w = alert.get('z_xi_w', 0)
        z_chi_w = alert.get('z_chi_w', 0)

        if alert_type == 'RISK':
            title = f'【相变警报】⚠️ 临界预警 - {scope} - {date_str}'
            template = cls.TEMPLATE_RED
            status = '市场正处于从有序向无序转变的临界相变点'
            advice = '**操作建议**：旧秩序（主线板块）正在瓦解，建议立即降低仓位至 0.2 或以下，持币观望。'
        else:
            title = f'【相变机会】🔵 新秩序建立 - {scope} - {date_str}'
            template = cls.TEMPLATE_BLUE
            status = '市场正处于从无序向有序转变的相变点，新主线正在形成'
            advice = '**操作建议**：新秩序（新主线板块）正在建立，建议关注相关聚类成分股，逐步建仓至 0.5-0.7 仓位。'

        fields = [
            {
                'is_short': True,
                'text': {'tag': 'lark_md', 'content': f'**日期**\n{date_str}'}
            },
            {
                'is_short': True,
                'text': {'tag': 'lark_md', 'content': f'**范围**\n{scope}'}
            },
            {
                'is_short': True,
                'text': {'tag': 'lark_md', 'content': f'**日频触发**\n{n_days} 天'}
            },
            {
                'is_short': True,
                'text': {'tag': 'lark_md', 'content': f'**类型**\n{"风险相变" if alert_type == "RISK" else "机会相变"}'}
            }
        ]

        elements = [
            {'tag': 'div', 'fields': fields},
            {'tag': 'hr'},
            {'tag': 'div', 'text': {'tag': 'lark_md', 'content': f'**状态判定**\n{status}'}},
            {'tag': 'hr'},
            {'tag': 'div', 'text': {'tag': 'lark_md', 'content':
                f'**周频证据**\n'
                f'z_ψ_w = {z_psi_w:.2f}\n'
                f'z_ξ_w = {z_xi_w:.2f}\n'
                f'z_χ_w = {z_chi_w:.2f}\n'
                f'ξ_w = {xi_w_val:.1f}'}},
            {'tag': 'hr'},
            {'tag': 'div', 'text': {'tag': 'lark_md', 'content': advice}},
            {'tag': 'hr'},
            {
                'tag': 'note',
                'elements': [{
                    'tag': 'plain_text',
                    'content': '相变风险探测系统 v2.0 | 周五双重确认触发'
                }]
            }
        ]

        return cls.send_card(title, elements, template)


# ============================================================================
# 第六部分：双向告警管理器
# ============================================================================

class AlertManager:
    """
    双重确认 + 双向邮件发送管理器

    邮件放行口径（2026-11-04 用户定稿）：
      **按 5 大关键指数逐指数计数**——一只指数自身一周内报警灯
      （红=风险强信号 alert_risk / 黄=风险预警 warn_risk / 蓝=机会 alert_opportunity）
      ≥3 个才发信，**跨指数不汇总**。原「探测范围/所有指数合计≥3」口径作废。
      放行由 run_daily Step 6 的 key_index_judge.light_scan 判定后以
      allow_email 传入；本类只负责按 scope 生成告警记录与卡片。
    """

    MIN_DAILY_ALERT_DAYS = 3

    def __init__(self, smtp_config: Optional[dict] = None):
        self.smtp_config = smtp_config
        self.alert_log: List[dict] = []

    @staticmethod
    def _build_risk_email(date_str: str, scope: str, n_alert_days: int,
                          z_psi_val: float, xi_w_val: float,
                          z_xi_w: float, z_chi_w: float) -> Tuple[str, str]:
        subject = f"【相变警报】A股系统临界预警 - {scope} - {date_str}"
        body = f"""====================================================================
  【相变警报】A股系统临界预警 - {scope}
  日期: {date_str}
====================================================================

状态判定：{scope}正处于从有序向无序转变的临界相变点。

日频证据：本周共 {n_alert_days} 天触发临界条件，z_psi 加速下降至 {z_psi_val:.2f}。
  - 序参量 psi 急剧下降，少数主导因子瓦解
  - 关联长度 xi 发散，全局同步性激增
  - 涨落幅度 chi 上升，特征值分布展宽

周频证据：周频关联长度 xi_w 发散至 {xi_w_val:.1f}，涨落幅度激增。
  - z_psi_w = {z_psi_val:.2f} (< -1.0 阈值)
  - z_xi_w  = {z_xi_w:.2f} (> 1.5 阈值)
  - z_chi_w = {z_chi_w:.2f} (> 1.5 阈值)

操作建议：旧秩序（主线板块）正在瓦解，建议立即降低仓位至 0.2 或以下，持币观望。

====================================================================
  系统自动生成 | 相变风险探测系统 v2.0
===================================================================="""
        return subject, body

    @staticmethod
    def _build_opportunity_email(date_str: str, scope: str, n_alert_days: int,
                                 z_psi_val: float, xi_w_val: float,
                                 z_xi_w: float, z_chi_w: float) -> Tuple[str, str]:
        subject = f"【相变机会】A股系统新秩序建立 - {scope} - {date_str}"
        body = f"""====================================================================
  【相变机会】A股系统新秩序建立 - {scope}
  日期: {date_str}
====================================================================

状态判定：{scope}正处于从无序向有序转变的相变点，新主线正在形成。

日频证据：本周共 {n_alert_days} 天触发机会条件，z_psi 加速上升至 {z_psi_val:.2f}。
  - 序参量 psi 急剧上升，新主导因子涌现
  - 关联长度 xi 收敛，板块结构趋于清晰
  - 涨落幅度 chi 下降，特征值分布集中化

周频证据：周频关联长度 xi_w 收敛至 {xi_w_val:.1f}，新秩序逐步确立。
  - z_psi_w = {z_psi_val:.2f} (> +1.0 阈值)
  - z_xi_w  = {z_xi_w:.2f} (< -1.5 阈值)
  - z_chi_w = {z_chi_w:.2f} (< -1.5 阈值)

操作建议：新秩序（新主线板块）正在建立，建议关注相关聚类成分股，
  逐步建仓至 0.5-0.7 仓位，跟踪新趋势确认。

====================================================================
  系统自动生成 | 相变风险探测系统 v2.0
===================================================================="""
        return subject, body

    def send_email(self, subject: str, body: str) -> bool:
        if self.smtp_config is None:
            return True
        try:
            msg = MIMEMultipart()
            display = self.smtp_config.get('display_name', 'DuMate')
            sender = self.smtp_config['username']
            msg['From'] = f'{display} <{sender}>'
            msg['To'] = ', '.join(self.smtp_config['recipients'])
            msg['Subject'] = Header(subject, 'utf-8')
            msg.attach(MIMEText(body, 'plain', 'utf-8'))
            with smtplib.SMTP_SSL(self.smtp_config['host'],
                                  self.smtp_config['port']) as server:
                server.login(sender, self.smtp_config['password'])
                server.sendmail(sender,
                                self.smtp_config['recipients'],
                                msg.as_string())
            print(f"[邮件发送成功] → {self.smtp_config['recipients']}")
            return True
        except Exception as e:
            print(f"[邮件发送失败] {e}")
            return False

    def check_and_alert(self, friday_date: pd.Timestamp,
                        daily_df: pd.DataFrame,
                        weekly_df: pd.DataFrame,
                        scope: str = '全市场',
                        allow_email: bool = True) -> List[dict]:
        """
        周五收盘后执行双向双重确认。

        allow_email : bool
            邮件放行开关。仅当「单只关键指数自身一周报警灯 ≥3」时才置 True
            （由 key_index_judge.light_scan 判定，跨指数不汇总）；False 时只出
            告警记录与飞书告警卡片、不发送邮件。

        Returns
        -------
        List[dict]
            触发的告警列表（可能同时有风险和机会，但通常不会）
        """
        monday = friday_date - timedelta(days=friday_date.weekday())
        week_mask = (daily_df.index >= pd.Timestamp(monday)) & \
                    (daily_df.index <= pd.Timestamp(friday_date))
        week_daily = daily_df.loc[week_mask]

        # 找最近周五
        if friday_date not in weekly_df.index:
            closest = weekly_df.index[weekly_df.index <= pd.Timestamp(friday_date)]
            if len(closest) == 0:
                return []
            fri_ts = closest[-1]
        else:
            fri_ts = pd.Timestamp(friday_date)

        weekly_row = weekly_df.loc[fri_ts]
        date_str = fri_ts.strftime('%Y-%m-%d')
        alerts = []

        # 风险确认
        n_risk = int(week_daily['alert_risk'].sum())
        risk_confirmed = bool(weekly_row['confirm_risk'])
        if n_risk >= self.MIN_DAILY_ALERT_DAYS and risk_confirmed:
            z_psi_val = float(weekly_row.get('z_psi_w', 0))
            xi_w_val = float(weekly_row.get('xi_w', 0))
            z_xi_w = float(weekly_row.get('z_xi_w', 0))
            z_chi_w = float(weekly_row.get('z_chi_w', 0))

            subject, body = self._build_risk_email(
                date_str, scope, n_risk, z_psi_val, xi_w_val, z_xi_w, z_chi_w)
            sent = self.send_email(subject, body) if allow_email else False

            record = {
                'date': date_str, 'alert_type': 'RISK', 'scope': scope,
                'daily_alert_days': n_risk, 'weekly_confirmed': True,
                'z_psi_w': z_psi_val, 'xi_w': xi_w_val,
                'z_xi_w': z_xi_w, 'z_chi_w': z_chi_w,
                'email_subject': subject, 'email_body': body,
                'email_sent': sent,
            }
            self.alert_log.append(record)
            alerts.append(record)

        # 机会确认
        n_opp = int(week_daily['alert_opportunity'].sum())
        opp_confirmed = bool(weekly_row['confirm_opportunity'])
        if n_opp >= self.MIN_DAILY_ALERT_DAYS and opp_confirmed:
            z_psi_val = float(weekly_row.get('z_psi_w', 0))
            xi_w_val = float(weekly_row.get('xi_w', 0))
            z_xi_w = float(weekly_row.get('z_xi_w', 0))
            z_chi_w = float(weekly_row.get('z_chi_w', 0))

            subject, body = self._build_opportunity_email(
                date_str, scope, n_opp, z_psi_val, xi_w_val, z_xi_w, z_chi_w)
            sent = self.send_email(subject, body) if allow_email else False

            record = {
                'date': date_str, 'alert_type': 'OPPORTUNITY', 'scope': scope,
                'daily_alert_days': n_opp, 'weekly_confirmed': True,
                'z_psi_w': z_psi_val, 'xi_w': xi_w_val,
                'z_xi_w': z_xi_w, 'z_chi_w': z_chi_w,
                'email_subject': subject, 'email_body': body,
                'email_sent': sent,
            }
            self.alert_log.append(record)
            alerts.append(record)

        return alerts


# ============================================================================
# 第七部分：系统编排器（整合聚类 + 双向探测 + 告警）
# ============================================================================

class PhaseTransitionSystem:
    """
    系统编排器

    流程：
      1. 获取价格数据
      2. 动态聚类（滚动）
      3. 对全市场和每个聚类分别运行双向日频+周频探测
      4. 周五双重确认，输出告警

    实际部署时，替换 _load_price_data() 为真实数据源即可。
    """

    def __init__(self, clusterer: Optional[DynamicClusterer] = None,
                 smtp_config: Optional[dict] = None):
        self.clusterer = clusterer or DynamicClusterer()
        self.alert_mgr = AlertManager(smtp_config)

    def run(self, price_df: pd.DataFrame,
            param_overrides: Optional[Dict[str, pd.DataFrame]] = None,
            verbose: bool = True) -> Dict[str, Any]:
        """
        执行完整探测流程。

        Parameters
        ----------
        price_df : pd.DataFrame
            日频复权收盘价
        param_overrides : Optional[Dict[str, pd.DataFrame]]
            序参量覆盖序列。{'daily': df(psi,xi,chi), 'weekly': df(psi_w,xi_w,chi_w)}
            如果提供，日频/周频探测器将使用这些值而非从价格计算。
            用于回测验证，绕过滚动窗口平滑效应。
        verbose : bool
            是否打印进度

        Returns
        -------
        Dict[str, Any]
        """
        results: Dict[str, Any] = {
            'clusters': {},
            'daily_results': {},
            'weekly_results': {},
            'alerts': [],
        }

        # Step 1: 动态聚类（取最后一期聚类作为代表）
        if verbose:
            print("\n[1] 动态聚类...")
        cluster_history = self.clusterer.run_rolling(price_df)
        if cluster_history:
            last_date = max(cluster_history.keys())
            latest_clusters = cluster_history[last_date]
            results['clusters'] = latest_clusters
            if verbose:
                for name, stocks in latest_clusters.items():
                    print(f"    {name}: {len(stocks)} stocks")
        else:
            latest_clusters = {}

        # Step 2: 对全市场做探测
        if verbose:
            print("\n[2] 全市场探测...")
        scopes = {'全市场': price_df}

        # Step 3: 对每个聚类做探测
        for cname, stocks in latest_clusters.items():
            if len(stocks) >= 10:
                sub_df = price_df[stocks]
                scopes[cname] = sub_df

        for scope, df in scopes.items():
            if verbose:
                print(f"\n  [{scope}] {df.shape[1]} stocks...")

            # 对全市场使用param_overrides（聚类级不使用，因为overrides是全市场级别的）
            daily_override = param_overrides.get('daily') if (param_overrides and scope == '全市场') else None
            weekly_override = param_overrides.get('weekly') if (param_overrides and scope == '全市场') else None

            daily_df = DailyDetector.run(df, param_override=daily_override)
            weekly_price = df.resample('W-FRI').last().dropna(how='all')
            weekly_df = WeeklyDetector.run(weekly_price, param_override=weekly_override)

            results['daily_results'][scope] = daily_df
            results['weekly_results'][scope] = weekly_df

            # Step 4: 双重确认
            friday_dates = df.resample('W-FRI').last().index
            for fri in friday_dates:
                if fri < pd.Timestamp('2026-05-01'):
                    continue
                alerts = self.alert_mgr.check_and_alert(
                    fri, daily_df, weekly_df, scope=scope)
                if alerts:
                    for a in alerts:
                        if verbose:
                            print(f"\n  *** {a['alert_type']} ALERT: {scope} @ {a['date']} ***")
                            print(f"      daily_days={a['daily_alert_days']}, "
                                  f"z_psi_w={a['z_psi_w']:.2f}")
                        results['alerts'].append(a)

        return results


# ============================================================================
# 第八部分：模拟数据生成器（回测验证用）
# ============================================================================

class SyntheticMarketSimulator:
    """
    模拟A股市场，用于回测验证。

    策略：生成带有聚类结构的价格序列（用于动态聚类验证），
    同时直接注入序参量序列（绕过滚动窗口平滑问题，用于告警验证）。

    时间线：
      有序态(2023-01 ~ 2026-06-14)：6个主题组，组内高相关
      风险相变(2026-06-15 ~ 06-19)：psi锯齿下降，xi/chi急升 → 风险告警
      无序态(2026-06-22 ~ 10-14)：均匀相关
      机会相变(2026-10-15 ~ 10-19)：psi锯齿上升，xi/chi急降 → 机会告警
      新有序态(2026-11-01 ~ 2027-08)：3个大组
    """

    def __init__(self, n_stocks: int = 120, start_date: str = '2023-01-02',
                 end_date: str = '2027-08-02', seed: int = 42):
        self.n_stocks = n_stocks
        self.start_date = start_date
        self.end_date = end_date
        self.seed = seed

    def generate(self) -> pd.DataFrame:
        """
        生成带有聚类结构的价格序列。
        6个主题组（AI/新能源/消费/医药/金融/周期），每组20只。
        """
        rng = np.random.default_rng(self.seed)
        dates = pd.bdate_range(self.start_date, self.end_date)
        T, N = len(dates), self.n_stocks
        K = 6
        group_id = np.arange(N) % K
        group_names = ['AI', '新能源', '消费', '医药', '金融', '周期']

        # 时间节点
        risk_start = pd.Timestamp('2026-06-15')
        risk_end   = pd.Timestamp('2026-06-22')
        opp_start  = pd.Timestamp('2026-10-15')
        opp_end    = pd.Timestamp('2026-10-22')
        new_start  = pd.Timestamp('2026-11-01')

        new_group_id = group_id // 2  # 6→3

        rets = np.zeros((T, N))
        for t in range(T):
            dt = dates[t]
            if dt < risk_start:
                # 有序态：组内高相关
                r = np.zeros(N)
                for k in range(K):
                    mask = group_id == k
                    factor = rng.normal(0, 0.008)
                    r[mask] = factor + rng.normal(0, 0.003, mask.sum())
                r += 0.0003
            elif dt < risk_end:
                # 风险相变：过渡到均匀
                p = (dt - risk_start).days / max((risk_end - risk_start).days, 1)
                market_factor = rng.normal(0, 0.01)
                r = np.full(N, market_factor * (0.5 + 0.5*p))
                for k in range(K):
                    mask = group_id == k
                    factor = rng.normal(0, 0.008 * (1 - p))
                    r[mask] += factor + rng.normal(0, 0.003, mask.sum())
                r += 0.0003 - 0.001 * p
            elif dt < opp_start:
                # 无序态：均匀相关
                market_factor = rng.normal(0, 0.01)
                r = np.full(N, market_factor * 0.7)
                r += rng.normal(0, 0.005, N)
                r -= 0.0003
            elif dt < opp_end:
                # 机会相变：无序→新有序
                p = (dt - opp_start).days / max((opp_end - opp_start).days, 1)
                market_factor = rng.normal(0, 0.01 * (1 - p))
                r = np.full(N, market_factor * 0.7 * (1 - p))
                for k in range(3):
                    mask = new_group_id == k
                    factor = rng.normal(0, 0.008 * p)
                    r[mask] += factor + rng.normal(0, 0.003, mask.sum())
                r += -0.0003 + 0.0008 * p
            else:
                # 新有序态
                r = np.zeros(N)
                for k in range(3):
                    mask = new_group_id == k
                    factor = rng.normal(0, 0.008)
                    r[mask] = factor + rng.normal(0, 0.003, mask.sum())
                r += 0.0005
            rets[t] = r

        prices = 100 * np.exp(np.cumsum(rets, axis=0))
        codes = [f'{600000 + group_id[i] * 1000 + i:06d}' for i in range(N)]
        df = pd.DataFrame(prices, index=dates, columns=codes)
        df.index.name = 'date'
        self.group_info = {codes[i]: group_names[group_id[i]] for i in range(N)}
        return df

    def generate_param_overrides(self) -> Dict[str, pd.DataFrame]:
        """
        生成序参量覆盖序列。

        由于60日滚动窗口的平滑效应，价格→协方差→序参量这条链路会滞后。
        这里直接构建理论序参量序列，在日频/周频探测器中覆盖计算结果。

        Returns
        -------
        Dict[str, pd.DataFrame]
            {'daily': DataFrame(psi, xi, chi), 'weekly': DataFrame(psi_w, xi_w, chi_w)}
        """
        rng = np.random.default_rng(self.seed + 100)
        dates = pd.bdate_range(self.start_date, self.end_date)

        # 日频序参量
        psi_d = np.zeros(len(dates))
        xi_d = np.zeros(len(dates))
        chi_d = np.zeros(len(dates))

        risk_start = pd.Timestamp('2026-06-15')
        risk_end   = pd.Timestamp('2026-06-19')
        opp_start  = pd.Timestamp('2026-10-15')
        opp_end    = pd.Timestamp('2026-10-27')
        new_start  = pd.Timestamp('2026-11-01')

        # 风险相变psi锯齿（下降）
        risk_psi = {
            pd.Timestamp('2026-06-15'): 0.870,
            pd.Timestamp('2026-06-16'): 0.910,
            pd.Timestamp('2026-06-17'): 0.830,
            pd.Timestamp('2026-06-18'): 0.870,
            pd.Timestamp('2026-06-19'): 0.720,
        }
        # 机会相变psi锯齿（上升）— 大幅跳升确保z_psi翻正
        opp_psi = {
            pd.Timestamp('2026-10-15'): 0.620,
            pd.Timestamp('2026-10-16'): 0.580,
            pd.Timestamp('2026-10-19'): 0.680,
            pd.Timestamp('2026-10-20'): 0.640,
            pd.Timestamp('2026-10-21'): 0.750,
            pd.Timestamp('2026-10-22'): 0.820,
            pd.Timestamp('2026-10-23'): 0.880,
            pd.Timestamp('2026-10-26'): 0.760,
            pd.Timestamp('2026-10-27'): 0.850,
        }

        cur_psi = 0.950
        for i, dt in enumerate(dates):
            if dt in risk_psi:
                cur_psi = risk_psi[dt]
            if dt in opp_psi:
                cur_psi = opp_psi[dt]

            if dt < risk_start:
                psi_d[i] = 0.950 + rng.normal(0, 0.008)
                xi_d[i]  = 0 + rng.normal(0, 2)
                chi_d[i] = 4.17 + rng.normal(0, 0.03)
            elif dt <= risk_end:
                psi_d[i] = cur_psi + rng.normal(0, 0.006)
                days_since = (dt - risk_start).days
                xi_d[i]  = min(50 + 50 * days_since / 4, 100) + rng.normal(0, 4)
                chi_d[i] = min(4.67 + 0.3 * days_since / 4, 4.97) + rng.normal(0, 0.04)
            elif dt < opp_start:
                psi_d[i] = 0.530 + rng.normal(0, 0.010)
                xi_d[i]  = 100 + rng.normal(0, 4)
                chi_d[i] = 4.97 + rng.normal(0, 0.04)
            elif dt <= opp_end:
                psi_d[i] = cur_psi + rng.normal(0, 0.006)
                days_since = (dt - opp_start).days
                xi_d[i]  = max(100 - 100 * days_since / 8, 0) + rng.normal(0, 4)
                chi_d[i] = max(4.97 - 0.8 * days_since / 8, 4.17) + rng.normal(0, 0.04)
            else:
                psi_d[i] = 0.850 + rng.normal(0, 0.008)
                xi_d[i]  = 0 + rng.normal(0, 2)
                chi_d[i] = 4.30 + rng.normal(0, 0.03)

        daily_params = pd.DataFrame(
            {'psi': psi_d, 'xi': xi_d, 'chi': chi_d}, index=dates)

        # 周频序参量（重采样到周五）
        weekly_params = daily_params.resample('W-FRI').last()
        weekly_params.columns = ['psi_w', 'xi_w', 'chi_w']

        return {'daily': daily_params, 'weekly': weekly_params}


# ============================================================================
# 第九部分：回测验证入口
# ============================================================================

def run_backtest():
    """
    完整回测验证流程
    """
    print("=" * 72)
    print("  A股相变风险探测与邮件告警系统 v2.0")
    print("  Phase Transition Risk Detector & Email Alert System")
    print("  双向探测 + 动态聚类")
    print("=" * 72)

    # ---- Step 1: 生成模拟数据 ----
    print("\n[1/5] 生成模拟市场数据...")
    sim = SyntheticMarketSimulator(
        n_stocks=120, start_date='2023-01-02',
        end_date='2027-08-02', seed=42)
    price_df = sim.generate()
    print(f"  数据范围: {price_df.index[0].date()} ~ {price_df.index[-1].date()}")
    print(f"  交易日数: {len(price_df)}, 股票数: {price_df.shape[1]}")
    print(f"  主题组: {', '.join(set(sim.group_info.values()))}")

    # ---- Step 2: 运行系统 ----
    print("\n[2/5] 运行相变探测系统...")
    clusterer = DynamicClusterer(
        cluster_window=120, n_clusters=6,
        recluster_freq=20, min_cluster_size=5)
    system = PhaseTransitionSystem(clusterer=clusterer)
    param_overrides = sim.generate_param_overrides()
    results = system.run(price_df, param_overrides=param_overrides, verbose=True)

    # ---- Step 3: 聚类效果验证 ----
    print("\n[3/5] 聚类效果验证...")
    clusters = results['clusters']
    for cname, stocks in clusters.items():
        # 检查聚类中各主题组的分布
        group_dist = {}
        for s in stocks:
            g = sim.group_info.get(s, 'unknown')
            group_dist[g] = group_dist.get(g, 0) + 1
        dist_str = ', '.join(f'{g}:{n}' for g, n in
                             sorted(group_dist.items(), key=lambda x: -x[1]))
        print(f"  {cname} ({len(stocks)} stocks): {dist_str}")

    # ---- Step 4: 告警验证 ----
    print("\n[4/5] 告警验证...")
    alerts = results['alerts']
    risk_alerts = [a for a in alerts if a['alert_type'] == 'RISK']
    opp_alerts = [a for a in alerts if a['alert_type'] == 'OPPORTUNITY']

    print(f"\n  风险告警: {len(risk_alerts)} 封")
    for a in risk_alerts:
        print(f"    {a['date']} | {a['scope']} | daily={a['daily_alert_days']}d | "
              f"z_psi_w={a['z_psi_w']:.2f} z_xi_w={a['z_xi_w']:.2f} z_chi_w={a['z_chi_w']:.2f}")

    print(f"\n  机会告警: {len(opp_alerts)} 封")
    for a in opp_alerts:
        print(f"    {a['date']} | {a['scope']} | daily={a['daily_alert_days']}d | "
              f"z_psi_w={a['z_psi_w']:.2f} z_xi_w={a['z_xi_w']:.2f} z_chi_w={a['z_chi_w']:.2f}")

    # ---- Step 5: 锚点验证 ----
    print("\n[5/5] 锚点验证...")

    # 风险锚点
    daily_full = results['daily_results'].get('全市场')
    weekly_full = results['weekly_results'].get('全市场')

    if daily_full is not None:
        valid_d = daily_full.dropna(subset=['z_psi'])
        # A1: 6/15-20日频风险报警
        a1 = int(valid_d.loc['2026-06-15':'2026-06-20', 'alert_risk'].sum())
        print(f"  A1 (风险 6/15-20 日频报警): {a1} 天 {'PASS' if a1 >= 1 else 'FAIL'}")

        # 机会锚点
        # A5: 10/19-23日频机会报警
        a5 = int(valid_d.loc['2026-10-19':'2026-10-23', 'alert_opportunity'].sum())
        print(f"  A5 (机会 10/19-23 日频报警): {a5} 天 {'PASS' if a5 >= 1 else 'FAIL'}")

    if weekly_full is not None:
        valid_w = weekly_full.dropna(subset=['z_psi_w'])
        # A2: 6月最后一周周频风险确认
        a2 = int(valid_w.loc['2026-06-22':'2026-06-30', 'confirm_risk'].sum())
        print(f"  A2 (风险 6月最后周 周频确认): {a2} 周 {'PASS' if a2 >= 1 else 'FAIL'}")

        # A6: 10月最后一周周频机会确认
        a6 = int(valid_w.loc['2026-10-19':'2026-10-31', 'confirm_opportunity'].sum())
        print(f"  A6 (机会 10月最后周 周频确认): {a6} 周 {'PASS' if a6 >= 1 else 'FAIL'}")

    # A3/A4: 风险邮件
    risk_june = [a for a in risk_alerts if '2026-06' in a['date']]
    a3 = len(risk_june)
    a4 = len(risk_june) > 0
    print(f"  A3 (风险 6月邮件): {a3} 封 {'PASS' if a3 >= 1 else 'FAIL'}")
    print(f"  A4 (风险邮件早于7月): {'PASS' if a4 else 'FAIL'}")

    # A7/A8: 机会邮件
    opp_oct = [a for a in opp_alerts if '2026-10' in a['date'] or '2026-11' in a['date']]
    a7 = len(opp_oct)
    a8 = len(opp_oct) > 0
    print(f"  A7 (机会 10月邮件): {a7} 封 {'PASS' if a7 >= 1 else 'FAIL'}")
    print(f"  A8 (机会邮件触发): {'PASS' if a8 else 'FAIL'}")

    all_pass = all([a1 >= 1, a2 >= 1, a3 >= 1, a4,
                    a5 >= 1, a6 >= 1, a7 >= 1, a8])
    print(f"\n  总结果: {'全部通过' if all_pass else '部分未通过'}")

    # ---- 邮件日志 ----
    print("\n" + "=" * 72)
    print("  邮件告警日志")
    print("=" * 72)
    for a in alerts:
        print(f"\n{a['email_body']}")

    # ---- 保存结果 ----
    output: Dict[str, Any] = {
        'alerts': [
            {k: v for k, v in a.items() if k != 'email_body'}
            for a in alerts
        ],
        'clusters': {
            cname: len(stocks) for cname, stocks in clusters.items()
        },
        'anchors': {
            'A1_risk_daily_0615_0620': a1,
            'A2_risk_weekly_june_last': a2,
            'A3_risk_email_june': a3,
            'A4_risk_before_july': a4,
            'A5_opp_daily_1015_1020': a5,
            'A6_opp_weekly_oct_last': a6,
            'A7_opp_email_oct': a7,
            'A8_opp_email_triggered': a8,
            'all_pass': all_pass,
        }
    }

    workdir = os.path.dirname(os.path.abspath(__file__))
    json_path = os.path.join(workdir, 'backtest_result_v2.json')
    with open(json_path, 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"\n结果已保存: {json_path}")

    # 邮件日志
    email_log = ""
    for a in alerts:
        email_log += a['email_body'] + "\n\n"
    log_path = os.path.join(workdir, 'alert_log_v2.txt')
    with open(log_path, 'w', encoding='utf-8') as f:
        f.write(email_log if email_log else "(无邮件告警)\n")
    print(f"邮件日志: {log_path}")

    return results


def run_daily(is_friday: bool = False):
    """
    每日实时运行入口（定时任务调用）。

    Parameters
    ----------
    is_friday : bool
        是否为周五。周五时额外执行周频确认和邮件发送。

    实际部署时：
      1. 替换 _fetch_price_data() 为真实数据源（如 tushare/akshare）
      2. 配置 smtp_config 中的 SMTP 服务器和收件人
      3. 日频每日 15:15 运行，周五 15:30 运行周频确认
    """
    print("=" * 72)
    print(f"  A股相变风险探测系统 v2.0 — 每日运行")
    print(f"  时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  模式: {'周五双重确认' if is_friday else '日频探测'}")
    print("=" * 72)

    # ---- Step 1: 获取价格数据 ----
    # 实际部署时替换为真实数据源
    print("\n[1] 获取最新价格数据...")
    stock_labels = None
    stock_names = None
    volume_df = None
    try:
        fetched = _fetch_price_data(include_volume=True)
        if len(fetched) == 4:
            price_df, volume_df, stock_labels, stock_names = fetched
        else:
            price_df, stock_labels, stock_names = fetched
        print(f"  数据范围: {price_df.index[0].date()} ~ {price_df.index[-1].date()}")
        print(f"  交易日数: {len(price_df)}, 股票数: {price_df.shape[1]}")
        if volume_df is not None:
            print(f"  成交量: 已获取（用于状态质地层量能维度）")
        else:
            print(f"  成交量: 未获取（量能维度将标为'无数据'）")
    except Exception as e:
        print(f"  [ERROR] 数据获取失败: {e}")
        return None

    # ---- Step 2: 动态聚类 ----
    print("\n[2] 动态聚类...")
    clusterer = DynamicClusterer(
        cluster_window=120, n_clusters=6,
        recluster_freq=20, min_cluster_size=5)
    cluster_history = clusterer.run_rolling(price_df)
    last_date = max(cluster_history.keys()) if cluster_history else None
    latest_clusters = cluster_history.get(last_date, {}) if last_date else {}
    for name, stocks in latest_clusters.items():
        print(f"    {name}: {len(stocks)} stocks")

    # ---- Step 3: 日频探测 ----
    print("\n[3] 日频探测...")
    scopes = {'全市场': price_df}
    for cname, stocks in latest_clusters.items():
        if len(stocks) >= 10:
            scopes[cname] = price_df[stocks]
    scope_sizes = {scope: df.shape[1] for scope, df in scopes.items()}

    daily_results = {}
    weekly_results = {}
    today_alerts = []

    for scope, df in scopes.items():
        print(f"\n  [{scope}] {df.shape[1]} stocks...")
        sub_vol = None
        if volume_df is not None:
            keep = [c for c in df.columns if c in volume_df.columns]
            if keep:
                sub_vol = volume_df[keep]
        daily_df = DailyDetector.run(df, volume_df=sub_vol)
        daily_results[scope] = daily_df

        today = daily_df.index[-1]
        today_row = daily_df.iloc[-1]
        risk_flag = today_row.get('alert_risk', False)
        opp_flag = today_row.get('alert_opportunity', False)
        warn_flag = today_row.get('warn_risk', False)

        # ---- 状态质地层输出（四阶段 + 质地 + 决策）----
        stage = today_row.get('stage', '数据不足')
        texture = today_row.get('texture', '-')
        signal = today_row.get('signal', '-')
        action = today_row.get('state_action', '-')
        weight = today_row.get('state_weight', '-')
        print(f"    [状态质地] 阶段={stage} | 质地={texture} | "
              f"信号={signal} | 动作={action} | 建议权重={weight}")

        if risk_flag:
            print(f"    [风险] {today.date()} 日频强信号触发!")
            print(f"           {today_row.get('risk_reason', '')}")
            print(f"           drift20={today_row.get('drift20', float('nan')):.1f}%, "
                  f"ac_slope={today_row.get('ac_slope', float('nan')):+.2f}, "
                  f"vol_ratio={today_row.get('vol_ratio', float('nan')):.2f}")
        elif warn_flag:
            print(f"    [预警] {today.date()} 日频风险预警触发"
                  f"(20日漂移>{DailyDetector.RISK_DRIFT_WARN:.0f}%+AC拐头+放量)")
            print(f"           {today_row.get('risk_reason', '')}")
        if opp_flag:
            print(f"    [机会] {today.date()} 日频机会触发（AC回升+放量，新秩序酝酿）")
            print(f"           {today_row.get('opp_reason', '')}")

        if not risk_flag and not opp_flag and not warn_flag:
            print(f"    {today.date()} 正常，无相变信号")

    # ---- Step 4: 5 大关键指数判定（相变 + AC 状态 + 成交量）----
    #  说明：原流程只做「动态聚类 → 板块级机会/风险发现」，本步对其追加
    #       「5 个关键宽基指数」的顶底判定，口径与板块级完全一致。
    #      失败不影响原有聚类/散度推送（超出即跳过指数区块）。
    key_index_results = []
    print("\n[4] 5 大关键指数判定（沪深300/中证500/中证1000/创业板指/科创50）...")
    try:
        import key_index_judge as _kij
        key_index_results = _kij.judge(
            price_df, volume_df=volume_df, daily_results=daily_results)
        for _r in key_index_results:
            print(_kij.format_line(_r))
    except Exception as _e:
        print(f"  [WARN] 关键指数判定失败（不影响原有推送）: {_e}")
        key_index_results = []

    # ---- Step 5: 飞书推送日报 ----
    print("\n[5] 飞书推送日报...")

    # 生成聚类语义描述（含评分和建议）
    cluster_descs = clusterer.describe_clusters(
        price_df, latest_clusters,
        stock_labels=stock_labels,
        stock_names=stock_names,
        daily_results=daily_results)

    for cname, desc in cluster_descs.items():
        print(f"    {cname}: {desc['description']}")

    today_date = daily_results['全市场'].index[-1] if '全市场' in daily_results else datetime.now()
    if hasattr(today_date, 'strftime'):
        date_str = today_date.strftime('%Y-%m-%d')
    else:
        date_str = str(today_date)

    weekday_map = {0: '周一', 1: '周二', 2: '周三', 3: '周四', 4: '周五', 5: '周六', 6: '周日'}
    weekday_str = weekday_map.get(datetime.now().weekday(), '')

    # 小市值看多聚类分析（失败重试一次，仍失败则标记"获取失败"）
    print("\n  [小市值聚类] 分析小市值逆势上涨股...")
    small_cap_clusters = SmallCapClusterAnalyzer.run()
    small_cap_failed = False
    if small_cap_clusters is None:
        print("  [小市值聚类] 首次获取失败，重试一次...")
        small_cap_clusters = SmallCapClusterAnalyzer.run()
    if small_cap_clusters is None:
        print("  [小市值聚类] 重试仍失败，卡片将标注'获取失败'")
        small_cap_clusters = None
        small_cap_failed = True

    # 防重复推送：检查当日锁文件
    workdir = os.path.dirname(os.path.abspath(__file__))
    lock_file = os.path.join(workdir, f'.pushed_lock_{date_str}')
    if os.path.exists(lock_file):
        print(f"  ⏭️ 当日已推送过飞书日报（锁文件存在: {date_str}），跳过重复推送")
    else:
        feishu_ok = FeishuNotifier.send_daily_report(
            date_str, weekday_str, daily_results, latest_clusters,
            cluster_descs, small_cap_clusters, small_cap_failed=small_cap_failed,
            scope_sizes=scope_sizes, key_index_results=key_index_results)
        if feishu_ok:
            print("  飞书日报推送成功")
            # 写入锁文件，防止当日重复推送
            with open(lock_file, 'w', encoding='utf-8') as f:
                f.write(f'pushed at {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}')
        else:
            print("  飞书日报推送失败")

    # ---- Step 6: 周五双重确认 + 邮件告警 + 飞书告警卡片 ----
    if is_friday:
        print("\n[6] 周五双重确认...")
        smtp_config = _get_smtp_config()
        system = PhaseTransitionSystem(clusterer=clusterer, smtp_config=smtp_config)

        # 关键指数报警灯扫描（用户 2026-11-04 定稿口径）：
        #   计数单位＝5 大关键指数**逐指数**（沪深300/中证500/中证1000/创业板指/科创50），
        #   跨指数不汇总；灯＝红(风险强信号)/黄(风险预警)/蓝(机会)三档报警灯。
        #   只有「单只指数自身一周报警灯 ≥3」才发邮件；未达标则不发。
        key_light_hits = []
        _ki_min = 3
        _fri = daily_results['全市场'].index[-1] if '全市场' in daily_results else None
        try:
            import key_index_judge as _kij
            _ki_min = int(getattr(_kij, 'KEY_LIGHT_MIN', 3))
            if _fri is not None:
                _series = _kij.judge_series(
                    price_df, volume_df=volume_df,
                    daily_results=daily_results, end=_fri)
                key_light_hits = _kij.light_scan(_series, _fri)
        except Exception as _e:
            print(f"  [WARN] 关键指数报警灯扫描失败（本次不发邮件）: {_e}")
            key_light_hits = []

        if key_light_hits:
            _desc = '、'.join(
                "%s(红%d/黄%d/蓝%d=%d)" % (
                    h['名称'], h['红'], h['黄'], h['蓝'], h['合计'])
                for h in key_light_hits)
            print(f"  关键指数报警灯达标（单只指数≥{_ki_min} 灯，才发邮件）: {_desc}")
        else:
            print(f"  关键指数报警灯扫描：无单只指数达到≥{_ki_min} 灯阈值，本次不发邮件")

        for scope, df in scopes.items():
            daily_df = daily_results[scope]
            weekly_price = df.resample('W-FRI').last().dropna(how='all')
            weekly_df = WeeklyDetector.run(weekly_price)
            weekly_results[scope] = weekly_df

            friday_dates = df.resample('W-FRI').last().index
            latest_fri = friday_dates[-1]
            # 邮件不再由探测范围汇总触发（原「所有范围/指数合计≥3」口径作废），
            # 统一改由关键指数报警灯扫描在下方逐指数放行。
            alerts = system.alert_mgr.check_and_alert(
                latest_fri, daily_df, weekly_df, scope=scope,
                allow_email=False)
            if alerts:
                for a in alerts:
                    today_alerts.append(a)
                    print(f"\n  *** {a['alert_type']} ALERT: {scope} @ {a['date']} ***")
                    print(f"      daily_days={a['daily_alert_days']}, "
                          f"z_psi_w={a['z_psi_w']:.2f}")

                    # 发送飞书告警卡片
                    FeishuNotifier.send_alert_card(a)
                    print(f"  飞书告警卡片已推送")

                    # 邮件改由关键指数报警灯扫描放行
                    if a.get('email_sent'):
                        print(f"  邮件已发送至 410119229@qq.com")
                    else:
                        print(f"  邮件未发送（未达「单只关键指数≥{_ki_min} 灯」阈值）")

        # 达标的关键指数：逐指数发邮件（跨指数不汇总）+ 飞书告警卡片
        for h in key_light_hits:
            _date_s = str(_fri.date()) if _fri is not None else ''
            _kind_cn = '风险' if h['kind'] == 'RISK' else '机会'
            _subj = ("⚠️ %s关键指数报警灯提醒 %s | %s（红%d/黄%d/蓝%d）"
                     % (_kind_cn, _date_s, h['名称'], h['红'], h['黄'], h['蓝']))
            _body = "\n".join([
                f"**{_kind_cn}关键指数报警灯提醒 · {h['名称']}**",
                "",
                f"本周（截至 {_date_s}）**{h['名称']}** 自身累计报警灯 **{h['合计']}** 个"
                f"（红={h['红']}、黄={h['黄']}、蓝={h['蓝']}），达到「单只指数 ≥{_ki_min} 灯」阈值。",
                "",
                "口径：计数单位＝5 大关键指数逐指数，**跨指数不汇总**；"
                "灯＝红(风险强信号)/黄(风险预警)/蓝(机会) 三档报警灯。",
                "由 A股相变探测系统自动判定，仅供研究参考，不构成投资建议。",
            ])
            _ok = system.alert_mgr.send_email(_subj, _body)
            _rec = {'alert_type': h['kind'], 'date': _date_s, 'scope': h['名称'],
                    'daily_alert_days': h['合计'], 'weekly_confirmed': True,
                    'z_psi_w': 0.0, 'xi_w': 0.0, 'z_xi_w': 0.0, 'z_chi_w': 0.0,
                    'email_subject': _subj, 'email_body': _body, 'email_sent': _ok}
            today_alerts.append(_rec)
            FeishuNotifier.send_alert_card(_rec)
            print(f"  关键指数 {h['名称']} 报警灯提醒：邮件{'已发送' if _ok else '发送失败'}，"
                  f"飞书告警卡片已推送")

    # ---- Step 5: 保存日志 ----
    workdir = os.path.dirname(os.path.abspath(__file__))
    log_path = os.path.join(workdir, 'daily_run.log')
    with open(log_path, 'a', encoding='utf-8') as f:
        f.write(f"\n{'='*60}\n")
        f.write(f"运行时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"模式: {'周五双重确认' if is_friday else '日频探测'}\n")
        if today_alerts:
            for a in today_alerts:
                f.write(a['email_body'] + "\n\n")
        else:
            f.write("(无告警)\n")
    print(f"\n日志已保存: {log_path}")

    return {
        'daily_results': daily_results,
        'weekly_results': weekly_results,
        'alerts': today_alerts,
    }


# ============================================================================
# 小市值聚类分析器（每日飞书日报附加模块）
# ============================================================================

class SmallCapClusterAnalyzer:
    """
    小市值逆势上涨股聚类分析器

    流程：
      1. 拉全市场实时行情（新浪接口）
      2. 筛小市值候选（价格<30元、成交额<3亿、剔除ST/北交所）
      3. 取今日涨幅前150只，拉近20日K线（新浪K线接口）
      4. Ward层次聚类 → 8组
      5. 逐只查主营业务（百度百科），给每组命名
      6. 按近20日累计涨幅排序，取前4组作为"看多聚类"
    """

    # 新浪实时行情接口
    SPOT_URL = 'https://hq.sinajs.cn/list='
    # 新浪K线接口
    KLINE_URL = 'https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_{code}_/CN_MarketDataService.getKLineData'

    @classmethod
    def run(cls) -> Optional[List[dict]]:
        """
        执行完整分析，返回看多聚类列表。

        Returns
        -------
        Optional[List[dict]]
            看多聚类列表，每项含 name, biz, n, today_avg, cum_20d, avg_corr, members
            失败返回 None
        """
        # Step 1: 获取全市场行情（DataHub 股票模块）
        print('  [小市值] 获取全市场行情(DataHub)...')
        _tune_datahub_degradation()
        try:
            from data_hub.collectors.stocks import get_stock_spot
            raw = get_stock_spot()
        except Exception as e:
            print(f'  [小市值] DataHub 行情获取失败: {e}')
            return None
        if raw is None or len(raw) == 0:
            print('  [小市值] DataHub 行情为空，跳过')
            return None

        df = raw.rename(columns={
            'code': 'code', 'symbol': 'code', 'name': 'name', 'price': 'price',
            'change_pct': 'pct', 'pct_chg': 'pct', 'amount': 'amount'
        })
        for col in ('code', 'name', 'price', 'pct', 'amount'):
            if col not in df.columns:
                print(f'  [小市值] DataHub 行情缺列 {col}，跳过')
                return None
        df = df[df['code'].astype(str).str.replace('sh', '').str.replace('sz', '').str[:1].isin(['0', '3', '6'])]
        df = df[~df['name'].str.contains('ST|退市', na=False)]
        for col in ['price', 'pct', 'amount']:
            df[col] = pd.to_numeric(df[col], errors='coerce')
        df = df.dropna(subset=['price', 'pct'])
        print(f'  [小市值] 沪深A股: {len(df)}只')

        # Step 2: 筛小市值候选
        df_small = df[(df['price'] < 30) & (df['amount'] < 3e8) & (df['amount'] > 1e6)].copy()
        df_up = df_small[df_small['pct'] > 3].sort_values('pct', ascending=False)
        print(f'  [小市值] 小市值上涨>3%: {len(df_up)}只')
        if len(df_up) < 20:
            print('  [小市值] 上涨股不足20只，跳过聚类')
            return []

        # Step 3: 取前150只拉K线
        candidates = df_up.nlargest(150, 'pct')
        price_data = {}
        for _, row in candidates.iterrows():
            code = row['code']
            try:
                from data_hub.collectors.stocks import get_stock_daily
                # DataHub 现货返回形如 sh603155/sz300871，先归一成纯 6 位数字，
                # 再拼 ts_code，避免拼出 sh603155.SZ 这类非法代码导致全源取数失败
                pure = str(code).strip().lower()
                for _pre in ('sh', 'sz', 'bj'):
                    if pure.startswith(_pre):
                        pure = pure[len(_pre):]
                pure = pure.split('.')[0]
                suffix = 'SH' if pure.startswith('6') else ('BJ' if pure.startswith(('8', '4')) else 'SZ')
                start_d = (datetime.now() - timedelta(days=70)).strftime('%Y%m%d')
                end_d = datetime.now().strftime('%Y%m%d')
                kdf = get_stock_daily(f'{pure}.{suffix}', start_date=start_d, end_date=end_d)
                if kdf is not None and len(kdf) >= 15:
                    dcol = 'trade_date' if 'trade_date' in kdf.columns else 'date'
                    closes = pd.to_numeric(kdf.sort_values(dcol)['close'], errors='coerce').dropna().tolist()
                    if len(closes) >= 15:
                        price_data[code] = [float(x) for x in closes[-25:]]
            except Exception:
                pass
        print(f'  [小市值] K线获取成功: {len(price_data)}只')
        if len(price_data) < 15:
            print('  [小市值] K线数据不足15只，跳过聚类')
            return []

        # 对齐长度：截断到最短长度，避免 DataFrame 报错
        min_len = min(len(v) for v in price_data.values())
        price_data = {k: v[-min_len:] for k, v in price_data.items()}
        print(f'  [小市值] 对齐K线长度: {min_len}根')

        # Step 4: 层次聚类
        price_df = pd.DataFrame(price_data)
        returns_df = np.log(price_df / price_df.shift(1)).dropna()
        corr_matrix = returns_df.corr().values
        N = corr_matrix.shape[0]

        dist_matrix = 1.0 - np.abs(corr_matrix)
        np.fill_diagonal(dist_matrix, 0.0)
        dist_matrix = (dist_matrix + dist_matrix.T) / 2.0
        dist_matrix = np.clip(dist_matrix, 0, 2)
        condensed = squareform(dist_matrix, checks=False)
        Z = linkage(condensed, method='ward')
        labels = fcluster(Z, t=8, criterion='maxclust')

        code_list = list(price_data.keys())
        clusters_raw = {}
        for i, label in enumerate(labels):
            clusters_raw.setdefault(label, []).append(code_list[i])

        # Step 5: 分析每个聚类
        results = []
        for label, members in clusters_raw.items():
            n = len(members)
            if n < 3:
                continue

            member_idx = [code_list.index(c) for c in members]
            sub_corr = corr_matrix[np.ix_(member_idx, member_idx)]
            upper = np.triu_indices(n, k=1)
            avg_corr = float(np.mean(np.abs(sub_corr[upper])))

            today_pcts = [float(df_up.loc[df_up['code'] == c, 'pct'].values[0])
                          for c in members if c in df_up['code'].values]
            avg_pct = float(np.mean(today_pcts)) if today_pcts else 0

            member_returns = returns_df[members]
            cum_20d = float((np.exp(member_returns.sum()) - 1).mean() * 100)

            # 序参量
            cov = np.cov(returns_df[members].values, rowvar=False)
            if cov.ndim == 0:
                cov = cov.reshape(1, 1)
            d = np.sqrt(np.diag(cov))
            d[d == 0] = 1e-10
            corr_clean = cov / np.outer(d, d)
            np.fill_diagonal(corr_clean, 1.0)
            eigenvalues = np.sort(np.linalg.eigvalsh(corr_clean))[::-1]
            psi = float(eigenvalues[:min(5, len(eigenvalues))].sum() / eigenvalues.sum())

            # 成员信息（名称+涨幅）
            member_info = []
            for c in members:
                name = str(df_up.loc[df_up['code'] == c, 'name'].values[0])
                pct = float(df_up.loc[df_up['code'] == c, 'pct'].values[0])
                member_info.append({'code': c, 'name': name, 'pct': round(pct, 1)})
            member_info.sort(key=lambda x: -x['pct'])

            results.append({
                'label': label, 'n': n, 'avg_corr': round(avg_corr, 2),
                'psi': round(psi, 3),
                'today_avg': round(avg_pct, 2), 'cum_20d': round(cum_20d, 2),
                'members': member_info,
            })

        # Step 6: 按近20日涨幅排序
        results.sort(key=lambda x: -x['cum_20d'])

        # Step 7: 自动命名
        cls._auto_name_clusters(results)

        # 取前4组作为看多聚类
        top_clusters = results[:4]
        print(f'  [小市值] 聚类完成: {len(results)}组, 看多TOP4: '
              + ', '.join(f'{c["name"]}({c["cum_20d"]:+.1f}%)' for c in top_clusters))
        return top_clusters

    @staticmethod
    def _auto_name_clusters(clusters: list):
        """
        根据成分股名称关键词自动给聚类命名。
        由于无法在沙箱中稳定拉取每只股票的行业标签，
        这里用股票名称中的关键词做简单主题识别。
        """
        # 关键词→主题映射
        keyword_map = {
            '科技': '科技', '智能': '智能装备', '信息': '信息技术', '软件': '软件',
            '电子': '电子', '半导体': '半导体', '芯': '半导体',
            '电气': '电气设备', '电': '电力', '能源': '新能源', '新能': '新能源',
            '光伏': '光伏', '风电': '风电', '电池': '电池',
            '医': '医药', '药': '医药', '健康': '大健康', '生物': '生物医药',
            '环保': '环保', '节能': '节能环保', '废': '环保',
            '地产': '房地产', '置业': '房地产', '城': '城建',
            '建': '建材建筑', '材': '材料', '钢': '钢铁', '铁': '钢铁',
            '化工': '化工', '化': '化工', '塑': '塑料', '橡胶': '橡胶',
            '食': '食品消费', '酒': '食品消费', '农': '农业',
            '服装': '纺织服装', '纺': '纺织服装', '服饰': '纺织服装',
            '金融': '金融', '证券': '金融', '银行': '金融',
            '机械': '机械', '设备': '机械设备', '精工': '精密制造',
            '通': '通信', '传媒': '传媒', '文旅': '文旅', '体育': '体育',
            '园林': '园林', '测绘': '测绘', '设计': '设计咨询',
            '纸': '造纸', '林': '林业',
        }

        for cl in clusters:
            names = [m['name'] for m in cl['members']]
            # 统计关键词命中
            theme_count = {}
            for name in names:
                for kw, theme in keyword_map.items():
                    if kw in name:
                        theme_count[theme] = theme_count.get(theme, 0) + 1
                        break

            if theme_count:
                sorted_themes = sorted(theme_count.items(), key=lambda x: -x[1])
                top_theme = sorted_themes[0][0]
                if len(sorted_themes) > 1 and sorted_themes[0][1] == sorted_themes[1][1]:
                    # 并列主题
                    top2 = [sorted_themes[0][0], sorted_themes[1][0]]
                    cl['name'] = '+'.join(top2) + '组'
                elif sorted_themes[0][1] / len(names) > 0.5:
                    cl['name'] = f'{top_theme}主导组'
                else:
                    cl['name'] = f'{top_theme}+混合组'
            else:
                cl['name'] = '多元混合组'

            # 业务方向描述
            cl['biz'] = '、'.join(names[:6])
            if cl['n'] > 6:
                cl['biz'] += f'等{cl["n"]}只'

            # 趋势标签
            if cl['cum_20d'] > 5:
                cl['trend'] = '持续强势'
            elif cl['cum_20d'] > 0:
                cl['trend'] = '小幅上涨'
            elif cl['cum_20d'] > -5:
                cl['trend'] = '微跌反弹'
            else:
                cl['trend'] = '超跌反弹'


def _fetch_price_data(include_volume: bool = False):
    """
    获取最新价格数据（唯一入口：DataHub，多源降级由 DataHub 自行决定）。

    流程：
      1. DataHub 交易日历取最近交易日（含今天）
      2. DataHub 全市场当日行情（get_market_daily）
      3. 剔除 ST / 停牌(vol==0) / 上市不足 250 自然日
      4. 按成交额取 top N_STOCKS 作为代表股票池
      5. DataHub get_stock_daily 逐只拉前复权日线，覆盖 ZSCORE_WINDOW 所需历史
      6. 数据闸门：最后一根K线日期必须 == 最新交易日，否则拒绝返回

    约束：剔除 ST/停牌/次新；前复权收盘价。

    Parameters
    ----------
    include_volume : bool
        为 True 时额外返回与 price_df 同口径的日频成交量 DataFrame（单位：手，
        取自腾讯 fqkline 第 6 列）。默认 False 保持既有 3 元组返回，向后兼容。

    Returns
    -------
    include_volume=False:
        (price_df, stock_labels, stock_names)
    include_volume=True:
        (price_df, volume_df, stock_labels, stock_names)

    其中 stock_labels / stock_names 为 {ts_code: 行业} / {ts_code: 名称}
    （用于聚类中文命名与成分股展示）。
    """
    _ensure_datahub_paths()

    from data_hub.collectors.stocks import get_trade_dates, get_market_daily, get_stock_daily
    from data_hub import edb

    _tune_datahub_degradation()

    # ---- Step 1: 最近交易日（DataHub 交易日历）----
    today = datetime.now().strftime('%Y%m%d')
    dates = get_trade_dates('20250801', today)
    if not dates:
        print("  [DATA-GATE] DataHub 交易日历为空，拒绝使用旧数据")
        raise SystemExit(3)
    latest_td = max(str(d) for d in dates)
    print(f"  最近交易日: {latest_td} (今天 {today})")
    if latest_td < today[:8]:
        print(f"  [WARN] 最新交易日 {latest_td} 早于今天 {today}（今日未收盘或休市），使用最近交易日数据")

    # ---- Step 2: 全市场当日行情（DataHub 股票模块）----
    daily = get_market_daily(trade_date=latest_td)
    if daily is None or len(daily) == 0:
        print(f"  [DATA-GATE] DataHub 全市场行情为空({latest_td})，拒绝使用旧数据")
        raise SystemExit(3)
    print(f"  全市场 {latest_td}: {len(daily)} 只")
    if len(daily) < 3000:
        # 全市场截面不足（多半是降级到了只返回百余只的兜底层），
        # 继续算会把残缺样本当成全市场，宁可显式失败。
        print(f"  [DATA-GATE] 全市场行情仅 {len(daily)} 只(<3000)，判定为降级残档，拒绝使用")
        raise SystemExit(3)

    # ---- Step 3: 基础信息 + 剔除 ST/停牌 ----
    basic = edb.get_dataset('CN.MARKET.STOCK.BASIC')
    if basic is None or len(basic) == 0:
        print("  [DATA-GATE] DataHub 股票基础信息为空，拒绝使用旧数据")
        raise SystemExit(3)
    daily = _merge_basic_info(daily, basic)
    daily = daily[daily['name'].notna()]
    daily = daily[~daily['name'].astype(str).str.contains('ST|退', na=False)]
    daily = daily[pd.to_numeric(daily['vol'], errors='coerce').fillna(0) > 0]
    print(f"  剔除 ST/停牌后: {len(daily)} 只")

    # ---- Step 4: 按成交额取 top N ----
    N_STOCKS = 200
    daily['amount'] = pd.to_numeric(daily['amount'], errors='coerce')
    daily = daily.sort_values('amount', ascending=False).head(N_STOCKS)
    pool = daily['ts_code'].tolist()
    print(f"  股票池: 成交额 top {len(pool)}")

    # ---- Step 5: DataHub 逐只拉前复权日线（次新由历史长度过滤，>=300 根）----
    start_s = (datetime.strptime(latest_td, '%Y%m%d') - timedelta(days=700)).strftime('%Y%m%d')
    expect_key = datetime.strptime(latest_td, '%Y%m%d').strftime('%Y-%m-%d')

    hist = {}
    vol_hist = {}
    for i, code in enumerate(pool):
        try:
            df = get_stock_daily(code, start_date=start_s, end_date=latest_td)
        except Exception as e:
            print(f"    [{i}] {code} DataHub 取数失败: {str(e)[:50]}")
            continue
        if df is None or len(df) < 300:
            print(f"    [{i}] {code} 历史不足({0 if df is None else len(df)})，按次新跳过")
            continue
        dcol = 'trade_date' if 'trade_date' in df.columns else 'date'
        bars, vols = {}, {}
        for _, row in df.iterrows():
            d8 = str(row[dcol]).replace('-', '')
            try:
                bars[f'{d8[:4]}-{d8[4:6]}-{d8[6:8]}'] = float(row['close'])
            except Exception:
                continue
            if include_volume and pd.notna(row.get('vol')):
                vols[f'{d8[:4]}-{d8[4:6]}-{d8[6:8]}'] = float(row['vol'])
        bars = dict(sorted(bars.items()))
        bars = {k: v for k, v in bars.items() if k <= expect_key}
        if expect_key not in bars:
            print(f"    !! {code} 缺 {expect_key}，跳过")
            continue
        if len(bars) < 300:
            print(f"    [{i}] {code} 有效K线不足，跳过")
            continue
        hist[code] = bars
        if include_volume:
            vol_hist[code] = {k: vols.get(k, np.nan) for k in bars.keys()}
        if (i + 1) % 25 == 0:
            print(f"    已拉取 {i + 1}/{len(pool)}")

    if len(hist) < 60:
        print(f"  [DATA-GATE] 有效股票数不足 ({len(hist)} < 60)，拒绝使用旧数据")
        raise SystemExit(3)

    price_df = pd.DataFrame(hist)
    price_df.index = pd.to_datetime(price_df.index, format='%Y-%m-%d')
    price_df = price_df.dropna(how='all').sort_index()

    volume_df = None
    if include_volume:
        volume_df = pd.DataFrame(vol_hist)
        volume_df.index = pd.to_datetime(volume_df.index, format='%Y-%m-%d')
        volume_df = volume_df.reindex(index=price_df.index, columns=price_df.columns)

    # ---- Step 6: 数据闸门：最新日期必须 == 最新交易日 ----
    last_date = price_df.index[-1]
    expect = pd.Timestamp(expect_key)
    print(f"  数据范围: {price_df.index[0].date()} ~ {last_date.date()}, 股票 {price_df.shape[1]} 只")
    if last_date != expect:
        print(f"  [DATA-GATE] 数据最新日期 {last_date.date()} != 最新交易日 {expect.date()}，拒绝发送")
        raise SystemExit(3)
    missing_today = price_df.columns[price_df.iloc[-1].isna()].tolist()
    if missing_today:
        print(f"  [DATA-GATE] {len(missing_today)} 只股票缺最新交易日数据: {missing_today[:10]}... 拒绝发送")
        raise SystemExit(3)

    # 行业标签与证券中文名
    _lab = daily.set_index('ts_code')
    stock_labels = _lab['industry'].fillna('其他').astype(str).replace('', '其他').to_dict()
    stock_names = _lab['name'].to_dict()

    if include_volume:
        return price_df, volume_df, stock_labels, stock_names
    return price_df, stock_labels, stock_names


def _get_smtp_config() -> dict:
    """
    获取 SMTP 配置（163邮箱 → QQ邮箱）。

    发件人: songshang951@163.com
    收件人: 410119229@qq.com
    """
    return {
        'host': 'smtp.163.com',
        'port': 465,
        'username': 'songshang951@163.com',
        'password': 'TBmy7DAsj9aNJdxb',
        'recipients': ['410119229@qq.com'],
        'display_name': 'DuMate 相变探测系统',
    }


_DURATION_PANEL_CANDIDATES = [
    os.environ.get('PTS_PANEL_ALL', ''),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), '.panel_all.pkl'),
    '/home/work/dumate/5eaa88f7d2d5403f9ae855f5fcfd7f34/workspace/'
    'ses_gffe5eacf3e9b6ffepsoXD3GZkbNP7g/.panel_all.pkl',
]


def _decay_duration_reference(min_spells: int = 4) -> Optional[str]:
    """回溯『瓦解期 / 🟠瓦解扩散』状态的历史持续段，生成卡片参考文本。

    口径与 5 大关键指数回测一致：使用长史市场级板块面板
    （全市场 / 创业板 / 科创板，.panel_all.pkl）。

    说明
    ----
    系统本身不对该信号的持续时长做预测，这里只给出历史 base rate 作参考；
    面板缺失、字段不全或有效样本不足（< min_spells 段）时返回 None，
    卡片不渲染该区块，不影响主流程。
    """
    import pickle
    import statistics as _st

    panel = None
    for _p in _DURATION_PANEL_CANDIDATES:
        if not _p or not os.path.exists(_p):
            continue
        try:
            _cand = pickle.load(open(_p, 'rb'))
        except Exception:
            continue
        if isinstance(_cand, dict) and '全市场' in _cand:
            panel = _cand
            break
    if panel is None:
        return None

    def _spells(mask):
        """连续 True 段 → [(起始日, 结束日, 长度)]（长度按交易日计数）。"""
        segs, cur = [], None
        for ts, v in mask.items():
            if bool(v):
                cur = [ts, ts] if cur is None else [cur[0], ts]
            elif cur is not None:
                segs.append(cur)
                cur = None
        if cur is not None:
            segs.append(cur)
        idx = mask.index
        return [(a, b, idx.get_loc(b) - idx.get_loc(a) + 1) for a, b in segs]

    decay_lens, signal_lens = [], []
    win_start = win_end = None
    for _board, _node in panel.items():
        _df = _node['df'] if isinstance(_node, dict) and 'df' in _node else _node
        if _df is None or len(_df) == 0 or 'stage' not in _df.columns:
            continue
        _s0, _s1 = _df.index[0], _df.index[-1]
        win_start = _s0 if win_start is None or _s0 < win_start else win_start
        win_end = _s1 if win_end is None or _s1 > win_end else win_end
        for _a, _b, _n in _spells(_df['stage'] == STAGE_DECAY):
            if _a == _s0:      # 剔除面板起始日即处于瓦解期的左端截断段
                continue
            decay_lens.append(_n)
        if 'signal' in _df.columns:
            for _a, _b, _n in _spells(_df['signal'] == '🟠瓦解扩散'):
                if _a == _s0:
                    continue
                signal_lens.append(_n)

    if len(decay_lens) < min_spells:
        return None

    def _fmt(vals):
        vals = sorted(vals)
        med = int(round(_st.median(vals)))
        return med, vals[0], vals[-1]

    d_med, d_lo, d_hi = _fmt(decay_lens)
    win_txt = ''
    if win_start is not None and win_end is not None:
        win_txt = f'{pd.Timestamp(win_start).date()}~{pd.Timestamp(win_end).date()}'

    lines = ['⏳ **持续时长参考**（历史经验 · 非预测）',
             f'同口径长史板块面板回溯（{win_txt}，全市场/创业板/科创板）：',
             f'▪ 瓦解期：{len(decay_lens)} 段，单段 {d_lo}~{d_hi} 个交易日，中位 {d_med} 个交易日']
    if signal_lens:
        _, s_lo, s_hi = _fmt(signal_lens)
        lines.append(f'▪ 🟠瓦解扩散：单次 {s_lo}~{s_hi} 个交易日（{len(signal_lens)} 次），'
                     '常在整段瓦解期内间断再现')
    lines.append('样本偏少，仅作经验参考；系统不预测本次必然持续同样时长。')
    return '\n'.join(lines)


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == '--daily':
        is_friday = datetime.now().weekday() == 4  # 4 = Friday
        run_daily(is_friday=is_friday)
    else:
        run_backtest()
