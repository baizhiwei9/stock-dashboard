#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""宽基 ETF 资金跟踪（准实时，交易时段每小时一轮）

取数纪律（用户 2026-12-02）：所有数据必须经 DataHub，且每一类指标都有多源降级，
一档拿不到就换下一档，落库时记录这一轮到底用了哪一档。

    行情（价格/涨跌/成交额/外盘/内盘/份额/规模）
        data_hub.collectors.stocks.etf_quote.get_etf_quote
        AKShare(东财快照) → 腾讯 → 新浪 → TuShare 日线兜底(stale)
        闸门：覆盖率 ≥80%、实时档行情时间必须是当日；外盘/内盘缺失就走专链补
              （腾讯 → 东财 push2），仍缺就留空，不伪造。

    份额与净申赎
        data_hub.collectors.misc.etf_net_flow.get_etf_net_flow（该采集器自身四级降级：
        AKShare 两所日频 → tushare fund_share 全市场 → DataHub etf_share → 逐只回补）

    20 日均额
        data_hub.get_etf_daily（内部 AKShare → TuShare → web 降级）+ 按交易日本地缓存

口径（唯一权威定义，改口径先改这里）
────────────────────────────────────────────────
    成交额 amount_yi   = 行情源成交额（统一折算）                      单位：亿元
    主动净买入 active  = (外盘 − 内盘) / (外盘 + 内盘) × amount_yi      单位：亿元
                         二级市场逐笔方向推算，不是资金净流入/申赎
    放量倍数 ratio     = amount_yi / (20 日均额 × 已走交易分钟比例)      收盘后比例 = 1
    份额 share_yi      = 交易所官方披露（T+1），盘中没有公开的实时申赎源
    净申赎 flow_yi     = 份额变化 × 价格（取 etf_net_flow 的 net_flow_yi）
    核心池判定          = 核心池合计：ratio ≥1.8 且 active >0 → 大概率上班（发邮件，当天一封）
                        ratio ≥1.3 且 active >0 → 有护盘迹象
                        ratio ≥1.8 且 active ≤0 → 放量方向不对
                        ratio ≥1.3 → 成交活跃，证据不够
                        其余 → 没看出
                        核心池有 ≥20% 的只缺外盘/内盘 → 数据不足（不猜）

落库：data/etf_fund_watch.db（snapshot / judge，每次带 ts 与数据来源 source）
产物：out/latest.json + 站点同目录 etf_fund_watch.json（页面 JS 每 60 秒拉）

用法
────
    python3 etf_fund_watch.py                 # 抓一轮、落库、判定，上班则发邮件
    python3 etf_fund_watch.py --email        # 自己发邮件（默认不发：告警统一走 standalone 的 notify 出口）
    python3 etf_fund_watch.py --probe         # 只打印行情，不落库
    python3 etf_fund_watch.py --publish       # 额外重发站点（默认不做）
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, time as dtime
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
OUT_DIR = os.path.join(HERE, "out")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
DB_PATH = os.path.join(DATA_DIR, "etf_fund_watch.db")
for _d in (DATA_DIR, OUT_DIR, CACHE_DIR):
    os.makedirs(_d, exist_ok=True)

# ── 核心池：主要宽基主力 ETF（人工配置，非官方持仓名单）──────────────
POOL = [
    {"code": "sh510300", "name": "沪深300ETF华泰柏瑞", "index": "沪深300", "core": True},
    {"code": "sh510330", "name": "沪深300ETF华夏", "index": "沪深300", "core": True},
    {"code": "sz159919", "name": "沪深300ETF嘉实", "index": "沪深300", "core": True},
    {"code": "sh510500", "name": "中证500ETF南方", "index": "中证500", "core": True},
    {"code": "sz159922", "name": "中证500ETF嘉实", "index": "中证500", "core": True},
    {"code": "sh512100", "name": "中证1000ETF南方", "index": "中证1000", "core": True},
    {"code": "sz159845", "name": "中证1000ETF华夏", "index": "中证1000", "core": True},
    {"code": "sh588000", "name": "科创50ETF华夏", "index": "科创50", "core": True},
    {"code": "sh588080", "name": "科创50ETF易方达", "index": "科创50", "core": True},
    {"code": "sz159915", "name": "创业板ETF易方达", "index": "创业板指", "core": True},
    {"code": "sz159949", "name": "创业板50ETF华安", "index": "创业板50", "core": True},
    {"code": "sh510050", "name": "上证50ETF华夏", "index": "上证50", "core": True},
]

OPEN_AM, CLOSE_AM = dtime(9, 30), dtime(11, 30)
OPEN_PM, CLOSE_PM = dtime(13, 0), dtime(15, 0)
TOTAL_MIN = 240


# ── DataHub 接入 ────────────────────────────────────────────────────
def datahub():
    """注入 DataHub 到 sys.path（优先环境变量，其次仓库同级目录）。"""
    cands = [os.environ.get("DATAHUB_ROOT"),
             os.path.join(os.path.dirname(os.path.dirname(HERE)), "..", "datahub-multi-tier"),
             os.path.expanduser("~/datahub-multi-tier")]
    for c in cands:
        if c and os.path.isdir(os.path.join(c, "data_hub")):
            root = os.path.abspath(c)
            if root not in sys.path:
                sys.path.insert(0, root)
            break
    try:
        import data_hub as dh  # noqa: F401
        return dh
    except Exception as e:                                    # pragma: no cover
        print("[warn] DataHub 不可用：%s" % e)
        return None


def ts_code_of(code: str) -> str:
    from data_hub.collectors.stocks.etf_quote import norm_code
    return norm_code(code)[0]


# ── 时间与进度 ──────────────────────────────────────────────────────
def progress_ratio(now: datetime | None = None) -> float:
    """已走交易分钟 / 240。盘前 0，午休按上午走完算，收盘后 1。"""
    now = now or datetime.now()
    t = now.time()
    if t < OPEN_AM:
        return 0.0
    if t <= CLOSE_AM:
        return max(1, (now - now.replace(hour=9, minute=30, second=0,
                                         microsecond=0)).total_seconds() / 60) / TOTAL_MIN
    if t < OPEN_PM:
        return 120 / TOTAL_MIN
    if t <= CLOSE_PM:
        mins = 120 + (now - now.replace(hour=13, minute=0, second=0,
                                        microsecond=0)).total_seconds() / 60
        return min(TOTAL_MIN, mins) / TOTAL_MIN
    return 1.0


# ── 行情（多源降级，全在 DataHub 里） ──────────────────────────────
def fetch_quotes(codes: list[str]) -> tuple[dict, str, bool]:
    """返回 ({ts_code: row}, 行情来源, 是否 stale)。一档都拿不到时抛错。"""
    from data_hub.collectors.stocks.etf_quote import get_etf_quote
    df = get_etf_quote(codes)
    if df is None or len(df) == 0:
        raise RuntimeError("行情四档全部失败（akshare/腾讯/新浪/tushare），本轮不出数")
    rows = {}
    for _, r in df.iterrows():
        d = {k: (None if r.get(k) != r.get(k) else r.get(k)) for k in df.columns}
        rows[str(d["ts_code"])] = d
    src = str(df["source"].iloc[0]) if "source" in df.columns else "unknown"
    stale = bool(df["stale"].iloc[0]) if "stale" in df.columns else False
    return rows, src, stale


# ── 份额与净申赎（etf_net_flow 自带四级降级） ──────────────────────
def fetch_shares(codes: list[str]) -> dict:
    """{ts_code: {share_yi, d_share_yi, flow_yi, share_date}}；失败返回空 dict。"""
    try:
        from data_hub.collectors.misc.etf_net_flow import get_etf_net_flow
        # lookback_days 只需「最新交易日 + 前一日」两天做差分；给 3 是留一天余量
        # （遇到停牌/缺数）。原来是 8，配合 _days_since 的 1.7 倍窗口放大成
        # 22 次全市场请求、33 秒，纯浪费——下面只取 groupby 后的最后一行。
        df = get_etf_net_flow(codes=[ts_code_of(c) for c in codes], lookback_days=3)
        if df is None or len(df) == 0:
            return {}
        out = {}
        for code, g in df.groupby("ts_code"):
            g = g.sort_values("trade_date")
            last = g.iloc[-1]
            out[str(code)] = {
                "share_yi": (float(last["fund_share"]) / 1e8
                             if last.get("fund_share") == last.get("fund_share") else None),
                "d_share_yi": (float(last["d_share"]) / 1e8
                               if last.get("d_share") == last.get("d_share") else None),
                "flow_yi": (float(last["net_flow_yi"])
                            if last.get("net_flow_yi") == last.get("net_flow_yi") else None),
                "share_date": str(last["trade_date"]),
            }
        return out
    except Exception as e:                                   # noqa: BLE001
        print("[warn] 份额链全部失败：%s" % str(e)[:150])
        return {}


# ── 20 日均额（DataHub 内部降级 + 按交易日缓存） ───────────────────
def _load_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except Exception:                                        # noqa: BLE001
        return {}


def _save_json(path: str, obj) -> None:
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(obj, fp, ensure_ascii=False)


def avg_amount_20(dh, ts_code: str, today: str, cache: dict) -> tuple[float | None, str]:
    """近 20 个交易日成交额均值（亿元）。DataHub amount 单位=千元 → /1e5。"""
    hit = (cache.get("avg20") or {}).get(ts_code) or {}
    if hit.get("asof") == today and hit.get("value") is not None:
        return hit["value"], hit.get("last_date", "")
    if dh is None:
        return hit.get("value"), hit.get("last_date", "")
    try:
        from datetime import timedelta
        start = (datetime.strptime(today, "%Y%m%d") - timedelta(days=60)).strftime("%Y%m%d")
        df = dh.get_etf_daily(ts_code=ts_code, start_date=start, end_date=today)
        if df is None or len(df) == 0:
            return hit.get("value"), hit.get("last_date", "")
        df = df.sort_values("trade_date").tail(20)
        val = float(df["amount"].astype(float).mean()) / 1e5
        last = str(df["trade_date"].iloc[-1])
        cache.setdefault("avg20", {})[ts_code] = {"asof": today, "value": val, "last_date": last}
        return val, last
    except Exception as e:                                   # noqa: BLE001
        print("[warn] 20 日均额取数失败 %s：%s" % (ts_code, str(e)[:120]))
        return hit.get("value"), hit.get("last_date", "")


# ── 判定 ────────────────────────────────────────────────────────────
def judge(rows: list[dict], progress: float, stale: bool = False) -> dict:
    core = [r for r in rows if r["core"] and r.get("avg20_yi")]
    amount = sum(r["amount_yi"] or 0 for r in core)
    base = sum(r["avg20_yi"] for r in core) * progress
    active_rows = [r for r in core if r.get("active_yi") is not None]
    active = sum(r["active_yi"] for r in active_rows)
    ratio = (amount / base) if base > 0 else None

    enough = core and len(active_rows) / float(len(core)) >= 0.8
    if stale or ratio is None or not core:
        verdict = "数据不足"        # stale=实时源全挂退回 TuShare 日线（陈旧数据），不猜方向
    elif not enough:
        verdict = "数据不足"        # 外盘/内盘缺失过多，不猜方向
    elif ratio >= 1.8 and active > 0:
        verdict = "大概率上班"
    elif ratio >= 1.3 and active > 0:
        verdict = "有护盘迹象"
    elif ratio >= 1.8:
        verdict = "放量方向不对"
    elif ratio >= 1.3:
        verdict = "成交活跃，证据不够"
    else:
        verdict = "没看出"
    return {"verdict": verdict, "core_amount_yi": round(amount, 2),
            "core_active_yi": round(active, 2),
            "core_ratio": round(ratio, 2) if ratio is not None else None,
            "n_total": len(rows), "n_core": len(core),
            "n_active": len(active_rows)}


# ── 落库 ────────────────────────────────────────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot(
  ts TEXT, trade_date TEXT, code TEXT, name TEXT, index_name TEXT,
  price REAL, pct REAL, amount_yi REAL, outer REAL, inner REAL,
  active_yi REAL, share_yi REAL, share_date TEXT, d_share_yi REAL,
  flow_yi REAL, scale_yi REAL, avg20_yi REAL, progress REAL, vol_ratio REAL,
  source TEXT, flow_source TEXT,
  PRIMARY KEY(ts, code));
CREATE TABLE IF NOT EXISTS judge(
  ts TEXT PRIMARY KEY, trade_date TEXT, verdict TEXT,
  core_amount_yi REAL, core_active_yi REAL, core_ratio REAL,
  n_total INTEGER, n_core INTEGER, n_active INTEGER, source TEXT);
-- 2026-12-07 大佬要求：卡片要能看出「每个宽基指数近 20 / 60 日的流入流出趋势」。
-- snapshot / judge 是盘中每轮快照（一天 6 条），粒度太细且历史只有几天，
-- 看趋势要的是「每个交易日 × 每个指数」一行，所以单独一张日度表。
-- 口径：净申赎 = 份额变化 × 当日收盘价（份额为交易所 T+1 官方披露）。
CREATE TABLE IF NOT EXISTS flow_daily(
  trade_date TEXT, index_name TEXT, n INTEGER, net_flow_yi REAL, updated_at TEXT,
  PRIMARY KEY(trade_date, index_name));
CREATE INDEX IF NOT EXISTS idx_snap_code ON snapshot(code, ts);
CREATE INDEX IF NOT EXISTS idx_flow_idx ON flow_daily(index_name, trade_date);
"""

SNAP_COLS = ["ts", "trade_date", "code", "name", "index_name", "price", "pct",
             "amount_yi", "outer", "inner", "active_yi", "share_yi", "share_date",
             "d_share_yi", "flow_yi", "scale_yi", "avg20_yi", "progress", "vol_ratio",
             "source", "flow_source"]
JUDGE_COLS = ["ts", "trade_date", "verdict", "core_amount_yi", "core_active_yi",
              "core_ratio", "n_total", "n_core", "n_active", "source"]


def _ensure_schema(con) -> None:
    """旧表结构（无 source 列）就地重建：库里是本地快照数据，可弃。"""
    for t, cols in (("snapshot", SNAP_COLS), ("judge", JUDGE_COLS)):
        cur = con.execute("PRAGMA table_info(%s)" % t)
        have = [r[1] for r in cur.fetchall()]
        if have and not set(cols).issubset(set(have)):
            print("[warn] %s 表结构过期（缺 %s），重建" % (t, ",".join(set(cols) - set(have))))
            con.execute("DROP TABLE %s" % t)
    con.executescript(SCHEMA)


# ── 日度趋势：按宽基指数汇总的净申赎（近 20 / 60 日） ──────────────
FLOW_SYNC_MARK = os.path.join(CACHE_DIR, "flow_daily_sync.json")
FLOW_LOOKBACK = 65          # 交易日窗口，覆盖 60 日还留 5 天余量


def sync_flow_daily(con, force: bool = False) -> dict:
    """把「按宽基指数汇总的日度净申赎」增量落 flow_daily 表。

    数据源：data_hub.collectors.misc.etf_net_flow.get_etf_net_flow
            （份额走交易所 T+1 官方披露，净申赎 = 份额变化 × 当日收盘价）。

    为什么不当场算进 snapshot：趋势看的是「每个交易日一行」的历史序列，
    和盘中快照（一天 6 条）粒度不同；而且份额是 T+1 的，盘中反复拉
    65 个交易日只会白等约 50 秒。所以每天最多同步一次。
    """
    today = datetime.now().strftime("%Y%m%d")
    mark = _load_json(FLOW_SYNC_MARK)
    if not force and mark.get("asof") == today:
        return {"ok": True, "skipped": True, "data_asof": mark.get("data_asof")}
    try:
        from data_hub.collectors.misc.etf_net_flow import get_etf_net_flow
        # 自己带 codes 和「指数 → ETF」映射，而不是用现成的 aggregate_etf_net_flow：
        # 后者的 index_name 只认 data_hub 内置的五大宽基，本任务的池子里还有
        # 上证50 / 创业板50，走内置口径会漏两个指数、跟上面的明细表对不上。
        code2idx = {ts_code_of(p["code"]): p["index"] for p in POOL}
        df = get_etf_net_flow(codes=list(code2idx), lookback_days=FLOW_LOOKBACK)
        if df is None or not len(df):
            print("[warn] 指数级净申赎汇总为空，flow_daily 本轮不更新")
            return {"ok": False, "reason": "empty"}
        df = df.copy()
        df["index_name"] = df["ts_code"].astype(str).map(code2idx)
        df = df[df["index_name"].notna()]
        g = df.groupby(["trade_date", "index_name"]).agg(
            n=("ts_code", "nunique"), net_flow_yi=("net_flow_yi", "sum")).reset_index()
        if not len(g):
            print("[warn] 指数映射后无数据，flow_daily 本轮不更新")
            return {"ok": False, "reason": "empty"}
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        recs = [(str(r.trade_date), str(r.index_name), int(r.n),
                 round(float(r.net_flow_yi), 4), now) for r in g.itertuples(index=False)]
        con.executemany(
            "INSERT OR REPLACE INTO flow_daily"
            "(trade_date, index_name, n, net_flow_yi, updated_at) VALUES(?,?,?,?,?)",
            recs)
        con.commit()
        asof = max(r[0] for r in recs)
        _save_json(FLOW_SYNC_MARK, {"asof": today, "data_asof": asof, "rows": len(recs)})
        print("[flow_daily] 同步 %d 行（%d 个交易日 × %d 个指数），最新交易日 %s" % (
            len(recs), len({r[0] for r in recs}), len({r[1] for r in recs}), asof))
        return {"ok": True, "rows": len(recs), "data_asof": asof}
    except Exception as e:                                   # noqa: BLE001
        print("[warn] flow_daily 同步失败：%s" % str(e)[:160])
        return {"ok": False, "reason": str(e)[:160]}


def save(rows: list[dict], j: dict, progress: float, ts: str, source: str) -> None:
    con = akdb.connect(DB_PATH)
    try:
        _ensure_schema(con)
        con.executemany(
            "INSERT OR REPLACE INTO snapshot(%s) VALUES(%s)"
            % (",".join(SNAP_COLS), ",".join("?" * len(SNAP_COLS))),
            [[ts, r["trade_date"], r["code"], r["name"], r["index_name"], r["price"],
              r["pct"], r["amount_yi"], r["outer"], r["inner"], r["active_yi"],
              r["share_yi"], r.get("share_date", ""), r.get("d_share_yi"),
              r.get("flow_yi"), r["scale_yi"], r.get("avg20_yi"), progress,
              r.get("vol_ratio"), r.get("source", source), r.get("flow_source")]
             for r in rows])
        con.execute(
            "INSERT OR REPLACE INTO judge(%s) VALUES(%s)"
            % (",".join(JUDGE_COLS), ",".join("?" * len(JUDGE_COLS))),
            [ts, rows[0]["trade_date"], j["verdict"], j["core_amount_yi"],
             j["core_active_yi"], j["core_ratio"], j["n_total"], j["n_core"],
             j["n_active"], source])
        con.commit()
    finally:
        con.close()


# ── 邮件 ────────────────────────────────────────────────────────────
def send_email(subject: str, body: str) -> bool:
    """走钉钉企业邮箱 dws（与其它任务同一通道）；缺配置就如实失败。"""
    lib = os.path.normpath(os.path.join(HERE, "..", "_lib"))
    if lib not in sys.path:
        sys.path.insert(0, lib)
    try:
        import app_secrets
        sender = app_secrets.get("email.sender")
        to = app_secrets.get("email.recipients")
    except Exception as e:                                   # noqa: BLE001
        print("[邮件] 读取邮箱配置失败：%s" % e)
        return False
    cli = os.path.expanduser("~/.local/bin/dws")
    if not (sender and to):
        print("[邮件] 未配置 email.sender/email.recipients，跳过")
        return False
    if not os.path.exists(cli):
        print("[邮件] 未找到 dws：%s" % cli)
        return False
    import subprocess
    cmd = [cli, "mail", "message", "send", "--from", sender, "--to", to,
           "--subject", subject, "--content", body, "--format", "json"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        out = (p.stdout or "").strip()
        try:
            return bool(json.loads(out).get("success"))
        except Exception:                                    # noqa: BLE001
            print("[邮件] 返回不可解析：%s %s" % (out[:200], (p.stderr or "")[:200]))
            return False
    except Exception as e:                                   # noqa: BLE001
        print("[邮件] 发送异常：%s" % e)
        return False


def email_body(rows: list[dict], j: dict, progress: float, ts: str, source: str) -> str:
    lines = ["**%s**（快照 %s，交易进度 %d%%，行情源 %s）" % (
        j["verdict"], ts, round(progress * 100), source),
        "",
        "核心池成交额 %.2f 亿元，放量倍数 %s，主动净买入 %.2f 亿元（%d/%d 只含外盘内盘）" % (
            j["core_amount_yi"],
            ("%.2f×" % j["core_ratio"]) if j["core_ratio"] is not None else "—",
            j["core_active_yi"], j["n_active"], j["n_core"]),
        "",
        "| ETF | 指数 | 成交额(亿) | 主动净买入(亿) | 涨跌% | 倍数 |",
        "|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda x: -(x["amount_yi"] or 0)):
        lines.append("| %s | %s | %.2f | %s | %s | %s |" % (
            r["name"], r["index_name"], r["amount_yi"] or 0,
            ("%+.2f" % r["active_yi"]) if r.get("active_yi") is not None else "NA(无外内盘)",
            ("%+.2f" % r["pct"]) if r.get("pct") is not None else "NA",
            ("%.2f×" % r["vol_ratio"]) if r.get("vol_ratio") else "—"))
    lines += ["", "口径：主动净买入 = (外盘−内盘)/(外盘+内盘)×成交额，属二级市场逐笔方向推算；"
                  "份额为交易所 T+1 官方披露；行情源 %s；结论仅为量价推测，不构成投资建议。" % source,
              "", "来自 DoMate"]
    return "\n".join(lines)


# ── 主流程 ──────────────────────────────────────────────────────────
def run(probe: bool = False, email_on: bool = False, publish_on: bool = False) -> dict:
    datahub()                      # 先把 DataHub 注入 sys.path，后面所有取数都走它
    codes = [p["code"] for p in POOL]
    quotes, source, stale = fetch_quotes(codes)
    if probe:
        for k, v in list(quotes.items())[:3]:
            print(k, {x: v.get(x) for x in ("name", "price", "amount_yi", "outer", "inner",
                                            "share_yi", "source", "quote_ts")})
        return {}

    progress = progress_ratio()
    dh = datahub()
    today = datetime.now().strftime("%Y%m%d")
    shares = fetch_shares(codes)
    avg_cache = _load_json(os.path.join(CACHE_DIR, "avg20.json"))

    rows, missed = [], []
    for p in POOL:
        ts_code = ts_code_of(p["code"])
        q = quotes.get(ts_code)
        if not q or q.get("price") is None:
            missed.append(p["code"])
            continue
        sh = shares.get(ts_code) or {}
        avg20, avg20_date = avg_amount_20(dh, ts_code, today, avg_cache)
        r = {
            "code": p["code"], "ts_code": ts_code,
            "name": (q.get("name") or p["name"]),
            "index_name": p["index"], "core": p["core"],
            "price": q.get("price"), "pct": q.get("pct"),
            "trade_date": q.get("trade_date") or today,
            "amount_yi": q.get("amount_yi"),
            "outer": q.get("outer"), "inner": q.get("inner"),
            "share_yi": sh.get("share_yi") or q.get("share_yi"),
            "scale_yi": q.get("scale_yi"),
            "avg20_yi": avg20, "avg20_date": avg20_date,
            "share_date": sh.get("share_date", ""),
            "d_share_yi": sh.get("d_share_yi"),
            "flow_yi": sh.get("flow_yi"),
            "source": q.get("source") or source,
            "flow_source": q.get("flow_src"),
        }
        o, i = r["outer"], r["inner"]
        tot = (o or 0) + (i or 0)
        r["active_yi"] = ((o - i) / tot * r["amount_yi"]) if (tot > 0 and r["amount_yi"]) else None
        r["vol_ratio"] = (r["amount_yi"] / (avg20 * progress)) if (avg20 and progress > 0
                                                                  and r["amount_yi"]) else None
        rows.append(r)
    if not rows:
        raise RuntimeError("行情都拿到了但一只也没解析成功（codes=%s）" % codes)
    _save_json(os.path.join(CACHE_DIR, "avg20.json"), avg_cache)

    # 缺数必须出声。之前 missed 只塞进 payload，日志里一个字都没有，卡片上
    # 少几只也看不出来——真实踩过：看板只显示 6 只，被当成「池子没加沪深300」。
    # 缺一只就让倍数分子分母同时少一块，判定会偏，所以缺任何一只都要留痕。
    if missed:
        print("[warn] 行情缺失 %d/%d 只：%s"
              % (len(missed), len(POOL), ",".join(missed)))

    j = judge(rows, progress, stale=stale)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save(rows, j, progress, ts, source)

    # 日度趋势表：失败不影响本轮快照（趋势是附加信息，主判定照常）
    try:
        _con = akdb.connect(DB_PATH)
        try:
            _ensure_schema(_con)
            sync_flow_daily(_con)
        finally:
            _con.close()
    except Exception as e:                                   # noqa: BLE001
        print("[warn] flow_daily 落库失败：%s" % str(e)[:120])

    payload = {"ts": ts, "progress": round(progress, 4), "judge": j,
               "source": source, "stale": stale, "missed": missed,
               "n_pool": len(POOL), "n_rows": len(rows),
               "rows": [{k: v for k, v in r.items() if k != "core"} for r in rows]}
    with open(os.path.join(OUT_DIR, "latest.json"), "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=1, default=str)
    site_json = os.path.join(os.path.dirname(os.path.dirname(HERE)), "etf_fund_watch.json")
    try:
        with open(site_json, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, default=str)
    except OSError as e:                                     # noqa: BLE001
        print("[warn] 站点 JSON 写入失败：%s" % e)

    print("[%s] %s | 源 %s%s | core 成交额 %.2f 亿 / 倍数 %s / 主动 %+.2f 亿 | %d/%d 只" % (
        ts, j["verdict"], source, "(stale)" if stale else "",
        j["core_amount_yi"],
        ("%.2f" % j["core_ratio"]) if j["core_ratio"] is not None else "—",
        j["core_active_yi"], len(rows), len(POOL)))

    if email_on and j["verdict"] == "大概率上班":
        state = os.path.join(DATA_DIR, "email_state.json")
        today_key = rows[0]["trade_date"]
        sent = _load_json(state)
        if sent.get("last_date") != today_key:
            ok = send_email("🐕 宽基ETF资金 · 今天国家队大概率上班（%s）" % ts[:16],
                            email_body(rows, j, progress, ts, source))
            print("[邮件] %s" % ("已发送" if ok else "发送失败"))
            if ok:
                _save_json(state, {"last_date": today_key, "ts": ts})
    if publish_on:
        publish_site()
    return payload


def publish_site(timeout: int = 300) -> bool:
    """把最新快照推到 Pages（整包重发 index.html + etf_fund_watch.json）。

    · 22:30–22:55 是 build 的发布窗口，直接跳过避让；
    · 没有 coze-dev 登录态时跳过（本任务只负责落库 + 报警，不依赖发布）。
    """
    import subprocess
    now = datetime.now()
    hhmm = now.hour * 60 + now.minute
    if 22 * 60 + 30 <= hhmm <= 22 * 60 + 55:
        print("[发布] 与 22:40 build 窗口重叠，跳过本轮发布")
        return False
    sh = os.path.join(os.path.dirname(os.path.dirname(HERE)), "publish.sh")
    if not os.path.exists(sh):
        print("[发布] 未找到 publish.sh，跳过")
        return False
    if not os.path.exists(os.path.expanduser("~/.coze/cli/config.json")):
        print("[发布] 本机没有 coze-dev 登录态，跳过发布（数据已落库、JSON 已更新）")
        return False
    try:
        p = subprocess.run(["bash", sh], capture_output=True, text=True,
                           timeout=timeout, env=dict(os.environ, ALLOW_SKIP="1"))
        both = (p.stdout or "") + (p.stderr or "")
        if "跳过发布" in both:
            print("[发布] 未装 coze-dev，本轮跳过（数据已落库）")
            return False
        ok = p.returncode == 0
        print("[发布] %s" % ("成功" if ok else ("失败：" + both.strip().splitlines()[-1][:160]
                                              if both.strip() else "失败")))
        return ok
    except Exception as e:                                   # noqa: BLE001
        print("[发布] 异常：%s" % e)
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--email", action="store_true",
                    help="判定命中时自己发邮件（默认不发，交给上层 notify 统一预警）")
    ap.add_argument("--publish", action="store_true",
                    help="顺便把站点重发一次（默认不发布：本任务只负责落库 + 报警）")
    a = ap.parse_args()
    run(probe=a.probe, email_on=a.email, publish_on=a.publish)
    return 0


if __name__ == "__main__":
    sys.exit(main())