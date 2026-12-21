#!/usr/bin/env python3
"""统一的中间产物层：带 TTL，过期或缺失就重新取数。

约定：
- 缓存只落 `$DUMATE_STATE/<task>/cache/`，不进仓库
- 有 TTL 才算缓存；没有 TTL 的中间文件不允许存在
- 取数失败但旧缓存还在：用旧值并在 stderr 标 STALE（数据可慢，但不能没有）

用法：
    from tasks._shared.cache import cached
    df = cached("diag_price_df", lambda: fetch_prices(), ttl_hours=24)
"""
from __future__ import annotations
import os, pickle, sys, time
from pathlib import Path

def cache_dir(task: str | None = None) -> Path:
    base = Path(os.environ.get("DUMATE_STATE", str(Path.home() / ".dumate/state")))
    task = task or os.environ.get("DUMATE_TASK", "default")
    d = base / task / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d

def cached(key: str, fetch, ttl_hours: float = 24, task: str | None = None):
    """按 key 读缓存；超过 ttl_hours 或缺失时调用 fetch() 刷新。"""
    p = cache_dir(task) / f"{key}.pkl"
    fresh = p.exists() and (time.time() - p.stat().st_mtime) < ttl_hours * 3600
    if fresh:
        try:
            with p.open("rb") as f:
                return pickle.load(f)
        except Exception:
            pass
    try:
        obj = fetch()
    except Exception as e:
        if p.exists():
            print(f"STALE {key}: 取数失败({type(e).__name__})，用旧缓存 {p}", file=sys.stderr)
            with p.open("rb") as f:
                return pickle.load(f)
        raise
    tmp = p.with_suffix(".tmp")
    with tmp.open("wb") as f:
        pickle.dump(obj, f, protocol=4)
    os.replace(tmp, p)
    return obj

def purge(task: str | None = None, older_than_hours: float = 24 * 30) -> int:
    """清理超过保留期的缓存，返回删除个数。"""
    d = cache_dir(task); n = 0
    for f in d.glob("*.pkl"):
        if time.time() - f.stat().st_mtime > older_than_hours * 3600:
            f.unlink(); n += 1
    return n
