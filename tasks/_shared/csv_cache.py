#!/usr/bin/env python3
"""CSV 读取统一入口：优先读 TTL 缓存，其次读 CSV（含归档目录），最后报错。

约定：CSV 只作为一次性来源，读过后落到 cache；之后走 cache，按 TTL 刷新。
CSV 归档到 var/_csv_archive/ 后，这里仍能回退读取。

用法：
    from tasks._shared.csv_cache import read_csv_cached
    df = read_csv_cached("case/x/data.csv", ttl_hours=24, **read_csv_kwargs)
"""
from __future__ import annotations
import os, pickle, sys, time
from pathlib import Path

def _state_dir() -> Path:
    base = Path(os.environ.get("DUMATE_STATE", str(Path.home() / ".dumate/state")))
    task = os.environ.get("DUMATE_TASK", "default")
    d = base / task / "csv_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d

def read_csv_cached(path, ttl_hours: float = 24, **kwargs):
    import pandas as pd
    p = Path(path)
    key = str(p).replace("/", "_").replace("\\", "_").strip("_")
    c = _state_dir() / f"{key}.pkl"
    fresh = c.exists() and (time.time() - c.stat().st_mtime) < ttl_hours * 3600
    if fresh:
        try:
            with c.open("rb") as f:
                return pickle.load(f)
        except Exception:
            pass
    src = p
    if not src.exists():
        alt = p.parent / "_csv_archive" / p.name
        root = os.environ.get("DUMATE_WORKSPACE")
        cand = []
        if root:
            cand.append(Path(root) / "var" / "_csv_archive" / p.name)
        cand.append(p.parent.parent / "_csv_archive" / p.name)
        for x in cand:
            if x.exists():
                src = x; break
    if not src.exists():
        raise FileNotFoundError(f"CSV 不存在且无缓存: {p}")
    df = pd.read_csv(src, **kwargs)
    tmp = c.with_suffix(".tmp")
    with tmp.open("wb") as f:
        pickle.dump(df, f, protocol=4)
    os.replace(tmp, c)
    return df
