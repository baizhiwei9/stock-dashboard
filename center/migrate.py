#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把旧 dashboard 的 facts.db / 页面搬进 stock-center 的 state.db。

    python -m center.migrate                       # 默认路径，直接搬
    python -m center.migrate --dry-run             # 只报数不动库
    python -m center.migrate --source /path/facts.db \\
        --target /path/state.db --pages-dir /path/dashboard

三张表：

    facts          → stock_facts   （machine 统一记为 --machine，默认 legacy）
    ingest_client  → stock_clients （配额与最近频率原样保留）
    *.html         → stock_pages   （index.html + YYYY-MM-DD.html，--pages-dir 给了才搬）

迁移是幂等的（全部 ``INSERT OR REPLACE``），可以重复跑；图片不在这里搬——
新服务直接从同一个 ``dashboard-images/`` 桶前缀读旧图，老库里只有文件没有
登记行，迁移它们反而会把列表撑乱。
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import sqlite3
import sys

from ._fw import load_framework

load_framework()

from async_dashboard.backends.sqlite import SqliteBackend  # noqa: E402

from .stock_center import SCHEMA_SQL, page_keep  # noqa: E402
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

DEFAULT_SOURCE = os.environ.get("STOCK_FACTS_DB") or "/root/work/dashboard/facts.db"
DEFAULT_TARGET = (os.environ.get("STOCK_CENTER_STATE_DB")
                  or os.path.join(os.environ.get("STOCK_CENTER_HOME")
                                  or "/tmp/stock-center", "state.db"))


def _now() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _read_source(path: str):
    if not os.path.isfile(path):
        raise SystemExit("源库不存在：%s" % path)
    con = akdb.connect(path, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        facts = [dict(r) for r in con.execute(
            "SELECT date,domain,entity,metric,value_num,value_text,source,"
            "ingested_at FROM facts")] if "facts" in tables else []
        # ``ingest_client`` 是旧表名；新版可能已经叫 stock_clients
        ctable = ("stock_clients" if "stock_clients" in tables
                  else "ingest_client")
        clients = [dict(r) for r in con.execute(
            "SELECT client,freq,day,ok_cnt,last_at FROM %s" % ctable)
            ] if ctable in tables else []
    finally:
        con.close()
    return facts, clients


def _pages(pages_dir: str):
    out = []
    if not pages_dir:
        return out
    if not os.path.isdir(pages_dir):
        raise SystemExit("页面目录不存在：%s" % pages_dir)
    for name in sorted(os.listdir(pages_dir)):
        if name != "index.html" and not (len(name) == 15
                                         and name.endswith(".html")):
            continue
        path = os.path.join(pages_dir, name)
        if not os.path.isfile(path):
            continue
        with open(path, "rb") as f:
            data = f.read()
        if not data:
            continue
        mtime = dt.datetime.fromtimestamp(os.path.getmtime(path))
        out.append({"name": name, "data": data,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "updated_at": mtime.strftime("%Y-%m-%d %H:%M:%S"),
                    "data_date": "" if name == "index.html" else name[:-5]})
    return out


def migrate(source: str, target: str, *, machine: str = "legacy",
            pages_dir: str = "", dry_run: bool = False) -> dict:
    machine = (machine or "legacy")[:64]
    facts, clients = _read_source(source)
    pages = _pages(pages_dir)
    report = {"source": source, "target": target, "machine": machine,
              "facts": len(facts), "clients": len(clients),
              "pages": len(pages), "written": 0, "dry_run": bool(dry_run)}
    if dry_run:
        return report

    os.makedirs(os.path.dirname(os.path.abspath(target)) or ".", exist_ok=True)
    backend = SqliteBackend(target)
    backend.ensure_schema("stock", SCHEMA_SQL)
    now = _now()
    rows = [(f["date"], f["domain"], f["entity"], f["metric"],
             f.get("value_num"), f.get("value_text"), f.get("source") or "",
             machine, f.get("ingested_at") or now) for f in facts]
    if rows:
        backend.executemany(
            "INSERT OR REPLACE INTO stock_facts"
            "(date,domain,entity,metric,value_num,value_text,source,machine,"
            " ingested_at) VALUES(?,?,?,?,?,?,?,?,?)", rows)
    crow = [(c["client"], c["day"], c.get("freq") or "daily",
             int(c.get("ok_cnt") or 0), c.get("last_at") or "") for c in clients]
    if crow:
        backend.executemany(
            "INSERT OR REPLACE INTO stock_clients"
            "(client,day,freq,ok_cnt,last_at) VALUES(?,?,?,?,?)", crow)
    for page in pages:
        backend.execute(
            "INSERT OR REPLACE INTO stock_pages"
            "(name,data,size,sha256,updated_at,data_date) VALUES(?,?,?,?,?,?)",
            (page["name"], page["data"], len(page["data"]), page["sha256"],
             page["updated_at"], page["data_date"]))
    keep = page_keep()
    if keep > 0:
        rows = backend.query(
            "SELECT name FROM stock_pages ORDER BY name DESC")
        dated = [r["name"] for r in rows
                 if str(r.get("name") or "").endswith(".html")
                 and len(str(r.get("name") or "")) == 15]
        for name in dated[keep:]:
            backend.execute("DELETE FROM stock_pages WHERE name=?", (name,))
    report["written"] = int(backend.query(
        "SELECT COUNT(*) AS n FROM stock_facts")[0]["n"])
    report["clients_in_db"] = int(backend.query(
        "SELECT COUNT(*) AS n FROM stock_clients")[0]["n"])
    report["pages_in_db"] = int(backend.query(
        "SELECT COUNT(*) AS n FROM stock_pages")[0]["n"])
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="旧 dashboard 数据 → stock-center")
    ap.add_argument("--source", default=DEFAULT_SOURCE,
                    help="旧 facts.db（默认 %(default)s）")
    ap.add_argument("--target", default=DEFAULT_TARGET,
                    help="新 state.db（默认 %(default)s）")
    ap.add_argument("--machine", default="legacy",
                    help="旧数据在 stock_facts.machine 里的归属名")
    ap.add_argument("--pages-dir", default="",
                    help="旧页面目录（给了才搬 index.html 与日期快照）")
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写库")
    args = ap.parse_args(argv)
    got = migrate(args.source, args.target, machine=args.machine,
                  pages_dir=args.pages_dir, dry_run=args.dry_run)
    print(json.dumps(got, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
