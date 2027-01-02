# -*- coding: utf-8 -*-
"""本地 SQLite 取数缓存（data/cache.db）——日更只补最新缺失日，不再每天全窗口重拉。

表结构
------
kvs(key TEXT, trade_date INTEGER, payload TEXT, PRIMARY KEY(key, trade_date))
    key     = "<序列前缀>|<标识>"，标识可为交易所（SSE/SZSE/BSE）、ETF 或指数代码
    payload = 该行除 trade_date 外的全部字段（JSON）
meta(mkey TEXT PRIMARY KEY, mval TEXT)
    记录「已尝试到哪一天」等状态，避免对上游尚未发布的日期反复重试。

用法
----
    import cache
    cache.q("etf_share", "20260301", "20261202")        # 按区间读出 DataFrame
    cache.max_date("etf_share")                        # 该序列库内最新交易日（0=空库）
    cache.upsert("etf_share", df)                      # 按 (key, trade_date) 覆盖写入
    cache.set_meta("etf_share|attempt", "20261204")

首次迁移（把既有 CSV 灌入库）：
    python cache.py --seed
"""
from __future__ import annotations
try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
    from tasks._shared.csv_cache import read_csv_cached

import json
import os
import sqlite3
from typing import Any, Dict, Iterable, Optional, Sequence

import pandas as pd
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, "data")
DB = os.path.join(D, "cache.db")

_DDL = """
CREATE TABLE IF NOT EXISTS kvs (
    key        TEXT    NOT NULL,
    trade_date INTEGER NOT NULL,
    payload    TEXT    NOT NULL,
    PRIMARY KEY (key, trade_date)
);
CREATE INDEX IF NOT EXISTS idx_kvs_key_date ON kvs (key, trade_date);
CREATE TABLE IF NOT EXISTS meta (mkey TEXT PRIMARY KEY, mval TEXT NOT NULL);
"""


def _conn() -> sqlite3.Connection:
    os.makedirs(D, exist_ok=True)
    c = akdb.connect(DB, timeout=60)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    c.executescript(_DDL)
    return c


def _rows(prefix: str, df: pd.DataFrame, id_col: str) -> Iterable[tuple]:
    """把 DataFrame 转成 (key, trade_date, payload) 三元组。"""
    if df is None or df.empty:
        return []
    d = df.copy()
    d["trade_date"] = d["trade_date"].astype(int)
    if id_col == "__none__":
        d["__k"] = ""
    elif id_col in d.columns:
        d["__k"] = d[id_col].astype(str)
    else:
        raise KeyError(f"缓存写入缺少标识列 {id_col}，现有列：{list(d.columns)}")
    keys = d.pop("__k")
    out = []
    for k, td, row in zip(keys, d["trade_date"], d.drop(columns=["trade_date"]).to_dict("records")):
        out.append((f"{prefix}|{k}", int(td), json.dumps(row, ensure_ascii=False, default=str)))
    return out


def upsert(prefix: str, df: pd.DataFrame, id_col: str = "ts_code") -> int:
    """按 (key, trade_date) 覆盖写入，返回写入行数（线程安全，无全局状态）。"""
    rows = list(_rows(prefix, df, id_col))
    if not rows:
        return 0
    with _conn() as c:
        c.executemany("INSERT OR REPLACE INTO kvs(key, trade_date, payload) VALUES (?,?,?)", rows)
    return len(rows)


def q(prefix: str, start: Any = None, end: Any = None,
      keys: Optional[Sequence[str]] = None) -> pd.DataFrame:
    """按前缀（可选区间/标识）读出并还原为 DataFrame。"""
    sql = "SELECT key, trade_date, payload FROM kvs WHERE key LIKE ?"
    args: list = [f"{prefix}|%"]
    if start is not None:
        sql += " AND trade_date >= ?"
        args.append(int(start))
    if end is not None:
        sql += " AND trade_date <= ?"
        args.append(int(end))
    if keys:
        sql += " AND key IN (%s)" % ",".join("?" * len(keys))
        args += [f"{prefix}|{k}" for k in keys]
    sql += " ORDER BY trade_date, key"
    with _conn() as c:
        rows = c.execute(sql, args).fetchall()
    if not rows:
        return pd.DataFrame()
    recs = []
    for k, td, payload in rows:
        r = json.loads(payload)
        r["trade_date"] = int(td)
        r.setdefault("_key", k.split("|", 1)[1])
        recs.append(r)
    df = pd.DataFrame(recs)
    return df.drop(columns=["_key"])


def max_date(prefix: str) -> int:
    """该序列库内最新交易日；空库返回 0。"""
    with _conn() as c:
        r = c.execute("SELECT MAX(trade_date) FROM kvs WHERE key LIKE ?", (f"{prefix}|%",)).fetchone()
    return int(r[0]) if r and r[0] is not None else 0


def coverage(prefix: str) -> Dict[str, int]:
    """每个标识的最新日期，形如 {'512480.SH': 20261202, ...}。"""
    with _conn() as c:
        rows = c.execute(
            "SELECT key, MAX(trade_date) FROM kvs WHERE key LIKE ? GROUP BY key", (f"{prefix}|%",)
        ).fetchall()
    return {k.split("|", 1)[1]: int(v) for k, v in rows}


def get_meta(mkey: str, default: Optional[str] = None) -> Optional[str]:
    with _conn() as c:
        r = c.execute("SELECT mval FROM meta WHERE mkey = ?", (mkey,)).fetchone()
    return r[0] if r else default


def set_meta(mkey: str, mval: str) -> None:
    with _conn() as c:
        c.execute("INSERT OR REPLACE INTO meta(mkey, mval) VALUES (?,?)", (mkey, mval))


def stats() -> Dict[str, Dict[str, int]]:
    """库内各序列的行数与日期范围，供日志/诊断使用。"""
    out: Dict[str, Dict[str, int]] = {}
    with _conn() as c:
        for pfx, n, lo, hi in c.execute(
                "SELECT substr(key, 1, instr(key,'|')-1) p, COUNT(*), MIN(trade_date), MAX(trade_date)"
                " FROM kvs GROUP BY p ORDER BY p"):
            out[pfx] = {"rows": int(n), "from": int(lo), "to": int(hi)}
    return out


# ---------------- 首次迁移：既有 CSV -> 库 ----------------
_SEED = (
    # (序列前缀, CSV 文件, 标识列)
    ("margin_summary", "margin_summary_raw.csv", "exchange_id"),
    ("index_amount", "index_amount.csv", "ts_code"),
    ("index_main", "index_main.csv", "ts_code"),
    ("etf_share", "etf_share.csv", "ts_code"),
    ("etf_price", "etf_price.csv", "ts_code"),
    ("limit_counts", "limit_counts.csv", "__none__"),
)


def seed() -> Dict[str, int]:
    """把现有 CSV 全量灌入库（幂等）。返回各序列入库行数。"""
    done = {}
    for prefix, fname, id_col in _SEED:
        p = os.path.join(D, fname)
        if not os.path.exists(p):
            done[prefix] = 0
            continue
        df = read_csv_cached(p)
        if "trade_date" not in df.columns:
            done[prefix] = 0
            continue
        if id_col == "__none__":
            df = df.assign(__id__="ALL")
            id_col = "__id__"
        done[prefix] = upsert(prefix, df, id_col)
    return done


if __name__ == "__main__":
    import sys
    if "--seed" in sys.argv:
        print("seed:", seed())
    print("stats:")
    for k, v in stats().items():
        print(f"  {k}: {v['rows']} 行 {v['from']}~{v['to']}")