# -*- coding: utf-8 -*-
"""EDB 宽表刷新结果与库内历史合并。

2026-12-27：macro_weekly 09:00 跑失败。CN.PPI.YOY 首选历史源 nbs:ppi_hist 在首个
序列上超时，引擎降级到只回最新一期的 nbs:ppi_detail（1 行），而 force_refresh
路径的返回值只含本次抓到的增量，不含库中已有历史。compute_edb 拿到的 PPI.YOY
只有 2026-11、利润库存只到 2026-10，real_inv 交集为空，第 116 行对空序列取
iloc[-1] 崩掉。

这里先照常 force_refresh 取最新，再用一次非强制读取补全库里历史（同日优先保留
刚抓到的值）。非强制读取紧接刷新之后命中新鲜缓存，不会重复打源。
"""
from __future__ import annotations

import pandas as pd


def merge_fresh_with_cache(fresh, cached, columns=None) -> pd.DataFrame:
    """合并刷新结果与缓存历史：fresh 优先，cached 补缺口。"""
    if fresh is None or not len(fresh):
        out = cached.copy() if cached is not None and len(cached) else pd.DataFrame()
    elif cached is None or not len(cached):
        out = fresh.copy()
    else:
        out = fresh.combine_first(cached)
    if columns is not None:
        out = out.reindex(columns=list(columns))
    if not len(out):
        return out
    return out.sort_index()


def fetch_wide_with_history(api, codes, start=None) -> pd.DataFrame:
    """force_refresh 取最新，并用缓存补齐只回增量时丢失的历史。"""
    fresh = api.get_wide(codes, start=start, force_refresh=True)
    try:
        cached = api.get_wide(codes, start=start, force_refresh=False)
    except Exception as exc:  # noqa: BLE001
        print("[warn] EDB 缓存补全历史失败：%s" % exc)
        cached = None
    return merge_fresh_with_cache(fresh, cached, columns=codes)
