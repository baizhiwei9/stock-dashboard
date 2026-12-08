# -*- coding: utf-8 -*-
"""京沪楼市监控：取数 + 告警判定（只做数据，不出图不发信）。

用户口径（2026-11-25）
--------------------
- 只盯**北京、上海**；
- 指标：成交面积、成交价（用**挂牌均价**替代）、挂牌数量；
- 任一指标变化 **>10%** 告警；KDJ/MACD 沿用旧口径；**VWAP 突破 ±1σ/±2σ** 也告警；
- 图与邮件在私有任务 `house_watch_chart`（本任务只写 `data/market.json` 快照）。

数据来源与口径
-------------
- 成交面积/套数：网签（`data_hub.house.fetch_all`，北京住建委 + 上海开源归档），**无成交金额**；
- 挂牌均价/挂牌数量：中国房价行情（`creprice_source.py`，移动端才有挂牌套数）；
- 价格序列：70 城房价指数的环比连乘还原形状，按最新挂牌均价锚定 → **近似单价**，
  实测月单独标出（`real_months`），不把回溯段说成逐月实测。

产物
----
- ``data/market.json``   图表任务消费的快照（价格/通道/KDJ/MACD/周度/挂牌/告警）
- ``data/creprice.json`` 挂牌价与挂牌量的月度累积（每跑一次追加当期）
- ``out/latest.json``   本期摘要；``out/alerts.json`` 告警与信号；``out/report.md`` 人读版
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT = os.path.join(HERE, "out")

sys.path.insert(0, HERE)
import creprice_source  # noqa: E402
import indicators as ind  # noqa: E402

try:
    from data_hub import house
except ImportError as exc:                      # 部署机没装 datahub 时给明确提示
    print("[FATAL] 无法 import data_hub.house：%s" % exc, file=sys.stderr)
    print("        需先装 datahub-multi-tier（pip install -e . 或设 PYTHONPATH）", file=sys.stderr)
    raise SystemExit(1)

#: city code → (中文名, 成交口径说明)
CITY_MAP = {"BJ": ("北京", "北京存量房网签（不含商业）"),
            "SH": ("上海", "上海二手网签（含商业车位）")}
WATCH = tuple(CITY_MAP)
#: 新房（商品房）成交面积：统计局月报在 house 库里的键
STAT_AREA_KEY = {"北京": "bj_stat", "上海": "sh_stat"}
VWAP_WINDOW = 12
OVERBOUGHT = (80.0, 100.0)          # K ≥80 或 J ≥100 视为超买
OVERSOLD = (20.0, 0.0)

#: 挂牌数量口径护栏（2026-12-08）。中国房价行情移动端给的「挂牌数量」不是**在售存量**，
#: 量级比京沪真实二手房挂牌存量（十万套级）小 20~30 倍（实测 2026-10 北京 5,869、
#: 上海 6,514），月间波动主要来自采样而非市场。低于下限一律判「数据不全」，
#: 只展示不告警，避免 3,922 套 / -33.17% 这种假信号进告警。
LISTINGS_MIN = {"北京": 50000, "上海": 50000}
LISTINGS_MIN_DEFAULT = 50000


def listings_floor(label):
    """该城市挂牌数量的合理下限（套）。"""
    return LISTINGS_MIN.get(label, LISTINGS_MIN_DEFAULT)


def listings_suspect(label, value):
    """挂牌数量是否不可信 → ``(suspect, 原因)``。"""
    if value is None:
        return True, "无值"
    floor = listings_floor(label)
    if value < floor:
        return True, ("%s 套低于 %s 套下限，疑样本不全/口径不符（该源非在售存量）"
                      % (format(value, ","), format(floor, ",")))
    return False, ""



def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, sort_keys=False)
    os.replace(tmp, path)
    return path


# ────────────────────────────── 取数
def fetch_market(cities=("北京", "上海")):
    """网签（京沪二手）→ 返回 data_hub 的原始结果，失败不影响后续。"""
    try:
        return house.fetch_all(sync_sh=True)
    except Exception as exc:
        return {"cities": {}, "error": "%s: %s" % (type(exc).__name__, exc)}


def fetch_index(verbose=False):
    """70 城房价指数（月度）。它是指数不是价格，这里只用它的环比形状。"""
    try:
        return house.fetch_price(verbose=verbose)
    except Exception as exc:
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}


def fetch_fj_price(verbose=False):
    """房天下月度价格序列：新房成交均价近 6 期 / 二手挂牌参考均价近 12 期。

    没有这一步，图1 的「价格」栏就是空白——``compare_block`` 只读库不抓数，
    新部署机或库空时价格腿永远是空的（2026-12-07 实测踩到）。
    """
    try:
        return house.fetch_fj_price(verbose=verbose)
    except Exception as exc:                    # noqa: BLE001 - 价格抓不到不废整轮
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}


def fetch_creprice(cities=("北京", "上海")):
    """挂牌均价 + 挂牌数量，并与历史合并成月度累积表。"""
    got = creprice_source.fetch(cities=cities)
    hist = _load_json(os.path.join(DATA, "creprice.json"), {})
    for city, rec in (got.get("cities") or {}).items():
        slot = hist.setdefault(city, {})
        slot[rec["month"]] = {**rec, "fetched": got.get("fetched_at")}
    if got.get("cities"):
        _save_json(os.path.join(DATA, "creprice.json"), hist)
    return got, hist


# ────────────────────────────── 判定
def change_items(city, label, basis, threshold, weekly, creprice_hist):
    """三类变化告警：周度面积/套数、月度挂牌价、月度挂牌量。

    返回 ``(alerts, notes)``：挂牌数量低于口径下限时**不进告警**，只写 notes 说明，
    数值仍在快照里展示（``suspect=True``）。
    """
    out, notes = [], []
    full = [w for w in weekly if not w.get("partial") and (w.get("days") or 0) >= 6]
    if len(full) >= 2:
        cur, prev = full[-1], full[-2]
        for metric, key, unit in (("成交面积", "area", "㎡"), ("成交套数", "deals", "套")):
            ch = ind.pct(cur.get(key), prev.get(key))
            if ch is not None and abs(ch) > threshold:
                out.append({"kind": "change", "code": key, "city": city, "label": label,
                            "metric": metric, "unit": unit, "latest": cur.get(key),
                            "prev": prev.get(key), "change_pct": ch,
                            "period": "周 %s" % cur.get("label"),
                            "basis": basis, "basis_detail": "上周 %s" % prev.get("label")})

    tbl = creprice_hist.get(label) or {}
    months = sorted(tbl)
    if months:
        last = tbl[months[-1]] or {}
        ch, detail = None, ""
        if len(months) >= 2:
            ch = ind.pct(last.get("price_yuan"), (tbl[months[-2]] or {}).get("price_yuan"))
            detail = "上期 %s" % months[-2]
        if ch is None:
            ch, detail = last.get("mom_pct"), "源披露环比"
        if ch is not None and abs(ch) > threshold:
            out.append({"kind": "change", "code": "price", "city": city, "label": label,
                        "metric": "挂牌均价", "unit": "元/㎡",
                        "latest": last.get("price_yuan"), "prev": None, "change_pct": ch,
                        "period": "月 %s（挂牌口径）" % months[-1],
                        "basis": "中国房价行情 挂牌均价", "basis_detail": detail})
        lst = [(m, (tbl[m] or {}).get("listings")) for m in months
               if (tbl[m] or {}).get("listings")]
        if len(lst) >= 2:
            ch = ind.pct(lst[-1][1], lst[-2][1])
            if ch is not None and abs(ch) > threshold:
                bad_cur, why_cur = listings_suspect(label, lst[-1][1])
                bad_prev, why_prev = listings_suspect(label, lst[-2][1])
                if bad_cur or bad_prev:
                    notes.append("%s 挂牌数量 %s 套（%s）变化 %+.2f%% 未告警：%s"
                                 % (label, format(lst[-1][1], ","), lst[-1][0], ch,
                                    why_cur or why_prev))
                else:
                    out.append({"kind": "change", "code": "listings", "city": city,
                                "label": label, "metric": "挂牌数量", "unit": "套",
                                "latest": lst[-1][1], "prev": lst[-2][1], "change_pct": ch,
                                "period": "月 %s" % lst[-1][0],
                                "basis": "中国房价行情 月度挂牌套数",
                                "basis_detail": "上期 %s" % lst[-2][0]})
    return out, notes


def signal_items(city, label, months, level, bands, k, d, j, dif, dea, hist):
    """技术信号：KDJ 超买超卖/中轴、MACD 零轴与金死叉、VWAP ±1σ/±2σ 新穿越。"""
    out = []
    if len(level) < 2:
        return out
    p, i = -2, -1
    if k[p] < 50 <= k[i]:
        out.append({"kind": "tech", "code": "kdj_mid_cross_up", "city": city,
                    "label": label, "text": "KDJ 中轴(50)上穿", "period": "月 %s" % months[i]})
    if k[p] > 50 >= k[i]:
        out.append({"kind": "tech", "code": "kdj_mid_cross_down", "city": city,
                    "label": label, "text": "KDJ 中轴(50)下破", "period": "月 %s" % months[i]})
    prev_ob = k[p] >= OVERBOUGHT[0] or j[p] >= OVERBOUGHT[1]
    cur_ob = k[i] >= OVERBOUGHT[0] or j[i] >= OVERBOUGHT[1]
    prev_os = k[p] <= OVERSOLD[0] or j[p] <= OVERSOLD[1]
    cur_os = k[i] <= OVERSOLD[0] or j[i] <= OVERSOLD[1]
    if cur_ob and not prev_ob:
        out.append({"kind": "tech", "code": "kdj_overbought", "city": city, "label": label,
                    "text": "KDJ 进入超买区（K=%.1f J=%.1f）" % (k[i], j[i]),
                    "period": "月 %s" % months[i]})
    if cur_os and not prev_os:
        out.append({"kind": "tech", "code": "kdj_oversold", "city": city, "label": label,
                    "text": "KDJ 进入超卖区（K=%.1f J=%.1f）" % (k[i], j[i]),
                    "period": "月 %s" % months[i]})
    if dif[p] <= 0 < dif[i]:
        out.append({"kind": "tech", "code": "macd_zero_up", "city": city, "label": label,
                    "text": "MACD 零轴上穿", "period": "月 %s" % months[i]})
    if dif[p] >= 0 > dif[i]:
        out.append({"kind": "tech", "code": "macd_zero_down", "city": city, "label": label,
                    "text": "MACD 零轴下破", "period": "月 %s" % months[i]})
    if dif[p] <= dea[p] and dif[i] > dea[i]:
        out.append({"kind": "tech", "code": "macd_golden", "city": city, "label": label,
                    "text": "MACD 金叉", "period": "月 %s" % months[i]})
    if dif[p] >= dea[p] and dif[i] < dea[i]:
        out.append({"kind": "tech", "code": "macd_death", "city": city, "label": label,
                    "text": "MACD 死叉", "period": "月 %s" % months[i]})

    z = [ind.zscore(v, w, s) for v, w, s in zip(level, bands["vwap"], bands["sigma"])]
    if z[-1] is not None and z[-2] is not None:
        for kk, tag in ((1, "1σ"), (2, "2σ")):
            if z[-2] < kk <= z[-1]:
                out.append({"kind": "vwap", "code": "vwap_up_%d" % kk, "city": city,
                            "label": label, "text": "价格上穿 +%s（VWAP 通道）" % tag,
                            "period": "月 %s" % months[-1]})
            if z[-2] > -kk >= z[-1]:
                out.append({"kind": "vwap", "code": "vwap_down_%d" % kk, "city": city,
                            "label": label, "text": "价格下穿 -%s（VWAP 通道）" % tag,
                            "period": "月 %s" % months[-1]})
    return out


# ────────────────────────────── 商品房 vs 二手房
def _stat_area(city):
    """统计局 1-N 月累计商品房销售面积（万㎡）。期次少、不连续就按有的给，不补。"""
    rows = []
    try:
        db = house.store.load(STAT_AREA_KEY[city], "monthly") or {}
    except Exception:
        db = {}
    for period in sorted(db):
        r = db[period] or {}
        if r.get("sales") is None:
            continue
        rows.append({"period": str(r.get("period") or period),
                     "wan_m2": float(r["sales"]), "yoy": r.get("sales_yoy")})
    return rows


def _weekly_area(code, weeks=12):
    """网签周度成交（面积/套数）；不满周带 partial 标记，不冒充整周。"""
    try:
        rows = house.weekly(code, weeks=weeks)
    except Exception:
        return []
    return [{"label": w.get("label"), "start": w.get("start"), "end": w.get("end"),
             "days": w.get("days"), "deals": w.get("deals"), "area": w.get("area"),
             "partial": w.get("partial")} for w in (rows or [])]


def _price_series(city, kind):
    """房天下月度价格（kind: new 新房成交均价 / old 二手挂牌参考均价）。

    异常不再静默吞掉：以前 ``except: return []`` 会让价格腿凭空消失、图上只写
    「没有价格数据」，事后分不清是库空还是取数出错（2026-12-07 实测踩到）。
    """
    ser = house.fj_price_series(city, kind=kind)
    return [{"month": m, "price": v, "mom": mom, "yoy": yoy}
            for m, v, mom, yoy in (ser or [])]


def compare_block():
    """商品房（新房）vs 二手房：成交面积与价格，供出图侧画趋势对照。

    两条腿口径不同，**不相加、不换算成同一口径**：
    - 面积：上海有真周序列（二手 ``SH`` / 一手 ``SH_NEW``，网签按自然周聚合）；
      北京官方只报最新一日 + 当月累计，周/月二手成交缺源，改给统计局 1-N 月
      累计商品房销售面积（期次少，柱状、不连线）；
    - 价格：房天下月度序列 —— 新房=商品住宅成交均价，二手=挂牌房源参考均价（非成交价）。
    缺源就留空并写进 ``notes``，出图侧画「无数据」，不拿别的源补位。
    """
    blk = {"area": {}, "price": {}, "notes": []}

    sh_new, sh_old = _weekly_area("SH_NEW"), _weekly_area("SH")
    if sh_new or sh_old:
        blk["area"]["上海"] = {
            "kind": "weekly", "unit": "㎡", "new": sh_new, "old": sh_old,
            "basis": "网签周度（二手含商业车位；一手=上海一手房网签）"}

    bj_stat, bj_day = _stat_area("北京"), {}
    try:
        db = house.store.load("BJ", "daily") or {}
        if db:
            day = sorted(db)[-1]
            bj_day = {"date": day, **(db[day] or {})}
    except Exception:
        bj_day = {}
    if bj_stat or bj_day:
        blk["area"]["北京"] = {
            "kind": "mixed", "unit": "万㎡/㎡",
            "new_monthly": bj_stat, "old_latest_day": bj_day,
            "basis": "新房=统计局 1-N 月累计商品房销售面积（万㎡）；"
                     "二手=存量房网签，官方只报最新一日（㎡）"}
        blk["notes"].append("北京二手成交周/月序列缺源（官方只给最新一日），"
                            "不拿日频凑周；新房面积仅 %d 期累计口径" % len(bj_stat))

    for city in ("北京", "上海"):
        try:
            new, old = _price_series(city, "new"), _price_series(city, "old")
        except Exception as exc:                    # noqa: BLE001 - 记清楚原因，不静默
            blk["notes"].append("%s 价格腿取数异常（%s: %s）" % (city, type(exc).__name__, exc))
            continue
        if not (new or old):
            blk["notes"].append("%s 价格腿为空：库内 fj_price.json 没有该城数据"
                                "（先跑 python -m data_hub.house fetch-fj-price）" % city)
            continue
        blk["price"][city] = {
            "new": new, "old": old,
            "basis": "新房=房天下商品住宅成交均价；二手=房天下全网挂牌房源参考均价（非成交价）"}

    blk["notes"].append("面积与价格频率不同：面积看周度网签（上海）或统计局累计（北京），"
                        "价格看月度；两城口径不同，不可横比")
    return blk


# ────────────────────────────── 快照
def build_snapshot(threshold=10.0, with_index=True, with_creprice=True, verbose=False):
    asof = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    steps = {}
    if with_index:
        steps["index"] = fetch_index(verbose=verbose)
    if with_creprice:
        steps["fj_price"] = fetch_fj_price(verbose=verbose)   # 价格序列：缺它图1 价格栏只能空白
        got, hist = fetch_creprice()
        steps["creprice"] = got
    else:
        hist = _load_json(os.path.join(DATA, "creprice.json"), {})

    snap = {"asof": asof, "threshold": threshold, "window": VWAP_WINDOW,
            "cities": {}, "alerts": [], "signals": [], "notes": [],
            "suppressed": [], "steps": {}}

    for code in WATCH:
        label, basis = CITY_MAP[code]
        series = house.price(label, months=None)
        weekly = house.weekly(code, weeks=13)
        if len(series) < 24:
            snap["notes"].append("%s：70 城指数不足 24 期，未出图" % label)
            continue
        months = [s["month"] for s in series]
        level = ind.level_from_mom(series)
        cream = ((hist.get(label) or {}) if isinstance(hist, dict) else {})
        anchor_month = sorted(cream)[-1] if cream else None
        anchor_yuan = (cream.get(anchor_month) or {}).get("price_yuan") if anchor_month else None
        scale = (anchor_yuan / level[-1]) if anchor_yuan else 1.0

        deals = {m["month"]: m.get("deals") for m in house.monthly(code, months=240)}
        weights = [deals.get(m) or 0 for m in months]
        bands = ind.vwap_bands(level, weights, window=VWAP_WINDOW)
        k, d, j = ind.kdj(level)
        dif, dea, hist_h = ind.macd(level)
        listing = [{"month": m, "listings": (cream[m] or {}).get("listings"),
                    "price_yuan": (cream[m] or {}).get("price_yuan"),
                    "suspect": listings_suspect(label, (cream[m] or {}).get("listings"))[0]}
                   for m in sorted(cream) if (cream[m] or {}).get("listings")]

        snap["cities"][code] = {
            "label": label, "basis": basis,
            "price": {
                "months": months,
                "values": [None if v is None else round(v * scale) for v in level],
                "anchor": {"month": anchor_month, "price_yuan": anchor_yuan},
                "real_months": [m for m in cream if (cream[m] or {}).get("price_yuan")],
                "window": VWAP_WINDOW, "weighted": bands["weighted"],
                "bands": {kk: [None if v is None else round(v * scale, 1)
                               for v in bands[kk]]
                          for kk in ("vwap", "upper1", "lower1", "upper2", "lower2", "sigma")},
            },
            "kdj": {"k": k, "d": d, "j": j,
                    "last": {"k": k[-1], "d": d[-1], "j": j[-1]}},
            "macd": {"dif": dif, "dea": dea, "hist": hist_h},
            "weekly": [{"label": w.get("label"), "start": w.get("start"),
                        "end": w.get("end"), "days": w.get("days"),
                        "deals": w.get("deals"), "area": w.get("area"),
                        "partial": w.get("partial")} for w in weekly],
            "listing": listing,
        }
        chg, chg_notes = change_items(code, label, basis, threshold, weekly, hist)
        snap["alerts"].extend(chg)
        snap["suppressed"].extend(chg_notes)
        snap["signals"].extend(signal_items(code, label, months, level, bands,
                                            k, d, j, dif, dea, hist_h))
    snap["compare"] = compare_block()
    snap["steps"] = {k: (v if not isinstance(v, dict) else
                         {"ok": v.get("ok"), "error": v.get("error")})
                     for k, v in steps.items()}
    return snap


# ────────────────────────────── 输出
def render_report(snap):
    lines = ["# 京沪楼市监控（%s）" % snap["asof"], "",
             "阈值：变化 >%g%%；VWAP ±1σ/±2σ 新穿越；KDJ 80/20、MACD 零轴与金死叉"
             % snap["threshold"], ""]
    for code, c in (snap.get("cities") or {}).items():
        p = c["price"]
        last = p["values"][-1] if p["values"] else None
        lines.append("## %s（%s）" % (c["label"], c["basis"]))
        lines.append("- 挂牌均价（锚 %s）：%s 元/㎡%s"
                     % (p.get("anchor", {}).get("month") or "-",
                        "-" if last is None else format(int(last), ","),
                        "（实测月 %s）" % "、".join(p.get("real_months") or []) or ""))
        wk = [w for w in c["weekly"] if not w.get("partial")]
        if wk:
            w = wk[-1]
            lines.append("- 周成交：%s　%s ㎡ / %s 套" %
                         (w.get("label"), format(round(w.get("area") or 0, 2), ","),
                          format(w.get("deals") or 0, ",")))
        if c.get("listing"):
            l = c["listing"][-1]
            lines.append("- 挂牌数量：%s 套（%s）%s"
                         % (format(l["listings"], ","), l["month"],
                            "　⚠️ 数据不全，不参与告警" if l.get("suspect") else ""))
        lines.append("")
    chg = [a for a in snap["alerts"]]
    lines.append("## 变化告警（>%g%%）" % snap["threshold"])
    lines += ["- %s %s：%s → %+.2f%%（%s）"
              % (a["label"], a["metric"],
                 "n/a" if a.get("latest") is None else format(a["latest"], ","),
                 a["change_pct"], a["period"]) for a in chg] or ["- 无"]
    lines.append("")
    sup = snap.get("suppressed") or []
    if sup:
        lines.append("## 未告警（数据不全）")
        lines += ["- %s" % x for x in sup]
        lines.append("")
    lines.append("## 技术信号")
    lines += ["- %s %s：%s" % (s["label"], s["period"], s["text"])
              for s in snap["signals"]] or ["- 无"]
    lines.append("")
    lines.append("## 商品房 vs 二手房")
    cmp = snap.get("compare") or {}
    area = cmp.get("area") or {}
    for city in ("北京", "上海"):
        a = area.get(city) or {}
        if a.get("kind") == "weekly":
            old = [w for w in a.get("old") or [] if not w.get("partial") and w.get("area")]
            new = [w for w in a.get("new") or [] if not w.get("partial") and w.get("area")]
            if old:
                lines.append("- %s二手周成交：%s　%.2f 万㎡（%s 套）"
                             % (city, old[-1]["label"], old[-1]["area"] / 1e4,
                                format(old[-1].get("deals") or 0, ",")))
            if new:
                lines.append("- %s一手周成交：%s　%.2f 万㎡（%s 套）"
                             % (city, new[-1]["label"], new[-1]["area"] / 1e4,
                                format(new[-1].get("deals") or 0, ",")))
        elif a:
            nm = a.get("new_monthly") or []
            if nm:
                lines.append("- %s商品房累计销售面积：%s　%.2f 万㎡（同比 %s）"
                             % (city, nm[-1]["period"], nm[-1]["wan_m2"],
                                "-" if nm[-1].get("yoy") is None
                                else "%+.1f%%" % nm[-1]["yoy"]))
            day = a.get("old_latest_day") or {}
            if day.get("area"):
                lines.append("- %s二手网签（仅最新一日，%s）：%.2f 万㎡（%s 套）"
                             % (city, day.get("date"), day["area"] / 1e4,
                                format(day.get("deals") or 0, ",")))
    price = cmp.get("price") or {}
    for city in ("北京", "上海"):
        p = price.get(city) or {}
        for kind, label in (("new", "新房成交均价"), ("old", "二手挂牌参考均价")):
            rows = p.get(kind) or []
            if rows:
                lines.append("- %s%s（%s）：%s 元/㎡"
                             % (city, label, rows[-1]["month"],
                                format(int(rows[-1]["price"]), ",")))
    if not (area or price):
        lines.append("- 无（统计局/房天下源未取到）")
    for n in cmp.get("notes") or []:
        lines.append("- 口径：%s" % n)
    lines.append("")
    lines.append("## 口径")
    lines.append("- 成交=网签（北京不含商业、上海含商业车位，京沪不可横比）；网签无成交金额，推不出成交单价。")
    lines.append("- 价格=挂牌均价（要价口径）；红点为实测月，更早为 70 城指数形态回溯，非逐月实测。")
    lines.append("- 挂牌数量=中国房价行情移动端月度挂牌套数；该源非在售存量（量级小 20~30 倍），"
                 "低于 5 万套判数据不全，只展示不告警。")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="京沪楼市监控取数与判定")
    ap.add_argument("--threshold", type=float, default=10.0)
    ap.add_argument("--skip-net", action="store_true", help="不抓网签（用库内已有）")
    ap.add_argument("--skip-index", action="store_true", help="不抓 70 城指数")
    ap.add_argument("--skip-creprice", action="store_true", help="不抓挂牌价/量（用本地累积）")
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args(argv)

    steps = {}
    if not a.skip_net:
        res = fetch_market()
        steps["market"] = {c: v for c, v in (res.get("cities") or {}).items()
                           if isinstance(v, dict)}
        if res.get("error"):
            steps["market_error"] = res["error"]

    snap = build_snapshot(threshold=a.threshold, with_index=not a.skip_index,
                          with_creprice=not a.skip_creprice, verbose=a.verbose)
    snap["steps"].update({k: v for k, v in steps.items() if k != "market_error"})
    if steps.get("market_error"):
        snap["notes"].append("网签取数失败：%s" % steps["market_error"])

    os.makedirs(DATA, exist_ok=True)
    os.makedirs(OUT, exist_ok=True)
    _save_json(os.path.join(DATA, "market.json"), snap)
    _save_json(os.path.join(OUT, "latest.json"),
               {"asof": snap["asof"], "cities": list(snap["cities"]),
                "alerts": len(snap["alerts"]), "signals": len(snap["signals"]),
                "threshold": snap["threshold"], "steps": snap["steps"],
                "notes": snap["notes"]})
    _save_json(os.path.join(OUT, "alerts.json"),
               {"asof": snap["asof"], "alerts": snap["alerts"], "signals": snap["signals"]})
    with open(os.path.join(OUT, "report.md"), "w", encoding="utf-8") as f:
        f.write(render_report(snap))
    print(render_report(snap))
    return 0 if snap["cities"] else 1


if __name__ == "__main__":
    raise SystemExit(main())