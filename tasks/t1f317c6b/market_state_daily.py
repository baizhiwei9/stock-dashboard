# -*- coding: utf-8 -*-
try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
    from tasks._shared.csv_cache import read_csv_cached
import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
"""市场状态每日诊断 - 参数化版本
方法论: 四维收益-暴露张量 + Tucker(HOSVD+HOOI) + 三模式子空间距离
- 资产池: broad=9宽基指数 / industry=21行业ETF(新浪不提供申万/中证行业指数K线, 用行业ETF做代理)
- 因子池: 7个风格因子, 滚动60日单因子回归beta为暴露, 截面z-score, 与两个资产池均无重叠
- T=60, h=21, 1.5sigma激活门, argmax归因
用法:
  python market_state_daily.py list
  python market_state_daily.py warmup --pool broad|industry   # 预热全量距离序列
  python market_state_daily.py run --pool broad|industry [--no-feishu]
  python market_state_daily.py run --all [--no-feishu]
"""
import argparse, json, os, sys, time, urllib.request
import numpy as np
import pandas as pd

# [baseline-stats] 基线组合统计栏（fail-safe，任何异常返回空值）
def _bs(key, kind='text'):
    try:
        import sys as _b
        _d = (WS + "/shared")
        if _d not in _b.path:
            _b.path.insert(0, _d)
        import report_stats as _r
        return _r.segment(key, kind)
    except Exception:
        return [] if kind in ('card', 'lines') else ''


T, H = 60, 21
# 吸收比率 AR 参数(对齐《吸收比率AR指标设计文档 v1.0》)
AR_WIN, AR_REF, AR_PCT = 20, 120, 90   # 相关矩阵窗口(交易日) / 分位参考窗口 / 阈值分位
MA_FILTER, DEDEMEAN = 60, True         # 方向约束均线长度 / 是否去共同因子(文档口径必须 True)
VER = 'v1.6'
CHANGE_LOG = ('2026-11-03: 吸收比率AR改为去共同因子口径(eps=R-每日截面均值, AR=lambda1/N, 窗口20日), '
              '新增AR预警(AR高于近120日P90分位且池等权指数收盘>MA60 亮灯); '
              '2026-10-24: 报告最前新增「机会/风险速览」摘要块(红色字体): 有风险行业时列示风险行业与机会状态, 无风险行业时直接说明"没有风险的行业就是有机会的行业"; 飞书卡片与md日报同步; '
              '2026-10-22: 单指数风险新增80日动量趋势维度(仅在80日动量转负时启用趋势优先: 转负->至少"关注", 空头排列收盘<MA20<MA60->"风险"); '
              '取数改为每次抓取最新交易日并带退避重试, 报告/卡片/JSON新增"数据完整性"标注(哪项数据落后几个交易日); '
              '2026-09-22: 新增单指数风险逐指数判断(5日收益z/20日波动z/250日回撤分位/池内主流偏离z), 风险-强势-关注-正常分级')
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
DAILY = os.path.join(DATA, 'daily')
os.makedirs(DAILY, exist_ok=True)

# ---------------- 资产池与因子池定义 ----------------
POOLS = {
    'broad': {
        'label': '宽基指数(9)',
        'assets': {
            'hs300': ('sh000300', '沪深300'), 'kc50': ('sh000688', '科创50'),
            'sz50': ('sh000016', '上证50'), 'sz180': ('sh000010', '上证180'),
            'szzs': ('sh000001', '上证指数'), 'zz500': ('sh000905', '中证500'),
            'zz1000': ('sh000852', '中证1000'), 'cyb': ('sz399006', '创业板指'),
            'szhl': ('sz399324', '深证红利'),
        },
    },
    'industry': {
        'label': '行业ETF(21)',
        'assets': {
            '512480': ('sh512480', '半导体'), '515790': ('sh515790', '光伏'),
            '512660': ('sh512660', '军工'), '512800': ('sh512800', '银行'),
            '512880': ('sh512880', '证券'), '512010': ('sh512010', '医药'),
            '159928': ('sz159928', '消费'), '512690': ('sh512690', '酒'),
            '515210': ('sh515210', '钢铁'), '515220': ('sh515220', '煤炭'),
            '512580': ('sh512580', '环保'), '516160': ('sh516160', '新能源'),
            '515050': ('sh515050', '5G'), '512200': ('sh512200', '房地产'),
            '512400': ('sh512400', '有色'), '159870': ('sz159870', '化工'),
            '159996': ('sz159996', '家电'), '516110': ('sh516110', '汽车'),
            '512980': ('sh512980', '传媒'), '512720': ('sh512720', '计算机'),
            '159611': ('sz159611', '电力'),
        },
    },
}
FACTORS = {
    'f01': ('sh000015', '上证红利'), 'f02': ('sh000009', '上证380'),
    'f03': ('sh000906', '中证800'), 'f04': ('sh000032', '上证能源'),
    'f05': ('sh000068', '上证国企'), 'f06': ('sz399001', '深证成指'),
    'f07': ('sz399330', '深证100'),
}

# ---------------- 参数解读 (报告与卡片共用) ----------------
PARAM_GUIDE = {
    'gate': '激活门: 三个距离中最大 z 超过 1.5σ 才触发结构性压力示警; 全部未超 = 非结构性压力(微观结构/波动率产品等), 风险等级低',
    'd_time': '时间模式距离: 全市场「同步运动/崩盘」结构位移。z 高且为最大(>1.5σ) → 全面崩盘风险; 未超 → 结构正常',
    'd_factor': '因子模式距离: 价值/动量/质量等风格因子「领导权轮换」。z 高且为最大(>1.5σ) → 风格轮换风险',
    'd_asset': '资产模式距离: 资产「分组重组/截面分化」。z 高且为最大(>1.5σ) → 信用消解/异质分散风险',
    'AR': '吸收比率(去共同因子口径): 每日先减去全池截面均值(剔除大盘共同波动), 再对相关矩阵取第一特征值占比 λ₁/N, 窗口20日。越高 → 剔除大盘后资产间抱团越紧(资金挤向同一方向)',
    'FT': '金融湍流: 收益相对历史协方差的偏离度(Mahalanobis)。越高 → 当前行情越异常',
    'corr': '平均两两相关系数: 越高 → 资产同向运动越明显',
    'fdisp': '因子分散度: 截面多空因子收益标准差。越高 → 风格间分化越大',
    'rv': '已实现波动率(60日): 越高 → 实际波动风险越大',
    'conf': '置信度按 z 幅度分级: ≥3 高 / 2~3 中高 / 1.5~2 中(触发) / 历史分位>90% 低-中 / 其余 低',
}

def guide_text():
    """参数解读纯文本块 (md 报告末尾)"""
    g = ['', '【参数解读】(每个指标什么意思 / 高了代表什么 / 超阈值风险)']
    for k in ['gate', 'd_time', 'd_factor', 'd_asset']:
        g.append(f'- {k}: {PARAM_GUIDE[k]}')
    g.append('- 监视器: ' + ' | '.join(f'{k} {PARAM_GUIDE[k].split(": ", 1)[1]}' for k in ['AR', 'FT', 'corr', 'fdisp', 'rv']))
    g.append(f'- 置信度: {PARAM_GUIDE["conf"]}')
    g.append('(本诊断是结构性归因, 不预测涨跌; 未触发激活门不代表不会下跌, 只是结构层面未见异常)')
    return '\n'.join(g)

# ---------------- 数据获取(新浪) ----------------
def adjust_splits(s, jump=0.25):
    """前复权: 检测|单日收益|>jump的假跳空(ETF份额折算/拆分/合并), 将该日之前全部价格等比缩放消除跳空.
    阈值25%避开真实大涨(2024-09-30/10-08 创业板指、科创50 单日+15~18%为真实行情).
    返回与输入等长的新序列(索引不变)."""
    s = s.astype(float).copy()
    i = 1
    while i < len(s):
        prev, cur = s.iloc[i - 1], s.iloc[i]
        r = cur / prev - 1.0
        if abs(r) > jump and prev > 0:
            factor = cur / prev  # 跳空日相对前一日的真实缩放
            s = s.copy()
            s.iloc[:i] = s.iloc[:i] * factor  # 之前全部等比
            i = 1
        else:
            i += 1
    return s

def fetch_sina(symbol, retries=3, backoff=1.2):
    """DataHub 股票模块日线（前复权）：返回 pd.Series(close)，索引为日期。

    与原新浪口径的差别：DataHub 已输出前复权价，故不再在调用处做 adjust_splits。
    指数（sh000300 等）走 get_index_daily，ETF（sh512480 等）走 get_etf_daily。
    """
    import sys as _sys
    _hub = (WS + "/projects/datahub-three-tier")
    _deps = (WS + "/py_deps")
    for _p in (_deps, _hub):
        if _p not in _sys.path:
            _sys.path.insert(0, _p)

    _IDX = {'000001': '.SH', '000010': '.SH', '000016': '.SH', '000300': '.SH',
            '000688': '.SH', '000905': '.SH', '000852': '.SH', '000985': '.CSI',
            '399006': '.SZ', '399324': '.SZ', '399001': '.SZ'}
    raw = str(symbol).strip().lower()
    prefix = raw[:2] if raw[:2] in ('sh', 'sz') else ''
    num = (raw[2:] if prefix else raw).split('.')[0]
    is_etf = num.startswith(('15', '16', '51', '52', '56', '58'))

    last_err = None
    for i in range(max(1, retries)):
        try:
            if is_etf:
                from data_hub.collectors.misc import get_etf_daily
                df = get_etf_daily(code=num, lookback=1600)
            else:
                from data_hub.collectors.stocks import get_index_daily
                ts_code = num + _IDX.get(num, '.SH' if (prefix == 'sh' or num.startswith('000')) else '.SZ')
                df = get_index_daily(ts_code=ts_code, lookback=1600)
            if df is None or len(df) == 0:
                raise RuntimeError(f'{symbol} DataHub 返回空')
            dcol = 'trade_date' if 'trade_date' in df.columns else 'date'
            out = pd.DataFrame({
                'date': pd.to_datetime(df[dcol].astype(str)),
                'close': pd.to_numeric(df['close'], errors='coerce'),
            }).dropna().drop_duplicates('date')
            return out.set_index('date').sort_index()['close']
        except Exception as ex:
            last_err = ex
            if i < retries - 1:
                time.sleep(backoff * (i + 1))
    raise RuntimeError(f'{symbol} 取数失败(重试{retries}次): {last_err}')

def get_series(pool_name):
    """拉取并缓存资产池+因子池收盘价(读取与抓取后均前复权), 返回 {key: pd.Series}.
    取数策略: 先按最新交易日抓取(带退避重试), 成功即回写缓存; 全部重试失败才回退本地缓存并告警,
    不再用"缓存距今≤5天"直接放行, 避免陈旧价格混入当日诊断."""
    pool = POOLS[pool_name]
    cache = os.path.join(DATA, pool_name + '_px')
    os.makedirs(cache, exist_ok=True)
    out = {}
    all_sym = dict(pool['assets'])
    all_sym.update(FACTORS)
    for key, (sym, _name) in all_sym.items():
        fpath = os.path.join(cache, key + '.csv')
        cached = None
        if os.path.exists(fpath):
            try:
                s0 = read_csv_cached(fpath, parse_dates=['date']).set_index('date')['close']
                if len(s0):
                    cached = s0
            except Exception as e:
                print(f'  [warn] {key} {sym} 缓存读取失败: {e}', flush=True)
        try:
            s = fetch_sina(sym)
            s.to_csv(fpath, header=True)  # 复权后回写缓存
            out[key] = s
        except Exception as e:
            print(f'  [warn] {key} {sym} 取数失败, 回退本地缓存: {e}', flush=True)
            if cached is not None:
                out[key] = cached
        time.sleep(0.1)
    return out

def data_integrity(px_all, pool_name):
    """核对各标的最后交易日: 以全体标的中最新的最后交易日为基准, 统计落后标的与落后交易日数.
    返回 dict(baseline_date, complete, incomplete[list], text)"""
    name_map = {k: v[1] for k, v in POOLS[pool_name]['assets'].items()}
    name_map.update({k: v[1] for k, v in FACTORS.items()})
    last_dates = {k: v.index[-1] for k, v in px_all.items() if len(v)}
    if not last_dates:
        return {'baseline_date': None, 'complete': False, 'incomplete': [],
                'text': '数据不全: 未取到任何标的数据'}
    baseline = max(last_dates.values())
    ref = None
    for k, v in px_all.items():
        if len(v) and v.index[-1] == baseline and (ref is None or len(v) > len(ref)):
            ref = v
    ref_dates = list(ref.index) if ref is not None else []
    incomplete = []
    for k in sorted(last_dates):
        last = last_dates[k]
        if last < baseline:
            lag_td = sum(1 for d in ref_dates if d > last) if ref_dates else None
            incomplete.append({'key': k, 'name': name_map.get(k, k),
                               'last_date': str(last.date()),
                               'lag_td': lag_td if lag_td is not None else (baseline - last).days})
    if not incomplete:
        text = f'数据完整(基准交易日 {baseline.date()})'
    else:
        parts = '; '.join(f'{r["name"]} 最新{r["last_date"]} 落后{r["lag_td"]}个交易日' for r in incomplete)
        text = f'数据不全(基准交易日 {baseline.date()}): {parts}'
    return {'baseline_date': str(baseline.date()), 'complete': len(incomplete) == 0,
            'incomplete': incomplete, 'text': text}

# ---------------- Tucker 工具 ----------------
def unfold(X, mode):
    return np.moveaxis(X, mode, 0).reshape(X.shape[mode], -1)

def mode_product(X, U, mode):
    Xm = np.moveaxis(X, mode, 0)
    out = np.tensordot(U.T, Xm, axes=(1, 0))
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
    P1, P2 = U1 @ U1.T, U2 @ U2.T
    return float(np.linalg.norm(P1 - P2, ord='fro'))

def make_tensor(rw, fw, n_factors):
    ch0 = np.repeat(rw[:, None, :], n_factors, axis=1)
    ch1 = np.moveaxis(fw, 1, 2)
    return np.stack([ch0, ch1], axis=-1)

# ---------------- 每日诊断主流程 ----------------
def rolling_beta_each(y, factors, win):
    m, K = factors.shape
    out = np.full((m, K), np.nan)
    for t in range(win - 1, m):
        X = np.column_stack([np.ones(win), factors[t - win + 1:t + 1]])
        for k in range(K):
            XX = X[:, [0, k + 1]]
            b, *_ = np.linalg.lstsq(XX, y[t - win + 1:t + 1], rcond=None)
            out[t, k] = b[1]
    return out

def cross_z(X):
    """截面 z-score: 沿资产轴(axis=1)标准化, 输入 (m, N, K) -> (m, N, K)"""
    out = np.full_like(X, np.nan)
    m, _N, K = X.shape
    for t in range(m):
        row = X[t]
        if not np.isfinite(row).all():
            continue
        mu = row.mean(axis=0, keepdims=True)
        sd = row.std(axis=0, keepdims=True)
        sd = np.where(sd < 1e-12, 1.0, sd)
        out[t] = (row - mu) / sd
    return out

# ---------------- 单指数风险判断 ----------------
def per_asset_risk(pool, px, rets, assets, min_hist=300):
    """对池内每个资产用其自身历史信号判断风险状态(不依赖池级 Tucker 归因).
    信号:
      - ret_z: 5日累计收益相对自身历史5日滚动收益分布的 z (排除当前点)
      - vol_z: 20日已实现波动率相对自身历史分布的 z
      - dd_pct: 250日回撤深度处于自身历史回撤序列的百分位
      - dev_z: 60日累计收益相对池内等权组合累计收益之差的 z (脱离池内主流结构)
    分级: 任一信号极端(|z|>=2.5 或回撤分位>=97%) -> 风险; |z|>=1.5 或分位>=90% -> 关注; 否则正常.
    趋势优先(仅在80日动量转负时启用): 动量转负 -> 至少"关注"; 空头排列(收盘<MA20<MA60) -> "风险".
    返回: list[dict] name, ret5, ret_z, vol_z, dd_last, dd_pct, dev_z, mom80, level, note
    """
    pool_roll = (1 + rets[assets].mean(axis=1)).rolling(60).apply(np.prod, raw=True) - 1
    out = []
    for a in assets:
        name = pool['assets'][a][1]
        ra = rets[a]
        px_a = px[a]
        # 5日收益 z
        roll5 = (1 + ra).rolling(5).apply(np.prod, raw=True) - 1
        last5 = float(roll5.iloc[-1])
        h5 = roll5.rolling(300, min_periods=min_hist).mean().iloc[-1]
        s5 = roll5.rolling(300, min_periods=min_hist).std().iloc[-1]
        ret_z = (last5 - h5) / s5 if s5 and s5 > 0 else 0.0
        # 20日波动率 z
        vol20 = ra.rolling(20).std()
        v_last = float(vol20.iloc[-1])
        hv = vol20.rolling(300, min_periods=min_hist).mean().iloc[-1]
        sv = vol20.rolling(300, min_periods=min_hist).std().iloc[-1]
        vol_z = (v_last - hv) / sv if sv and sv > 0 else 0.0
        # 250日回撤分位
        dd = 1 - px_a / px_a.rolling(250, min_periods=60).max()
        dd_last = float(dd.iloc[-1])
        dd_pct = float((dd.iloc[:-1] <= dd_last).mean()) if len(dd) > 1 else 0.0
        # 相对池内主流结构偏离 z
        a_roll = (1 + ra).rolling(60).apply(np.prod, raw=True) - 1
        dev = (a_roll - pool_roll).dropna()
        dev_last = float(dev.iloc[-1])
        hd = dev.rolling(300, min_periods=min_hist).mean().iloc[-1]
        sd = dev.rolling(300, min_periods=min_hist).std().iloc[-1]
        dev_z = (dev_last - hd) / sd if sd and sd > 0 else 0.0
        # 80日动量 + 均线排列(趋势维度)
        close_last = float(px_a.iloc[-1])
        mom80 = float(close_last / px_a.iloc[-81] - 1) if len(px_a) > 81 else 0.0
        ma20 = float(px_a.rolling(20).mean().iloc[-1]) if len(px_a) >= 20 else np.nan
        ma60 = float(px_a.rolling(60).mean().iloc[-1]) if len(px_a) >= 60 else np.nan
        bear_align = (not np.isnan(ma20)) and (not np.isnan(ma60)) and close_last < ma20 and close_last < ma60
        # 分级 + 一句话解读
        notes = []
        if ret_z <= -2.5:
            notes.append(f'急跌(5日收益{last5 * 100:+.1f}%, z={ret_z:.1f})')
        elif ret_z <= -1.5:
            notes.append(f'偏弱(5日收益{last5 * 100:+.1f}%, z={ret_z:.1f})')
        if dev_z <= -2.5:
            notes.append(f'显著弱于池内主流(z={dev_z:.1f})')
        elif dev_z <= -1.5:
            notes.append(f'弱于池内主流(z={dev_z:.1f})')
        if dev_z >= 2.5:
            notes.append(f'显著强于池内主流(z={dev_z:.1f})')
        elif dev_z >= 1.5:
            notes.append(f'强于池内主流(z={dev_z:.1f})')
        if vol_z >= 2.5:
            notes.append(f'波动飙升(vol z={vol_z:.1f})')
        elif vol_z >= 1.5:
            notes.append(f'波动抬升(vol z={vol_z:.1f})')
        if dd_pct >= 0.97:
            notes.append(f'回撤历史极端({dd_last * 100:.1f}%, 分位{dd_pct:.0%})')
        elif dd_pct >= 0.90:
            notes.append(f'回撤偏深({dd_last * 100:.1f}%, 分位{dd_pct:.0%})')
        # 分级: 下跌/波动/回撤极端 -> 风险; 强势异动 -> 强势(机会信号); 中等偏离 -> 关注; 否则正常
        down_extreme = (ret_z <= -2.5 or dev_z <= -2.5 or vol_z >= 2.5 or dd_pct >= 0.97)
        up_extreme = (ret_z >= 2.5 or dev_z >= 2.5)
        down_flag = (ret_z <= -1.5 or dev_z <= -1.5 or vol_z >= 1.5 or dd_pct >= 0.90)
        up_flag = (ret_z >= 1.5 or dev_z >= 1.5)
        if down_extreme:
            level = '风险'
        elif up_extreme:
            level = '强势'
        elif down_flag or up_flag:
            level = '关注'
        else:
            level = '正常'
        # 趋势优先(仅在80日动量转负时启用, 用户口径):
        # 动量转负 -> 至少"关注"; 同时空头排列(收盘<MA20<MA60) -> "风险"
        struct_level = level
        if mom80 < 0:
            if bear_align:
                level = '风险'
            elif struct_level in ('正常', '强势'):
                level = '关注'
            if level != struct_level:
                notes.append(f'趋势优先: 80日动量转负({mom80 * 100:+.1f}%)'
                             + (', 空头排列(收盘<MA20<MA60)' if bear_align else '')
                             + f', 结构信号原为{struct_level}')
            else:
                notes.append(f'80日动量转负({mom80 * 100:+.1f}%)')
        note = '; '.join(notes) if notes else '各信号均在常态区间'
        out.append({'name': name, 'key': a, 'ret5': last5, 'ret_z': ret_z,
                    'vol_z': vol_z, 'dd_last': dd_last, 'dd_pct': dd_pct,
                    'dev_z': dev_z, 'mom80': mom80, 'level': level, 'note': note})
    order = {'风险': 0, '强势': 1, '关注': 2, '正常': 3}
    out.sort(key=lambda r: (order[r['level']], -abs(r['ret_z'])))
    return out

def asset_risk_md(per_asset):
    """单指数风险 -> Markdown 区块"""
    levels = ['风险', '强势', '关注', '正常']
    n_level = {lv: sum(1 for r in per_asset if r['level'] == lv) for lv in levels}
    g = ['', '【单指数风险】(基于单资产自身信号, 非池级归因)',
         '信号口径: 5日收益z / 20日波动率z(相对自身历史) / 250日回撤分位 / 60日累计收益相对池内主流偏离z',
         '趋势维度: 80日动量(仅在动量转负时启用趋势优先: 转负->至少关注; 空头排列收盘<MA20<MA60->风险)',
         '阈值: 下跌/波动/回撤极端 -> 风险; 强势异动 -> 强势(机会); |z|>=1.5 或分位>=90% -> 关注; 否则正常',
         f'统计: 风险 {n_level["风险"]} | 强势 {n_level["强势"]} | 关注 {n_level["关注"]} | 正常 {n_level["正常"]}']
    flag_mark = {'风险': '!', '强势': '+', '关注': '~', '正常': ' '}
    for r in per_asset:
        g.append(f'  [{flag_mark[r["level"]]}] {r["level"]} {r["name"]}: 80日动量{r["mom80"] * 100:+.1f}% | {r["note"]}')
    return '\n'.join(g)

def asset_risk_json(per_asset):
    return [{'name': r['name'], 'ret5': r['ret5'], 'ret_z': r['ret_z'], 'vol_z': r['vol_z'],
             'dd': r['dd_last'], 'dd_pct': r['dd_pct'], 'dev_z': r['dev_z'], 'mom80': r['mom80'],
             'level': r['level'], 'note': r['note']} for r in per_asset]

# ---------------- 机会/风险速览 (报告与卡片最前) ----------------
def _red(s):
    """红色字体 (飞书 lark_md 与本地 md 均可渲染的 font 标签)"""
    return f"<font color='red'>{s}</font>"

def _opp_risk_parts(per_asset, pool_name):
    unit = '行业' if pool_name == 'industry' else '指数'
    opp = [r['name'] for r in per_asset if r['level'] == '强势']
    risk = [r['name'] for r in per_asset if r['level'] == '风险']
    no_risk = [r['name'] for r in per_asset if r['level'] != '风险']
    return unit, opp, risk, no_risk

def opp_risk_md(per_asset, pool_name):
    """报告最前的「机会/风险速览」摘要块(红色字体). 用户口径:
      - 有风险: 最前列出风险标的;
      - 有机会: 列出强势(机会)标的; 无机会时明确写出"无机会"并提示规避风险标的;
      - 无风险(行情转好): 直接告知"没有风险的行业都是有机会的行业"并列出这些标的.
    """
    unit, opp, risk, no_risk = _opp_risk_parts(per_asset, pool_name)
    g = ['', _red('【机会/风险速览】(报告最前)')]
    if not risk:
        g.append(_red(f'无风险{unit} → 没有风险的{unit}都是有机会的{unit}: '
                      + ('、'.join(no_risk) if no_risk else '无')))
        g.append(_red(f'强势(机会){unit}: ' + ('、'.join(opp) if opp else '无')))
    else:
        g.append(_red(f'机会{unit}: ' + ('、'.join(opp) if opp else '无')))
        g.append(_red(f'风险{unit}({len(risk)}只): ' + '、'.join(risk)))
        if not opp:
            g.append(_red(f'说明: 当前无机会{unit}(强势档 0 只), 需重点规避上述风险{unit}'))
    return '\n'.join(g)

def opp_risk_card(per_asset, pool_name):
    """飞书卡片最前的「机会/风险速览」块 (lark_md, 红色字体)"""
    unit, opp, risk, no_risk = _opp_risk_parts(per_asset, pool_name)
    if not risk:
        return _red(f'【速览】无风险{unit} → 没有风险的{unit}都是有机会的{unit}: '
                    + ('、'.join(no_risk) if no_risk else '无'))
    s = _red(f'【速览】机会{unit}: ' + ('、'.join(opp) if opp else '无')
             + f'　|　风险{unit}({len(risk)}只): ' + '、'.join(risk))
    if not opp:
        s += '\n' + _red(f'当前无机会{unit}(强势档 0 只), 需重点规避上述风险{unit}')
    return s

def absorption_ar(win_df):
    """吸收比率 AR(去共同因子口径, 见《吸收比率AR指标设计文档 v1.0》):
      eps[t,i] = R[t,i] - mean_i(R[t,:])   # 每日先减去全池截面均值(共同因子)
      C = corrcoef(eps); 对角线强制为1, NaN->0, 对称化 (C + C^T)/2
      AR = lambda_1 / N                    # N = 当日有效资产数
    返回该窗口末日的 AR(越高表示剔除大盘后资产间抱团越紧)。"""
    R = np.asarray(win_df, dtype=float)
    if R.ndim != 2 or R.shape[1] < 2 or R.shape[0] < 2:
        return np.nan
    if DEDEMEAN:
        R = R - R.mean(axis=1, keepdims=True)
    C = np.corrcoef(R, rowvar=False)
    N = C.shape[0]
    C = np.where(np.isfinite(C), C, 0.0)
    np.fill_diagonal(C, 1.0)
    C = (C + C.T) / 2.0
    ev = np.linalg.eigvalsh(C)
    return float(ev[-1] / N)

def run_pool(pool_name, use_feishu=True):
    pool = POOLS[pool_name]
    assets = list(pool['assets'].keys())
    n_f = len(FACTORS)
    print(f'[pool] {pool_name} {pool["label"]} | 资产N={len(assets)} 因子K={n_f} ({", ".join(FACTORS)})', flush=True)

    # 1. 数据
    px_all = get_series(pool_name)
    integ = data_integrity(px_all, pool_name)
    print(f'[0] 数据完整性: {integ["text"]}', flush=True)
    need = assets + list(FACTORS)
    missing = [k for k in need if k not in px_all or len(px_all[k]) == 0]
    if missing:
        raise RuntimeError(f'数据不全, 缺少标的 {missing}')
    px = pd.DataFrame({k: px_all[k] for k in need}).dropna()
    rets = px.pct_change().dropna()
    if len(rets) < T + H + 10:
        raise RuntimeError('数据不足')
    rA = rets[assets]
    print(f'[1] 价格对齐 {px.shape}, 收益 {rets.shape}, 区间 {rets.index[0].date()} ~ {rets.index[-1].date()}', flush=True)

    # 2. 因子暴露(滚动60日单因子beta) + 截面z
    fmat = rets[list(FACTORS)].values
    Fbeta = np.stack([rolling_beta_each(rA[a].values, fmat, T) for a in assets], axis=1)
    Fz = cross_z(Fbeta)
    print(f'[2] 滚动beta 形状{Fbeta.shape}, 有效{np.isfinite(Fbeta).sum()}, 暴露z 均值{np.nanmean(Fz):.4f} 标准差{np.nanstd(Fz):.4f} (N={len(assets)})', flush=True)

    # 3. 距离序列: 增量 -> 合并历史缓存
    cache_csv = os.path.join(DATA, f'd_series_{pool_name}.csv')
    hist = pd.DataFrame()
    if os.path.exists(cache_csv):
        hist = read_csv_cached(cache_csv, parse_dates=['date']).set_index('date')
    rvals, fvals = rA.values, Fz
    n = len(rets)
    dates = rets.index
    ranks = [max(1, T // 5), max(1, n_f // 5), min(min(len(assets), n_f), max(1, len(assets) - 1)), 2]
    new_rows = []
    for t in range(T + H - 1, n):
        d = dates[t]
        if d in hist.index:
            continue
        w0, w1 = t - T + 1, t
        v0, v1 = w0 - H, w1 - H
        if (not np.isfinite(fvals[w0:w1 + 1]).all()) or (not np.isfinite(fvals[v0:v1 + 1]).all()):
            continue
        X1 = make_tensor(rvals[w0:w1 + 1], fvals[w0:w1 + 1], n_f)
        X2 = make_tensor(rvals[v0:v1 + 1], fvals[v0:v1 + 1], n_f)
        U1, U2 = hooi(X1, ranks), hooi(X2, ranks)
        new_rows.append((d, proj_dist(U1[0], U2[0]), proj_dist(U1[1], U2[1]), proj_dist(U1[2], U2[2])))
        if len(new_rows) == 1:
            print(f'[3] 首个新增窗口 {d.date()}', flush=True)
    if new_rows:
        nd = pd.DataFrame(new_rows, columns=['date', 'd_time', 'd_factor', 'd_asset']).set_index('date')
        hist = pd.concat([hist, nd])
        hist = hist[~hist.index.duplicated(keep='last')].sort_index()
        hist.to_csv(cache_csv)
    print(f'[3] 距离序列 {len(hist)} 窗口 {hist.index[0].date()} ~ {hist.index[-1].date()}, 本次新增 {len(new_rows)}', flush=True)
    if len(hist) < 120:
        raise RuntimeError('距离序列过短, 无法标准化')

    # 4. 监视器(向量化全量, 与距离窗口对齐)
    D = hist.copy()
    # 数据不全(某标的落后)会把价格窗口截短: 缓存中晚于当前窗口的距离行无法在本轮对齐, 先剔除并告警,
    # 否则 rets.index 的定位表查不到这些日期会直接 KeyError 崩掉(数据补齐后这些窗口会自动重算)
    _dropped = D.index.difference(rets.index)
    if len(_dropped):
        print(f'[warn] 距离缓存 {len(_dropped)} 个窗口({_dropped.min().date()}~{_dropped.max().date()}) 晚于当前价格窗口 '
              f'{rets.index[-1].date()}, 本轮剔除(数据补齐后自动重算)', flush=True)
        D = D.loc[D.index.isin(rets.index)]
    ars, fts, cors, disps = [], [], [], []
    loc = {dt: i for i, dt in enumerate(rets.index)}
    idxs = [loc[d] for d in D.index]
    rets_a = rets[assets]
    for i in idxs:
        # AR(吸收比率): 去共同因子口径, 窗口 AR_WIN 日, AR = lambda1 / N
        ars.append(absorption_ar(rets_a.iloc[i - AR_WIN + 1:i + 1]) if i - AR_WIN + 1 >= 0 else np.nan)
        w = rets_a.iloc[i - T + 1:i + 1]
        Cv = w.cov().values
        rcm = w - w.mean()
        last = rcm.iloc[-1].values
        fts.append(float(last @ np.linalg.pinv(Cv) @ last))
        c = w.corr().values
        if c.shape[0] > 1:
            iu = np.triu_indices(c.shape[0], 1)
            cors.append(float(c[iu].mean()))
        else:
            cors.append(0.0)
        disps.append(float(rets[list(FACTORS)].iloc[-len(w):].subtract(
            rets[list(FACTORS)].iloc[-len(w):].mean(axis=1), axis=0).std(axis=1).mean()))
    D['AR'] = ars
    D['FT'] = fts
    D['corr'] = cors
    D['fdisp'] = disps
    rvs = rets_a.rolling(T).std().mean(axis=1)
    D['rv'] = rvs.loc[D.index].values
    # 吸收比率预警(通道B口径, 文档 v1.0): AR_t > 过去AR_REF日P{AR_PCT}分位 且 池等权指数收盘 > MA{MA_FILTER}
    D['AR_thr'] = D['AR'].rolling(AR_REF, min_periods=AR_REF).quantile(AR_PCT / 100.0)
    pool_px = (1 + rets_a.mean(axis=1)).cumprod()
    D['AR_dir'] = (pool_px > pool_px.rolling(MA_FILTER).mean()).reindex(D.index)
    D['AR_alert'] = (D['AR'] > D['AR_thr']) & (D['AR_dir'] == True)
    print(f'[4] 监视器对齐完成 {len(D)} 行', flush=True)

    # 5. z-score + 归因
    for c, zc in zip(['d_time', 'd_factor', 'd_asset'], ['z_time', 'z_factor', 'z_asset']):
        mu, sd = D[c].mean(), D[c].std()
        D[zc] = (D[c] - mu) / sd

    def attribute(row):
        vals = [row['z_time'], row['z_factor'], row['z_asset']]
        mx = max(vals)
        if mx <= 1.5:
            return '非结构性压力'
        idx = int(np.argmax(vals))
        return ['全面市场崩盘(时间主导)', '因子/风格轮换(因子主导)', '信用消解/异质分散(资产主导)'][idx]

    D['attribution'] = D.apply(attribute, axis=1)
    latest = D.iloc[-1]
    # 吸收比率预警读数(通道B)
    ar_now = float(latest['AR'])
    ar_thr_now = float(latest['AR_thr']) if np.isfinite(latest['AR_thr']) else float('nan')
    ar_dir_now = bool(latest['AR_dir']) if pd.notna(latest['AR_dir']) else False
    ar_alert_now = bool(latest['AR_alert']) if pd.notna(latest['AR_alert']) else False

    # 5b. 单指数风险(基于单资产自身信号, 逐一对池内每个指数给出风险状态)
    per_asset = per_asset_risk(pool, px, rets, assets)

    # 6. 输出
    pct = {c: float((D[c] <= latest[c]).mean()) for c in ['d_time', 'd_factor', 'd_asset']}
    mx_z = max(latest['z_time'], latest['z_factor'], latest['z_asset'])
    gate = mx_z > 1.5
    if mx_z >= 3:
        conf = '高'
    elif mx_z >= 2:
        conf = '中高'
    elif mx_z >= 1.5:
        conf = '中(信号触发)'
    elif max(pct.values()) > 0.9:
        conf = '低-中'
    else:
        conf = '低'
    # 与传统监视器对比解读
    if latest['FT'] > 2.5 and not ar_alert_now:
        caveat = '金融湍流偏高但吸收比率未亮灯(低于阈值) -> 距离归因可信度需结合分模式'
    elif latest['z_factor'] > 1.5 and latest['FT'] < 1 and latest['rv'] < D['rv'].quantile(0.6):
        caveat = '纯因子轮换: 价格端可能未见明显大跌'
    elif latest['z_time'] > 1.5 and latest['z_factor'] < 1.5:
        caveat = '全面崩盘但因子结构未换 -> 注意指数层面系统风险'
    else:
        caveat = '常规对照'
    risk_txt = '触发' if gate else '未触发'
    lines = [
        f'== Tucker 张量分解状态示警 | {latest.name.date()} | {pool["label"]} | 代码 {VER} ==',
        opp_risk_md(per_asset, pool_name),
        f'【更新】 {CHANGE_LOG}',
        f'【数据完整性】 {integ["text"]}',
        '',
        f'【三模式距离 z-score】  max_z={mx_z:.3f} (激活门>1.5) {risk_txt}',
        f'  d_time   同步/崩盘     z={latest["z_time"]:+.3f}  历史分位{pct["d_time"] * 100:.1f}%',
        f'  d_factor 风格轮换      z={latest["z_factor"]:+.3f}  历史分位{pct["d_factor"] * 100:.1f}%',
        f'  d_asset  分组/截面发散  z={latest["z_asset"]:+.3f}  历史分位{pct["d_asset"] * 100:.1f}%',
        f'【归因结论】 {latest["attribution"]}',
        f'【监视器对照】 AR={latest["AR"]:.3f} FT={latest["FT"]:.3f} corr={latest["corr"]:.3f} '
        f'fdisp={latest["fdisp"]:.4f} rv(60d)={latest["rv"]:.4f}',
        f'【吸收比率AR预警】口径: 去共同因子(eps=R-当日截面均值) + λ₁/N, 窗口{AR_WIN}日, 阈值=近{AR_REF}日P{AR_PCT}分位',
        f'  AR={ar_now:.3f} | 阈值P{AR_PCT}={ar_thr_now:.3f} | 池等权指数收盘>MA{MA_FILTER}: {"是" if ar_dir_now else "否"} | 状态: {"亮灯(通道B预警)" if ar_alert_now else "静默"}',
        f'【解读】 {caveat}',
        f'【置信度】 {conf} (基于 z 幅度 {mx_z:.2f} 与历史分位 {max(pct.values()) * 100:.0f}%)',
        '',
        '【最新一日资产涨跌】: ' + ' | '.join(
            f'{pool["assets"][a][1]} {rets[a].iloc[-1] * 100:+.2f}%' for a in assets),
        '',
    ]
    text = '\n'.join(lines) + guide_text() + '\n' + asset_risk_md(per_asset) + '\n' + _bs('tucker', 'text')
    print(text, flush=True)

    # 7. 落盘
    fname = os.path.join(DAILY, f'{pool_name}_{latest.name:%Y%m%d}.md')
    with open(fname, 'w', encoding='utf-8') as f:
        f.write(text + '\n')
    latest_json = os.path.join(DATA, f'latest_{pool_name}.json')
    json_r = {
        'pool': pool_name, 'pool_label': pool['label'], 'date': latest.name.date().isoformat(),
        'z': {c: float(latest[c]) for c in ['z_time', 'z_factor', 'z_asset']},
        'd': {c: float(latest[c]) for c in ['d_time', 'd_factor', 'd_asset']},
        'percentile': pct, 'activation_gate_hit': bool(gate), 'attribution': latest['attribution'],
        'confidence': conf, 'ar': float(latest['AR']), 'ft': float(latest['FT']),
        'corr': float(latest['corr']), 'fdisp': float(latest['fdisp']), 'rv': float(latest['rv']),
        'ar_params': {'win': AR_WIN, 'ref': AR_REF, 'pct': AR_PCT, 'ma': MA_FILTER, 'dedemean': DEDEMEAN},
        'ar_thr': ar_thr_now, 'ar_dir_above_ma60': ar_dir_now, 'ar_alert': ar_alert_now,
        'caveat': caveat, 'per_asset': asset_risk_json(per_asset),
        'data_integrity': integ,
    }
    with open(latest_json, 'w', encoding='utf-8') as f:
        json.dump(json_r, f, ensure_ascii=False, indent=2)
    print(f'[5] 已落盘 {fname} 与 {latest_json}', flush=True)

    # 8. 飞书推送(交互式卡片)
    if use_feishu:
        payload = build_card(latest, pct, mx_z, gate, conf, caveat, pool_name, pool, assets, rets, per_asset, integ)
        push_feishu(payload, pool_name)
    return json_r

# ---------------- 飞书交互式卡片 ----------------
def _feishu_hook():
    """读取已有飞书配置中的 webhook(不新造凭据); 无配置则返回 None 跳过推送"""
    try:
        import importlib.util
        for cand in [
            (WS + "/ses_gffe5fb973b4beffe8IdHR8Rmy21klf/feishu_config.py"),
            os.path.expanduser("~/.dumate-config/feishu_config.py"),
        ]:
            if os.path.exists(cand):
                spec = importlib.util.spec_from_file_location("feishu_cfg", cand)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                if getattr(mod, "WEBHOOK_URL", ""):
                    return mod.WEBHOOK_URL
    except Exception:
        pass
    return os.environ.get("FEISHU_HOOK", "")

def _col_row(cells):
    """一行 = 一个 column_set; cells: [(content, weight), ...]"""
    return {
        'tag': 'column_set', 'flex_mode': 'none', 'background_style': 'default',
        'columns': [
            {'tag': 'column', 'width': 'weighted', 'weight': w, 'vertical_align': 'top',
             'elements': [{'tag': 'div', 'text': {'tag': 'lark_md', 'content': c}}]}
            for c, w in cells
        ],
    }

def _md(s):
    return {'tag': 'div', 'text': {'tag': 'lark_md', 'content': s}}

def build_card(latest, pct, mx_z, gate, conf, caveat, pool_name, pool, assets, rets, per_asset, integ=None):
    """构造飞书交互式卡片 payload (不依赖 markdown 表格)"""
    date_str = latest.name.date().isoformat() if hasattr(latest.name, 'date') else str(latest.name)[:10]
    risk_txt = '【触发】' if gate else '【未触发】'
    tpl = 'red' if gate else 'blue'
    rise = ' | '.join(f'{pool["assets"][a][1]} {rets[a].iloc[-1] * 100:+.2f}%' for a in assets)
    guide_short = ('参数解读: '
                   'd_time=全市场同步/崩盘结构位移, d_factor=风格因子领导权轮换, d_asset=资产分组重组/截面分化; '
                   '任一 z>1.5σ 且为最大即触发对应风险(崩盘/风格轮换/信用消解), 全未超=非结构性压力。'
                   f'吸收比率 AR(去共同因子, 窗口{AR_WIN}日, λ₁/N)越高表示剔除大盘后资产抱团越紧: '
                   f'AR高于近{AR_REF}日P{AR_PCT}分位且池等权指数收盘>MA{MA_FILTER} 时亮灯(通道B); '
                   '监视器: FT越高行情越异常, corr越高同向越明显, fdisp越高风格分化越大, rv(60日)越高波动风险越大。'
                   f'置信度分级: {PARAM_GUIDE["conf"]}')
    elements = [
        _md(opp_risk_card(per_asset, pool_name)),
        {'tag': 'hr'},
        _md(f'**归因结论**: {latest["attribution"]}　**激活门**: {risk_txt} (max_z={mx_z:.3f}, 阈值1.5)　**置信度**: {conf}'),
        _md(f'**数据完整性**: {integ["text"] if integ else "未校验"}'),
        {'tag': 'hr'},
        _md('**三模式距离 z-score** (当前窗口 vs 21日前窗口子空间位移)'),
        _col_row([('**模式 (含义)**', 4), ('**z-score**', 2), ('**历史分位**', 2)]),
        _col_row([('d_time 全市场同步/崩盘', 4), (f'{latest["z_time"]:+.3f}', 2), (f'{pct["d_time"] * 100:.1f}%', 2)]),
        _col_row([('d_factor 风格/因子轮换', 4), (f'{latest["z_factor"]:+.3f}', 2), (f'{pct["d_factor"] * 100:.1f}%', 2)]),
        _col_row([('d_asset 分组/截面发散', 4), (f'{latest["z_asset"]:+.3f}', 2), (f'{pct["d_asset"] * 100:.1f}%', 2)]),
        {'tag': 'hr'},
        _md('**监视器对照** (与传统风险指标交叉验证)'),
        _col_row([('『吸收比率 AR』(去共同因子 λ₁/N)', 2), (f'{latest["AR"]:.3f}', 1)]),
        _col_row([(f'『AR 阈值 P{AR_PCT}/近{AR_REF}日』', 2), (f'{latest["AR_thr"]:.3f}', 1)]),
        _col_row([('『AR 预警(通道B)』', 2), (((('亮灯' if latest["AR_alert"] else '静默') + f'　收盘>MA{MA_FILTER}: ' + ('是' if latest["AR_dir"] else '否'))), 1)]),
        _col_row([('『金融湍流 FT』', 2), (f'{latest["FT"]:.3f}', 1)]),
        _col_row([('『平均相关系数』', 2), (f'{latest["corr"]:.3f}', 1)]),
        _col_row([('『因子分散度』', 2), (f'{latest["fdisp"]:.4f}', 1)]),
        _col_row([('『已实现波动率(60日)』', 2), (f'{latest["rv"]:.4f}', 1)]),
        _col_row([('解读', 3), (caveat, 2)]),
        {'tag': 'hr'},
        _md(f'**最新一日资产涨跌**: {rise}'),
        {'tag': 'hr'},
        _md('**单指数风险** (逐指数过算法, 非池级归因)'),
        _col_row([('级别', 1), ('指数', 3), ('80日动量', 2), ('信号解读', 5)])]
    # 单指数风险: 只列 风险/强势/关注, 全部正常则一句话带过
    alerts = [r for r in per_asset if r['level'] in ('风险', '强势', '关注')]
    if alerts:
        for r in alerts:
            elements.append(_col_row([(f"[{r['level']}]", 1), (r['name'], 3),
                                      (f"{r['mom80'] * 100:+.1f}%", 2), (r['note'], 5)]))
        n_ok = sum(1 for r in per_asset if r['level'] == '正常')
        if n_ok:
            elements.append(_col_row([('正常', 1), (f'其余 {n_ok} 个指数', 3), ('-', 2), ('各信号均在常态区间', 5)]))
    else:
        elements.append(_col_row([('正常', 1), (f'全部 {len(per_asset)} 个指数', 3), ('-', 2), ('各信号均在常态区间', 5)]))
    elements += [
        {'tag': 'hr'},
        _md('**参数解读**'),
        {'tag': 'note', 'elements': [{'tag': 'plain_text', 'content': guide_short}]},
        {'tag': 'note', 'elements': [{'tag': 'plain_text', 'content': f'代码 {VER} | {CHANGE_LOG} | 结构性归因, 不预测涨跌'}]},
    ]
    elements += _bs('tucker', 'card')
    _has_risk = bool(gate) or any(r['level'] == '风险' for r in per_asset)
    _has_opp = any(r['level'] == '强势' for r in per_asset)
    _ar_alert = bool(latest['AR_alert']) if pd.notna(latest['AR_alert']) else False
    _mk = ('AR抱团预警 | ' if _ar_alert else '') + ('注意风险 | ' if _has_risk else '') + ('注意机会 | ' if _has_opp else '')
    return {
        'msg_type': 'interactive',
        'card': {
            'config': {'wide_screen_mode': True},
            'header': {
                'template': tpl,
                'title': {'tag': 'plain_text', 'content': f'Tucker 张量分解状态示警 | {pool["label"]} | {date_str} | {_mk}来自 DoMate'},
            },
            'elements': elements,
        },
    }

def push_feishu(payload, pool_name):
    """推送飞书卡片（自建应用通道 app-only；webhook 已关停）。"""
    import os as _os, sys as _sys
    d = _os.path.dirname(_os.path.abspath(__file__))
    for _ in range(8):
        cand = _os.path.join(d, 'case', '_lib', 'feishu_push.py')
        if _os.path.isfile(cand):
            lib = _os.path.dirname(cand)
            if lib not in _sys.path:
                _sys.path.insert(0, lib)
            break
        parent = _os.path.dirname(d)
        if parent == d:
            break
        d = parent
    try:
        from feishu_push import app_post
        resp = app_post(payload, timeout=15)
        ok = bool(resp.ok)
        print(f'[feishu] {pool_name} 推送{"成功" if ok else "失败: " + str(resp.json())}', flush=True)
    except Exception as e:
        print(f'[feishu] 推送异常: {e}', flush=True)

# ---------------- 入口 ----------------
if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['list', 'warmup', 'run', 'rzrq'])
    ap.add_argument('--pool', choices=list(POOLS) + ['all'])
    ap.add_argument('--no-feishu', action='store_true')
    ap.add_argument('--since', default=None,
                    help='两融监控历史回填起点 YYYY-MM-DD（默认2015-01-01）')
    ap.add_argument('--dry-run', action='store_true',
                    help='两融监控只计算打印，不发送邮件')
    ap.add_argument('--force', action='store_true',
                    help='两融监控忽略同日幂等，强制重发')
    ap.add_argument('--max-mcap-days', type=int, default=None,
                    help='两融监控单轮最多拉取市值天数（分段回填用）')
    args = ap.parse_args()

    if args.cmd == 'list':
        for p, cfg in POOLS.items():
            print(f'{p}: {cfg["label"]} 资产={list(cfg["assets"])}')
        print(f'factors: {list(FACTORS)}')
        sys.exit(0)

    if args.cmd == 'rzrq':
        # 两融余额活跃度监控（子模块复用入口）
        rzrq_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                'rzrq_activity_monitor')
        sys.path.insert(0, rzrq_dir)
        import rzrq_monitor  # noqa: E402
        sys.exit(rzrq_monitor.run(since=args.since, dry_run=args.dry_run,
                                  force=args.force,
                                  feishu=not args.no_feishu,
                                  max_mcap_days=args.max_mcap_days))

    pools = list(POOLS) if (args.pool in (None, 'all')) else [args.pool]
    for p in pools:
        t0 = time.time()
        try:
            run_pool(p, use_feishu=not args.no_feishu)
        except Exception as e:
            print(f'[{p}] 失败: {e}')
        print(f'[{p}] 耗时 {time.time() - t0:.1f}s', flush=True)