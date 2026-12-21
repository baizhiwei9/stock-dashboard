# -*- coding: utf-8 -*-
try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
    from tasks._shared.csv_cache import read_csv_cached
"""多因子结构视角市场状态诊断 - 沪深300 vs 科创50 测试运行
流程: 数据 -> R/F -> 四维张量 -> Tucker(HOSVD+HOOI) -> 三模式距离 -> z-score -> 归因 -> 基线对照
"""
import numpy as np
import pandas as pd
import json

T, H = 60, 21                          # 推荐窗口与horizon
ASSETS = ['hs300', 'kc50']             # 两个资产
FACTORS = ['szzs', 'zz1000', 'zz500', 'sz50', 'sz180', 'cyb', 'szhl']  # 7个风格因子代理
DATA = 'data'

# ---------- 1. 数据加载 ----------
def load_close(name):
    df = read_csv_cached(f'{DATA}/{name}.csv', parse_dates=['date']).set_index('date').sort_index()
    return df['close']

closes = {k: load_close(k) for k in set(ASSETS) | set(FACTORS)}
px = pd.DataFrame(closes).dropna()
rets = px.pct_change().dropna()
print(f"[1] 价格对齐 {px.shape}, 收益 {rets.shape}, 区间 {rets.index[0].date()} ~ {rets.index[-1].date()}")

rA = rets[ASSETS].copy()               # 资产收益 (T_all x N)

# ---------- 2. 因子暴露: 滚动60日单因子回归beta ----------
def rolling_beta_each(y: np.ndarray, factors: np.ndarray, win: int) -> np.ndarray:
    """y: (m,), factors: (m, K) -> beta_t[k]: 用 [t-win+1, t] 回归, 返回 (m, K), 前win-1行为NaN"""
    m, K = factors.shape
    out = np.full((m, K), np.nan)
    for t in range(win - 1, m):
        X = np.column_stack([np.ones(win), factors[t-win+1:t+1]])
        for k in range(K):
            XX = X[:, [0, k+1]]
            b, *_ = np.linalg.lstsq(XX, y[t-win+1:t+1], rcond=None)
            out[t, k] = b[1]
    return out

fmat = rets[FACTORS].values           # (m, K) 因子收益
Fbeta = np.stack([rolling_beta_each(rA[a].values, fmat, T) for a in ASSETS], axis=1)  # (m, N, K)
print(f"[2] 滚动beta: 形状{Fbeta.shape}, 有效{np.isfinite(Fbeta).sum()}")

# 截面 z-score (每时点x因子, 跨资产)
def cross_z(X):
    mu = np.nanmean(X, axis=1, keepdims=True)
    sd = np.nanstd(X, axis=1, keepdims=True)
    sd[sd < 1e-12] = 1.0
    return (X - mu) / sd

Fz = cross_z(Fbeta)
print(f"[3] 暴露z-score: 均值{np.nanmean(Fz):.6f} 标准差{np.nanstd(Fz):.6f} (截面N=2)")

# ---------- 3. 张量与Tucker工具 ----------
def unfold(X, mode):
    return np.moveaxis(X, mode, 0).reshape(X.shape[mode], -1)

def mode_product(X, U, mode):
    # U: (d_mode, r) 正交列; 投影该模式: X x_mode U (r = 压缩后)
    Xm = np.moveaxis(X, mode, 0)                  # (d, rest)
    out = np.tensordot(U.T, Xm, axes=(1, 0))      # (r, rest)
    return np.moveaxis(out, 0, mode)

def hosvd(X, ranks):
    Us = []
    for m in range(X.ndim):
        Um, *_ = np.linalg.svd(unfold(X, m), full_matrices=False)
        Us.append(Um[:, :ranks[m]])
    return Us

def hooi(X, ranks, max_iter=60, tol=1e-10):
    Us = hosvd(X, ranks)
    for _ in range(max_iter):
        Us_new = []
        for m in range(X.ndim):
            Y = X
            for n in range(X.ndim):
                if n != m:
                    Y = mode_product(Y, Us[n], n)
            Um, *_ = np.linalg.svd(unfold(Y, m), full_matrices=False)
            Us_new.append(Um[:, :ranks[m]])
        diff = max(np.linalg.norm(Us_new[m] @ Us_new[m].T - Us[m] @ Us[m].T) for m in range(X.ndim))
        Us = Us_new
        if diff < tol:
            break
    return Us

def proj_dist(U1, U2):
    P1 = U1 @ U1.T; P2 = U2 @ U2.T
    return float(np.linalg.norm(P1 - P2, ord='fro'))

def make_tensor(rw, fw):
    """rw: 收益窗口 (60,N), fw: 暴露z窗口 (60,N,K) -> (60,K,N,2)"""
    ch0 = np.repeat(rw[:, None, :], len(FACTORS), axis=1)          # (60,K,N)
    ch1 = np.moveaxis(fw, 1, 2)                                    # (60,K,N)
    return np.stack([ch0, ch1], axis=-1)

# ---------- 4. 滚动窗口: 距离序列 + 基线监视器（同一有效窗口集合） ----------
rvals = rA.values; fvals = Fz
n = len(rets); dates = rets.index
fcross = rets[FACTORS].subtract(rets[FACTORS].mean(axis=1), axis=0)  # 截面去均
ranks = [max(1, T // 5), max(1, len(FACTORS) // 5), 1, 2]  # 时间12/因子1/资产1(N=2防退化)/通道不压缩
print(f"[4] Tucker秩: {ranks}")

rows, ar5, ft, corr, disp = [], [], [], [], []
for t in range(T + H - 1, n):
    w0, w1 = t - T + 1, t                  # 当前窗口
    v0, v1 = w0 - H, w1 - H                # h日前窗口
    if (not np.isfinite(fvals[w0:w1+1]).all()) or (not np.isfinite(fvals[v0:v1+1]).all()):
        continue
    X1 = make_tensor(rvals[w0:w1+1], fvals[w0:w1+1])
    X2 = make_tensor(rvals[v0:v1+1], fvals[v0:v1+1])
    U1, U2 = hooi(X1, ranks), hooi(X2, ranks)
    rows.append((dates[t], proj_dist(U1[0], U2[0]), proj_dist(U1[1], U2[1]), proj_dist(U1[2], U2[2])))
    Rc = rets[ASSETS].iloc[w0:w1+1]
    Cv = Rc.cov().values
    ev = np.maximum(np.linalg.eigvalsh(Cv), 0); s = ev.sum()
    ar5.append(ev[-1] / s if s > 0 else 0.5)                     # 前1PC占比(N=2代替前5)
    Rcm = Rc - Rc.mean()
    ft.append(float(Rcm.iloc[-1].values @ np.linalg.pinv(Cv) @ Rcm.iloc[-1].values))
    corr.append(float(Rc.corr().iloc[0, 1]))
    disp.append(float(fcross.iloc[w0:w1+1].std(axis=1).mean()))
    if len(rows) == 1:
        print(f"[5] 首个有效窗口 t={t} -> {dates[t].date()}")

D = pd.DataFrame(rows, columns=['date', 'd_time', 'd_factor', 'd_asset']).set_index('date')
D['AR1'] = ar5; D['FT'] = ft; D['corr'] = corr; D['fdisp'] = disp
Dz = (D[['d_time', 'd_factor', 'd_asset']] - D[['d_time', 'd_factor', 'd_asset']].mean()) / D[['d_time', 'd_factor', 'd_asset']].std()
Dz.columns = ['z_time', 'z_factor', 'z_asset']
D = D.join(Dz)
rvs = rets[ASSETS].rolling(T).std().mean(axis=1)
D['rv'] = rvs.reindex(D.index).values
print(f"[6] 对齐后窗口数: {len(D)}, 区间 {D.index[0].date()} ~ {D.index[-1].date()}")
print("    距离统计:")
print(D[['d_time', 'd_factor', 'd_asset']].describe().T[['mean', 'std', 'min', 'max']].to_string())

# ---------- 5. 归因 ----------
def attribute(row):
    vals = [row['z_time'], row['z_factor'], row['z_asset']]
    mx = max(vals)
    if mx <= 1.5:
        return '非结构性压力'
    idx = int(np.argmax(vals))
    return ['全面市场崩盘(时间主导)', '因子/风格轮换(因子主导)', '信用消解/异质分散(资产主导)'][idx]

D['attribution'] = D.apply(attribute, axis=1)
D.to_csv('data/distance_series.csv')
print(f"[7] 激活(任一z>1.5)窗口数: {(D[['z_time','z_factor','z_asset']].max(axis=1) > 1.5).sum()}")

# ---------- 6. 最新窗口输出 ----------
latest = D.iloc[-1]
print("\n===== 最新窗口 =", latest.name.date(), "=====")
for col in ['d_time', 'd_factor', 'd_asset', 'z_time', 'z_factor', 'z_asset']:
    print(f"  {col}: {latest[col]:.4f}")
print(f"  激活门: max_z = {max(latest['z_time'], latest['z_factor'], latest['z_asset']):.3f} (>1.5触发)")
print(f"  主导模式: {latest['attribution']}")
print(f"  对照: AR1={latest['AR1']:.3f} FT={latest['FT']:.3f} corr={latest['corr']:.3f} fdisp={latest['fdisp']:.4f} rv={latest['rv']:.4f}")

pct = {c: float((D[c] <= latest[c]).mean()) for c in ['d_time', 'd_factor', 'd_asset']}
print(f"  历史百分位: { {k: f'{v*100:.1f}%' for k, v in pct.items()} }")

json.dump({'latest': latest.name.date().isoformat(),
           'z': {c: float(latest[c]) for c in ['z_time', 'z_factor', 'z_asset']},
           'd': {c: float(latest[c]) for c in ['d_time', 'd_factor', 'd_asset']},
           'activation_gate_hit': bool(max(latest['z_time'], latest['z_factor'], latest['z_asset']) > 1.5),
           'attribution': latest['attribution'],
           'percentile': pct, 'ar1': float(latest['AR1']), 'ft': float(latest['FT']),
           'corr': float(latest['corr']), 'fdisp': float(latest['fdisp']), 'rv': float(latest['rv'])},
          open('data/latest_result.json', 'w'), ensure_ascii=False, indent=2)
print("\n已保存 data/distance_series.csv 与 data/latest_result.json")