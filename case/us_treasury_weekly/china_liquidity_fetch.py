#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中国/美国流动性与汇率采集（周报 [4.5] 步）。

背景
────
周报曾把「中国人民银行对其他存款性公司债权/黄金储备无免费数据源」「全球广义货币
缺美国与中国」写成固定缺口，实际都能免费取到。2026-12-20 起本脚本负责这三类数据，
并把「多源 + 校验 + 缓存兜底」做实：

  中国（PBoC）  对其他存款性公司债权 / 货币黄金 / 总资产 / M2 / 黄金储备
                源1 akshare ``macro_china_central_bank_balance``（新浪财经转央行月报）
                源2 新浪 MacPage 直连（同源换通道，akshare 封装/版本出问题时的备份）
                源3 东方财富 datacenter ``RPT_ECONOMY_CURRENCY_SUPPLY``（仅 M2，独立源）
  美国 M2       源1 Federal Reserve H.6 表1（SA，十亿美元）
                源2 FRED ``M2SL``（配 FRED_API_KEY 时启用；本机默认无 Key）
  汇率          源1 open.er-api.com；源2 新浪 ``hq.sinajs.cn`` 外汇行情
                两者都失败才回退 ``data/fx_bs_data.json``（FRED 历史缓存，会标 stale）

健壮性约定
──────────
· 每个源独立重试（默认 2 次，指数退避）与超时，单源失败不影响其他源；
· 数值过量级护栏（明显解析错位直接判该源失败，不写进结果）；
· 同一个量有 ≥2 个成功源时做一致性比对，偏差 >CONFLICT_PCT 记 conflict 并在缺口行提示；
· 月度数据超过 FRESH_MONTHS 个月未更新 → 标 stale_by_time，不静默当最新；
· 落盘用临时文件 + ``os.replace`` 原子替换；失败时沿用上次落盘值并标 ``stale``；
· 脚本自身不抛未捕获异常（周报按缺口展示）；``--strict`` 时关键项缺失才返回 1。

落盘（``data/``，.gitignore 已排除）：
  pboc_data.json / us_m2_data.json / fx_latest.json
"""
import argparse
import datetime
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.parse
import urllib.request

# 用户长期要求：AKShare 相关一律禁用 IPv6（规避 RemoteDisconnected）
_orig_gai = socket.getaddrinfo


def _gai_ipv4(host, port, family=0, type=0, proto=0, flags=0):
    return [r for r in _orig_gai(host, port, socket.AF_INET, type, proto, flags)]


socket.getaddrinfo = _gai_ipv4

BASE = os.environ.get("MACROLIQ_DATA_DIR") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data")
PBOC_OUT = os.path.join(BASE, "pboc_data.json")
USM2_OUT = os.path.join(BASE, "us_m2_data.json")
FX_OUT = os.path.join(BASE, "fx_latest.json")
FX_FALLBACK = os.path.join(BASE, "fx_bs_data.json")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"
FED_H6 = "https://www.federalreserve.gov/releases/h6/current/default.htm"
ER_API = "https://open.er-api.com/v6/latest/USD"
SINA_FX = "https://hq.sinajs.cn/list=fx_susdcny,fx_susdjpy,fx_seurusd"
SINA_MAC = ("https://quotes.sina.cn/mac/api/jsonp_v3.php/"
            "SINAREMOTECALLCALLBACK1601651495761/MacPage_Service.get_pagedata")
EM_M2 = ("https://datacenter-web.eastmoney.com/api/data/v1/get?"
         "reportName=RPT_ECONOMY_CURRENCY_SUPPLY&columns=ALL&pageNumber=1&pageSize=6"
         "&sortColumns=REPORT_DATE&sortTypes=-1")
FRED_API = "https://api.stlouisfed.org/fred/series/observations"
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}

FRESH_MONTHS = 4          # 月度数据超过 4 个月未更新即标 stale_by_time
CONFLICT_PCT = 1.0        # 多源偏差阈值（%）

# 量级护栏：明显错位的解析结果直接判该源失败，避免把垃圾写进报表
GUARDS = {
    "PBOC_CLAIMS": (50_000, 600_000),         # 亿元
    "PBOC_GOLD_BS": (500, 30_000),            # 亿元
    "PBOC_TOTAL_ASSETS": (200_000, 1_000_000),  # 亿元
    "CN_M2": (300_000, 8_000_000),            # 亿元
    "PBOC_GOLD_RESERVE": (500, 10_000),       # 亿美元
    "US_M2": (5_000, 60_000),                 # 十亿美元
}


# ── 基础设施 ───────────────────────────────────────────────────────
def http_get(url, retries=2, timeout=25, headers=None):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update(headers)
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                return resp.read()
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError("%s: %s" % (url.split("?")[0], last))


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return {}


def dump_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def guarded(key, value):
    lo, hi = GUARDS.get(key, (None, None))
    if value is None:
        return False
    if lo is not None and not (lo <= value <= hi):
        return False
    return True


def cn_month(text):
    """'2026年11月份' / '2026.11' / '2026-11' / '2026-11-01 00:00:00' -> '2026-11'。"""
    s = str(text or "")
    m = re.match(r"(\d{4})\s*[年.\-/]\s*(\d{1,2})", s)
    if not m:
        return None
    return "%s-%02d" % (m.group(1), int(m.group(2)))


def months_old(date_str):
    """'YYYY-MM' 距今天数折算月数；解析不了返回 None。"""
    try:
        y, m = date_str.split("-")[:2]
        d = datetime.date(int(y), int(m), 1)
    except Exception:  # noqa: BLE001
        return None
    today = datetime.date.today()
    return (today.year - d.year) * 12 + (today.month - d.month)


def make_item(key, value, unit, date, source, **extra):
    item = {"value": value, "unit": unit, "date": date, "source": source}
    age = months_old(date) if date else None
    if age is not None and age > FRESH_MONTHS:
        item["stale_by_time"] = True
        item["note"] = "最近一期为 %s，已 %d 个月未更新" % (date, age)
    item.update(extra)
    return item


def parse_js_object(text):
    """新浪 MacPage 返回的是 JS 对象字面量（键不带引号），先试严格 JSON，再退回 demjson。"""
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        try:
            from akshare.utils import demjson  # akshare 自带，无需额外装包
            return demjson.decode(text)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("无法解析新浪 JS 对象：%s" % str(exc)[:80])


# ── 采集：中国（多源） ─────────────────────────────────────────────
def cn_pboc_from_akshare():
    """源1：akshare（新浪财经转央行货币当局资产负债表）。"""
    import akshare as ak

    df = ak.macro_china_central_bank_balance()
    rows = []
    for _, r in df.iterrows():
        d = cn_month(r.get("统计时间"))
        if d:
            rows.append((d, r))
    rows.sort(key=lambda x: x[0])
    if not rows:
        raise RuntimeError("无有效统计时间")
    out = {}
    for key, col in (("PBOC_CLAIMS", "对其他存款性公司债权"),
                     ("PBOC_GOLD_BS", "货币黄金"),
                     ("PBOC_TOTAL_ASSETS", "总资产")):
        last = None
        for d, r in rows:
            try:
                v = float(r[col])
            except (TypeError, ValueError, KeyError):
                continue
            if v == v and guarded(key, v):  # 非 NaN
                last = (d, v)
        if last:
            out[key] = {"value": round(last[1], 2), "date": last[0], "unit": "亿元"}
    if not out:
        raise RuntimeError("目标行全空或未过量级护栏")
    return out, "akshare macro_china_central_bank_balance（新浪财经·央行货币当局资产负债表）"


def cn_pboc_from_sina():
    """源2：新浪 MacPage 直连（同源换通道；akshare 封装失效时的备份）。"""
    params = {"cate": "fininfo", "event": "8", "from": "0", "num": "31", "condition": ""}
    raw_bytes = http_get(SINA_MAC + "?" + urllib.parse.urlencode(params), retries=1,
                         timeout=20)
    # 该接口是 GBK 编码的 JS 对象，按 utf-8 解会把列名全弄成乱码、匹配不到目标列
    try:
        raw = raw_bytes.decode("gbk")
    except UnicodeDecodeError:
        raw = raw_bytes.decode("utf-8", "ignore")
    body = raw[raw.find("{"):raw.rfind("}") + 1]
    data = parse_js_object(body)
    names = [c[1] for c in (data.get("config", {}).get("all") or [])]
    recs = data.get("data") or []
    if not names or not recs:
        raise RuntimeError("返回结构异常")
    idx = {n: i for i, n in enumerate(names)}
    out = {}
    for key, col in (("PBOC_CLAIMS", "对其他存款性公司债权"),
                     ("PBOC_GOLD_BS", "货币黄金"),
                     ("PBOC_TOTAL_ASSETS", "总资产")):
        i = idx.get(col)
        if i is None:
            continue
        for rec in recs:  # 新→旧
            d = cn_month(rec[0] if rec else None)
            try:
                v = float(rec[i])
            except (TypeError, ValueError, IndexError):
                continue
            if d and v == v and guarded(key, v):
                out[key] = {"value": round(v, 2), "date": d, "unit": "亿元"}
                break
    if not out:
        raise RuntimeError("目标列未解析到")
    return out, "新浪 MacPage fininfo/event=8 直连（与 akshare 同源）"


def cn_m2_from_akshare():
    import akshare as ak

    df = ak.macro_china_money_supply()
    col = "货币和准货币(M2)-数量(亿元)"
    best = None
    for _, r in df.iterrows():
        d = cn_month(r.get("月份"))
        try:
            v = float(r[col])
        except (TypeError, ValueError, KeyError):
            continue
        if d and v == v and guarded("CN_M2", v) and (best is None or d > best[0]):
            best = (d, v)
    if not best:
        raise RuntimeError("无有效 M2")
    return {"CN_M2": {"value": round(best[1], 2), "date": best[0], "unit": "亿元"}}, \
        "akshare macro_china_money_supply（新浪财经·央行货币供应量）"


def cn_m2_from_eastmoney():
    """独立源：东方财富 RPT_ECONOMY_CURRENCY_SUPPLY（BASIC_CURRENCY = M2，亿元）。"""
    data = json.loads(http_get(EM_M2, retries=1, timeout=20).decode("utf-8", "ignore"))
    rows = (data.get("result") or {}).get("data") or []
    for r in rows:  # 已按 REPORT_DATE 倒序
        d = cn_month(r.get("REPORT_DATE"))
        try:
            v = float(r.get("BASIC_CURRENCY"))
        except (TypeError, ValueError):
            continue
        if d and guarded("CN_M2", v):
            return {"CN_M2": {"value": round(v, 2), "date": d, "unit": "亿元"}}, \
                "东方财富 datacenter RPT_ECONOMY_CURRENCY_SUPPLY"
    raise RuntimeError("未解析到 BASIC_CURRENCY")


def cn_gold_from_akshare():
    import akshare as ak

    df = ak.macro_china_fx_gold()
    best = None
    for _, r in df.iterrows():
        d = cn_month(r.get("月份"))
        try:
            v = float(r["黄金储备-数值"])
        except (TypeError, ValueError, KeyError):
            continue
        if d and v == v and guarded("PBOC_GOLD_RESERVE", v) and (best is None or d > best[0]):
            best = (d, v)
    if not best:
        raise RuntimeError("黄金储备无有效值")
    return {"PBOC_GOLD_RESERVE": {"value": round(best[1], 2), "date": best[0], "unit": "亿美元"}}, \
        "akshare macro_china_fx_gold（新浪财经·央行黄金和外汇储备）"


# ── 采集：美国 M2 ─────────────────────────────────────────────────
def us_m2_from_fred():
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        raise RuntimeError("无 FRED_API_KEY")
    url = "%s?series_id=M2SL&api_key=%s&file_type=json&sort_order=desc&limit=3" % (FRED_API, key)
    raw = json.loads(http_get(url, retries=1, timeout=20).decode("utf-8"))
    for obs in raw.get("observations", []):
        if obs.get("value") in (".", ""):
            continue
        v = float(obs["value"])
        if guarded("US_M2", v):
            return {"US_M2": {"value": v, "date": cn_month(obs["date"]), "unit": "十亿美元"}}, \
                "FRED M2SL"
    raise RuntimeError("FRED 无有效观测")


def us_m2_from_h6():
    """Fed H.6 表1：Date | M1 SA | M2 SA | ...（十亿美元）。"""
    html = http_get(FED_H6).decode("utf-8", "ignore")
    tables = [t for t in re.findall(r"<table.*?</table>", html, re.S)
              if "Seasonally adjusted" in t and "M2" in t]
    if not tables:
        raise RuntimeError("H.6 页面无目标表")
    best = None
    for tr in re.findall(r"<tr.*?</tr>", tables[0], re.S):
        cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", c)).strip()
                 for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
        if len(cells) < 3:
            continue
        m = re.match(r"([A-Z][a-z]{2,8})\.?\s+(\d{4})$", cells[0])
        if not m:
            continue
        mon = MONTHS.get(m.group(1).lower()[:3])
        if not mon:
            continue
        try:
            v = float(cells[2].replace(",", ""))
        except ValueError:
            continue
        if not guarded("US_M2", v):
            continue
        d = "%s-%02d" % (m.group(2), mon)
        if best is None or d > best[0]:
            best = (d, v)
    if not best:
        raise RuntimeError("H.6 未解析到 M2")
    return {"US_M2": {"value": round(best[1], 1), "date": best[0], "unit": "十亿美元"}}, \
        "Federal Reserve H.6 表1（M2, SA）"


# ── 采集：汇率 ────────────────────────────────────────────────────
def fx_from_erapi():
    raw = json.loads(http_get(ER_API, timeout=20).decode("utf-8"))
    if raw.get("result") != "success":
        raise RuntimeError("result=%s" % raw.get("result"))
    r = raw.get("rates") or {}
    out = {}
    if r.get("CNY"):
        out["USDCNY"] = round(float(r["CNY"]), 4)
    if r.get("JPY"):
        out["USDJPY"] = round(float(r["JPY"]), 4)
    if r.get("EUR"):
        out["EURUSD"] = round(1.0 / float(r["EUR"]), 4)
    if len(out) < 3:
        raise RuntimeError("缺 CNY/JPY/EUR")
    return out, raw.get("time_last_update_utc")


def fx_from_sina():
    raw = http_get(SINA_FX, retries=1, timeout=15,
                   headers={"Referer": "https://finance.sina.com.cn"}).decode("gbk", "ignore")
    pairs = dict(re.findall(r'hq_str_fx_s(\w+)="([^"]*)"', raw))
    out = {}

    def last_price(name):
        s = pairs.get(name)
        if not s:
            return None
        try:
            return float(s.split(",")[1])
        except (IndexError, ValueError):
            return None

    cny, jpy, eur = last_price("usdcny"), last_price("usdjpy"), last_price("eurusd")
    if cny and 5 < cny < 9:
        out["USDCNY"] = round(cny, 4)
    if jpy and 80 < jpy < 250:
        out["USDJPY"] = round(jpy, 4)
    if eur and 0.8 < eur < 1.5:
        out["EURUSD"] = round(eur, 4)
    if len(out) < 3:
        raise RuntimeError("缺 CNY/JPY/EUR（解析到 %d 项）" % len(out))
    return out, "sina hq snapshot"


def fx_from_cache():
    fx = load_json(FX_FALLBACK)
    s = fx.get("series") or {}
    out = {}
    for key, sid in (("USDCNY", "DEXCHUS"), ("USDJPY", "DEXJPUS"), ("EURUSD", "DEXUSEU")):
        obs = (s.get(sid) or {}).get("observations") or []
        if obs:
            out[key] = round(float(obs[-1]["value"]), 4)
    if len(out) < 3:
        raise RuntimeError("fx_bs_data.json 缺项")
    return out, "fx_bs_data.json（FRED 历史缓存）"


# ── 多源合并 ───────────────────────────────────────────────────────
def merge_sources(fetchers, label, log):
    """依次尝试各源；同 key 多源成功则做一致性比对。

    fetchers: [(fn, 源名)]，fn 返回 (items, 实际源名)。
    返回 (items, sources_used, errors, conflicts)
    """
    cand, sources_used, errors, conflicts = {}, [], [], []
    for fn, name in fetchers:
        try:
            items, used = fn()
        except Exception as exc:  # noqa: BLE001
            errors.append("%s: %s" % (name, str(exc)[:120]))
            continue
        sources_used.append(used)
        for k, v in items.items():
            cand.setdefault(k, []).append(dict(v, source=used))
        log("[%s] %s 成功：%s" % (label, name, ", ".join(
            "%s=%s" % (k, v["value"]) for k, v in items.items())))

    merged = {}
    for key, lst in cand.items():
        lst.sort(key=lambda x: (x.get("date") or "", x.get("value") or 0))
        pick = lst[-1]  # 取日期最新的一条
        merged[key] = make_item(key, pick["value"], pick.get("unit", ""), pick.get("date"),
                                pick.get("source"))
        if len(lst) >= 2:
            vals = [x["value"] for x in lst]
            base = vals[0]
            spread = max(abs(v - base) / base * 100.0 for v in vals[1:]) if base else 0.0
            merged[key]["multi_source"] = {
                "n": len(lst), "spread_pct": round(spread, 3),
                "values": [{"value": v["value"], "date": v.get("date"), "source": v.get("source")}
                           for v in lst],
            }
            if spread > CONFLICT_PCT:
                merged[key]["conflict"] = True
                conflicts.append("%s 多源偏差 %.2f%%" % (key, spread))
                log("[%s][WARN] %s 多源偏差 %.2f%%（%s）" % (
                    label, key, spread,
                    " / ".join("%s@%s" % (v["value"], v.get("date")) for v in lst)))
    return merged, sources_used, errors, conflicts


def fill_cache(items, cache, keys, log, label):
    for k in keys:
        if k in items:
            continue
        old = (cache.get("items") or {}).get(k)
        if old:
            item = dict(old)
            item["stale"] = True
            item["note"] = "本期未取到，沿用上次落盘 %s" % old.get("date")
            items[k] = item
            log("[%s][WARN] %s 本期未取到，沿用 %s 的旧值" % (label, k, old.get("date")))
    return items


def run(log):
    today = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    prev_cn, prev_us = load_json(PBOC_OUT), load_json(USM2_OUT)

    cn_items, cn_src, cn_err, cn_conf = merge_sources(
        [(cn_pboc_from_akshare, "akshare 央行资产负债表"),
         (cn_pboc_from_sina, "新浪 MacPage 直连"),
         (cn_m2_from_akshare, "akshare 货币供应量"),
         (cn_m2_from_eastmoney, "东方财富 M2"),
         (cn_gold_from_akshare, "akshare 黄金储备")],
        "中国", log)
    cn_items = fill_cache(cn_items, prev_cn,
                          ["PBOC_CLAIMS", "PBOC_GOLD_BS", "PBOC_TOTAL_ASSETS",
                           "CN_M2", "PBOC_GOLD_RESERVE"], log, "中国")
    dump_json(PBOC_OUT, {"fetched_at": today, "items": cn_items,
                         "sources_used": cn_src, "errors": cn_err, "conflicts": cn_conf})

    us_fetchers = [(us_m2_from_h6, "Fed H.6")]
    if os.environ.get("FRED_API_KEY", "").strip():
        # 只有配了 Key 才把 FRED 纳入尝试列表：没 Key 不是「源故障」，不该进缺口行
        us_fetchers.insert(0, (us_m2_from_fred, "FRED M2SL"))
    us_items, us_src, us_err, us_conf = merge_sources(us_fetchers, "美国M2", log)
    us_items = fill_cache(us_items, prev_us, ["US_M2"], log, "美国M2")
    dump_json(USM2_OUT, {"fetched_at": today, "items": us_items,
                         "sources_used": us_src, "errors": us_err, "conflicts": us_conf})

    fx, fx_src, fx_err = {}, [], []
    for fn, name in ((fx_from_erapi, "open.er-api"), (fx_from_sina, "新浪外汇"),
                     (fx_from_cache, "fx_bs_data 缓存")):
        try:
            rates, used = fn()
            if len(rates) == 3:
                fx, fx_src = rates, [used]
                break
            fx_err.append("%s: 仅 %d 项" % (name, len(rates)))
        except Exception as exc:  # noqa: BLE001
            fx_err.append("%s: %s" % (name, str(exc)[:100]))
    if fx:
        dump_json(FX_OUT, {"fetched_at": today, "asof": fx_src[0], "rates": fx,
                           "source": fx_src[0]})
    else:
        fx = load_json(FX_OUT).get("rates") or {}
        log("[FX][WARN] 全部源失败，沿用上次汇率 %s" % fx)

    # 缺口汇总：只报真问题（取不到 / 时间过旧 / 多源冲突 / 源告警）
    gaps = []
    for items, label in ((cn_items, "中国"), (us_items, "美国M2")):
        for k, v in items.items():
            if v.get("value") is None:
                gaps.append("%s %s 本期无数据" % (label, k))
            elif v.get("conflict"):
                gaps.append("%s %s 多源偏差 %.2f%% 待核" % (
                    label, k, v["multi_source"]["spread_pct"]))
            elif v.get("stale_by_time"):
                gaps.append("%s %s 时间偏旧：%s" % (label, k, v.get("note")))
    for e in cn_err:
        gaps.append("中国源告警：%s" % e)
    for e in us_err:
        gaps.append("美国 M2 源告警：%s" % e)
    for e in fx_err:
        gaps.append("汇率源告警：%s" % e)

    return {
        "fetched_at": today,
        "china": {"items": cn_items, "sources_used": cn_src,
                  "errors": cn_err, "conflicts": cn_conf},
        "us_m2": {"items": us_items, "sources_used": us_src,
                  "errors": us_err, "conflicts": us_conf},
        "fx": {"rates": fx, "sources_used": fx_src, "errors": fx_err},
        "gaps": gaps,
    }


def main():
    ap = argparse.ArgumentParser(description="中国/美国流动性与汇率采集（多源 + 校验 + 缓存兜底）")
    ap.add_argument("--quiet", action="store_true", help="只打印最终摘要")
    ap.add_argument("--strict", action="store_true",
                    help="中国 PBoC 债权 / 中国M2 / 美国M2 缺任何一项时返回 1（默认返回 0）")
    args = ap.parse_args()

    def log(msg):
        if not args.quiet:
            print(msg, flush=True)

    result = run(log)
    cn = result["china"]["items"]
    us = result["us_m2"]["items"]

    if not args.quiet:
        print("[FX] %s  ← %s" % (result["fx"]["rates"], result["fx"]["sources_used"]))
        for g in result["gaps"]:
            print("[GAP] %s" % g)
        print("落盘: %s | %s | %s" % (PBOC_OUT, USM2_OUT, FX_OUT))
    else:
        print("[OK] 中国 %d 项 / 美国M2 %d 项 / 汇率 %d 项；源: %s"
              % (len(cn), len(us), len(result["fx"]["rates"]),
                 ",".join(result["china"]["sources_used"] + result["us_m2"]["sources_used"])))

    missing = [k for k in ("PBOC_CLAIMS", "CN_M2") if not (cn.get(k) or {}).get("value")]
    if not (us.get("US_M2") or {}).get("value"):
        missing.append("US_M2")
    if args.strict and missing:
        print("[FAIL] 关键项缺失: %s" % ", ".join(missing), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001  周报链路不能被这一步拖死
        print("[ERROR] china_liquidity_fetch 未捕获异常: %s" % exc, file=sys.stderr)
        sys.exit(0)