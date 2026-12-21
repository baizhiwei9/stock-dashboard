# -*- coding: utf-8 -*-
try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
    from tasks._shared.csv_cache import read_csv_cached
from tasks._shared.csv_cache import read_csv_cached
"""胜率评估(修正版): 风险信号(三距离z任一>1.5σ)后 沪深300/科创50 出现>=2%单日暴跌的条件概率"""
import numpy as np, pandas as pd, json

DROP = 0.02
D = read_csv_cached('data/distance_series.csv', parse_dates=['date']).set_index('date')

def load_close(name):
    df = read_csv_cached(f'data/{name}.csv', parse_dates=['date']).set_index('date').sort_index()
    return df['close']
rets = pd.DataFrame({a: load_close(a).pct_change() for a in ['hs300', 'kc50']}).dropna()

sig = D[['z_time', 'z_factor', 'z_asset']].max(axis=1) > 1.5
D['signal'] = sig
D['dom'] = D[['z_time', 'z_factor', 'z_asset']].idxmax(axis=1).where(sig, '无信号')

def hit_matrix(hz):
    out = {}
    for a in ['hs300', 'kc50']:
        v = np.empty(len(D), dtype=float)
        v[:] = np.nan
        for i, dt in enumerate(D.index):
            idx = rets.index.get_loc(dt)
            fut = rets.index[idx+1: idx+1+hz]
            if len(fut) < hz:
                continue
            v[i] = float((rets.loc[fut, a] <= -DROP).any())
        out[a] = v
    return out

res = {}
for hz in [1, 3, 5]:
    hm = hit_matrix(hz)
    row = {'horizon': hz}
    for a in ['hs300', 'kc50']:
        v = pd.Series(hm[a], index=D.index)
        s, ns = v[sig], v[~sig]
        row[f'{a}_sig_n'] = int(sig.sum()); row[f'{a}_sig_hit'] = int(s.notna().sum() and s.sum())
        ss, nsd = s.mean(), ns.mean()
        row[f'{a}_sig_rate'] = float(ss); row[f'{a}_nosig_rate'] = float(nsd)
        row[f'{a}_lift'] = float(ss / nsd) if nsd > 0 else np.nan
        row[f'{a}_hit_count'] = int(s.sum())
    res[hz] = row

print("===== 条件胜率: 信号后未来N交易日内出现 >=2% 单日暴跌 =====")
print(f"{'N日':<5}{'资产':<8}{'信号后':<10}{'无信号':<10}{'信号命中':<10}{'提升':<6}")
for hz in [1, 3, 5]:
    r = res[hz]
    for a in ['hs300', 'kc50']:
        print(f"{hz:<5}{a:<8}{r[f'{a}_sig_rate']*100:<10.2f}%{r[f'{a}_nosig_rate']*100:<10.2f}%"
              f"{r[f'{a}_hit_count']}/{r[f'{a}_sig_n']:<9}{r[f'{a}_lift']:<6.2f}")

print("\n===== 按主导模式分拆 (3日, 沪深300) =====")
hm3 = hit_matrix(3)
for a in ['hs300', 'kc50']:
    v = pd.Series(hm3[a], index=D.index)
    seg = D[sig].assign(hit=v.loc[sig])
    g = seg.groupby('dom')['hit'].agg(count='size', hit='sum', rate='mean')
    g['rate%'] = g['rate'] * 100
    print(f"--- {a} ---")
    print(g.round(2).to_string())

print("\n===== 2026年信号明细 =====")
y26 = D[(D.index >= '2026-01-01') & sig]
hm1 = hit_matrix(1); hm3 = hit_matrix(3)
for a in ['hs300','kc50']:
    y26[f'hit1_{a}'] = pd.Series(hm1[a], index=D.index).loc[y26.index]
    y26[f'hit3_{a}'] = pd.Series(hm3[a], index=D.index).loc[y26.index]
print(y26[['z_time','z_factor','z_asset','dom','hit1_hs300','hit3_hs300','hit1_kc50','hit3_kc50']].round(3).to_string())
print(f"\n2026年信号窗口数: {len(y26)} / {D[D.index>='2026-01-01'].shape[0]}")

json.dump({'horizons': res,
           'by_dom_3d': {a: {k: {'n': int(v['count']), 'hit': int(v['hit']), 'rate': float(v['rate'])}
                              for k, v in D[sig].assign(hit=pd.Series(hm3[a], index=D.index).loc[sig]).groupby('dom')['hit'].agg(count='size', hit='sum', rate='mean').iterrows()}
                         for a in ['hs300','kc50']},
           'signals_2026': [{'date': str(i.date()), 'dom': r['dom'],
                             'z_time': float(r['z_time']), 'z_factor': float(r['z_factor']), 'z_asset': float(r['z_asset']),
                             'hit3_hs300': bool(r['hit3_hs300']) if not np.isnan(r['hit3_hs300']) else None,
                             'hit3_kc50': bool(r['hit3_kc50']) if not np.isnan(r['hit3_kc50']) else None}
                            for i, r in y26.iterrows()]},
          open('data/winrate_result.json', 'w'), ensure_ascii=False, indent=2)
print("\n已保存 data/winrate_result.json")
