#!/usr/bin/env python3
"""CSV 读取统一入口：优先读 TTL 缓存，其次读 CSV（含归档目录），最后报错。

约定：CSV 只作为一次性来源，读过后落到 cache；之后走 cache，按 TTL 刷新。
CSV 归档到 var/_csv_archive/ 后，这里仍能回退读取。

用法：
    from tasks._shared.csv_cache import read_csv_cached
    df = read_csv_cached("case/x/data.csv", ttl_hours=24, **read_csv_kwargs)
"""
from __future__ import annotations
import hashlib, json as _json, os, pickle, sys, time, uuid
from pathlib import Path

def _tmp_path(c: Path) -> Path:
    """临时文件名带进程号+随机后缀。

    同一批 CSV 会被并发任务同时读（如 ``run_scan --only margin`` 与 ``--only other``
    都读 ``data/md/*.csv``），而缓存 key 只由路径决定。若临时名固定为 ``.tmp``，
    两条进程会抢同一个文件：一方 ``os.replace`` 成功后临时文件已消失，另一方随即抛
    ``FileNotFoundError``（2026-12-23 09:18 两融日报即因此中止）。
    """
    return c.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")

def _state_dir() -> Path:
    base = Path(os.environ.get("DUMATE_STATE", str(Path.home() / ".dumate/state")))
    task = os.environ.get("DUMATE_TASK", "default")
    d = base / task / "csv_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d

def _key(path, kwargs=None) -> str:
    """缓存 key：路径 + 读取参数签名。

    只看路径会把「子集读取」污染整个缓存：``read_csv_cached(p, usecols=["trade_date"])``
    写下一张只有一列的帧后，后续全列读取直接拿到子集帧（2026-12-23 两融模块即因此
    在 ``pivot_table(values="rzye")`` 上报 KeyError: 'rzye'）。
    """
    base = str(Path(path)).replace("/", "_").replace("\\", "_").strip("_")
    if not kwargs:
        return base
    sig = _json.dumps(dict(sorted(kwargs.items())), sort_keys=True, default=str)
    return f"{base}.{hashlib.sha1(sig.encode()).hexdigest()[:10]}"

def cache_path(path, kwargs=None) -> Path:
    """某 CSV（按给定读取参数）对应的缓存文件路径。"""
    return _state_dir() / f"{_key(path, kwargs)}.pkl"

def invalidate(path) -> None:
    """CSV 被重写后删掉它的全部缓存副本（含各读取参数变体）。

    缓存 key 只由路径+参数决定，而 ``merge_days`` 类是直接 ``to_csv`` 回写的：不主动
    失效的话，24h TTL 内下游仍会读到旧帧（2026-12-23 两融模块即读到旧的合并结果，
    在 ``astype(int)`` 上被旧垃圾行碍死）。
    """
    base = _key(path)
    for c in [cache_path(path)] + list(_state_dir().glob(f"{base}.*.pkl")):
        try:
            c.unlink()
        except FileNotFoundError:
            pass

def read_csv_cached(path, ttl_hours: float = 24, **kwargs):
    import pandas as pd
    p = Path(path)
    c = cache_path(p, kwargs)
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
    tmp = _tmp_path(c)
    try:
        with tmp.open("wb") as f:
            pickle.dump(df, f, protocol=4)
        try:
            os.replace(tmp, c)
        except FileNotFoundError:
            if tmp.exists():
                raise
            # 并发进程已写好同一缓存并吞掉自己的临时文件：缓存就绪，视为成功
    finally:
        if tmp.exists():
            tmp.unlink()
    return df
