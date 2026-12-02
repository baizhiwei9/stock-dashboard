#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""宽基 ETF 资金跟踪（准实时，30 分钟一轮）

口径（唯一权威定义，改口径先改这里）
────────────────────────────────────────────────
    成交额 amount_yi   = 腾讯实时成交额(万元) / 1e4                 单位：亿元
    主动净买入 active  = (外盘 − 内盘) / (外盘 + 内盘) × amount_yi    单位：亿元
                         二级市场逐笔方向推算，不是资金净流入/申赎
    放量倍数 ratio     = amount_yi / (20 日均额 × 已走交易分钟比例)
                         收盘后比例 = 1；开盘前 ratio 记空
    份额 share_yi      = 腾讯行情份额字段（交易所官方披露，T+1）
                        ≈ 上一交易日官方份额，盘中没有公开实时申赎源
    净申赎 flow_yi     = (份额(t) − 份额(t−1)) × 现价 / 1e8
    核心池判定          = 核心池各只合计：ratio ≥ 1.8 且 active > 0 → 大概率上班
                        ratio ≥ 1.3 且 active > 0 → 有护盘迹象
                        ratio ≥ 1.8 且 active ≤ 0 → 放量方向不对
                        ratio ≥ 1.3 → 成交活跃，证据不够
                        其余 → 没看出

核心池是「主要宽基主力 ETF」的人工配置，不是汇金当前持仓名单；
所有结论都是量价推测，不构成投资建议。

落库：data/etf_fund_watch.db（snapshot / judge 两张表，每次都带 ts 时间戳）
产物：out/latest.json（站点同目录 etf_fund_watch.json 由 run_daily.sh 复制）

用法
────
    python3 etf_fund_watch.py                 # 抓一轮、落库、判定，上班则发邮件
    python3 etf_fund_watch.py --no-email      # 不发邮件
    python3 etf_fund_watch.py --probe         # 只打印抓到的字段，不落库
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import urllib.request
from datetime import datetime, time as dtime

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
OUT_DIR = os.path.join(HERE, "out")
DB_PATH = os.path.join(DATA_DIR, "etf_fund_watch.db")
for _d in (DATA_DIR, OUT_DIR):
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

TX_URL = "https://qt.gtimg.cn/q="
OPEN_AM, CLOSE_AM = dtime(9, 30), dtime(11, 30)
OPEN_PM, CLOSE_PM = dtime(13, 0), dtime(15, 0)
TOTAL_MIN = 240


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


# ── 行情抓取 ────────────────────────────────────────────────────────
def fetch_quotes(codes: list[str]) -> dict[str, list[str]]:
    """腾讯实时行情，一次请求拿全部代码。返回 {code: fields}。"""
    url = TX_URL + ",".join(codes)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    raw = urllib.request.urlopen(req, timeout=15).read().decode("gbk", "replace")
    out: dict[str, list[str]] = {}
    for line in raw.strip().split("\n"):
        if "=" not in line:
            continue
        key, body = line.split("=", 1)
        code = key.strip().replace("v_", "")
        out[code] = body.strip().strip('";').split("~")
    return out


def _f(fields: list[str], i: int, default: float | None = None) -> float | None:
    try:
        v = fields[i].strip()
        return float(v) if v not in ("", "-") else default
    except (IndexError, ValueError):
        return default


def parse_tx(code: str, f: list[str]) -> dict:
    """把腾讯字段解析成统一结构（索引已在 2026-12-02 实测确认）。"""
    price = _f(f, 3)
    prev = _f(f, 4)
    outer = _f(f, 7, 0.0) or 0.0
    inner = _f(f, 8, 0.0) or 0.0
    ts_raw = f[30].strip() if len(f) > 30 else ""
    amount_yi = (_f(f, 37, 0.0) or 0.0) / 1e4       # 万元 → 亿元
    share_yi = (_f(f, 72, 0.0) or 0.0) / 1e8        # 份 → 亿份
    scale_yi = _f(f, 44, 0.0) or 0.0                # 亿元
    tot = outer + inner
    active_yi = ((outer - inner) / tot * amount_yi) if tot > 0 else 0.0
    trade_date = ts_raw[:8] if len(ts_raw) >= 8 else datetime.now().strftime("%Y%m%d")
    stamp = "%s-%s-%s %s:%s:%s" % (ts_raw[0:4], ts_raw[4:6], ts_raw[6:8],
                                   ts_raw[8:10], ts_raw[10:12], ts_raw[12:14]) \
        if len(ts_raw) >= 14 else datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    name = (f[1].strip() if len(f) > 1 and f[1].strip() else code)
    for _p in ("XD", "XR", "DR"):       # 除息/除权前缀不展示
        if name.startswith(_p):
            name = name[len(_p):]
            break
    return {"code": code, "name": name, "price": price,
            "prev_close": prev, "pct": _f(f, 32, 0.0), "outer": outer, "inner": inner,
            "amount_yi": amount_yi, "active_yi": active_yi, "share_yi": share_yi,
            "scale_yi": scale_yi, "trade_date": trade_date, "quote_ts": stamp}


# ── DataHub：20 日均额与份额 ────────────────────────────────────────
def datahub():
    root = None
    for cand in (os.environ.get("DATAHUB_ROOT"),
                 os.path.join(os.path.dirname(os.path.dirname(HERE)), "..", "datahub-multi-tier"),
                 os.path.expanduser("~/datahub-multi-tier")):
        if cand and os.path.isdir(os.path.join(cand, "data_hub")):
            root = os.path.abspath(cand)
            break
    if root and root not in sys.path:
        sys.path.insert(0, root)
    try:
        import data_hub as dh  # noqa
        return dh
    except Exception as e:                                    # pragma: no cover
        print("[warn] DataHub 不可用：%s" % e)
        return None


def ts_code(code: str) -> str:
    c = code.lower()
    return c[2:].upper() + (".SH" if c.startswith("sh") else ".SZ")


CACHE_DIR = os.path.join(DATA_DIR, "cache")
os.makedirs(CACHE_DIR, exist_ok=True)


def _load_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fp:
            return json.load(fp)
    except Exception:
        return {}


def _save_json(path: str, obj) -> None:
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(obj, fp, ensure_ascii=False)


def avg_amount_20(dh, code: str, today: str, cache: dict) -> tuple[float | None, str]:
    """近 20 个交易日成交额均值（亿元）。DataHub amount 单位=千元 → /1e5。

    按交易日缓存：同一 today 内第二轮起不再请求 tushare（一天只更新一次）。
    """
    key = ts_code(code)
    hit = (cache.get("avg20") or {}).get(key) or {}
    if hit.get("asof") == today and hit.get("value") is not None:
        return hit["value"], hit.get("last_date", "")
    if dh is None:
        return hit.get("value"), hit.get("last_date", "")
    try:
        from datetime import timedelta
        start = (datetime.strptime(today, "%Y%m%d") - timedelta(days=60)).strftime("%Y%m%d")
        df = dh.get_etf_daily(ts_code=key, start_date=start, end_date=today)
        if df is None or len(df) == 0:
            return hit.get("value"), hit.get("last_date", "")
        df = df.sort_values("trade_date").tail(20)
        val = float(df["amount"].astype(float).mean()) / 1e5
        last = str(df["trade_date"].iloc[-1])
        cache.setdefault("avg20", {})[key] = {"asof": today, "value": val, "last_date": last}
        return val, last
    except Exception as e:
        print("[warn] 20 日均额取数失败 %s：%s" % (code, e))
        return hit.get("value"), hit.get("last_date", "")


def _pro():
    """tushare pro（走 data_hub 全局单例，单 IP 串行，不分散配额）。"""
    try:
        from data_hub.core.tushare_config import get_tushare_pro
        return get_tushare_pro()
    except Exception as e:                                    # pragma: no cover
        print("[warn] tushare 不可用：%s" % e)
        return None


def market_share(day: str) -> dict:
    """某交易日全市场 ETF 份额 {ts_code: 份}，按日缓存到 data/cache/share_YYYYMMDD.json。"""
    path = os.path.join(CACHE_DIR, "share_%s.json" % day)
    data = _load_json(path)
    if isinstance(data, dict) and len(data) >= 200:
        return data
    pro = _pro()
    if pro is None:
        return data if isinstance(data, dict) else {}
    try:
        df = pro.fund_share(trade_date=day)
        if df is None or len(df) == 0:
            return {}
        col = "fd_share" if "fd_share" in df.columns else "fund_share"
        mult = 10000.0 if col == "fd_share" else 1.0    # fd_share 单位=万份
        out = {}
        for code, v in zip(df["ts_code"], df[col]):
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv == fv:
                out[str(code)] = fv * mult
        if len(out) < 200:      # 残缺返回（只回几十条）不写缓存，宁缺勿假
            print("[warn] fund_share(%s) 只回 %d 条，不采信" % (day, len(out)))
            return {}
        _save_json(path, out)
        return out
    except Exception as e:
        print("[warn] 全市场份额取数失败 %s：%s" % (day, e))
        return {}


def share_series(today: str) -> dict:
    """最近两个有份额数据的交易日 → {ts_code: (d_share 亿份, 最新份额日)}。"""
    from datetime import timedelta
    d0 = datetime.strptime(today, "%Y%m%d")
    days = [(d0 - timedelta(days=i)).strftime("%Y%m%d") for i in range(1, 7)]
    got: list[tuple[str, dict]] = []
    for day in days:
        snap = market_share(day)
        if snap:
            got.append((day, snap))
        if len(got) >= 2:
            break
    if not got:
        return {}
    if len(got) == 1:
        return {c: (None, got[0][0]) for c in got[0][1]}
    cur_day, cur, prev = got[0][0], got[0][1], got[1][1]
    return {c: ((v - prev[c]) / 1e8 if c in prev else None, cur_day)
            for c, v in cur.items()}


# ── 判定 ────────────────────────────────────────────────────────────
def judge(rows: list[dict], progress: float) -> dict:
    core = [r for r in rows if r["core"] and r.get("avg20_yi")]
    amount = sum(r["amount_yi"] for r in core)
    base = sum(r["avg20_yi"] for r in core) * progress
    active = sum(r["active_yi"] for r in core)
    ratio = (amount / base) if base > 0 else None
    if ratio is None:
        verdict = "数据不足"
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
            "n_total": len(rows), "n_core": len(core)}


# ── 落库 ────────────────────────────────────────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot(
  ts TEXT, trade_date TEXT, code TEXT, name TEXT, index_name TEXT,
  price REAL, pct REAL, amount_yi REAL, outer REAL, inner REAL,
  active_yi REAL, share_yi REAL, share_date TEXT, d_share_yi REAL,
  flow_yi REAL, scale_yi REAL, avg20_yi REAL, progress REAL, vol_ratio REAL,
  PRIMARY KEY(ts, code));
CREATE TABLE IF NOT EXISTS judge(
  ts TEXT PRIMARY KEY, trade_date TEXT, verdict TEXT,
  core_amount_yi REAL, core_active_yi REAL, core_ratio REAL,
  n_total INTEGER, n_core INTEGER);
CREATE INDEX IF NOT EXISTS idx_snap_code ON snapshot(code, ts);
"""


def save(rows: list[dict], j: dict, progress: float, ts: str) -> None:
    con = sqlite3.connect(DB_PATH)
    try:
        con.executescript(SCHEMA)
        con.executemany(
            "INSERT OR REPLACE INTO snapshot VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(ts, r["trade_date"], r["code"], r["name"], r["index_name"], r["price"],
              r["pct"], r["amount_yi"], r["outer"], r["inner"], r["active_yi"],
              r["share_yi"], r.get("share_date", ""), r.get("d_share_yi"),
              r.get("flow_yi"), r["scale_yi"], r.get("avg20_yi"), progress,
              r.get("vol_ratio")) for r in rows])
        con.execute("INSERT OR REPLACE INTO judge VALUES(?,?,?,?,?,?,?,?)",
                    (ts, rows[0]["trade_date"], j["verdict"], j["core_amount_yi"],
                     j["core_active_yi"], j["core_ratio"], j["n_total"], j["n_core"]))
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
    except Exception as e:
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
        except Exception:
            print("[邮件] 返回不可解析：%s %s" % (out[:200], (p.stderr or "")[:200]))
            return False
    except Exception as e:
        print("[邮件] 发送异常：%s" % e)
        return False


def email_body(rows: list[dict], j: dict, progress: float, ts: str) -> str:
    lines = ["**%s**（快照 %s，交易进度 %d%%）" % (j["verdict"], ts, round(progress * 100)),
             "",
             "核心池成交额 %.2f 亿元，放量倍数 %s，主动净买入 %.2f 亿元" % (
                 j["core_amount_yi"],
                 ("%.2f×" % j["core_ratio"]) if j["core_ratio"] is not None else "—",
                 j["core_active_yi"]),
             "",
             "| ETF | 指数 | 成交额(亿) | 主动净买入(亿) | 涨跌% | 倍数 |",
             "|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda x: -(x["amount_yi"] or 0)):
        lines.append("| %s | %s | %.2f | %+.2f | %+.2f | %s |" % (
            r["name"], r["index_name"], r["amount_yi"], r["active_yi"], r["pct"] or 0,
            ("%.2f×" % r["vol_ratio"]) if r.get("vol_ratio") else "—"))
    lines += ["", "口径：主动净买入 = (外盘−内盘)/(外盘+内盘)×成交额，属二级市场逐笔方向推算；"
                  "份额为交易所 T+1 官方披露；结论仅为量价推测，不构成投资建议。",
              "", "来自 DoMate"]
    return "\n".join(lines)


# ── 主流程 ──────────────────────────────────────────────────────────
def run(probe: bool = False, email_on: bool = True, publish_on: bool = False) -> dict:
    codes = [p["code"] for p in POOL]
    raw = fetch_quotes(codes)
    if probe:
        for c in codes[:2]:
            print(c, raw.get(c))
        return {}

    progress = progress_ratio()
    dh = datahub()
    rows, missed = [], []
    for p in POOL:
        f = raw.get(p["code"])
        if not f or len(f) < 40:
            missed.append(p["code"])
            continue
        r = parse_tx(p["code"], f)
        r["index_name"], r["core"] = p["index"], p["core"]
        rows.append(r)
    if not rows:
        raise RuntimeError("腾讯行情一只都没解析成功（codes=%s）" % codes)

    today = rows[0]["trade_date"]
    avg_cache = _load_json(os.path.join(CACHE_DIR, "avg20.json"))
    shares = share_series(today)
    for r in rows:
        avg20, avg20_date = avg_amount_20(dh, r["code"], today, avg_cache)
        r["avg20_yi"], r["avg20_date"] = avg20, avg20_date
        r["vol_ratio"] = (r["amount_yi"] / (avg20 * progress)) if (avg20 and progress > 0) else None
        d_share, share_date = shares.get(ts_code(r["code"]), (None, ""))
        r["d_share_yi"], r["share_date"] = d_share, share_date
        r["flow_yi"] = (d_share * r["price"]) if (d_share is not None and r["price"]) else None
    _save_json(os.path.join(CACHE_DIR, "avg20.json"), avg_cache)

    j = judge(rows, progress)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if not rows:
        raise RuntimeError("腾讯行情一只都没解析成功（codes=%s）" % codes)
    save(rows, j, progress, ts)

    payload = {"ts": ts, "progress": round(progress, 4), "judge": j,
               "missed": missed,
               "rows": [{k: v for k, v in r.items() if k != "core"} for r in rows]}
    with open(os.path.join(OUT_DIR, "latest.json"), "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=1, default=str)
    # 站点同目录一份，供页面 JS 每 60 秒 fetch 刷新（publish.sh 会一并上传）
    site_json = os.path.join(os.path.dirname(os.path.dirname(HERE)), "etf_fund_watch.json")
    try:
        with open(site_json, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, default=str)
    except OSError as e:
        print("[warn] 站点 JSON 写入失败：%s" % e)

    print("[%s] %s | core 成交额 %.2f 亿 / 倍数 %s / 主动 %+.2f 亿 | %d/%d 只" % (
        ts, j["verdict"], j["core_amount_yi"],
        ("%.2f" % j["core_ratio"]) if j["core_ratio"] is not None else "—",
        j["core_active_yi"], len(rows), len(POOL)))

    if email_on and j["verdict"] == "大概率上班":
        state = os.path.join(DATA_DIR, "email_state.json")
        today = rows[0]["trade_date"]
        sent = {}
        if os.path.exists(state):
            try:
                sent = json.load(open(state, encoding="utf-8"))
            except Exception:
                sent = {}
        if sent.get("last_date") != today:
            ok = send_email("🐕 宽基ETF资金 · 今天国家队大概率上班（%s）" % ts[:16],
                            email_body(rows, j, progress, ts))
            print("[邮件] %s" % ("已发送" if ok else "发送失败"))
            if ok:
                json.dump({"last_date": today, "ts": ts}, open(state, "w", encoding="utf-8"))
    if publish_on:
        publish_site()
    return payload


def publish_site(timeout: int = 300) -> bool:
    """把最新快照推到 Pages（整包重发 index.html + etf_fund_watch.json）。

    · 22:30–22:55 是 build 的发布窗口，直接跳过避让，不抢它的部署；
    · 没有 coze-dev（沙箱 / 未装 CLI）时 publish.sh 走 ALLOW_SKIP，本轮记为跳过；
    · 发布失败只打印，不影响本轮数据与邮件。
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
    ap.add_argument("--no-email", action="store_true")
    ap.add_argument("--publish", action="store_true",
                    help="顺便把站点重发一次（默认不发布：本任务只负责落库 + 报警）")
    a = ap.parse_args()
    run(probe=a.probe, email_on=not a.no_email, publish_on=a.publish)
    return 0


if __name__ == "__main__":
    sys.exit(main())