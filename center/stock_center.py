#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stock-center —— 股市看板的统一中心实例（服务型）。

一个进程同时干三件事，和 precious 中心共用 ``async_dashboard`` 框架与
``create_app`` 统一 HTTP 壳：

1. **站点页面**：``stock_pages`` 表存自包含 HTML，``/`` 出主看板
   ``main.html``，``/daily/`` 出当天日更页 ``index.html``，``/daily/<YYYY-MM-DD>.html``
   出日更历史快照；旧 ``/<YYYY-MM-DD>.html`` 链接继续可用；
2. **外部推送**：收 ``POST /api``（别名 ``/v1/ingest``、``/v2/ingest``），
   校验后写 ``stock_facts``，按 client+日期记成功次数（日更每天 2 次）；
3. **看板管理**：``/dashboard`` 仍是框架渲染的「外部推送」栏目，
   ``/api/v1/stats``、``/api/v1/health``、``/api/v1/machines`` 口径不变。

数据库只有这一个 ``state.db``：框架的 ``docs/meta/schema_migrations`` + 本项目
的 ``stock_facts / stock_clients / stock_pages``，表名带项目前缀，不会和
precious 的表打架。

**历史兼容**（接手旧的 ingest_api 函数，老客户端不用改）：
    POST /api, /v1/ingest, /v2/ingest        推送指标
    GET  /v1/health, /v1/stats               健康/统计
    GET  /v1/queue, /v1/drain                队列长度 / 拉走暂存
    POST /api/v1/images/<tab>?name=x.png     传图（原始字节或 JSON）
    GET  /api/v1/images/<tab>/<name>         读图
    GET  /v1/images/list, /v1/images/drain   图片清单
    GET  /upload                             网页上传页

注意：本模块不能开 ``from __future__ import annotations``。``create_app`` 里的
FastAPI 路由注解要用真实类型对象；字符串注解在模块全局里找不到 ``Request``，
会把 ``req`` 当成必填 query 参数（422）。
"""
import base64
import datetime as dt
import hashlib
import hmac
import html
import json
import math
import os
import re
import threading
import time
import traceback
from typing import Any, Dict, List, Optional, Tuple

from ._fw import load_framework

load_framework()

from async_dashboard import AsyncDashboard, Label, Panel, ApiError  # noqa: E402
from async_dashboard.bundles import BundleError, _safe_rel  # noqa: E402
from async_dashboard.server import extract_token  # noqa: E402

from . import bucket  # noqa: E402

# 放在 mount_routes 里注册；FastAPI 需要用真实类型解析路由参数
from fastapi import Request  # noqa: E402
from fastapi.responses import HTMLResponse, RedirectResponse, Response  # noqa: E402

# ── 校验规则（与旧 ingest_api 保持一致）────────────────────────────────
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
METRIC_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")
DOMAIN_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
IMG_TAB_RE = re.compile(r"^[a-z][a-z0-9_]{0,32}$")
IMG_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
PAGE_RE = re.compile(
    r"^(?:main\.html|index\.html|\d{4}-\d{2}-\d{2}\.html|etf_fund_watch\.json)$")
MACHINE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,32}$")

IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif"}
IMG_CTYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
              ".webp": "image/webp", ".svg": "image/svg+xml",
              ".gif": "image/gif"}

MAX_ROWS = 5000
MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_PAGE_BYTES = 12 * 1024 * 1024

#: 框架 SQLite 后端的项目表；一个库放两个项目的表，表名各自带前缀
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stock_facts (
    date        TEXT NOT NULL,
    domain      TEXT NOT NULL,
    entity      TEXT NOT NULL,
    metric      TEXT NOT NULL,
    value_num   REAL,
    value_text  TEXT,
    source      TEXT NOT NULL DEFAULT '',
    machine     TEXT NOT NULL DEFAULT '',
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (date, domain, entity, metric)
);
CREATE INDEX IF NOT EXISTS idx_stock_facts_domain_date
    ON stock_facts(domain, date);
CREATE INDEX IF NOT EXISTS idx_stock_facts_machine
    ON stock_facts(machine);
CREATE TABLE IF NOT EXISTS stock_clients (
    client  TEXT NOT NULL,
    day     TEXT NOT NULL,
    freq    TEXT NOT NULL DEFAULT 'daily',
    ok_cnt  INTEGER NOT NULL DEFAULT 0,
    last_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (client, day)
);
CREATE TABLE IF NOT EXISTS stock_pages (
    name       TEXT PRIMARY KEY,
    data       BLOB NOT NULL,
    size       INTEGER NOT NULL,
    sha256     TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    data_date  TEXT NOT NULL DEFAULT ''
);
"""


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name) or default)
    except (TypeError, ValueError):
        return default


def daily_limit() -> int:
    """日更 client 每天最多成功几次；0/负数表示不限（分钟级本来就不限）。"""
    return max(0, _env_int("STOCK_INGEST_DAILY_LIMIT", 2))


def page_keep() -> int:
    """日期快照保留份数（index.html 永远保留）。"""
    return max(0, _env_int("STOCK_PAGE_KEEP", 60))


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _today() -> str:
    return dt.date.today().isoformat()


def _valid_date(s: str) -> bool:
    try:
        dt.date.fromisoformat(s)
        return True
    except ValueError:
        return False


def _number(value) -> Optional[float]:
    if isinstance(value, bool) or value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        out = float(value)
        return out if math.isfinite(out) else None
    if isinstance(value, str):
        # 旧客户端经 Pydantic 推来的数值可能是字符串，这里同样收下
        try:
            out = float(value.strip())
        except ValueError:
            return None
        return out if math.isfinite(out) else None
    return None


def _freq(payload: Dict[str, Any]) -> str:
    raw = str(payload.get("freq") or "daily").strip().lower()
    return "intraday" if raw == "intraday" else "daily"


def _machine_of(headers: Dict[str, str], fallback: str) -> str:
    got = str((headers or {}).get("x-dashboard-server") or "").strip()
    return got if MACHINE_RE.match(got) else str(fallback or "stock-center")


def _sniff_image_ext(data: bytes) -> str:
    """按文件头判断图片类型；认不出来返回空串。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    head = data[:4096].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
        return ".svg"
    return ""


def _fmt_value(value_num, value_text) -> str:
    if value_num is not None:
        try:
            return ("%g" % float(value_num))
        except (TypeError, ValueError):
            pass
    return "" if value_text is None else str(value_text)


class StockCenter(AsyncDashboard):
    """服务型股市看板中心。"""

    name = "stock-center"
    PROJECT = "stock"
    SCHEMA_SQL = SCHEMA_SQL
    MIGRATIONS: tuple = ()

    #: 由 build_center 注入；测试可直接替换
    bucket_get = None
    bucket_put = None

    def __init__(self, *args, home: str = "", ingest_token: str = "", **kwargs):
        self.home = os.path.abspath(
            home or os.environ.get("STOCK_CENTER_HOME") or "/tmp/stock-center")
        self.ingest_token = str(
            ingest_token or os.environ.get("STOCK_INGEST_TOKEN") or "")
        self._collect_lock = threading.Lock()
        self._queue_lock = threading.Lock()
        self._image_restore_started = False
        super().__init__(*args, **kwargs)
        try:
            os.makedirs(self.home, exist_ok=True)
        except OSError:
            traceback.print_exc()

    # ── 生命周期：启动时补队列、刷新「外部推送」栏目 ──
    def collect(self) -> None:
        if not self._collect_lock.acquire(blocking=False):
            return
        try:
            self._drain_queue()
            self._register_ingest_panels()
        except Exception:                                    # noqa: BLE001
            traceback.print_exc()
        finally:
            self._collect_lock.release()

    # ── 入库 ──
    def handle_ingest(self, payload: Dict[str, Any], *,
                      headers: Optional[Dict[str, str]] = None,
                      remote: str = "") -> Dict[str, Any]:
        headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        machine = _machine_of(headers, self.machine)
        now = _now()
        norm = self._normalize(payload, machine=machine, now=now)
        domain, freq = norm["domain"], norm["freq"]
        limit = daily_limit()
        day = _today()
        if freq != "intraday" and limit > 0:
            used = self._quota_used(day, domain)
            if used >= limit:
                raise ApiError(
                    429, "quota_exceeded",
                    "超出次数限制，每天最多 %d 次（%s 今天已成功 %d 次）"
                    % (limit, domain, used))

        try:
            written = self._write_rows(norm["rows"])
            if written <= 0:
                raise RuntimeError("写库返回 %d 行" % written)
        except Exception as e:                               # noqa: BLE001
            # 写库失败不丢数据：先入队，等本机 pull.py 或下次启动重放
            try:
                self._queue_append(payload, machine=machine, queued_at=now)
            except Exception as qe:                          # noqa: BLE001
                raise ApiError(503, "unavailable",
                               "写库失败且入队失败：%s" % str(qe)[:160])
            # 写库失败不计次：这次一行都没落进 stock_facts（库里仍是空的），
            # 配额不能被吃掉，否则当天补推会被 429 挡住。配额只在真正落盘时 +1；
            # 队列重放（_drain_queue）同样不计次。
            cnt = self._quota_used(day, domain)
            return {
                "written": 0, "queued": len(norm["rows"]),
                "skipped": norm["skipped"], "domain": domain,
                "note": "写库失败转队列: %s" % str(e)[:120],
                "today_count": cnt,
                "daily_limit": limit if freq != "intraday" else None,
                "machine": machine,
            }

        cnt = self._bump(day, domain, freq, now)
        return {
            "written": written, "skipped": norm["skipped"], "domain": domain,
            "db": str(getattr(self.storage, "path", "") or ""),
            "today_count": cnt,
            "daily_limit": limit if freq != "intraday" else None,
            "machine": machine,
        }

    def _normalize(self, payload: Any, *, machine: str,
                   now: str) -> Dict[str, Any]:
        if not isinstance(payload, dict):
            raise ApiError(400, "bad_request", "请求体必须是 JSON 对象")
        domain = str(payload.get("domain") or "").strip()
        if not DOMAIN_RE.match(domain):
            raise ApiError(400, "bad_request",
                           "domain 非法: %s（需 ^[a-z][a-z0-9_]{0,31}$）"
                           % domain[:64])
        raw_rows = payload.get("rows")
        if not isinstance(raw_rows, list) or not raw_rows:
            raise ApiError(400, "bad_request", "rows 必须是非空数组")
        if len(raw_rows) > MAX_ROWS:
            raise ApiError(413, "payload_too_large",
                           "单次最多 %d 行" % MAX_ROWS)

        freq = _freq(payload)
        source = str(payload.get("source") or "ingest_api")[:64]
        base_entity = str(payload.get("entity") or "")
        rows: List[tuple] = []
        skipped = 0
        for item in raw_rows:
            if not isinstance(item, dict):
                skipped += 1
                continue
            date = str(item.get("date") or "").strip()
            metric = str(item.get("metric") or "").strip()
            if not DATE_RE.match(date) or not _valid_date(date):
                skipped += 1
                continue
            if not METRIC_RE.match(metric):
                skipped += 1
                continue
            entity = str(item.get("entity") or base_entity or "").strip()
            if not entity:
                skipped += 1
                continue
            value_num = _number(item.get("value_num"))
            value_text = item.get("value_text")
            value_text = None if value_text in (None, "") else str(value_text)[:512]
            if value_num is None and not value_text:
                skipped += 1
                continue
            rows.append((date, domain, entity[:64], metric, value_num,
                         value_text, source, machine, now))
        if not rows:
            raise ApiError(400, "bad_request",
                           "没有可写入的行（跳过 %d）" % skipped)
        return {"domain": domain, "freq": freq, "rows": rows, "skipped": skipped}

    def _write_rows(self, rows) -> int:
        return int(self.storage.executemany(
            "INSERT OR REPLACE INTO stock_facts"
            "(date,domain,entity,metric,value_num,value_text,source,machine,"
            " ingested_at) VALUES(?,?,?,?,?,?,?,?,?)", rows))

    # ── 配额（落库，重启不丢；旧的 /tmp json 不行）──
    def _quota_used(self, day: str, client: str) -> int:
        rows = self.storage.query(
            "SELECT ok_cnt FROM stock_clients WHERE client=? AND day=?",
            (client, day))
        return int(rows[0]["ok_cnt"] or 0) if rows else 0

    def _bump(self, day: str, client: str, freq: str, now: str) -> int:
        self.storage.execute(
            "INSERT INTO stock_clients(client,day,freq,ok_cnt,last_at)"
            " VALUES(?,?,?,1,?)"
            " ON CONFLICT(client,day) DO UPDATE SET"
            " ok_cnt=ok_cnt+1, freq=excluded.freq, last_at=excluded.last_at",
            (client, day, freq, now))
        return self._quota_used(day, client)

    # ── 队列：写库失败兜底，格式和旧 /tmp/ingest_queue.jsonl 同源 ──
    def queue_file(self) -> str:
        return (os.environ.get("STOCK_CENTER_QUEUE")
                or os.path.join(self.home, "queue.jsonl"))

    def _queue_read(self) -> List[Any]:
        path = self.queue_file()
        with self._queue_lock:
            try:
                with open(path, encoding="utf-8") as f:
                    lines = [ln for ln in f.read().splitlines() if ln.strip()]
            except OSError:
                return []
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue
        return out

    def _queue_write(self, entries: List[Any]) -> None:
        path = self.queue_file()
        with self._queue_lock:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            tmp = path + ".tmp.%d" % os.getpid()
            with open(tmp, "w", encoding="utf-8") as f:
                for item in entries:
                    f.write(json.dumps(item, ensure_ascii=False) + "\n")
            os.replace(tmp, path)

    def _queue_append(self, payload: Dict[str, Any], *, machine: str,
                      queued_at: str) -> None:
        entry = {"payload": payload, "machine": machine, "queued_at": queued_at}
        path = self.queue_file()
        with self._queue_lock:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _drain_queue(self) -> int:
        entries = self._queue_read()
        if not entries:
            return 0
        remaining, written = [], 0
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("payload"), dict):
                payload = entry["payload"]
                machine = str(entry.get("machine") or self.machine)
                now = str(entry.get("queued_at") or _now())
            else:
                payload, machine, now = entry, self.machine, _now()
            try:
                norm = self._normalize(payload, machine=machine, now=now)
                n = self._write_rows(norm["rows"])
                if n <= 0:
                    raise RuntimeError("写库返回 %s 行" % n)
                written += n
            except Exception:                                # noqa: BLE001
                traceback.print_exc()
                remaining.append(entry)
        if len(remaining) != len(entries):
            self._queue_write(remaining)
        return written

    # ── 读：事实、机器、统计、健康 ──
    def facts(self, domain: str = "", since: str = "", limit: int = 500,
              server: str = "", date: str = "", machine: str = "") -> List[Dict[str, Any]]:
        where, params = [], []
        if domain:
            where.append("domain=?")
            params.append(str(domain))
        if date:
            where.append("date=?")
            params.append(str(date))
        owner = machine or server
        if owner:
            where.append("machine=?")
            params.append(str(owner))
        sql = ("SELECT date,domain,entity,metric,value_num,value_text,source,"
               "machine,ingested_at FROM stock_facts")
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY date, domain, metric, entity"
        rows = self.storage.query(sql, params)
        if since:
            cut = str(since).replace("T", " ").rstrip("Z")[:19]
            rows = [r for r in rows
                    if str(r.get("ingested_at") or "") >= cut]
        for row in rows:
            row["server_id"] = str(row.get("machine") or "")
            row["updated_at"] = str(row.get("ingested_at") or "")
        try:
            n = int(limit)
        except (TypeError, ValueError):
            n = 500
        return rows[-n:] if n > 0 else rows

    def machines(self, date: str = "") -> Dict[str, Any]:
        got = super().machines(date)
        agg = {str(m.get("machine")): m for m in got.get("machines") or []}
        sql = ("SELECT machine, COUNT(*) AS n, MAX(ingested_at) AS last_seen"
               " FROM stock_facts")
        params: List[Any] = []
        if date:
            sql += " WHERE date=?"
            params.append(str(date))
        sql += " GROUP BY machine"
        for row in self.storage.query(sql, params):
            key = str(row.get("machine") or self.machine)
            item = agg.setdefault(key, {
                "machine": key, "tabs": 0, "panels": 0, "facts": 0,
                "last_seen": "", "synced": 0, "pending": 0, "failed": 0,
                "all_synced": True})
            item["facts"] = int(item.get("facts") or 0) + int(row.get("n") or 0)
            if str(row.get("last_seen") or "") > str(item.get("last_seen") or ""):
                item["last_seen"] = str(row.get("last_seen") or "")
        got["total"] = len(agg)
        got["machines"] = [agg[k] for k in sorted(agg)]
        return got

    def _client_stats(self) -> List[Dict[str, Any]]:
        rows = self.storage.query(
            "SELECT client,freq,ok_cnt FROM stock_clients WHERE day=?"
            " ORDER BY client", (_today(),))
        out = []
        for row in rows:
            freq = str(row.get("freq") or "daily").strip().lower() or "daily"
            out.append({"client": str(row.get("client") or ""),
                        "freq": freq,
                        "ok_today": int(row.get("ok_cnt") or 0),
                        "limit": daily_limit() if freq != "intraday" else None})
        return out

    def _domain_stats(self) -> List[Dict[str, Any]]:
        return self.storage.query(
            "SELECT domain, COUNT(*) AS rows, MAX(date) AS latest,"
            " MAX(ingested_at) AS ingested_at FROM stock_facts"
            " GROUP BY domain ORDER BY domain")

    def _page_stats(self) -> List[Dict[str, Any]]:
        return self.storage.query(
            "SELECT name,size,sha256,updated_at,data_date FROM stock_pages"
            " ORDER BY name DESC")

    def stats_snapshot(self) -> Dict[str, Any]:
        try:
            domains = self._domain_stats()
            clients = self._client_stats()
            pages = self._page_stats()
        except Exception as e:                               # noqa: BLE001
            return {"items": [], "totals": {}, "error": str(e)[:160],
                    "daily_limit": daily_limit()}
        queued = len(self._queue_read())
        totals = {"facts": sum(int(d.get("rows") or 0) for d in domains),
                  "domains": len(domains), "clients": len(clients),
                  "pages": len(pages), "queued": queued}
        items = [{"type": "domain", "id": d["domain"], "rows": d["rows"],
                  "latest": d["latest"], "ingested_at": d["ingested_at"]}
                 for d in domains]
        return {"items": items, "totals": totals, "domains": domains,
                "clients": clients, "daily_limit": daily_limit(),
                "pages": pages, "queued": queued}

    def health_extra(self) -> Dict[str, Any]:
        try:
            domains = self._domain_stats()
            return {"project": "stock",
                    "db": str(getattr(self.storage, "path", "") or ""),
                    "facts": sum(int(d.get("rows") or 0) for d in domains),
                    "domains": len(domains),
                    "pages": len(self._page_stats()),
                    "queued": len(self._queue_read()),
                    "today_clients": self._client_stats()}
        except Exception as e:                               # noqa: BLE001
            return {"project": "stock", "error": str(e)[:160]}

    def purge_now(self, days: int = 30) -> Dict[str, Any]:
        got = super().purge_now(days)
        try:
            facts = self.storage.query(
                "SELECT COUNT(*) AS n FROM stock_facts")[0]["n"]
            pages = len(self._page_stats())
        except Exception:                                    # noqa: BLE001
            facts, pages = 0, 0
        got["facts"] = {"kept": int(facts),
                        "note": "事实是主数据，不随 purge 清理"}
        got["pages"] = {"kept": int(pages)}
        return got

    # ── 「外部推送」栏目：每个 domain 一个窗口，只展示最新数据与今日次数 ──
    def _register_ingest_panels(self) -> None:
        self.register_label(Label(id="ext_pushes", title="外部推送",
                                  order=5, server_id=""))
        self.register_panel(Panel(
            id="ext_pushes__help", label_id="ext_pushes",
            title="接口说明", kind="html", order=0, server_id="",
            content=self._help_html(), meta={"artifact": "stock-center-info"}))
        rows = self.storage.query(
            "SELECT domain, COUNT(*) AS rows, MAX(date) AS latest,"
            " MAX(ingested_at) AS ingested_at FROM stock_facts"
            " GROUP BY domain ORDER BY latest DESC, domain LIMIT 30")
        clients = {c["client"]: c for c in self._client_stats()}
        for i, row in enumerate(rows):
            domain = str(row.get("domain") or "")
            if not DOMAIN_RE.match(domain):
                continue
            latest = self.storage.query(
                "SELECT date,entity,metric,value_num,value_text"
                " FROM stock_facts WHERE domain=?"
                " ORDER BY date DESC, metric, entity LIMIT 15", (domain,))
            self.register_panel(Panel(
                id="ext_pushes__%s" % domain, label_id="ext_pushes",
                title=domain, kind="html", order=1 + i, server_id="",
                content=self._domain_html(domain, row, latest,
                                          clients.get(domain)),
                meta={"domain": domain}))

    @staticmethod
    def _help_html() -> str:
        base = os.environ.get("STOCK_CENTER_PUBLIC_URL") \
            or "https://stock-dashboard.coze.site"
        esc = html.escape
        return (
            '<div style="font-family:system-ui,sans-serif;line-height:1.7">'
            '<h3 style="margin:.2em 0">股市看板中心</h3>'
            '<p>主站 <a href="/">%s/</a>；每日看板 <a href="/daily/">/daily/</a>，'
            '历史快照 <code>/daily/YYYY-MM-DD.html</code>（旧 '
            '<code>/YYYY-MM-DD.html</code> 兼容）；看板本页为「外部推送」汇总。</p>'
            '<p><b>推送指标：</b><code>POST /api</code>（别名 '
            '<code>/v1/ingest</code>、<code>/v2/ingest</code>），'
            'JSON 形如 <code>{"domain":"index","rows":[{"date":"2026-12-05",'
            '"entity":"沪深300","metric":"close","value_num":3912.3}]}</code>，'
            '请求头 <code>X-Ingest-Token</code>。</p>'
            '<p><b>推送页面：</b><code>POST /api/v1/pages</code>，'
            'JSON <code>{"name":"index.html","html_b64":"..."}</code>（主看板用 '
            '<code>main.html</code>，日更日期页用 <code>YYYY-MM-DD.html</code>），'
            '请求头 <code>X-Dashboard-Token</code>。</p>'
            '<p><b>图片：</b><code>POST /api/v1/images/&lt;tab&gt;?name=x.png</code>'
            '（原始字节或 JSON），网页上传 <a href="/upload">/upload</a>。</p>'
            '<p>日更 client 每天最多成功 2 次；分钟级 <code>freq=intraday</code> '
            '不占额度。机器名由 <code>X-Dashboard-Server</code> 指定，只用于管理。</p>'
            '</div>' % esc(base))

    @staticmethod
    def _domain_html(domain: str, summary: Dict[str, Any], rows,
                     client: Optional[Dict[str, Any]]) -> str:
        esc = html.escape
        trs = "".join(
            "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>"
            % (esc(r.get("date") or ""), esc(r.get("entity") or ""),
               esc(r.get("metric") or ""),
               esc(_fmt_value(r.get("value_num"), r.get("value_text"))))
            for r in rows)
        quota = ""
        if client:
            limit = client.get("limit")
            quota = "<p>今天已成功 <b>%d</b> 次%s</p>" % (
                int(client.get("ok_today") or 0),
                "" if limit is None else "（上限 %d）" % limit)
        return (
            '<div style="font-family:system-ui,sans-serif;line-height:1.6">'
            '<h3 style="margin:.2em 0">%s</h3>'
            '<p>共 <b>%d</b> 行，最新日期 <b>%s</b>，最近入库 %s</p>%s'
            '<table style="border-collapse:collapse;font-size:13px">'
            '<thead><tr><th align="left">date</th><th align="left">entity</th>'
            '<th align="left">metric</th><th align="left">value</th></tr></thead>'
            '<tbody>%s</tbody></table></div>' % (
                esc(domain), int(summary.get("rows") or 0),
                esc(summary.get("latest") or ""),
                esc(summary.get("ingested_at") or ""), quota, trs))

    # ── 图片：落 BundleStore + 镜像到对象存储（兼容旧 dashboard-images/ 前缀）──
    def put_images(self, tab_id, files, **kwargs):
        got = super().put_images(tab_id, files, **kwargs)
        try:
            self.mirror_images(got.get("images") or [])
        except Exception:                                    # noqa: BLE001
            traceback.print_exc()
        return got

    @staticmethod
    def _owner_of(doc: Dict[str, Any]) -> str:
        return str(doc.get("origin") or doc.get("machine")
                   or doc.get("server_id") or "").strip()

    @staticmethod
    def _bucket_image_key(tab: str, name: str) -> str:
        return "%s%s/%s" % (bucket.IMAGE_PREFIX, tab, name)

    def _image_row_key(self, doc: Dict[str, Any]) -> str:
        return self.bundles._doc_key(str(doc.get("tab") or ""),
                                     str(doc.get("name") or ""),
                                     str(doc.get("origin") or ""))

    def _mark_image(self, doc: Dict[str, Any], **updates) -> None:
        try:
            key = self._image_row_key(doc)
        except BundleError:
            return
        cur = self.storage.get(self.NS_IMAGE, key)
        if not cur:
            return
        cur.update(updates)
        self.storage.put(self.NS_IMAGE, key, cur)

    def _upload_bytes(self, doc: Dict[str, Any], data: bytes) -> bool:
        if not data or not bucket.configured():
            return False
        tab = str(doc.get("tab") or "")
        name = str(doc.get("name") or "")
        if not (IMG_TAB_RE.match(tab) and IMG_NAME_RE.match(name)):
            return False
        ext = os.path.splitext(name)[1].lower()
        ctype = IMG_CTYPES.get(ext, "application/octet-stream")
        key = self._bucket_image_key(tab, name)
        try:
            ok = bucket.put(key, data, ctype)
            if not ok:
                return False
            sha = hashlib.sha256(data).hexdigest()
            bucket.put_json(key + ".meta.json", {
                "tab": tab, "name": name, "size": len(data), "sha256": sha,
                "content_type": ctype,
                "uploaded_at": str(doc.get("uploaded_at") or _now())})
        except Exception:                                    # noqa: BLE001
            traceback.print_exc()
            return False
        self._mark_image(doc, bucket_sha=sha, backed_up_at=_now())
        return True

    def mirror_images(self, docs) -> int:
        if not bucket.configured() or not docs:
            return 0
        done = 0
        for doc in docs:
            tab = str(doc.get("tab") or "")
            name = str(doc.get("name") or "")
            try:
                data = self.bundles.image_data(tab, name,
                                               origin=self._owner_of(doc))
            except BundleError:
                data = None
            if data and self._upload_bytes(doc, data):
                done += 1
        return done

    def _write_image(self, tab: str, name: str, owner: str,
                     data: bytes) -> None:
        rel = _safe_rel(name)
        out = self.bundles._dir(tab, origin=owner)
        dest = os.path.join(out, rel)
        os.makedirs(os.path.dirname(dest) or out, exist_ok=True)
        tmp = dest + ".tmp.%d" % os.getpid()
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)

    def restore_images(self) -> Dict[str, Any]:
        """盘上缺图就从桶里补回；盘上有但没进桶的补传（容器重建场景）。"""
        stats = {"restored": 0, "backed_up": 0, "skipped": 0,
                 "missing": 0, "failed": 0}
        if not bucket.configured():
            return stats
        try:
            rows = self.bundles.images()
        except Exception:                                    # noqa: BLE001
            traceback.print_exc()
            return stats
        for doc in rows:
            tab = str(doc.get("tab") or "")
            name = str(doc.get("name") or "")
            owner = self._owner_of(doc)
            if not (IMG_TAB_RE.match(tab) and IMG_NAME_RE.match(name)):
                stats["skipped"] += 1
                continue
            try:
                full, err = self.bundles.file(tab, name, origin=owner)
            except BundleError:
                full, err = "", "bad path"
            if not err and full:
                sha = str(doc.get("sha256") or "")
                if str(doc.get("bucket_sha") or "") != sha:
                    data = self.bundles.image_data(tab, name, origin=owner)
                    stats["backed_up" if data and self._upload_bytes(doc, data)
                          else "skipped"] += 1
                else:
                    stats["skipped"] += 1
                continue
            try:
                data = bucket.get(self._bucket_image_key(tab, name))
            except Exception:                                # noqa: BLE001
                traceback.print_exc()
                stats["failed"] += 1
                continue
            if not data:
                stats["missing"] += 1
                continue
            sha = hashlib.sha256(data).hexdigest()
            want = str(doc.get("sha256") or "")
            if want and sha != want:
                stats["failed"] += 1
                continue
            try:
                self._write_image(tab, name, owner, data)
            except Exception:                                # noqa: BLE001
                traceback.print_exc()
                stats["failed"] += 1
                continue
            self._mark_image(doc, bucket_sha=sha)
            stats["restored"] += 1
        print("[stock-center] 图片恢复：%s" % stats, flush=True)
        return stats

    def start_image_restore(self) -> None:
        if self._image_restore_started or not bucket.configured():
            return
        self._image_restore_started = True
        threading.Thread(target=self.restore_images,
                         name="stock-image-restore", daemon=True).start()

    # ── 页面：DB 里的自包含 HTML，直接按名出 ──
    def _page_row(self, name: str) -> Optional[Dict[str, Any]]:
        rows = self.storage.query(
            "SELECT name,data,size,sha256,updated_at,data_date"
            " FROM stock_pages WHERE name=?", (name,))
        return rows[0] if rows else None

    def page_response(self, name: str):
        row = self._page_row(name)
        if not row:
            return None
        data = row.get("data")
        if isinstance(data, memoryview):
            data = bytes(data)
        elif not isinstance(data, (bytes, bytearray)):
            data = bytes(data or b"")
        cache = ("no-cache" if name in ("index.html", "main.html",
                                        "etf_fund_watch.json")
                 else "public, max-age=3600")
        headers = {"Cache-Control": cache,
                   "ETag": '"%s"' % str(row.get("sha256") or "")}
        if name.endswith(".json"):
            return Response(content=bytes(data), media_type="application/json",
                            headers=headers)
        return HTMLResponse(content=bytes(data), headers=headers)

    def save_page(self, name: str, data: bytes, *,
                  data_date: str = "") -> Dict[str, Any]:
        if not PAGE_RE.match(name):
            raise ApiError(400, "bad_request",
                           "页面名只收 main.html、index.html、YYYY-MM-DD.html"
                           " 或 etf_fund_watch.json")
        if not data:
            raise ApiError(400, "bad_request", "页面内容为空")
        if len(data) > MAX_PAGE_BYTES:
            raise ApiError(413, "payload_too_large",
                           "页面超过 %d MB" % (MAX_PAGE_BYTES // 1024 // 1024))
        sha = hashlib.sha256(data).hexdigest()
        if not data_date and name.endswith(".html") and DATE_RE.match(name[:-5]):
            data_date = name[:-5]
        self.storage.execute(
            "INSERT OR REPLACE INTO stock_pages"
            "(name,data,size,sha256,updated_at,data_date) VALUES(?,?,?,?,?,?)",
            (name, data, len(data), sha, _now(), data_date or ""))
        pruned = self._prune_pages(page_keep())
        return {"name": name, "size": len(data), "sha256": sha,
                "pruned": pruned, "pages": len(self._page_stats())}

    def _prune_pages(self, keep: int) -> int:
        if keep <= 0:
            return 0
        rows = self.storage.query(
            "SELECT name FROM stock_pages ORDER BY name DESC")
        dated = [r["name"] for r in rows
                 if str(r.get("name") or "").endswith(".html")
                 and DATE_RE.match(str(r.get("name") or "")[:-5])]
        doomed = dated[keep:]
        for name in doomed:
            self.storage.execute("DELETE FROM stock_pages WHERE name=?", (name,))
        return len(doomed)

    # ── 鉴权：mount 的路由自己查（create_app 只覆盖 /api/v1 标准口）──
    def _require(self, headers: Dict[str, str], *, admin: bool = False) -> None:
        provided = extract_token(headers or {})
        if admin:
            want = str(self.token or "")
            if not want:
                raise ApiError(503, "unavailable", "未配置管理 token")
            if not provided or not hmac.compare_digest(provided, want):
                raise ApiError(401, "unauthorized", "token 不正确")
            return
        allowed = [s for s in (self.ingest_token, self.token) if s]
        if not allowed:
            return
        if not provided or not any(hmac.compare_digest(provided, s)
                                   for s in allowed):
            raise ApiError(401, "unauthorized", "token 不正确")

    @staticmethod
    async def _json_body(req, limit: int) -> Any:
        raw = await req.body()
        if len(raw) > limit:
            raise ApiError(413, "payload_too_large",
                           "请求体超过 %d MB" % (limit // 1024 // 1024))
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise ApiError(400, "bad_request", "请求体不是合法 JSON")

    # ── 历史/项目路由 ──
    def mount_routes(self, app) -> None:
        center = self

        def main_page():
            # 主看板存成 main.html；首次上线前还没推主站时退回旧日更页，避免空白。
            return (center.page_response("main.html")
                    or center.page_response("index.html")
                    or HTMLResponse(center.render()))

        @app.get("/", include_in_schema=False)
        def page_index():
            return main_page()

        @app.get("/index.html", include_in_schema=False)
        def page_index_html():
            return main_page()

        @app.get("/main.html", include_in_schema=False)
        def page_main_html():
            return main_page()

        @app.get("/daily", include_in_schema=False)
        def page_daily_redirect():
            # 带斜杠才能让页面里的相对日期链接解析到 /daily/YYYY-MM-DD.html。
            return RedirectResponse(url="/daily/", status_code=307)

        @app.get("/daily/", include_in_schema=False)
        @app.get("/daily/index.html", include_in_schema=False)
        def page_daily_index():
            got = center.page_response("index.html")
            if got is None:
                raise ApiError(404, "not_found", "日更页面不存在")
            return got

        @app.get("/daily/{name}.html", include_in_schema=False)
        def page_daily_dated(name: str):
            if not DATE_RE.match(name):
                raise ApiError(404, "not_found", "页面不存在")
            got = center.page_response(name + ".html")
            if got is None:
                raise ApiError(404, "not_found", "页面不存在：%s" % name)
            return got

        @app.get("/etf_fund_watch.json", include_in_schema=False)
        def page_etf_watch():
            got = center.page_response("etf_fund_watch.json")
            if got is None:
                raise ApiError(404, "not_found", "ETF 资金数据不存在")
            return got

        @app.get("/{name}.html", include_in_schema=False)
        def page_dated(name: str):
            if not DATE_RE.match(name):
                raise ApiError(404, "not_found", "页面不存在")
            got = center.page_response(name + ".html")
            if got is None:
                raise ApiError(404, "not_found", "页面不存在：%s" % name)
            return got

        @app.get("/api/v1/pages", include_in_schema=False)
        def pages_list():
            return {"ok": True, "count": len(center._page_stats()),
                    "pages": center._page_stats(),
                    "retention": page_keep()}

        @app.get("/api/v1/pages/{name}", include_in_schema=False)
        def pages_get(name: str):
            got = center.page_response(name)
            if got is None:
                raise ApiError(404, "not_found", "页面不存在：%s" % name)
            return got

        @app.post("/api/v1/pages", include_in_schema=False)
        async def pages_push(req: Request):
            headers = {str(k).lower(): str(v) for k, v in req.headers.items()}
            center._require(headers, admin=True)
            payload = await center._json_body(req, MAX_PAGE_BYTES + 65536)
            if not isinstance(payload, dict):
                raise ApiError(400, "bad_request", "请求体必须是 JSON 对象")
            name = str(payload.get("name") or "").strip()
            raw_b64 = str(payload.get("html_b64") or "")
            if raw_b64:
                try:
                    data = base64.b64decode(raw_b64 + "=" * (-len(raw_b64) % 4))
                except (ValueError, TypeError):
                    raise ApiError(400, "bad_request", "html_b64 不是合法 base64")
            else:
                data = str(payload.get("html") or "").encode("utf-8")
            want = str(payload.get("sha256") or "")
            actual = hashlib.sha256(data).hexdigest()
            if want and want != actual:
                raise ApiError(409, "conflict", "sha256 与内容不一致")
            got = center.save_page(name, data,
                                   data_date=str(payload.get("data_date") or ""))
            got["ok"] = True
            return got

        @app.delete("/api/v1/pages/{name}", include_in_schema=False)
        def pages_delete(req: Request, name: str):
            headers = {str(k).lower(): str(v) for k, v in req.headers.items()}
            center._require(headers, admin=True)
            if not PAGE_RE.match(name):
                raise ApiError(400, "bad_request", "页面名不合法")
            n = center.storage.execute(
                "DELETE FROM stock_pages WHERE name=?", (name,))
            return {"ok": True, "deleted": bool(n), "name": name}

        @app.get("/v1/queue", include_in_schema=False)
        def queue_info():
            return {"ok": True, "queue_file": center.queue_file(),
                    "pending": len(center._queue_read())}

        @app.get("/v1/drain", include_in_schema=False)
        def queue_drain(req: Request, clear: int = 1):
            headers = {str(k).lower(): str(v) for k, v in req.headers.items()}
            center._require(headers)
            # 服务自己先试着补写；仍失败的行才交给老 pull.py 兜底带走。
            # 旧客户端只看 ok/count/items，语义不变。
            try:
                center._drain_queue()
            except Exception:                                # noqa: BLE001
                traceback.print_exc()
            entries = center._queue_read()
            items = [e["payload"] if isinstance(e, dict)
                     and isinstance(e.get("payload"), dict) else e
                     for e in entries]
            if clear and entries:
                center._queue_write([])
            return {"ok": True, "count": len(items), "items": items}

        # 图片上传：原始字节或 JSON（data_b64 / images[]）
        @app.post("/api/v1/images/{tab}", include_in_schema=False)
        @app.post("/v1/images/{tab}", include_in_schema=False)
        async def image_post(tab: str, req: Request):
            headers = {str(k).lower(): str(v) for k, v in req.headers.items()}
            center._require(headers)
            if not IMG_TAB_RE.match(tab):
                raise ApiError(400, "bad_request", "tab 非法")
            raw = await req.body()
            if not raw:
                raise ApiError(400, "bad_request", "请求体为空")
            if len(raw) > MAX_IMAGE_BYTES:
                raise ApiError(413, "payload_too_large", "图片超过 16MB")
            ctype = (req.headers.get("content-type") or "").split(";")[0] \
                .strip().lower()
            files: List[Tuple[str, bytes]] = []
            if ctype in ("application/json", "text/json") or raw[:1] == b"{":
                try:
                    payload = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    raise ApiError(400, "bad_request", "JSON 解析失败")
                if not isinstance(payload, dict):
                    raise ApiError(400, "bad_request", "JSON 必须是对象")
                query_name = str(req.query_params.get("name") or "")
                items = payload.get("images")
                if items is None:
                    items = [payload]
                if not isinstance(items, list):
                    raise ApiError(400, "bad_request",
                                   "JSON 需要 images: [{name,data_b64}]")
                for item in items:
                    if not isinstance(item, dict):
                        raise ApiError(400, "bad_request", "images 每项都要是对象")
                    name = str(item.get("name") or payload.get("name")
                               or query_name or "")
                    val = str(item.get("data_b64") or item.get("data")
                              or item.get("b64") or "")
                    if val.startswith("data:") and "," in val:
                        val = val.split(",", 1)[1]
                    try:
                        data = base64.b64decode(
                            val + "=" * (-len(val) % 4), validate=True)
                    except (ValueError, TypeError):
                        raise ApiError(400, "bad_request",
                                       "图片 %s 的 base64 解不开" % name)
                    files.append((name, data))
                query_name = ""
            else:
                query_name = str(req.query_params.get("name") or "")
                files = [(query_name, raw)]

            saved: List[Dict[str, Any]] = []
            for name, data in files:
                saved.append(center._save_image(tab, name, data,
                                                machine=_machine_of(
                                                    headers, center.machine)))
            if len(saved) == 1:
                return saved[0]
            return {"ok": True, "tab": tab, "count": len(saved),
                    "images": saved}

        @app.get("/api/v1/images/{tab}/{name}", include_in_schema=False)
        def image_get(tab: str, name: str):
            if not (IMG_TAB_RE.match(tab) and IMG_NAME_RE.match(name)):
                raise ApiError(400, "bad_request", "tab / name 非法")
            data, ctype, sha = center._read_image(tab, name)
            if data is None:
                raise ApiError(404, "not_found", "图片不存在")
            return Response(content=data, media_type=ctype, headers={
                "Cache-Control": "public, max-age=86400",
                "ETag": '"%s"' % sha,
            })

        @app.delete("/api/v1/images/{tab}/{name}", include_in_schema=False)
        def image_delete(req: Request, tab: str, name: str):
            headers = {str(k).lower(): str(v) for k, v in req.headers.items()}
            center._require(headers, admin=True)
            if not (IMG_TAB_RE.match(tab) and IMG_NAME_RE.match(name)):
                raise ApiError(400, "bad_request", "tab / name 非法")
            doc = next((d for d in center.images(tab)
                        if str(d.get("name") or "") == name), None)
            deleted = False
            if doc:
                deleted = center.delete_image(tab, name,
                                              machine=center._owner_of(doc))
            try:
                bucket.delete(center._bucket_image_key(tab, name))
                bucket.delete(center._bucket_image_key(tab, name) + ".meta.json")
            except Exception:                                # noqa: BLE001
                traceback.print_exc()
            return {"ok": True, "deleted": bool(deleted),
                    "name": "%s/%s" % (tab, name)}

        @app.get("/v1/images/list", include_in_schema=False)
        @app.get("/v1/images/drain", include_in_schema=False)
        def images_list(req: Request, tab: str = ""):
            headers = {str(k).lower(): str(v) for k, v in req.headers.items()}
            center._require(headers, admin=True)
            items = center._image_items(tab)
            return {"ok": True, "count": len(items), "items": items}

        @app.get("/upload", include_in_schema=False)
        def upload_page():
            return HTMLResponse(UPLOAD_HTML)

    def _image_items(self, tab: str = "") -> List[Dict[str, Any]]:
        out = []
        for doc in self.images(tab):
            t = str(doc.get("tab") or "")
            n = str(doc.get("name") or "")
            if not (IMG_TAB_RE.match(t) and IMG_NAME_RE.match(n)):
                continue
            ext = os.path.splitext(n)[1].lower()
            out.append({
                "tab": t, "name": n, "size": int(doc.get("size") or 0),
                "sha256": str(doc.get("sha256") or ""),
                "content_type": IMG_CTYPES.get(
                    ext, "application/octet-stream"),
                "uploaded_at": str(doc.get("uploaded_at") or ""),
                "url": "/api/v1/images/%s/%s" % (t, n),
            })
        out.sort(key=lambda x: (x["tab"], x["name"]))
        return out

    def _save_image(self, tab: str, name: str, data: bytes,
                    *, machine: str) -> Dict[str, Any]:
        if not data:
            raise ApiError(400, "bad_request", "图片为空")
        if len(data) > MAX_IMAGE_BYTES:
            raise ApiError(413, "payload_too_large", "图片超过 16MB")
        sniffed = _sniff_image_ext(data)
        if not sniffed:
            raise ApiError(400, "bad_request",
                           "内容不是支持的图片格式（png/jpg/webp/svg/gif）")
        if not name:
            name = "upload-%s%s" % (time.strftime("%Y%m%d%H%M%S"), sniffed)
        if not IMG_NAME_RE.match(name):
            raise ApiError(400, "bad_request", "图片名不合法")
        ext = os.path.splitext(name)[1].lower()
        if ext not in IMG_EXTS:
            raise ApiError(400, "bad_request", "不支持的扩展名：%s" % ext)
        if ext in (".jpg", ".jpeg"):
            if sniffed != ".jpg":
                raise ApiError(400, "bad_request", "扩展名与内容不一致")
        elif ext != sniffed:
            raise ApiError(400, "bad_request", "扩展名与内容不一致")
        got = self.put_images(tab, [(name, data)], title="", machine=machine)
        doc = next((d for d in got.get("images") or []
                    if str(d.get("name") or "") == name), {})
        sha = str(doc.get("sha256") or hashlib.sha256(data).hexdigest())
        return {"ok": True, "tab": tab, "name": name, "size": len(data),
                "sha256": sha,
                "url": "/api/v1/images/%s/%s" % (tab, name),
                "stored": "bucket" if bucket.configured() else "local"}

    def _find_image_doc(self, tab: str, name: str) -> Optional[Dict[str, Any]]:
        for doc in self.images(tab):
            if str(doc.get("name") or "") == name:
                return doc
        return None

    def _read_image(self, tab: str, name: str):
        doc = self._find_image_doc(tab, name)
        owner = self._owner_of(doc) if doc else ""
        data = None
        try:
            data = self.bundles.image_data(tab, name, origin=owner)
        except BundleError:
            data = None
        if data is None:
            try:
                data = bucket.get(self._bucket_image_key(tab, name))
            except Exception:                                # noqa: BLE001
                traceback.print_exc()
                data = None
        if data is None:
            return None, "application/octet-stream", ""
        if doc:
            want = str(doc.get("sha256") or "")
            sha = hashlib.sha256(data).hexdigest()
            if want and sha != want:
                return None, "application/octet-stream", ""
            if not os.path.exists(os.path.join(
                    self.bundles._dir(tab, origin=owner), _safe_rel(name))):
                try:
                    self._write_image(tab, name, owner, data)
                except Exception:                            # noqa: BLE001
                    traceback.print_exc()
        else:
            sha = hashlib.sha256(data).hexdigest()
        ext = os.path.splitext(name)[1].lower()
        return data, IMG_CTYPES.get(ext, "application/octet-stream"), sha


UPLOAD_HTML = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>看板图片上传 · stock-dashboard</title>
<style>
body{font:15px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif;max-width:760px;margin:40px auto;padding:0 16px;color:#1a1a1a}
input,button{font:inherit;padding:8px;margin:4px 0}
code{background:#f3f3f3;padding:1px 4px;border-radius:4px}
#out img{max-width:100%;border:1px solid #ddd;margin-top:12px}
</style></head><body>
<h2>看板图片上传</h2>
<p>接口：<code>POST /api/v1/images/&lt;tab&gt;?name=xxx.png</code>，请求头 <code>X-Dashboard-Token</code>。支持 png/jpg/webp/svg/gif，单张 ≤16MB。</p>
<label>Token <input id="tok" type="password" placeholder="X-Dashboard-Token"></label><br>
<label>分类 tab <input id="tab" value="uploads"></label><br>
<input id="file" type="file" accept="image/*"><br>
<button id="go">上传</button>
<div id="out"></div>
<script>
document.getElementById('go').onclick = async () => {
  const f = document.getElementById('file').files[0];
  const out = document.getElementById('out');
  if (!f) { out.textContent = '先选一张图'; return; }
  const tok = document.getElementById('tok').value.trim();
  const tab = document.getElementById('tab').value.trim() || 'uploads';
  out.textContent = '上传中…';
  try {
    const r = await fetch('/api/v1/images/' + encodeURIComponent(tab) + '?name=' + encodeURIComponent(f.name), {
      method: 'POST', headers: {'X-Dashboard-Token': tok}, body: f
    });
    const j = await r.json();
    if (!r.ok) { out.textContent = '失败：' + JSON.stringify(j); return; }
    out.textContent = '';
    const p = document.createElement('p');
    p.textContent = '上传成功，URL：' + location.origin + j.url;
    const a = document.createElement('a');
    a.href = j.url; a.target = '_blank'; a.textContent = '打开图片';
    const img = document.createElement('img'); img.src = j.url;
    out.append(p, a, document.createElement('br'), img);
  } catch (e) { out.textContent = '出错：' + e; }
};
</script></body></html>"""


__all__ = ["StockCenter", "SCHEMA_SQL", "daily_limit", "page_keep", "UPLOAD_HTML"]
