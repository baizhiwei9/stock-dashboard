# -*- coding: utf-8 -*-
try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[3]))
    from tasks._shared.csv_cache import read_csv_cached
import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
"""两融余额活跃度监控 - 数据获取与缓存

- 两融余额：tushare margin（SSE+SZSE+BSE 的 rzrqye 融资融券余额合计）
- 全A市值：tushare daily_basic 按交易日逐日全市场 total_mv 求和（万元 -> 亿元）
- 日频缓存 CSV：trade_date, margin_balance(亿元), market_cap(亿元), activity
- 增量更新：已有缓存只补齐缺失交易日，避免重复全量拉取
"""
import datetime
import os
import sys
import time

# 公共依赖目录（沙箱内 pip 用户目录不持久，统一从持久化依赖目录加载）
_PYLIBS = [
    (WS + "/pylibs"),
    (WS + "/ses_gffe5ea8aaca93ffeHyamlhKpZfCuW2/py_deps"),
    '/tmp/.pip-global/lib/python3.12/site-packages',
]
for _p in _PYLIBS:
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

import pandas as pd
import tushare as ts

# ---- dataHub 统一取数（首选通道）------------------------------------------
_HUB_REPO = (WS + "/projects/datahub-three-tier")
_HUB_DEPS = (WS + "/py_deps")
for _p in (_HUB_REPO, _HUB_DEPS):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)
_EDB = None


def edb():
    """data_hub.edb 惰性单例；不可用时返回 None，由调用方回退旧通道。"""
    global _EDB
    if _EDB is None:
        try:
            from data_hub import edb as _e
            _EDB = _e
        except Exception as exc:  # 缺依赖/路径异常时明确告警，不静默
            print(f"[数据] dataHub 不可用，回退 tushare 直连: {type(exc).__name__}: {exc}",
                  flush=True)
            _EDB = False
    return _EDB or None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rzrq_config import (CACHE_FILE, DEFAULT_SINCE, MCAP_PROGRESS_FILE,
                         TS_HTTP_URL, get_tushare_token)


def init_pro():
    pro = ts.pro_api(get_tushare_token())
    pro._DataApi__http_url = TS_HTTP_URL
    return pro


def _retry_call(fn, *args, retries=3, cool=90, **kwargs):
    """统一调用：遇到代理 IP 超限则冷却后重试，其余错误按次退避。"""
    for attempt in range(retries):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            if 'ip超限' in str(e):
                print(f"[数据] IP超限，冷却{cool}s")
                time.sleep(cool)
            elif attempt == retries - 1:
                raise
            else:
                time.sleep(2 * (attempt + 1))
    return None


def _trade_days(pro, start, end):
    cal = _retry_call(pro.trade_cal, exchange='SSE', start_date=start,
                      end_date=end, is_open='1')
    if cal is None or 'cal_date' not in cal:
        return []
    return sorted(cal['cal_date'].tolist())


def fetch_margin_history(pro, start, end):
    """区间内两融余额（亿元）按日序列。rzrqye 单位元，转亿元。

    优先走 dataHub 数据集 CN.MARKET.MARGIN.SUMMARY（Tushare 主源 + 交易所口径兜底），
    不可用时回退原 tushare 直连。
    """
    e = edb()
    if e is not None:
        try:
            df = e.get_dataset("CN.MARKET.MARGIN.SUMMARY",
                               start_date=str(start), end_date=str(end))
            if df is not None and len(df):
                g = (df.groupby("trade_date")["rzrqye"].sum()
                       .reset_index().rename(columns={"rzrqye": "margin_balance"}))
                g["margin_balance"] = g["margin_balance"] / 1e8
                g["trade_date"] = g["trade_date"].astype(str)
                return g.sort_values("trade_date").reset_index(drop=True)
        except Exception as exc:
            print(f"[数据] dataHub 两融汇总失败，回退 tushare: {str(exc)[:90]}", flush=True)
    # tushare margin 单次区间建议 <= 约800个交易日，分段拉
    days = _trade_days(pro, start, end)
    rows = []
    chunk = 600
    for i in range(0, len(days), chunk):
        seg = days[i:i + chunk]
        df = _retry_call(pro.margin, start_date=seg[0], end_date=seg[-1],
                         retries=6)
        if df is not None and len(df):
            rows.append(df[['trade_date', 'exchange_id', 'rzrqye']].copy())
        time.sleep(1.0)
    if not rows:
        return pd.DataFrame(columns=['trade_date', 'margin_balance'])
    m = pd.concat(rows, ignore_index=True)
    g = m.groupby('trade_date')['rzrqye'].sum().reset_index()
    g.columns = ['trade_date', 'margin_balance']
    g['margin_balance'] = g['margin_balance'] / 1e8  # 元 -> 亿元
    return g.sort_values('trade_date').reset_index(drop=True)


def load_mcap_progress():
    """读取市值断点进度；无文件或损坏则返回空表。"""
    if not os.path.exists(MCAP_PROGRESS_FILE):
        return pd.DataFrame(columns=['trade_date', 'market_cap'])
    try:
        df = read_csv_cached(MCAP_PROGRESS_FILE, dtype={'trade_date': str})
        return df[~df['market_cap'].astype(str).isin(['', 'nan', 'None'])]
    except Exception:
        return pd.DataFrame(columns=['trade_date', 'market_cap'])


def save_mcap_progress(df):
    df.to_csv(MCAP_PROGRESS_FILE, index=False, encoding='utf-8-sig')


def fetch_marketcap(days, max_days=None, checkpoint=5):
    """按交易日逐日拉全A总市值（亿元=total_mv万元/1e4），带限频退避。

    断点续传：进度文件中的成功日直接并入，只拉缺失日，每 checkpoint 天落盘。
    max_days 限制本轮最多拉取天数（前台分段跑，防单次调用超时丢进度）。
    """
    pro = init_pro()
    prog = load_mcap_progress()
    done = {d: v for d, v in zip(prog['trade_date'], prog['market_cap'])}
    todo = [d for d in days if d not in done]
    if max_days:
        todo = todo[:max_days]
    if todo:
        print(f"[数据] 市值续传：已完成 {len(done)} 天，本轮拉 {len(todo)} 天", flush=True)
    out = [{'trade_date': d, 'market_cap': v} for d, v in done.items()]
    for i, d in enumerate(todo, 1):
        try:
            df = None
            e_hub = edb()
            if e_hub is not None:
                try:
                    df = e_hub.get_dataset("CN.MARKET.BASIC.DAILY", trade_date=d)
                except Exception as exc:
                    print(f"[数据] dataHub 每日指标失败，回退 tushare: {str(exc)[:80]}", flush=True)
                    df = None
            if df is None:
                df = _retry_call(pro.daily_basic, trade_date=d,
                                 fields='ts_code,total_mv')
            if df is None or len(df) == 0:
                cap = None
            else:
                cap = round(df['total_mv'].sum() / 1e4, 2)  # 万元 -> 亿元
        except Exception as e:
            cap = None
            print(f'[数据] {d} 市值拉取失败，标记缺失: {str(e)[:80]}', flush=True)
        out.append({'trade_date': d, 'market_cap': cap})
        time.sleep(1.0)  # 代理限频保护
        if i % checkpoint == 0:
            save_mcap_progress(pd.DataFrame(out))
            print(f'[数据] 市值进度 {len(out)} 天已落盘', flush=True)
    save_mcap_progress(pd.DataFrame(out))
    return pd.DataFrame(out)


def load_cache():
    if not os.path.exists(CACHE_FILE):
        return pd.DataFrame(columns=['trade_date', 'margin_balance',
                                     'market_cap', 'activity'])
    df = read_csv_cached(CACHE_FILE, dtype={'trade_date': str})
    return df


def save_cache(df):
    df.to_csv(CACHE_FILE, index=False, encoding='utf-8-sig')


def update_cache(pro, since=None, end=None, max_mcap_days=None):
    """把缓存补齐到最新交易日；返回更新后的日频表。

    max_mcap_days 限制单轮市值拉取天数：本轮未拉齐时返回 None（进度已落盘，
    不写半成品缓存避免 activity 永久缺失；下次运行自动续传）。
    """
    since = since or DEFAULT_SINCE
    end = end or datetime.date.today().strftime('%Y%m%d')
    cache = load_cache()
    have = set(cache['trade_date']) if len(cache) else set()

    days = _trade_days(pro, since.replace('-', ''), end.replace('-', ''))
    want = [d for d in days if d not in have]
    if not want:
        return cache

    print(f"[数据] 需补齐 {len(want)} 个交易日 ({want[0]} ~ {want[-1]})")
    # 两融余额：按全区间一次补齐（失败不落盘，避免 activity 永久缺失）
    try:
        marg = fetch_margin_history(pro, want[0], want[-1])
    except Exception as e:
        print(f'[数据] 两融余额拉取失败，本轮不落盘: {str(e)[:120]}')
        return None
    mcap = fetch_marketcap(want, max_days=max_mcap_days)
    # 单轮未拉齐：进度已保存，直接退出本轮，下次续传
    if len(want) > 0 and len(mcap) < len(want):
        missing = len(want) - len(mcap)
        print(f'[数据] 本轮市值未拉齐（缺口 {missing} 天），进度已保存，下次继续', flush=True)
        return None
    if marg.empty:
        marg = pd.DataFrame(columns=['trade_date', 'margin_balance'])
    merged = marg.merge(mcap, on='trade_date', how='outer').sort_values(
        'trade_date').reset_index(drop=True)
    merged['activity'] = (merged['margin_balance'] / merged['market_cap'])

    # 合并旧缓存：旧数据优先，缺失用新拉取的补
    if len(cache):
        cache = cache[~cache['trade_date'].isin(merged['trade_date'])]
    merged = pd.concat([cache, merged], ignore_index=True).sort_values(
        'trade_date').drop_duplicates('trade_date', keep='last').reset_index(
            drop=True)
    save_cache(merged)
    # 断点文件使命完成，清理（下次全量从缓存续）
    if os.path.exists(MCAP_PROGRESS_FILE):
        os.remove(MCAP_PROGRESS_FILE)
        print('[数据] 市值断点文件已清理', flush=True)
    return merged


def latest_trade_date(pro, end=None):
    end = end or datetime.date.today().strftime('%Y%m%d')
    days = _trade_days(pro, '20240101', end)
    return days[-1] if days else None


if __name__ == '__main__':
    pro = init_pro()
    df = update_cache(pro)
    print(df.tail(10).to_string())