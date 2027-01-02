# -*- coding: utf-8 -*-
"""datastore —— wide_ens_lib 的数据层（2026-12-01 起：一切落 SQLite，不读中间 csv）

为什么有它
==========
用户口径（2026-12-01）：「所有数据都落库，渲染层从数据库拿，不要读中间文件」。
原来 wide_ens_lib 里 10 多个脚本 ``pd.read_csv(<WS>/.cache/.../raw/*.csv)``：
指数日线、利差/跨市场因子、期权/行业特征、候选曲线、walk-forward 面板全是 csv。
本模块把它们统一收进一个 SQLite：

    <WS>/.cache/wide_ens.db
      index_daily(ts_code, trade_date, open, high, low, close, vol, amount)
      feat(series_id, trade_date, value)          # 利差/跨市场/orth/opt 特征（宽表长存）
      panel(code, trade_date, col, value)         # chan_zs_t1 的历史预测面板
      forecast(code, h, trade_date, col, value)   # h1_*/h5_* 候选曲线

读写约定
========
* 日期一律 ``YYYY-MM-DD``（库内标准）；对外返回的 DataFrame index 为 DatetimeIndex，
  与原 ``read_csv(..., parse_dates=True)`` 行为一致，调用方不用改用法。
* **一次性迁移**：库内没有某张表/某个序列、而磁盘上还有对应 csv 时，自动读 csv
  并写库（打一行 ``[migrate]`` 日志），之后就走库。csv 只是历史遗留，不再作为数据源。
* 缺数据一律返回空（不抛异常），由调用方决定是否告警/降级。
"""
from __future__ import annotations

import os
import sqlite3

import pandas as pd
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

try:
    from wsenv import WS, raw_dir
except ImportError:                                        # 单独跑时回退
    WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    raw_dir = lambda: os.path.join(WS, ".cache", "weekly_forecast", "raw")   # noqa: E731

_SCHEMA = """
CREATE TABLE IF NOT EXISTS index_daily (
    ts_code TEXT NOT NULL, trade_date TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL, vol REAL, amount REAL,
    PRIMARY KEY (ts_code, trade_date));
CREATE TABLE IF NOT EXISTS feat (
    series_id TEXT NOT NULL, trade_date TEXT NOT NULL, value REAL,
    PRIMARY KEY (series_id, trade_date));
CREATE TABLE IF NOT EXISTS panel (
    code TEXT NOT NULL, trade_date TEXT NOT NULL, col TEXT NOT NULL, value REAL,
    PRIMARY KEY (code, trade_date, col));
CREATE TABLE IF NOT EXISTS forecast (
    code TEXT NOT NULL, h INTEGER NOT NULL, trade_date TEXT NOT NULL,
    col TEXT NOT NULL, value REAL,
    PRIMARY KEY (code, h, trade_date, col));
CREATE INDEX IF NOT EXISTS ix_idx_code ON index_daily(ts_code, trade_date);
CREATE INDEX IF NOT EXISTS ix_feat ON feat(series_id, trade_date);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY, value TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS misc (
    name TEXT NOT NULL, trade_date TEXT NOT NULL, col TEXT NOT NULL, value REAL,
    PRIMARY KEY (name, trade_date, col));
CREATE INDEX IF NOT EXISTS ix_misc ON misc(name, trade_date);
"""

# csv 文件名 → index_daily.ts_code
IDX_CSV = {
    "idx_hs300.csv": "000300.SH", "idx_zz500.csv": "000905.SH",
    "idx_zz1000.csv": "000852.SH", "idx_kc50.csv": "000688.SH",
    "idx_cyb.csv": "399006.SZ",
}
# 特征类 csv（宽表：首列日期，其余列是序列）
FEAT_CSV = ("spread_factors.csv", "cross_market_factors.csv",
            "china_us_factors.csv", "orth_feats.csv", "opt_feat.csv")
_DATE_COLS = ("trade_date", "T", "date", "_date")


def db_path() -> str:
    p = os.path.join(WS, ".cache", "wide_ens.db")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


def connect() -> sqlite3.Connection:
    conn = akdb.connect(db_path())
    conn.executescript(_SCHEMA)
    return conn


def _ymd(x) -> str:
    s = str(x if x is not None else "").strip()
    if len(s) >= 10 and s[4] == "-":
        return s[:10]
    s = s.replace("-", "")[:8]
    return "%s-%s-%s" % (s[:4], s[4:6], s[6:]) if len(s) == 8 and s.isdigit() else ""


# 2026-12-01 用户口径：库是第一优先级；库没有时允许读 csv 兜底，但要**标黄**让人一眼看出
# 「这条不是库里来的」。这里记录本轮进程里发生过 csv 兜底的序列名，任务侧据此把
# 指标 quality 标成 estimated（页面渲染成黄色），与 stale（历史数据，红色）区分。
FALLBACK: set = set()


def _note_fallback(name: str) -> None:
    FALLBACK.add(str(name))
    print("[fallback] %s 库内无记录 → 用 csv 兜底（页面会标黄）" % name, flush=True)


def fallback_hits(hours: float = 0) -> list:
    """本轮进程内发生过 csv 兜底的序列名。hours>0 时只算这么久以内的（库里 meta 表）。"""
    hits = set(FALLBACK)
    if hours and hours > 0:
        import datetime as _dt
        cutoff = (_dt.datetime.now() - _dt.timedelta(hours=float(hours))).strftime(
            "%Y-%m-%d %H:%M:%S")
        try:
            conn = connect()
            try:
                rows = conn.execute(
                    "SELECT key FROM meta WHERE key LIKE 'fallback:%' AND updated_at >= ?",
                    (cutoff,)).fetchall()
                hits |= {r[0].split(":", 1)[-1] for r in rows}
            finally:
                conn.close()
        except Exception:                               # noqa: BLE001
            pass
    return sorted(hits)


def _persist_fallback(name: str) -> None:
    """把兜底记录也写进库（跨进程可见，页面构建时能据此标黄）。"""
    try:
        import datetime as _dt
        conn = connect()
        try:
            conn.execute("INSERT OR REPLACE INTO meta(key,value,updated_at) VALUES (?,?,?)",
                         ("fallback:%s" % name, "csv",
                          _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
            conn.commit()
        finally:
            conn.close()
    except Exception:                                   # noqa: BLE001
        pass


def _dt_index(s: pd.Series) -> pd.DatetimeIndex:
    # 2026-12-01 修：raw csv 的日期列常是 20130104 这类 8 位整数，直接 to_datetime 会被
    # 当成 ns 时间戳 → 全部落到 1970-01-01，宽表被压成一行（enh 家族因此 20/40 空输出）。
    x = pd.Series(s, copy=False).reset_index(drop=True)
    if pd.api.types.is_numeric_dtype(x):
        x = x.astype("Int64").astype(str)
    x = x.astype(str).str.strip()
    eight = x.str.fullmatch(r"\d{8}")
    out = pd.to_datetime(x.where(~eight), errors="coerce")
    if bool(eight.any()):
        out.loc[eight] = pd.to_datetime(x[eight], format="%Y%m%d", errors="coerce")
    return pd.DatetimeIndex(out)


# ── 指数日线 ─────────────────────────────────────────────────────────────
def save_index(ts_code: str, df: pd.DataFrame) -> int:
    """写指数日线。df 需含 trade_date + OHLCV 列。"""
    cols = [c for c in ("open", "high", "low", "close", "vol", "amount") if c in df.columns]
    rows = []
    for _, r in df.iterrows():
        d = _ymd(r.get("trade_date"))
        if not d:
            continue
        rows.append((ts_code, d, *[float(r[c]) if pd.notna(r.get(c)) else None for c in cols]))
    if not rows:
        return 0
    conn = connect()
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO index_daily(ts_code,trade_date,%s) VALUES (%s)"
            % (",".join(cols), ",".join("?" * (len(cols) + 2))), rows)
        conn.commit()
    finally:
        conn.close()
    return len(rows)


def _migrate_index_csv(fn: str) -> bool:
    p = os.path.join(raw_dir(), fn)
    if not os.path.isfile(p):
        return False
    d = pd.read_csv(p, dtype={"trade_date": str})
    n = save_index(IDX_CSV[fn], d)
    print("[migrate] %s → index_daily(%s) %d 行" % (fn, IDX_CSV[fn], n), flush=True)
    _note_fallback("index:%s" % fn)
    _persist_fallback("index:%s" % fn)
    return n > 0


def load_index(fn: str) -> pd.DataFrame:
    """按 csv 文件名（idx_hs300.csv）或 ts_code 取指数日线。

    返回 index=DatetimeIndex、列=open/high/low/close/vol/amount（与旧 read_csv 一致）。
    库内无数据时自动从 csv 迁移一次。
    """
    code = IDX_CSV.get(fn, fn)
    conn = connect()
    try:
        n = conn.execute("SELECT COUNT(*) FROM index_daily WHERE ts_code=?", (code,)).fetchone()[0]
    finally:
        conn.close()
    if n == 0 and fn in IDX_CSV:
        _migrate_index_csv(fn)
        conn = connect()
        try:
            n = conn.execute("SELECT COUNT(*) FROM index_daily WHERE ts_code=?",
                             (code,)).fetchone()[0]
        finally:
            conn.close()
    if n == 0:
        return pd.DataFrame()
    conn = connect()
    try:
        d = pd.read_sql_query(
            "SELECT trade_date, open, high, low, close, vol, amount FROM index_daily "
            "WHERE ts_code=? ORDER BY trade_date", conn, params=(code,))
    finally:
        conn.close()
    d["dt"] = _dt_index(d["trade_date"])
    d = d.dropna(subset=["dt"]).set_index("dt").drop(columns=["trade_date"]).sort_index()
    return d[~d.index.duplicated(keep="last")]


def load_index_raw(fn: str) -> pd.DataFrame:
    """与旧 ``pd.read_csv(raw/idx_*.csv)`` 完全同形：trade_date 为 YYYYMMDD 字符串。"""
    d = load_index(fn)
    if not len(d):
        return pd.DataFrame()
    out = d.reset_index(drop=True)
    out.insert(0, "trade_date", d.index.strftime("%Y%m%d"))
    return out


# ── 特征宽表（利差/跨市场/orth/opt）─────────────────────────────────────
def save_feat_wide(df: pd.DataFrame, prefix: str = "") -> int:
    """宽表 → feat 长表。index 为日期，列名作 series_id（可加前缀）。"""
    rows = []
    for d, row in df.iterrows():
        od = _ymd(d)
        if not od:
            continue
        for col, v in row.items():
            if v is None or (isinstance(v, float) and v != v):
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            rows.append(("%s%s" % (prefix, col), od, fv))
    if not rows:
        return 0
    conn = connect()
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO feat(series_id,trade_date,value) VALUES (?,?,?)", rows)
        conn.commit()
    finally:
        conn.close()
    return len(rows)


def _read_feat_csv(fn: str):
    p = os.path.join(raw_dir(), fn)
    if not os.path.isfile(p):
        return None
    d = pd.read_csv(p)
    dcol = next((c for c in d.columns if str(c).lower() in
                 tuple(x.lower() for x in _DATE_COLS)), None)
    if dcol is None:
        return None
    d[dcol] = _dt_index(d[dcol])
    d = d.dropna(subset=[dcol]).set_index(dcol).sort_index()
    d = d[~d.index.duplicated(keep="last")]
    return d.select_dtypes(include="number")


def load_feat_wide(fn: str) -> pd.DataFrame:
    """按 csv 文件名取特征宽表（自动迁移：库空 → 读 csv 一次并入库）。"""
    conn = connect()
    try:
        n = conn.execute("SELECT COUNT(*) FROM feat WHERE series_id LIKE ?",
                         (fn.replace(".csv", "") + "|%",)).fetchone()[0]
    finally:
        conn.close()
    if n == 0 and fn in FEAT_CSV:
        csv_df = _read_feat_csv(fn)
        if csv_df is not None and len(csv_df.columns):
            m = save_feat_wide(csv_df, prefix=fn.replace(".csv", "") + "|")
            print("[migrate] %s → feat %d 行" % (fn, m), flush=True)
            _note_fallback("feat:%s" % fn)
            _persist_fallback("feat:%s" % fn)
    conn = connect()
    try:
        d = pd.read_sql_query(
            "SELECT series_id, trade_date, value FROM feat WHERE series_id LIKE ? "
            "ORDER BY trade_date", conn, params=(fn.replace(".csv", "") + "|%",))
    finally:
        conn.close()
    if not len(d):
        return pd.DataFrame()
    d["col"] = d["series_id"].str.split("|", n=1).str[-1]
    w = d.pivot_table(index="trade_date", columns="col", values="value", aggfunc="last")
    w.index = _dt_index(pd.Series(w.index))
    return w[~w.index.isna()].sort_index()


def feather_series(prefix: str) -> pd.DataFrame:
    """按前缀取任意特征（如 ``orth.`` / ``option.`` 来自指标仓迁移）。"""
    conn = connect()
    try:
        d = pd.read_sql_query(
            "SELECT series_id, trade_date, value FROM feat WHERE series_id LIKE ? "
            "ORDER BY trade_date", conn, params=(prefix + "%",))
    finally:
        conn.close()
    if not len(d):
        return pd.DataFrame()
    w = d.pivot_table(index="trade_date", columns="series_id", values="value", aggfunc="last")
    w.index = _dt_index(pd.Series(w.index))
    return w[~w.index.isna()].sort_index()


# ── panel / forecast（模型产物，同样入库）───────────────────────────────
def save_panel(code: str, df: pd.DataFrame) -> int:
    rows = []
    for d, row in df.iterrows():
        od = _ymd(d)
        if not od:
            continue
        for col, v in row.items():
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv != fv:
                continue
            rows.append((code, od, str(col), fv))
    if not rows:
        return 0
    conn = connect()
    try:
        conn.executemany("INSERT OR REPLACE INTO panel(code,trade_date,col,value) "
                         "VALUES (?,?,?,?)", rows)
        conn.commit()
    finally:
        conn.close()
    return len(rows)


def load_panel(code: str) -> pd.DataFrame:
    """取某个指数的历史预测面板（宽表）。库空且磁盘有 csv 时迁移一次。"""
    conn = connect()
    try:
        n = conn.execute("SELECT COUNT(*) FROM panel WHERE code=?", (code,)).fetchone()[0]
    finally:
        conn.close()
    if n == 0:
        p = os.path.join(WS, ".cache", "chan_zs_t1", "panel_%s.csv" % code)
        if os.path.isfile(p):
            try:
                df = pd.read_csv(p, index_col=0, parse_dates=True)
                m = save_panel(code, df)
                print("[migrate] panel_%s.csv → panel %d 行" % (code, m), flush=True)
            except Exception as e:                          # noqa: BLE001
                print("[warn] panel_%s 迁移失败：%r" % (code, e), flush=True)
    conn = connect()
    try:
        d = pd.read_sql_query(
            "SELECT trade_date, col, value FROM panel WHERE code=? ORDER BY trade_date",
            conn, params=(code,))
    finally:
        conn.close()
    if not len(d):
        return pd.DataFrame()
    w = d.pivot_table(index="trade_date", columns="col", values="value", aggfunc="last")
    w.index = _dt_index(pd.Series(w.index))
    return w[~w.index.isna()].sort_index()


def save_forecast(code: str, h: int, df: pd.DataFrame) -> int:
    rows = []
    for d, row in df.iterrows():
        od = _ymd(d)
        if not od:
            continue
        for col, v in row.items():
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv != fv:
                continue
            rows.append((code, int(h), od, str(col), fv))
    if not rows:
        return 0
    conn = connect()
    try:
        conn.executemany("INSERT OR REPLACE INTO forecast(code,h,trade_date,col,value) "
                         "VALUES (?,?,?,?,?)", rows)
        conn.commit()
    finally:
        conn.close()
    return len(rows)


def save_misc(name: str, df: pd.DataFrame) -> int:
    """任意宽表入库（训练期候选曲线、周度特征等）。name 用 csv 相对路径作键。"""
    rows = []
    for d, row in df.iterrows():
        od = _ymd(d)
        if not od:
            continue
        for col, v in row.items():
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv != fv:
                continue
            rows.append((name, od, str(col), fv))
    if not rows:
        return 0
    conn = connect()
    try:
        conn.executemany("INSERT OR REPLACE INTO misc(name,trade_date,col,value) "
                         "VALUES (?,?,?,?)", rows)
        conn.commit()
    finally:
        conn.close()
    return len(rows)


def load_misc(name: str) -> pd.DataFrame:
    """按 csv 相对路径取任意宽表；库空时把磁盘上该 csv 迁一次再读。"""
    conn = connect()
    try:
        n = conn.execute("SELECT COUNT(*) FROM misc WHERE name=?", (name,)).fetchone()[0]
    finally:
        conn.close()
    if n == 0:
        p = os.path.join(WS, ".cache", name)
        if not os.path.isfile(p):
            p = os.path.join(raw_dir(), os.path.basename(name))
        if os.path.isfile(p):
            try:
                df = pd.read_csv(p)
                dcol = next((c for c in df.columns if str(c).lower() in
                             tuple(x.lower() for x in _DATE_COLS)), None)
                if dcol:
                    df[dcol] = _dt_index(df[dcol])
                    df = df.dropna(subset=[dcol]).set_index(dcol).sort_index()
                m = save_misc(name, df)
                print("[migrate] %s → misc %d 行" % (name, m), flush=True)
            except Exception as e:                          # noqa: BLE001
                print("[warn] %s 迁移失败：%r" % (name, e), flush=True)
    conn = connect()
    try:
        d = pd.read_sql_query(
            "SELECT trade_date, col, value FROM misc WHERE name=? ORDER BY trade_date",
            conn, params=(name,))
    finally:
        conn.close()
    if not len(d):
        return pd.DataFrame()
    w = d.pivot_table(index="trade_date", columns="col", values="value", aggfunc="last")
    w.index = _dt_index(pd.Series(w.index))
    return w[~w.index.isna()].sort_index()


def load_daily_raw(name: str) -> pd.DataFrame:
    """任意 raw/*.csv 日线（ETF 量/份额、全历史指数等）→ 与旧 read_csv 同形。

    2026-12-01 去 CSV：这类文件统一进 misc 表（键 ``raw/<文件名>``），
    库空且磁盘有该 csv 时一次性迁移后再读。
    """
    d = load_misc("raw/" + (name if name.endswith(".csv") else name + ".csv"))
    if not len(d):
        return pd.DataFrame()
    out = d.reset_index(drop=True)
    out.insert(0, "trade_date", d.index.strftime("%Y%m%d"))
    return out


def load_forecast(code: str, h: int) -> pd.DataFrame:
    """取候选曲线（h1_*/h5_*.csv 的库版）。"""
    conn = connect()
    try:
        n = conn.execute("SELECT COUNT(*) FROM forecast WHERE code=? AND h=?",
                         (code, int(h))).fetchone()[0]
    finally:
        conn.close()
    if n == 0:
        p = os.path.join(WS, ".cache", "wide_daily", "h%d_%s.csv" % (int(h), code))
        if os.path.isfile(p):
            try:
                df = pd.read_csv(p, index_col=0, parse_dates=True)
                m = save_forecast(code, int(h), df)
                print("[migrate] h%d_%s.csv → forecast %d 行" % (int(h), code, m), flush=True)
            except Exception as e:                          # noqa: BLE001
                print("[warn] h%d_%s 迁移失败：%r" % (int(h), code, e), flush=True)
    conn = connect()
    try:
        d = pd.read_sql_query(
            "SELECT trade_date, col, value FROM forecast WHERE code=? AND h=? "
            "ORDER BY trade_date", conn, params=(code, int(h)))
    finally:
        conn.close()
    if not len(d):
        return pd.DataFrame()
    w = d.pivot_table(index="trade_date", columns="col", values="value", aggfunc="last")
    w.index = _dt_index(pd.Series(w.index))
    return w[~w.index.isna()].sort_index()


if __name__ == "__main__":
    print("db:", db_path())
    for fn in IDX_CSV:
        d = load_index(fn)
        print("%-16s %5d 行 %s ~ %s" % (fn, len(d),
                                       d.index.min() if len(d) else "-",
                                       d.index.max() if len(d) else "-"))
    for fn in FEAT_CSV:
        d = load_feat_wide(fn)
        print("%-24s %5d 行 × %d 列" % (fn, len(d), len(d.columns)))