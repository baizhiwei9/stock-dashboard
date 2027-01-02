# -*- coding: utf-8 -*-
"""casedb —— case 任务侧统一的数据标准：**一切落 SQLite，且必须带日期列**。

2026-12-01 用户口径：不许再靠 `data/*.json` / `outputs/*.csv` 这类「按目录读文件」
取数，统一写进 SQLite 再读；每条数据都要标明它属于哪一天。

约定
────
1. 每任务一个库：`<task>/data/<task_key>.db`（SQLite，随任务目录走，不入 git）
2. 两张表：

   points(metric_key, obs_date, value_num, value_text, quality, source, updated_at)
       —— 对外展示的指标点，主键 (metric_key, obs_date)，同键同日 upsert
   series(name, obs_date, value_num, value_text, updated_at)
       —— 原始时间序列（一条名字一条序列），主键 (name, obs_date)

3. **日期是硬约束**：obs_date 缺失的行直接拒收（抛 ValueError），不允许「不知道哪天」
   的数据进库；下游读出来一定带 obs_date。
4. 读接口只给「每键最新一日」：`read_latest()`；要历史用 `read_series()`。

用法
────
    import casedb
    db = casedb.connect(task_dir, key)
    casedb.upsert_series(db, "inv.cn.g", [("2026-10-31", 5.3), ("2026-09-30", 5.1)])
    casedb.upsert_points(db, [{"key": "inv.cn.g", "value_num": 5.3, "obs_date": "2026-10-31"}])
    pts = casedb.read_latest(db, ["inv.cn.g"])          # -> [{"key","value_num","obs_date"}]

命令行自查：

    python3 case/_lib/casedb.py --list            # 列出所有任务的库与行数
    python3 case/_lib/casedb.py --db <path> --latest   # 打印某库最新点
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

DATE_COL = "obs_date"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS points (
    metric_key TEXT NOT NULL,
    obs_date   TEXT NOT NULL,
    value_num  REAL,
    value_text TEXT,
    quality    TEXT,
    source     TEXT,
    updated_at TEXT,
    PRIMARY KEY (metric_key, obs_date)
);
CREATE TABLE IF NOT EXISTS series (
    name       TEXT NOT NULL,
    obs_date   TEXT NOT NULL,
    value_num  REAL,
    value_text TEXT,
    updated_at TEXT,
    PRIMARY KEY (name, obs_date)
);
CREATE INDEX IF NOT EXISTS idx_points_date ON points(obs_date);
CREATE INDEX IF NOT EXISTS idx_series_name_date ON series(name, obs_date);
"""


def db_path(task_dir: str, key: str) -> str:
    """任务库位置：<task>/data/<key>.db"""
    return os.path.join(task_dir, "data", "%s.db" % key)


def connect(task_dir: str, key: str, path: str = "") -> sqlite3.Connection:
    """打开任务库；连接由 AK-DBman 给出（见 case/_lib/akdb.py，本仓不再写 sqlite3.connect）。"""
    p = path or db_path(task_dir, key)
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    conn = akdb.connect(p, autocommit=True)
    conn.executescript(_SCHEMA)
    conn.commit()
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _check_date(d: str, ctx: str) -> str:
    s = str(d or "").strip()
    if len(s) != 10 or s[4] != "-" or s[7] != "-":
        raise ValueError("%s 的日期不合法（必须是 YYYY-MM-DD）：%r" % (ctx, d))
    return s


def upsert_series(conn, name: str, rows, value_text: str = "") -> int:
    """写一条序列。rows = [(obs_date, value_num), ...] 或 [(obs_date, None, value_text)]。"""
    n = 0
    now = _now()
    for r in rows or []:
        d = _check_date(r[0], "series/%s" % name)
        v = r[1] if len(r) > 1 else None
        t = (r[2] if len(r) > 2 else value_text) or None
        conn.execute(
            "INSERT INTO series(name, obs_date, value_num, value_text, updated_at) "
            "VALUES (?,?,?,?,?) ON CONFLICT(name, obs_date) DO UPDATE SET "
            "value_num=excluded.value_num, value_text=excluded.value_text, "
            "updated_at=excluded.updated_at", (name, d, v, t, now))
        n += 1
    conn.commit()
    return n


def upsert_points(conn, rows, source: str = "") -> int:
    """写指标点。rows 每项要 key + obs_date，值取 value_num / value_text。"""
    n = 0
    now = _now()
    for p in rows or []:
        if not isinstance(p, dict):
            continue
        k = p.get("key") or p.get("metric_key")
        if not k:
            raise ValueError("points 行缺 key")
        d = _check_date(p.get(DATE_COL) or p.get("date"), "points/%s" % k)
        v = p.get("value_num", p.get("value"))
        t = p.get("value_text")
        conn.execute(
            "INSERT INTO points(metric_key, obs_date, value_num, value_text, quality, source, updated_at) "
            "VALUES (?,?,?,?,?,?,?) ON CONFLICT(metric_key, obs_date) DO UPDATE SET "
            "value_num=excluded.value_num, value_text=excluded.value_text, "
            "quality=excluded.quality, source=excluded.source, updated_at=excluded.updated_at",
            (k, d, v, t, p.get("quality") or "ok", p.get("source") or source, now))
        n += 1
    conn.commit()
    return n


def read_latest(conn, keys=None) -> list:
    """每个指标键取最新一日（这就是 emit 该交的东西）。"""
    if keys:
        q = ("SELECT metric_key, obs_date, value_num, value_text, quality FROM points "
             "WHERE metric_key IN (%s) AND obs_date = ("
             "  SELECT MAX(obs_date) FROM points p2 WHERE p2.metric_key = points.metric_key)"
             % ",".join("?" * len(keys)))
        rows = conn.execute(q, list(keys)).fetchall()
    else:
        rows = conn.execute(
            "SELECT metric_key, obs_date, value_num, value_text, quality FROM points WHERE obs_date = ("
            "  SELECT MAX(obs_date) FROM points p2 WHERE p2.metric_key = points.metric_key)").fetchall()
    return [{"key": r[0], "obs_date": r[1], "value_num": r[2], "value_text": r[3],
             "quality": r[4]} for r in rows]


def read_series(conn, name: str, limit: int = 400) -> list:
    rows = conn.execute(
        "SELECT obs_date, value_num, value_text FROM series WHERE name=? "
        "ORDER BY obs_date DESC LIMIT ?", (name, limit)).fetchall()
    return [{"obs_date": r[0], "value_num": r[1], "value_text": r[2]} for r in reversed(rows)]


def latest_series_date(conn, name: str) -> str:
    r = conn.execute("SELECT MAX(obs_date) FROM series WHERE name=?", (name,)).fetchone()
    return (r[0] or "") if r else ""


# ────────────────────────────── 自查 CLI ──────────────────────────────
def _cli(argv):
    import glob
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if "--list" in argv:
        for db in sorted(glob.glob(os.path.join(root, "*", "data", "*.db"))):
            try:
                c = akdb.connect(db)
                p = c.execute("SELECT COUNT(*), MAX(obs_date) FROM points").fetchone()
                s = c.execute("SELECT COUNT(*), MAX(obs_date) FROM series").fetchone()
                c.close()
                print("%-46s points=%-5d latest=%-12s series=%-5d latest=%s"
                      % (os.path.relpath(db, root), p[0], p[1] or "-", s[0], s[1] or "-"))
            except sqlite3.Error as e:
                print("%-46s 读失败 %s" % (db, e))
        return 0
    if "--db" in argv:
        db = argv[argv.index("--db") + 1]
        c = akdb.connect(db)
        if "--latest" in argv:
            for row in read_latest(c):
                print(row)
        elif "--sql" in argv:
            for row in c.execute(argv[argv.index("--sql") + 1]).fetchall():
                print(row)
        c.close()
        return 0
    print(__doc__)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
