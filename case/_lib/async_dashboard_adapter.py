#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""stock-dashboard → Async Dashboard 子类适配。

它把 stock-dashboard 已有的「板块（sections）」和「任务产出（case/<key>/out）」
翻译成 Async Dashboard 的「标签 + 窗口」：

    板块        → 标签（tab）
    任务报告    → 网页包（put_bundle，随 sync 推到主 Server，别台也能打开）；
                  旧框架没有 put_bundle 时退回 iframe（/files/<key>/out/report.html）
    任务产图    → 图片窗口：新框架存进 bundle（/files/bundles/<tab>/<key>/<图>），
                  sync 时自动推到主 Server；旧框架退回 /files/<key>/out/<图>
    没有产出    → 空标签 → 框架自动展示范本样

用法
────
    # 起一个只读看板（默认 8790，和现有 8767 控制台互不冲突）
    python3 case/_lib/async_dashboard_adapter.py serve --port 8790

    # 渲染成静态页
    python3 case/_lib/async_dashboard_adapter.py render -o dash.html

    # 把本机数据同步到主 Server
    python3 case/_lib/async_dashboard_adapter.py sync \
        --upstream http://main:8790 --token ***

    # 落库后转发（publish.py 会调 forward_after_publish）
    python3 case/_lib/async_dashboard_adapter.py publish --file out/latest.json --task mine

配置（环境变量，均有默认值）
────────────────────────────
    ASYNC_DASHBOARD_DIR      框架仓库目录（默认找同级 ../async-dashboard）
    ASYNC_DASHBOARD_STATE    存储规格：file:<path> | sqlite:<path> | memory
                             （默认 sqlite:<root>/dashboard/state.db）
    ASYNC_DASHBOARD_URL      主 Server 写接口（设置后优先走网络）
    ASYNC_DASHBOARD_TOKEN    写接口 token（也可写本地 config 的 dashboard_token）
    ASYNC_DASHBOARD_CONF     本地配置 JSON 路径（默认读 config/async_dashboard.local.json、config/ingest.json）
    ASYNC_DASHBOARD_SERVER   本机节点名（默认主机名；主 Server 用 main）
    ASYNC_DASHBOARD_ROLE     main | distributed（默认 distributed）
"""
from __future__ import annotations

import argparse
import glob
import html as _htmlmod
import json
import os
import re
import socket
import sys
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
CASE_DIR = os.path.dirname(HERE)
ROOT = os.path.dirname(CASE_DIR)

FRAMEWORK_ENV = "ASYNC_DASHBOARD_DIR"
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".svg")
CARD_NAMES = ("card.json", "feishu_card.json", "card_payload.json")


def _load_framework():
    """优先按 AnchorStructor 成员直接 import；没装才退回同级目录。"""
    try:
        import async_dashboard
        return async_dashboard
    except ImportError:
        pass
    cands = [os.environ.get(FRAMEWORK_ENV, ""),
             os.path.join(ROOT, "async-dashboard"),
             os.path.join(os.path.dirname(ROOT), "async-dashboard"),
             "/srv/async-dashboard"]
    for cand in cands:
        if cand and os.path.isdir(os.path.join(cand, "async_dashboard")):
            if cand not in sys.path:
                sys.path.insert(0, cand)
            break
    import async_dashboard                                     # noqa: F401
    return async_dashboard


_CENTER_KEYS = {"ASYNC_DASHBOARD_URL": "url", "ASYNC_DASHBOARD_CENTER": "url",
                "ASYNC_DASHBOARD_TOKEN": "token",
                "ASYNC_DASHBOARD_CENTER_TOKEN": "token",
                "ASYNC_DASHBOARD_PASSWORD": "password"}


def _center() -> Dict[str, str]:
    """仓外 secrets.json 的 center 段（与飞书凭据同一份；值不进仓库）。"""
    if HERE not in sys.path:                 # 单跑适配层时也能 import 同目录的 app_secrets
        sys.path.insert(0, HERE)
    try:
        import app_secrets
        sec = app_secrets.section("center")
        return {str(k): str(v).strip() for k, v in sec.items()
                if isinstance(v, (str, int, float)) and str(v).strip()}
    except Exception:                                          # noqa: BLE001
        return {}


def _say(msg: str) -> None:
    """收集端日志：写 stderr（node 的日志里能看到），不打断收集。"""
    try:
        sys.stderr.write("%s [stock] %s\n" % (
            __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:                                             # noqa: BLE001
        pass


def _center_show_err() -> bool:
    """要不要把「中心不可达」当卡片推上去。默认不推（隐藏），排查时开。"""
    v = (_cfg("STOCK_SHOW_CENTER_ERR") or "").strip().lower()
    return v in ("1", "true", "yes", "on")


def _cfg(name: str, default: str = "") -> str:
    """环境变量 > secrets.center 段 > 默认值。"""
    v = os.environ.get(name)
    if v:
        return v
    key = _CENTER_KEYS.get(name)
    if key:
        v = _center().get(key, "")
        if v:
            return v
    return default


def _read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _dash_conf() -> Dict[str, Any]:
    """本地配置：先 ASYNC_DASHBOARD_CONF，再 config/ 下两份本地 JSON（都不入库）。"""
    cands = [os.environ.get("ASYNC_DASHBOARD_CONF", ""),
             os.path.join(ROOT, "config", "async_dashboard.local.json"),
             os.path.join(ROOT, "config", "ingest.json")]
    merged: Dict[str, Any] = {}
    for path in cands:
        got = _read_json(path, {}) if path else {}
        if isinstance(got, dict):
            for k, v in got.items():
                merged.setdefault(k, v)
    return merged


def _dash_token() -> str:
    """写接口 token：环境变量优先，其次本地配置的 dashboard_token。"""
    return _cfg("ASYNC_DASHBOARD_TOKEN") or str(_dash_conf().get("dashboard_token") or "")


# ── 存储：默认落 SQLite 库，不再用 JSON 快照 ───────────────────────────────
# 框架的 ``FileBackend`` 注释写得很直白：「数据量大（几万条事实）时不要用它」。
# 它每次 put 都把**整份快照**重写一遍（precious 那边已经 5MB、revision 三万多次），
# 再叠一把跨进程文件锁，窗口一多就变成「写一次等一次」。框架给的替代是
# ``backends.sqlite.SqliteBackend``，docstring 里点名的用例就是 stock-dashboard
# 的落库转发，所以这里把默认存储从 ``state.json`` 换成 ``state.db``。
DB_NAME = "state.db"


def _default_db_path() -> str:
    return os.path.join(ROOT, "dashboard", DB_NAME)


def _state_spec() -> str:
    """存储规格：显式配置优先；默认 sqlite 库。"""
    spec = (_cfg("ASYNC_DASHBOARD_STATE") or "").strip()
    if spec:
        return spec
    return "sqlite:%s" % _default_db_path()


def _spec_db_path(spec: str) -> str:
    """从规格里取出 sqlite 库路径；不是 sqlite 规格就返回空串。"""
    s = str(spec or "").strip()
    low = s.lower()
    if low.startswith("sqlite:"):
        return os.path.expanduser(s.split(":", 1)[1].strip())
    if low.endswith(".db") or low.endswith(".sqlite") or low.endswith(".sqlite3"):
        return os.path.expanduser(s)
    return ""


def _legacy_json_of(db_path: str) -> str:
    """同名老快照：state.db → state.json（没有就返回空串）。"""
    base = os.path.splitext(db_path)[0]
    for cand in ("%s.json" % base,):
        if os.path.isfile(cand):
            return cand
    return ""


def migrate_json_to_sqlite(json_path: str, db_path: str, *,
                           force: bool = False) -> Dict[str, Any]:
    """一次性把 ``FileBackend`` 的 JSON 快照搬进 ``SqliteBackend``。

    幂等：目标库已有数据且没给 ``force`` 就直接跳过，不会把线上库冲掉。
    **不删原文件**：迁移成功后在快照旁边留一个 ``<json>.migrated`` 标记，
    回滚时把 ``ASYNC_DASHBOARD_STATE`` 指回 ``file:<json>`` 即可。
    """
    got = _read_json(json_path, None)
    if not isinstance(got, dict):
        return {"ok": False, "error": "读不出快照：%s" % json_path}
    data = got.get("data")
    if not isinstance(data, dict):
        return {"ok": False, "error": "快照里没有 data：%s" % json_path}
    _load_framework()
    from async_dashboard.backends.sqlite import SqliteBackend
    be = SqliteBackend(db_path)
    existing = {}
    for ns in ("labels", "panels", "facts", "bundles", "images",
               "servers", "meta", "tombstones", "pull_pending"):
        existing[ns] = len(be.list(ns))
    if sum(existing.values()) and not force:
        return {"ok": True, "skipped": "target not empty", "db": db_path,
                "existing": {k: v for k, v in existing.items() if v}}
    written: Dict[str, int] = {}
    for ns, bucket in sorted(data.items()):
        if not isinstance(bucket, dict):
            continue
        n = 0
        for key, doc in bucket.items():
            if not isinstance(doc, dict):
                continue
            be.put(str(ns), str(key), doc)
            n += 1
        if n:
            written[str(ns)] = n
    marker = json_path + ".migrated"
    try:
        with open(marker, "w", encoding="utf-8") as f:
            json.dump({"from": json_path, "to": db_path, "at": int(time.time()),
                       "written": written}, f, ensure_ascii=False)
    except OSError:
        marker = ""
    return {"ok": True, "db": db_path, "from": json_path, "written": written,
            "total": sum(written.values()), "revision": be.revision(),
            "marker": marker}


def ensure_storage(spec: str = "") -> str:
    """确认存储可用，返回最终规格。

    sqlite 规格 + 库还不存在 + 旁边躺着老快照 → 先把老数据迁进来再返回。
    迁移失败不阻断：照常返回 sqlite 规格（库是空的，页面会显示「还没有产出」，
    比整块报错好排查）。
    """
    spec = (spec or "").strip() or _state_spec()
    db = _spec_db_path(spec)
    if not db or os.path.isfile(db):
        return spec
    legacy = _legacy_json_of(db)
    if not legacy:
        return spec
    res = migrate_json_to_sqlite(legacy, db)
    _say("[storage] %s → %s：%s" % (
        legacy, db,
        res.get("written") if res.get("ok") else res.get("error") or res.get("skipped")))
    return spec


def _data_date_of(task: Dict[str, Any]) -> str:
    """任务的数据日期：task.json 显式给了就用，否则留空（面板上不硬编）。"""
    for k in ("data_date", "date", "obs_date"):
        v = str(task.get(k) or "").strip()
        if v:
            return v
    return ""


_DATE_IN_TEXT_RE = re.compile(r"(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})")
_DATE_ISO_RE = re.compile(r"^(20\d{2})[-_]?(\d{2})[-_]?(\d{2})")


def _norm_day(raw: Any) -> str:
    """把 20261203 / 2026-12-03 / 2026_12_03 归一成 ``YYYY-MM-DD``。"""
    m = _DATE_ISO_RE.match(str(raw or "").strip())
    if not m:
        return ""
    try:
        return datetime(int(m.group(1)), int(m.group(2)),
                        int(m.group(3))).strftime("%Y-%m-%d")
    except ValueError:
        return ""


def _file_day(path: str) -> str:
    """产出属于哪天的数据：文件名里的日期优先，否则用文件修改时间。"""
    name = os.path.basename(str(path or ""))
    m = _DATE_IN_TEXT_RE.search(name)
    if m:
        got = _norm_day("-".join(m.groups()))
        if got:
            return got
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d")
    except (OSError, ValueError, OverflowError):
        return ""


def _data_time(path: str) -> str:
    """数据产生时间（文件最后修改时间）；同步后看板按它显示「数据时间」。"""
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).strftime("%Y-%m-%d %H:%M")
    except (OSError, ValueError, OverflowError):
        return ""


def _output_day(path: str, task: Dict[str, Any]) -> str:
    """报告的数据日期：task.json 显式日期 > 文件名日期 > 文件修改时间。"""
    return (_norm_day(_data_date_of(task))
            or _file_day(path)
            or datetime.now().strftime("%Y-%m-%d"))


def sections(root: str = "") -> List[Dict[str, Any]]:
    got = _read_json(os.path.join(root or ROOT, "sections.json"), {}) or {}
    secs = got.get("sections") if isinstance(got, dict) else got
    return [s for s in (secs or []) if isinstance(s, dict)]


def tasks(root: str = "") -> List[Dict[str, Any]]:
    """与 scheduler/publish 同口径：case/ + CASE_EXTRA_DIRS。"""
    root = root or ROOT
    out: List[Dict[str, Any]] = []
    seen = set()
    dirs = [os.path.join(root, "case")]
    dirs += [p for p in _cfg("CASE_EXTRA_DIRS").split(":") if p.strip()]
    for base in dirs:
        for path in sorted(glob.glob(os.path.join(base, "*", "task.json"))):
            d = _read_json(path, None)
            if not isinstance(d, dict):
                continue
            key = d.get("key")
            if not key or key in seen:
                continue
            seen.add(key)
            d["_dir"] = os.path.dirname(path)
            out.append(d)
    return out


#: 报告源文件（report.html / report.md）入库后保留几天，超期自动删。
#: 报告本身走「文件 → 打包进看板库」，文件留着只是方便本地复查；不清会一直堆。
REPORT_KEEP_DAYS = 7.0
_REPORT_NAMES = ("report.html", "report.htm", "report.md", "card.md", "summary.md")


def _sweep_old_reports(task_dir: str, days: float = REPORT_KEEP_DAYS) -> int:
    """删掉 over 保留期 的报告源文件（只认 out/ 下那几个固定名字）。"""
    if not task_dir or days <= 0:
        return 0
    out_dir = os.path.join(task_dir, "out")
    if not os.path.isdir(out_dir):
        return 0
    cutoff = time.time() - days * 86400
    removed = 0
    for name in _REPORT_NAMES:
        fp = os.path.join(out_dir, name)
        try:
            if os.path.isfile(fp) and os.path.getmtime(fp) < cutoff:
                os.remove(fp)
                removed += 1
                _say("报告文件超期删除 %s" % fp)
        except OSError:
            continue
    return removed


def _latest_html(task_dir: str, key: str) -> str:
    cands = [os.path.join(task_dir, "out", "%s.html" % key),
             os.path.join(task_dir, "out", "report.html")]
    cands += glob.glob(os.path.join(task_dir, "out", "*.html"))
    got = [p for p in cands if os.path.isfile(p)]
    got.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return got[0] if got else ""


def _latest_images(task_dir: str, limit: int = 4) -> List[str]:
    got: List[str] = []
    for ext in ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.svg"):
        got += glob.glob(os.path.join(task_dir, "out", "**", ext), recursive=True)
    got = [p for p in got if os.path.isfile(p)]
    got.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return got[:limit]


CENTER_DEFAULT = "https://stock-dashboard.coze.site"
FREQ_LABEL = {"daily": "日更", "intraday": "分钟级"}

# ── 看板板块统一归并（与 precious-task 同一套口径）──
# 主看板按「类型优先」渲染：顶层是资产类型，机器降为类型里的来源车道。
# 标签仍按 8 个规范类型拆分（地产/股票/债券/宏观/流动性/因子/期货/其他），
# 单看某台机器的页面时也能直接找到对应板块；认不出来的值落「其他」，不丢窗口。
SECTION_TITLES = {
    "realestate": ("地产", 10),
    "stock": ("股票", 20),
    "bond": ("债券", 30),
    "macro": ("宏观", 40),
    "liquidity": ("流动性", 50),
    "factor": ("因子", 60),
    "futures": ("期货", 70),
    "misc": ("其他", 90),
}
_SECTION_ALIASES = {
    # 地产
    "realestate": "realestate", "house": "realestate", "housing": "realestate",
    "property": "realestate",
    # 股票
    "stock": "stock", "equity": "stock", "index": "stock", "sector": "stock",
    # 因子（因子排名 / 轮动 / 结构因子）
    "factor": "factor", "alpha": "factor",
    # 债券
    "bond": "bond", "credit": "bond", "rate": "bond", "macro_bond": "bond",
    # 宏观
    "macro": "macro", "fiscal": "macro",
    # 流动性
    "liquidity": "liquidity", "funding": "liquidity", "margin": "liquidity",
    # 期货
    "futures": "futures", "future": "futures", "commodity": "futures",
    "basis": "futures",
    # 其他
    "risk": "misc", "option": "misc", "health": "misc", "modules": "misc",
    "misc": "misc", "": "misc",
}


def canonical_section(key) -> str:
    """把一个 section 名收成 8 个规范类型之一；认不出来的归 ``misc``。"""
    return _SECTION_ALIASES.get(str(key or "").strip().lower(), "misc")


def _fetch_json(url: str, token: str = "", timeout: float = 3.0):
    """GET 一个 JSON；失败返回 (None, 原因)，绝不抛异常。"""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, method="GET")
    if token:
        req.add_header("X-Ingest-Token", token)
        req.add_header("X-Dashboard-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace")), ""
    except urllib.error.HTTPError as e:
        return None, "HTTP %s" % e.code
    except Exception as e:                                        # noqa: BLE001
        return None, str(e)[:120]


def center_stats(center: str = "", token: str = "", timeout: float = 3.0):
    """读中心的机器清单：新版框架 /api/v1/machines，旧中心退回 /v1/stats。

    Precious 侧（#254/#255 之后）已经按 ``/api/v1/machines`` 展示「哪台机器推了
    多少 tab/窗口」。stock 的新版主站上也取同一份；老部署只有 ``/v1/stats``
    （按 client 的配额计数），取不到 machines 就退回它，展示口径跟着数据结构走，
    不会因为换了接口整栏空白。
    """
    base = (center or _cfg("ASYNC_DASHBOARD_CENTER", CENTER_DEFAULT)).rstrip("/")
    if not base:
        return None, "未配置中心地址"
    tok = (token or _dash_token() or _cfg("ASYNC_DASHBOARD_CENTER_TOKEN")
           or _cfg("DASH_INGEST_TOKEN"))
    got, err = _fetch_json(base + "/api/v1/machines", tok, timeout)
    if isinstance(got, dict) and got.get("machines") is not None:
        return got, ""
    got, err2 = _fetch_json(base + "/v1/stats", tok, timeout)
    if not isinstance(got, dict):
        return None, err2 or err or "响应不是 JSON"
    return got, ""


def _esc(v) -> str:
    return (str(v if v is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def center_html(stats: Dict[str, Any], center: str = "") -> str:
    """中心栏：新版主站给 machines 清单，旧中心给 client 配额计数。"""
    machines = stats.get("machines")
    if machines is not None:
        tr = []
        for m in machines or []:
            tr.append("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                _esc(m.get("machine")), _esc(m.get("tabs")), _esc(m.get("panels")),
                _esc(m.get("last_seen") or "—")))
        if not tr:
            tr.append('<tr><td colspan="4">中心还没有收到任何机器的数据</td></tr>')
        return ('<div class="center"><p>中心 <code>%s</code> 已接入的机器：'
                '各机器把自己的任务页推上来后，这里就能看到。</p>'
                '<table><thead><tr><th>机器</th><th>标签</th><th>窗口</th>'
                '<th>最后写入</th></tr></thead><tbody>%s</tbody></table></div>'
                ) % (_esc(center), "".join(tr))
    clients = stats.get("clients") or []
    tr = []
    for c in clients:
        freq = str(c.get("freq") or "")
        ok, lim = c.get("ok_today"), c.get("limit")
        left = "不限次" if (freq == "intraday" or lim is None) else "%s/%s 次" % (ok, lim)
        tr.append("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            _esc(c.get("client")), FREQ_LABEL.get(freq, freq or "—"), _esc(left)))
    if not tr:
        tr.append('<tr><td colspan="3">中心今天还没有收到客户端数据</td></tr>')
    return ('<div class="center"><p>中心 <code>%s</code> 今日接收情况：'
            '日更每天最多成功 2 次（超了回 429，不影响本机任务）；'
            '分钟级不限次，只在这里看。</p>'
            '<table><thead><tr><th>客户端</th><th>频率</th><th>今日</th></tr></thead>'
            '<tbody>%s</tbody></table></div>') % (_esc(center), "".join(tr))


class StockDashboardMixin:
    """把「板块 + 任务产出」扫成标签与窗口。"""

    name = "stock-dashboard"

    def collect(self) -> None:
        """收集（**单飞**）：调度线程与周期收集线程都会调它（issue #41 / #39）。

        以前没有互斥：两个线程各自 register_label/register_panel/put_bundle，
        同名窗口互相覆盖、sync 并发推同一批包。这里用非阻塞锁，已有线程在收
        就直接返回，下个周期再收。
        """
        lock = getattr(self, "_collect_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._collect_lock = lock
        if not lock.acquire(blocking=False):
            return
        try:
            self.bootstrap_collect()
        finally:
            lock.release()

    def _drop_panel(self, tab: str, panel_id: str) -> None:
        """撤掉本地窗口，并把删除随 sync 传到主站（墓碑能力优先）。"""
        try:
            exists = self.storage.get(self.NS_PANEL,
                                      self.panel_key(tab, panel_id))
        except Exception:                                         # noqa: BLE001
            exists = None
        if not exists:
            return
        try:
            if (hasattr(self, "_delete_with_tombstone")
                    and self.delete_embed(tab, panel_id)):
                return
        except Exception:                                         # noqa: BLE001
            pass
        try:
            self.storage.delete(self.NS_PANEL, self.panel_key(tab, panel_id))
        except Exception:                                         # noqa: BLE001
            pass

    def _prune_old_panels(self, tab: str, key: str, keep_days: int = 30) -> None:
        """撤掉超过保留期的按日窗口（连同图片文件），别让库无限长。"""
        cutoff = (datetime.now() - timedelta(days=int(keep_days))).strftime("%Y-%m-%d")
        dated_re = re.compile(
            r"^%s__(?:img\d+|report)__(\d{4})(\d{2})(\d{2})$" % re.escape(key))
        try:
            panels = self.panels_of(tab, scope="all", include_expired=True)
        except Exception:                                         # noqa: BLE001
            return
        for panel in panels:
            pid = str(panel.get("id") or "")
            m = dated_re.match(pid)
            if not m:
                continue
            day = "%s-%s-%s" % m.groups()
            if day >= cutoff:
                continue
            meta = panel.get("meta") or {}
            image = str(meta.get("image") or "")
            if image:
                try:
                    self.delete_image(tab, image, machine=self.machine)
                    continue
                except Exception:                                 # noqa: BLE001
                    pass
            self._drop_panel(tab, pid)

    def _tab_id(self, base: str) -> str:
        """标签 id 加机器归属，避免多机同名标签互相覆盖（issue #41 / #22）。

        存储里标签是按**全局 id 覆盖写**：多台机器都注册 ``sec_stock`` 时，最后
        写的那台把标题与 meta 抢走。基类还没做 origin 维度，这里先在子类收口：
        名字没人占或占的就是本机 → 用原名（历史标签不搬家）；已被别的机器占了
        → 用 ``<base>@<machine>``，不抢人家的。
        """
        base = str(base or "")
        try:
            doc = self.storage.get(self.NS_LABEL, base) or {}
        except Exception:                                        # noqa: BLE001
            return base
        owner = str(doc.get("machine") or doc.get("server_id") or "")
        mine = str(getattr(self, "machine", "") or "")
        if owner and mine and owner != mine:
            return "%s@%s" % (base, mine)
        return base

    def bootstrap_collect(self) -> None:
        _load_framework()
        from async_dashboard import Label, Panel
        # 标签固定成 5 个规范板块：标题与顺序都写死，跟 sections.json 有几栏无关
        for ckey, (title, order) in SECTION_TITLES.items():
            self.register_label(Label(
                id=self._tab_id("sec_%s" % ckey), title=title, order=order,
                server_id="",           # 板块是全局定义；窗口才按机器过滤
                meta={"canonical": ckey}))
        for i, t in enumerate(tasks(getattr(self, "root", ROOT))):
            if t.get("enabled", True) is False:
                continue
            tab = self._tab_id("sec_%s" % canonical_section(t.get("section")))
            key = str(t.get("key"))
            title = t.get("title") or key
            report = _latest_html(t.get("_dir") or "", key)
            images = _latest_images(t.get("_dir") or "", 4)
            # 没有真正产出的任务（只有 status.json/auth.json 这类框架文件）不上标签：
            # 否则页面里全是点开空白的窗口，跟「同名日报只留最近的」是同一件事。
            if not report and not images:
                continue
            if report:
                # 报告一律 put_bundle 落库：sync 时连内容一起推到主 Server。
                # 不再退回 /files/<本机路径>——那条路只有本机能打开，别台机器和
                # 静态发布都是 404，等于「落库」只做了一半（issue #41）。
                try:
                    # 用 pack_webpage 而不是裸读字节：单 HTML 会把**同目录**的
                    # 图片/CSS 一起打进包，否则 report 里 <img src="chart.png">
                    # 这种相对引用在库里只有孤零零一个 index.html，别处打开就是破图。
                    from async_dashboard.webpage import pack_webpage
                    data, meta = pack_webpage(report)
                    day = _output_day(report, t)
                    opts = dict(
                        entry=meta.get("entry") or "index.html",
                        title=title,
                        # 窗口 id 带日期：同一任务每天各占一窗，日期下拉能回看
                        panel="%s__report__%s" % (key, day.replace("-", "")),
                        source="case/%s/out" % key,
                        data_date=day,
                        data_time=_data_time(report),
                        retention_days=30)
                    try:
                        self.put_bundle(tab, data, **opts)
                    except TypeError:                 # 老框架不认 data_time
                        opts.pop("data_time", None)
                        self.put_bundle(tab, data, **opts)
                except Exception as e:                        # noqa: BLE001
                    _say("[%s] report 落库失败：%s: %s"
                         % (key, type(e).__name__, str(e)[:160]))
            sources, images_meta, pushed = [], [], False
            if images and hasattr(self, "put_images"):
                # 先把图存进 bundle 根并登记，sync 时才会自动推到主 Server；
                # 旧框架没有 put_images 就退回 /files 本地路径，不改变原有行为。
                files = []
                for img in images:
                    day = _file_day(img) or datetime.now().strftime("%Y-%m-%d")
                    out_dir = os.path.join(t.get("_dir") or "", "out")
                    try:
                        rel = os.path.relpath(img, out_dir).replace(os.sep, "/")
                    except ValueError:
                        rel = os.path.basename(img)
                    # 按日目录：同名的日更图第二天不会覆盖昨天那张，日期下拉能回看。
                    name = "%s/%s/%s" % (key, day.replace("-", ""), rel)
                    try:
                        with open(img, "rb") as fh:
                            files.append((name, fh.read(), day))
                    except OSError:
                        continue
                if files:
                    try:
                        self.put_images(tab, [(n, b) for n, b, _ in files],
                                        title=title, register=False)
                        cutoff = (datetime.now() - timedelta(days=30)).strftime("%Y%m%d")
                        keep = {n for n, _, _ in files}
                        for doc in self.images(tab):
                            name = str(doc.get("name") or "")
                            if not name.startswith(key + "/") or name in keep:
                                continue
                            m = re.match(r"^%s/(\d{8})/" % re.escape(key), name)
                            if m and m.group(1) >= cutoff:
                                continue      # 最近 30 天的历史图留着给日期下拉
                            self.delete_image(tab, name)
                        sources = ["/files/bundles/%s/%s" % (tab, name)
                                   for name, _, _ in files]
                        images_meta = [(name, day) for name, _, day in files]
                        pushed = True
                    except Exception as e:                        # noqa: BLE001
                        _say("[%s] 图片落库失败：%s: %s"
                             % (key, type(e).__name__, str(e)[:160]))
                        sources = []
            if not pushed:
                # 不退回 /files：本机绝对路径在别台机器和静态发布上都是 404。
                # 与其挂一张打不开的图，不如这张图不出现（report 窗口还在）。
                sources = []
            for n, src in enumerate(sources, 1):
                stored, day = images_meta[n - 1]
                self.register_panel(Panel(
                    id="%s__img%d__%s" % (key, n, day.replace("-", "")),
                    label_id=tab,
                    title="%s · 图 %d" % (title, n), kind="image",
                    source=src, order=10 + i,
                    server_id=self.server_id,
                    meta={"task": key, "artifact": "image", "pushed": pushed,
                          "image": stored, "date": day}))
            # 老的无日期窗口位已被按日窗口接管，图片都推成功后再撤掉。
            if pushed:
                for n in range(1, 9):
                    self._drop_panel(tab, "%s__img%d" % (key, n))
            self._prune_old_panels(tab, key, 30)
            if not report and not images:
                # 留一个模板窗口，让页面显示「该任务还没产出」，而不是整块消失
                self.register_panel(Panel(
                    id="%s__pending" % key, label_id=tab, title=title,
                    kind="template", order=10 + i, server_id=self.server_id,
                    content="<div>任务 <b>{{task}}</b> 还没有 report/image 产出。</div>",
                    sample="<div>任务 <b>%s</b> 还没有 report/image 产出（模板样例）。</div>"
                           % key,
                    data={"task": key},
                    meta={"task": key, "artifact": "pending"}))
            # 库里的指标行：落库转发（publish → forward_after_publish）写进来的
            # 事实现成一张表，省得页面上只有 report 图、看不到数。没数据就不出窗口。
            try:
                facts = self.facts(domain=key, limit=400)
            except Exception:                                 # noqa: BLE001
                facts = []
            body = facts_panel_html(facts)
            if body:
                self.register_panel(Panel(
                    id="%s__facts" % key, label_id=tab,
                    title="%s · 数据" % title, kind="html", content=body,
                    order=10 + i + 50, server_id=self.server_id,
                    meta={"task": key, "artifact": "facts", "rows": len(facts)}))
            # 报告文件留一周左右（大佬 2026-12-20 定），超期自动清
            try:
                _sweep_old_reports(str(t.get("_dir") or ""))
            except Exception:                                 # noqa: BLE001
                pass
        self.collect_center()

    def collect_center(self) -> None:
        """把中心的机器清单搬成一页，本机页面也能看到同步情况。

        中心读不到时**不推「中心不可达」卡片**：网络抖一下就会在页面上留一张
        红字卡片，既没信息量又占版面（与 precious #254 同一口径）。默认把中心
        整栏撤掉——旧错误窗口与标签一起撤，框架有删除墓碑时连主站那份一起删；
        排查需要看错误时设 ``STOCK_SHOW_CENTER_ERR=1`` 恢复旧行为。
        """
        from async_dashboard import Label, Panel
        center = _cfg("ASYNC_DASHBOARD_CENTER", CENTER_DEFAULT).rstrip("/")
        stats, err = center_stats(center)
        if stats is None and not _center_show_err():
            self._hide_center(center, err)
            return
        self.register_label(Label(id="center", title="中心 · 接入机器", order=9991,
                                  server_id=""))
        if stats is None:
            self.register_panel(Panel(
                id="center__err", label_id="center", title="中心不可达",
                kind="template", order=1, server_id=self.server_id,
                content="<div>中心 <b>{{center}}</b> 读不到：{{err}}</div>",
                sample="<div>中心 <b>%s</b> 读不到（模板样例）。</div>" % center,
                data={"center": center, "err": err},
                meta={"artifact": "center"}))
            return
        # 中心恢复了：把上一轮可能残留的错误卡片撤掉（走墓碑，主站那份也消失），
        # 再挂机器清单。只删本地文档会让主站一直挂着旧卡片。
        self._clear_center_err()
        self.register_panel(Panel(
            id="center__stats", label_id="center", title="机器清单",
            kind="html", content=center_html(stats, center), order=1,
            server_id=self.server_id, meta={"artifact": "center"}))

    def _clear_center_err(self) -> None:
        """撤掉「中心不可达」窗口；框架支持墓碑删除时连主站那份一起删。

        能力判断只看 ``_delete_with_tombstone``，不看 ``delete_embed``：
        过渡版本的老框架已有本地版 ``delete_embed``，但它只删本地文档、
        不写墓碑，用它反而会让主站旧卡片一直留着。
        """
        try:
            if hasattr(self, "_delete_with_tombstone"):
                self.delete_embed("center", "center__err")
            else:
                self._drop_panel("center", "center__err")
        except Exception as e:                                    # noqa: BLE001
            _say("[center] 撤错误窗口失败（忽略）：%s: %s" % (type(e).__name__, e))

    def _hide_center(self, center: str, err: str) -> None:
        """中心读不到：撤掉中心栏（旧错误窗口 + 标签），任何异常都不外抛。"""
        self._clear_center_err()
        try:
            doc = self.storage.get(self.NS_LABEL, "center")
            if doc:
                if hasattr(self, "_delete_with_tombstone"):
                    self._delete_with_tombstone(self.NS_LABEL, doc, "label", "center")
                else:
                    self.storage.delete(self.NS_LABEL, "center")
        except Exception as e:                                    # noqa: BLE001
            _say("[center] 撤中心标签失败（忽略）：%s: %s" % (type(e).__name__, e))
        _say("[center] %s 读不到（%s），已隐藏中心栏" % (center, err or "无详情"))


def facts_panel_html(rows: List[Dict[str, Any]], *, limit: int = 80) -> str:
    """库里的事实行 → 一张表；只留最近一个数据日，避免几千行铺满页面。"""
    rows = [r for r in rows or [] if isinstance(r, dict)]
    if not rows:
        return ""
    rows.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("metric") or "")))
    last = str(rows[-1].get("date") or "")
    day = [r for r in rows if str(r.get("date") or "") == last]
    total = len(day)
    day = day[-limit:]

    def cell(r):
        v = r.get("value_num")
        if v is not None:
            try:
                return "%g" % float(v)
            except (TypeError, ValueError):
                return str(v)
        return str(r.get("value_text") or "")

    tr = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>"
        % (_esc(r.get("entity") or "_"), _esc(r.get("metric")),
           _esc(cell(r)), _esc(r.get("quality") or ""))
        for r in day)
    more = ("，另有 %d 行未显示" % (total - len(day))) if total > len(day) else ""
    return ('<div class="facts"><p>库里最近一个数据日 <code>%s</code>，'
            '共 %d 行%s。</p>'
            '<table><thead><tr><th>标的</th><th>指标</th><th>值</th><th>质量</th>'
            '</tr></thead><tbody>%s</tbody></table></div>'
            ) % (_esc(last), total, more, tr)


BUNDLE_IFRAME_RE = re.compile(
    r'<iframe\s+src="/files/bundles/([^"]+)"([^>]*)></iframe>', re.S)
BUNDLE_IMG_RE = re.compile(r'(<img\s+[^>]*?src=")/files/bundles/([^"]+)(")', re.S)
# 窗口右上角「在新标签打开」那个链接：内容已内联，再留 href 就是死链
BUNDLE_ZOOM_RE = re.compile(r'<a class="zoom" href="/files/bundles/[^"]*"[^>]*>')


def embed_bundles(html: str, dash) -> str:
    """把指向 bundle 的 iframe 换成自包含 ``srcdoc``。

    ``render`` 出来的静态页里，htmlzip 窗口的 src 是 ``/files/bundles/...``，
    只有 ``serve`` 起来才打得开；要发 Pages/当附件发出去，就得把页面内容内联
    进 HTML 本身。这里读库里的 bundle 文件，把相对图片/CSS 先转 data URI，
    再塞进 srcdoc——不依赖任何本地路径。
    """
    if not html or "files/bundles/" not in html:
        return html
    try:
        from async_dashboard.webpage import _Files, flatten_html
    except Exception:                                        # noqa: BLE001
        return html

    def load(parts: List[str]):
        """(tab, key2, rel) 三种切法都试一遍：带/不带 origin 段。"""
        if len(parts) < 2:
            return None, ""
        rel = parts[-1]
        cands = []
        if len(parts) >= 3:
            cands.append((parts[0], parts[-2]))
        cands.append((parts[0], ""))
        if len(parts) >= 4:
            cands.append((parts[1], parts[-2]))
        for tab, key2 in cands:
            full, err = dash.bundle_file(tab, rel, key2)
            if not err and full and os.path.isfile(full):
                return full, rel
        return None, rel

    def repl(m):
        src, attrs = m.group(1), m.group(2)
        parts = [p for p in src.split("/") if p]
        full, rel = load(parts)
        if not full:
            return m.group(0)
        try:
            with open(full, "rb") as f:
                raw = f.read()
        except OSError:
            return m.group(0)
        text = raw.decode("utf-8", "replace")
        try:
            body, _ = flatten_html(text, entry=rel,
                                   files=_Files(root=os.path.dirname(full)))
            if isinstance(body, bytes):
                text = body.decode("utf-8", "replace")
        except Exception:                                    # noqa: BLE001
            pass
        return ('<iframe srcdoc="%s"%s></iframe>'
                % (_htmlmod.escape(text, quote=True), attrs))

    out = BUNDLE_IFRAME_RE.sub(repl, html)

    def img_repl(m):
        src = m.group(2)
        parts = [p for p in src.split("/") if p]
        full, rel = load(parts)
        if not full:
            return m.group(0)
        try:
            with open(full, "rb") as f:
                raw = f.read()
        except OSError:
            return m.group(0)
        mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp", ".svg": "image/svg+xml"}.get(
                    os.path.splitext(rel)[1].lower(), "application/octet-stream")
        uri = "data:%s;base64,%s" % (
            mime, __import__("base64").b64encode(raw).decode("ascii"))
        return '%s%s%s' % (m.group(1), uri, m.group(3))

    out = BUNDLE_IMG_RE.sub(img_repl, out)
    return BUNDLE_ZOOM_RE.sub('<a class="zoom" title="已内联在本页">', out)


def _native_rows_to_pr237(rows: List[Dict[str, Any]], key: str) -> Dict[str, Any]:
    out_rows = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        item = {
            "date": r.get("obs_date") or r.get("date") or "",
            "metric": r.get("metric_key") or r.get("metric") or "",
            "entity": r.get("security_id") or r.get("entity") or "_",
        }
        if r.get("value_num") is not None:
            item["value_num"] = r.get("value_num")
        if r.get("value_text") not in (None, ""):
            item["value_text"] = r.get("value_text")
        if r.get("quality"):
            item["quality"] = r.get("quality")
        if "value_num" not in item and "value_text" not in item:
            continue
        out_rows.append(item)
    return {"domain": key, "source": "case/%s" % key, "rows": out_rows}


def _dash_base() -> str:
    """主 Server 基址：去掉尾部 `/` 与多余的 `/api` 尾缀。

    center.url 配的是「https://host/api」，而 DashboardClient 自己会拼
    `/api/v1/publish`；直接透传会拼成 `/api/api/v1/publish` → HTTP 404
    （2026-12-07 实测：/api/v1/publish 存在，/api/api/v1/publish 返回「没有这个接口」）。
    """
    url = (_cfg("ASYNC_DASHBOARD_URL") or "").strip().rstrip("/")
    if url.endswith("/api"):
        url = url[:-4].rstrip("/")
    return url


def forward_after_publish(key: str, rows: List[Dict[str, Any]], timeout: float = 5.0) -> Dict[str, Any]:
    """publish.py 落库成功后调用：写进 Async Dashboard，永不抛异常。

    优先级：`ASYNC_DASHBOARD_URL`（网络）→ `ASYNC_DASHBOARD_STATE`（本机文件后端）。
    两者都没配就返回 skipped，不改变现有 PR237 的转发行为。

    返回值带同步结果：
        {"ok": True, "synced": True/False, "pending": n, "written": n, ...}
    ``synced=False`` 表示数据已写本地库，但还没同步到主 Server —— 账本里是
    pending/failed，交给 ``sync-worker`` 或 ``sync`` 补推，不会假装成功。
    """
    try:
        if not rows:
            return {"skipped": "no rows"}
        payload = _native_rows_to_pr237(rows, key)
        if not payload.get("rows"):
            return {"skipped": "no rows"}
        url = _dash_base()
        if url:
            _load_framework()
            from async_dashboard.client import DashboardClient
            client = DashboardClient(url, _dash_token(),
                                     timeout=timeout,
                                     server_id=_cfg("ASYNC_DASHBOARD_SERVER",
                                                    socket.gethostname()),
                                     client_id=_cfg("ASYNC_DASHBOARD_CLIENT_ID"),
                                     client_secret=_cfg("ASYNC_DASHBOARD_CLIENT_SECRET"))
            resp = client.publish_sync(payload)
            return {"ok": True, "via": "url", "synced": bool(resp.get("ok")),
                    "written": len(payload["rows"]), "resp": resp}
        state = (_cfg("ASYNC_DASHBOARD_STATE") or "").strip()
        if state:
            dash = build_dashboard(storage=ensure_storage(state))
            got = dash.publish_payload(payload)
            sr = got.get("sync_result") or {}
            entries = got.get("sync") or []
            synced = bool(entries) and all(bool(e.get("synced")) for e in entries)
            return {"ok": True, "via": "file", "synced": synced,
                    "pending": sr.get("pending", 0 if synced else len(entries)),
                    "written": got.get("written"), "resp": got}
        return {"skipped": "not configured"}
    except Exception as e:                                        # noqa: BLE001
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:200])}


def build_dashboard(*, storage: str = "", role: str = "", server_id: str = "",
                    upstream: str = "", token: str = "", host: str = "127.0.0.1",
                    port: int = 8790):
    ad = _load_framework()
    from async_dashboard import AsyncDashboard
    from async_dashboard.storage import backend_from_spec

    class StockDashboard(StockDashboardMixin, AsyncDashboard):
        pass

    state = ensure_storage(storage)
    be = backend_from_spec(state)
    return StockDashboard(
        storage=be,
        role=role or _cfg("ASYNC_DASHBOARD_ROLE", "distributed"),
        server_id=server_id or _cfg("ASYNC_DASHBOARD_SERVER", socket.gethostname()),
        upstream=upstream or _dash_base(),
        token=token or _dash_token(),
        machine=_cfg("ASYNC_DASHBOARD_MACHINE", socket.gethostname()),
        client_id=_cfg("ASYNC_DASHBOARD_CLIENT_ID"),
        client_secret=_cfg("ASYNC_DASHBOARD_CLIENT_SECRET"),
        title="stock-dashboard",
        host=host, port=port,
        files_roots=[CASE_DIR],
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="stock-dashboard × Async Dashboard")
    ap.add_argument("--storage", default="", help="file:<path> | sqlite:<path> | memory")
    ap.add_argument("--role", default="", choices=["main", "distributed"])
    ap.add_argument("--server-id", dest="server_id", default="")
    ap.add_argument("--upstream", default="")
    ap.add_argument("--token", default="")
    sub = ap.add_subparsers(dest="cmd")

    sp = sub.add_parser("serve")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8790)

    sp = sub.add_parser("render")
    sp.add_argument("-o", "--out", default="dash.html")
    sp.add_argument("--scope", default="all")
    sp.add_argument("--embed", action="store_true",
                    help="把 bundle 页内联成自包含 HTML（不依赖 serve 也能打开）")

    sp = sub.add_parser("migrate", help="老 JSON 快照 → sqlite 库（一次性）")
    sp.add_argument("--from", dest="src", default="", help="老快照路径（默认按 --to 同名推断）")
    sp.add_argument("--to", dest="dst", default="", help="sqlite 库路径（默认 dashboard/state.db）")
    sp.add_argument("--force", action="store_true", help="目标库非空也覆盖")

    sp = sub.add_parser("sync")
    sp = sub.add_parser("sync-worker")
    sp.add_argument("--interval", type=float, default=60.0)
    sp.add_argument("--once", action="store_true")
    sp.add_argument("--date", default="")
    sp = sub.add_parser("status")
    sp.add_argument("--date", default="")
    sp.add_argument("--domain", default="")
    sp = sub.add_parser("dump")

    sp = sub.add_parser("publish")
    sp.add_argument("--task", required=True)
    sp.add_argument("--file", required=True, help="latest.json 或 rows JSON")

    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    if args.cmd == "migrate":
        dst = args.dst or _default_db_path()
        src = (args.src or _legacy_json_of(dst)
               or os.path.join(ROOT, "dashboard", "state.json"))
        res = migrate_json_to_sqlite(src, dst, force=args.force)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1

    dash = build_dashboard(storage=args.storage, role=args.role,
                           server_id=args.server_id, upstream=args.upstream,
                           token=args.token,
                           host=getattr(args, "host", "127.0.0.1"),
                           port=getattr(args, "port", 8790))
    dash.bootstrap()
    if args.cmd == "serve":
        dash.serve()
        return 0
    if args.cmd == "render":
        html = dash.render(args.scope)
        if getattr(args, "embed", False):
            html = embed_bundles(html, dash)
        out = os.path.abspath(args.out)
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            f.write(html)
        print("写出 %s（%d 字节）" % (out, len(html.encode())))
        return 0
    if args.cmd == "dump":
        print(json.dumps(dash.state("all"), ensure_ascii=False, indent=2)[:200000])
        return 0
    if args.cmd == "sync":
        out = {"pages": dash.sync_once(), "ledger": dash.sync_pending()}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out["ledger"].get("ok") else 1
    if args.cmd == "sync-worker":
        got = dash.sync_worker(interval=args.interval, once=args.once, date=args.date)
        print(json.dumps(got, ensure_ascii=False, indent=2))
        return 0 if got.get("ok") else 1
    if args.cmd == "status":
        got = dash.sync_status(date=args.date, domain=args.domain)
        print(json.dumps(got, ensure_ascii=False, indent=2))
        return 0 if (got["all_synced"] or not got["total"]) else 1
    if args.cmd == "publish":
        got = _read_json(os.path.expanduser(args.file), {}) or {}
        rows = got.get("points") or got.get("rows") or got
        payload = _native_rows_to_pr237(rows if isinstance(rows, list) else [], args.task)
        print(json.dumps(dash.publish_payload(payload), ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())