# -*- coding: utf-8 -*-
try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
    from tasks._shared.csv_cache import read_csv_cached
"""缠论（均线版）周度方向预测 · 多级别联立 · 五大宽基指数

标的：上证50(sh000016) / 沪深300(sh000300) / 中证500(sh000905) / 中证1000(sh000852) / 科创50(sh000688)
报告与卡片对外只保留两个方向层级：日线级别=DP（日线纯口径）、多级别联立=T4；
其余日线口径与联立口径仍然计算，仅用于历史命中率对照，不进入对外输出。

决策日：每周五收盘（当周五非交易日则该周自动跳过）——沿用用户确认的"每周五取决策日"口径
预测目标：决策日 T 收盘 -> 未来第 5 个交易日收盘方向（H=5，即"下周涨跌"）

口径：完全沿用既有权威内核 chan_ma_backtest
  均线 MA5/10/20 + MACD(10,25,9)、MA10 均线笔、四判据背驰(>=2 条)、一/二/三买判定
  级别：日线（定向）+ 60 分（结构/买点）+ 30 分（力度）；已剔除 30 分钟以下级别
全部逐日因果（只用截至 T 收盘的已完成笔），无前视。

窗口分层（因分钟数据可得区间不同）：
  日线窗口     日线数据可回溯到 2020-08；决策日自 DAY_START=2022-01-01 起（周五口径）
  60分窗口     60 分钟数据可得区间（新浪，2025-04 起）→ 口径 A/AF/R2/S1/T1/T4
  30分窗口     60+30 分钟同时可得（新浪 30 分 2026-01 起）→ 全部 11 口径
"""
import os, sys, json, datetime as _dt
from math import comb
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
CHAN_DIR = os.path.abspath(os.path.join(HERE, "..", "chan_ma_backtest"))
sys.path.insert(0, CHAN_DIR)

from chan_ma import add_indicators
from run_minute_level import (prep, signal_pure, signal_daily_anchor, confirm, combine,
                              ma_align, last_idx_on_or_before, bi_start_of, strength, probs,
                              WARMUP_BARS, DIV_OK)
from buy_points import classify

DATA = os.path.join(HERE, "data")
OUT = os.path.join(HERE, "out")
os.makedirs(OUT, exist_ok=True)

INDICES = {"sh000016": "上证50", "sh000300": "沪深300", "sh000905": "中证500",
           "sh000852": "中证1000", "sh000688": "科创50"}
DAY_START = "2022-01-01"
WARMUP_DAILY = 20
H = 5


def outward(v):
    """对外展示口径：只保留 看多 / 看空 / 震荡 三种明确表述。"""
    return {"偏多": "看多", "偏空": "看空", "震荡": "震荡"}.get(str(v), str(v))


def next_week_label(last_friday_iso):
    """决策日（周五）之后的下一周 5 个交易日（周一~周五）区间标签。"""
    f = _dt.date.fromisoformat(str(last_friday_iso))
    days, d = [], f + _dt.timedelta(days=1)
    while len(days) < 5:
        if d.weekday() < 5:
            days.append(d)
        d += _dt.timedelta(days=1)
    return f"{days[0].isoformat()} ~ {days[-1].isoformat()}"

DAILY_COLS = [
    ("DP",  "clsDP",  "日线纯口径（日线定向+日线结构）"),
    ("DPF", "clsDPF", "DP + 日线均线排列确认"),
    ("DB",  "clsDB",  "DP + 日线买点（看多仅二买/三买）"),
    ("DBF", "clsDBF", "DB + 日线均线排列确认"),
    ("DT",  "clsDT",  "日线趋势×日线买点（看多仅二买/三买）"),
    ("DTF", "clsDTF", "DT + 日线均线排列确认"),
]
# 仅依赖 日线 + 60分 的口径
ML60_COLS = [
    ("A",  "clsA",  "口径A（日线定向+60分结构，基准）"),
    ("AF", "clsAF", "口径A + 日线均线排列确认"),
    ("R2", "clsR2", "双级别共振（日线×60分，硬共振）"),
    ("S1", "clsS1", "分工联立+次级别买点（看多仅二买/三买）"),
    ("T1", "clsT1", "趋势+买点联立（日线趋势×60分二买/三买）"),
    ("T4", "clsT4", "趋势+买点联立（看空用「60分下跌未底背驰」）"),
]
# 需要 30 分（三级完整联立）
ML30_COLS = ML60_COLS[:-2] + [
    ("R3", "clsR3", "三级别共振（日线×60分×30分，硬共振）"),
    ("S2", "clsS2", "分工联立+次级别力度（30分不反向背驰）"),
    ("S3", "clsS3", "分工联立+买点+力度"),
    ("T2", "clsT2", "三级完整联立（T1+30分力度）"),
    ("T3", "clsT3", "三级买点联立（日线趋势×60分买点×30分买点）"),
] + [("T1", "clsT1", "趋势+买点联立（日线趋势×60分二买/三买）"),
     ("T4", "clsT4", "趋势+买点联立（看空用「60分下跌未底背驰」）")]


def binom_two_sided(k, n, p0=0.5):
    if n == 0:
        return None
    pk = comb(n, k) * (p0 ** k) * ((1 - p0) ** (n - k))
    tot = 0.0
    for i2 in range(n + 1):
        pi = comb(n, i2) * (p0 ** i2) * ((1 - p0) ** (n - i2))
        if pi <= pk + 1e-12:
            tot += pi
    return round(min(1.0, tot), 4)


def level_type(ctx, j):
    return classify(ctx["df"], ctx["df"]["hist"].to_numpy(float), ctx["bi"], j)[0]


def pick(cu, cd):
    if cu:
        return "偏多"
    if cd:
        return "偏空"
    return "震荡"


def run_index(code, name):
    D = prep(add_indicators(read_csv_cached(os.path.join(DATA, f"{code}_daily.csv"), parse_dates=["datetime"])))
    L = {k: prep(add_indicators(read_csv_cached(os.path.join(DATA, f"{code}_{k}min.csv"), parse_dates=["datetime"])))
         for k in ("60", "30")}

    END = os.environ.get("CHAN_END")
    if END:
        e = pd.Timestamp(END)
        D["df"] = D["df"][D["df"]["datetime"] <= e].reset_index(drop=True)
        D = prep(D["df"])
        for k in L:
            L[k]["df"] = L[k]["df"][L[k]["df"]["datetime"] <= e + pd.Timedelta(hours=23, minutes=59)].reset_index(drop=True)
            L[k] = prep(L[k]["df"])

    ddf = D["df"]; dts = D["dates"]; n = len(ddf)
    dstart = pd.Timestamp(DAY_START)

    def fwd(i, h):
        if i + h >= n:
            return None
        return int(float(ddf["close"].iloc[i + h]) > float(ddf["close"].iloc[i]))

    rows = []
    for i in range(n):
        T = dts.iloc[i]
        if T.dayofweek != 4:                       # 每周五
            continue
        j60 = last_idx_on_or_before(L["60"], T)
        j30 = last_idx_on_or_before(L["30"], T)
        min60 = bool(j60 >= 0 and L["60"]["cum"][j60] >= WARMUP_BARS)
        min30 = bool(min60 and j30 >= 0 and L["30"]["cum"][j30] >= WARMUP_BARS)
        in_daily = bool(T >= dstart and D["cum"][i] >= WARMUP_DAILY)
        if not (in_daily or min60):
            continue

        d = signal_pure(D, i)
        dt = level_type(D, i)
        is_up_d = (d["state"] == 1) or (d["sprout"] == 1)
        is_dn_d = (d["state"] == -1)
        align_d = ma_align(D["df"], i)
        bull_d = dt in ("二买", "三买")

        clsDP = d["cls"]
        row = dict(index=name, code=code, date=T.date().isoformat(),
                   close=round(float(ddf["close"].iloc[i]), 4),
                   in_daily=int(in_daily), in_ml60=int(min60), in_ml30=int(min30),
                   daily_state={1: "向上笔", -1: "向下笔", 0: "未确认"}[d["state"]],
                   daily_sprout=d["sprout"], daily_align=align_d, daily_type=dt,
                   clsDP=clsDP, clsDPF=confirm(clsDP, align_d),
                   clsDB=pick(clsDP == "偏多" and bull_d, clsDP == "偏空"),
                   clsDT=pick(is_up_d and bull_d, is_dn_d and clsDP == "偏空"),
                   f5=fwd(i, H),
                   f_date5=dts.iloc[i + H].date().isoformat() if i + H < n else "")
        row["clsDBF"] = confirm(row["clsDB"], align_d)
        row["clsDTF"] = confirm(row["clsDT"], align_d)

        if min60:
            A = signal_daily_anchor(D, L["60"], i, j60)
            h60 = signal_pure(L["60"], j60)
            th = level_type(L["60"], j60)
            bull_type = th in ("二买", "三买")
            clsA = A["cls"]
            row.update(dict(
                h60_cls=h60["cls"], h60_type=th,
                h60_db=round(h60["div_bear"], 3), h60_dl=round(h60["div_bull"], 3),
                clsA=clsA, clsAF=confirm(clsA, A["align"]),
                clsR2=combine(d["cls"], h60["cls"]),
                clsS1=pick(clsA == "偏多" and bull_type, clsA == "偏空"),
                clsT1=pick(is_up_d and bull_type, is_dn_d and h60["cls"] == "偏空"),
                clsT4=pick(is_up_d and bull_type, is_dn_d and h60["div_bull"] < DIV_OK),
            ))
        if min30:
            m30 = signal_pure(L["30"], j30)
            tm = level_type(L["30"], j30)
            bull_m = tm in ("二买", "三买")
            db_m, dl_m = m30["div_bear"], m30["div_bull"]
            h60 = signal_pure(L["60"], j60)
            th = row["h60_type"]; bull_type = th in ("二买", "三买")
            row.update(dict(
                m30_cls=m30["cls"], m30_type=tm,
                m30_db=round(db_m, 3), m30_dl=round(dl_m, 3),
                clsR3=combine(d["cls"], h60["cls"], m30["cls"]),
                clsS2=pick(row["clsA"] == "偏多" and db_m < DIV_OK,
                           row["clsA"] == "偏空" and dl_m < DIV_OK),
                clsS3=pick(row["clsA"] == "偏多" and bull_type and db_m < DIV_OK,
                           row["clsA"] == "偏空" and dl_m < DIV_OK),
                clsT2=pick(is_up_d and bull_type and db_m < DIV_OK,
                           is_dn_d and h60["cls"] == "偏空" and dl_m < DIV_OK),
                clsT3=pick(is_up_d and bull_type and bull_m,
                           is_dn_d and h60["cls"] == "偏空" and m30["cls"] == "偏空"),
            ))
        rows.append(row)

    df = pd.DataFrame(rows)
    suffix = f"_end{END}" if END else ""
    df.to_csv(os.path.join(OUT, f"weekly_{code}{suffix}.csv"), index=False, encoding="utf-8-sig")

    def acc(sub, cols):
        res = {}
        for key, cc, nm in cols:
            if cc not in sub.columns:
                res[key] = {"名称": nm, "看多": {"样本数": 0, "命中": 0, "胜率": None, "p值_双侧": None},
                            "看空": {"样本数": 0, "命中": 0, "胜率": None, "p值_双侧": None}, "忽略震荡": 0}
                continue

            def wrap(g):
                nn = len(g)
                if nn == 0:
                    return dict(样本数=0, 命中=0, 胜率=None, p值_双侧=None)
                ok = int((g["f5"] == 1).sum())
                return dict(样本数=nn, 命中=ok, 胜率=round(ok / nn, 4), p值_双侧=binom_two_sided(ok, nn))
            res[key] = {"名称": nm,
                        "看多": wrap(sub[(sub[cc] == "偏多") & sub["f5"].notna()]),
                        "看空": wrap(sub[(sub[cc] == "偏空") & sub["f5"].notna()]),
                        "忽略震荡": int((sub[cc] == "震荡").sum())}
        return res

    def block(sub, cols, tag):
        sub = sub[sub["f5"].notna()]
        nn = len(sub)
        up = int((sub["f5"] == 1).sum()) if nn else 0
        return {"窗口": tag, "决策日数": nn, "基准_上涨天数": up, "基准_下跌天数": nn - up,
                "基准_上涨占比": round(up / nn, 4) if nn else None,
                "基准_下跌占比": round(1 - up / nn, 4) if nn else None,
                "口径": acc(sub, cols)}

    daily_all = df[df["in_daily"] == 1]
    ml60_all = df[df["in_ml60"] == 1]
    ml30_all = df[df["in_ml30"] == 1]

    df["dt"] = pd.to_datetime(df["date"])
    first_f, last_f = df["date"].min(), df["date"].max()

    stats = {
        "指数": name, "代码": code,
        "决策日": "每周五收盘（当周五非交易日则该周跳过）",
        "预测目标": "T 收盘 -> T+5 收盘方向（下周涨跌）",
        "日线数据": f"{code}_daily.csv（日线可回溯至 2020-08；本报告决策日自 {DAY_START} 起）",
        "分钟数据": f"{code}_60min.csv / {code}_30min.csv（新浪 K 线，datalen=1500；60分自 2025-04、30分自 2026-01）",
        "级别约定": "日线 / 60 分 / 30 分；已剔除 30 分钟以下级别",
        "周五总数": int(len(df)),
        "日线口径": block(daily_all, DAILY_COLS, f"{first_f} ~ {last_f}（周五口径）"),
        "60分窗口口径": block(ml60_all, ML60_COLS, f"{ml60_all['date'].min() if len(ml60_all) else '—'} ~ {last_f}（60分可得区间）"),
        "30分窗口口径": block(ml30_all, ML30_COLS, f"{ml30_all['date'].min() if len(ml30_all) else '—'} ~ {last_f}（三级完整联立）"),
    }

    last = df.iloc[-1].to_dict()
    def g(k):
        v = last.get(k)
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return "—"
        return str(v)
    stats["最新决策日"] = {
        "日期": g("date"), "指数": name, "收盘": last["close"],
        "下周窗口": next_week_label(g("date")),
        "日线笔": g("daily_state"), "日线均线排列": g("daily_align"), "日线买点类型": g("daily_type"),
        "多级别可得": {"60分": bool(last.get("in_ml60", 0)), "30分": bool(last.get("in_ml30", 0))},
        "60分类型": g("h60_type"), "30分类型": g("m30_type"),
        "方向": {k: g(cc) for k, cc, _ in DAILY_COLS},
        "方向_联立": {k: g(cc) for k, cc, _ in ML30_COLS},
# 对外只保留这两个层级的明确方向（看多/看空/震荡）
        "对外方向": {"日线级别": outward(g("clsDP")), "多级别联立": outward(g("clsT4"))},
    }

    def _hit(blk, key):
        e = blk["口径"].get(key)
        if not e:
            return None
        return {"窗口": blk["窗口"], "口径": e["名称"],
                "看多": e["看多"], "看空": e["看空"], "忽略震荡": e["忽略震荡"]}
    stats["最新决策日"]["对外命中率"] = {
        "日线级别": _hit(stats["日线口径"], "DP"),
        "多级别联立": _hit(stats["60分窗口口径"], "T4"),
    }
    return stats, df


def main():
    all_stats = {}
    frames = []
    for code, name in INDICES.items():
        st, df = run_index(code, name)
        all_stats[code] = st
        frames.append(df.drop(columns=["dt"]))
    with open(os.path.join(OUT, "weekly_stats.json"), "w", encoding="utf-8") as f:
        json.dump(all_stats, f, ensure_ascii=False, indent=2)
    pd.concat(frames, ignore_index=True).to_csv(os.path.join(OUT, "weekly_all.csv"),
                                                index=False, encoding="utf-8-sig")

    for code, st in all_stats.items():
        print("=" * 74)
        L = st["最新决策日"]
        print(f"{st['指数']}（{code}） 最新决策日 {L['日期']}  下周窗口 {L['下周窗口']}  多级别可得 {L['多级别可得']}")
        print("  日线: 笔=%s 排列=%s 买点=%s" % (L["日线笔"], L["日线均线排列"], L["日线买点类型"]))
        print("  60分类型=%s  30分类型=%s" % (L["60分类型"], L["30分类型"]))
        print("  下周方向（日线口径）:", L["方向"])
        print("  下周方向（三级联立）:", L["方向_联立"])
        for bn in ("日线口径", "60分窗口口径", "30分窗口口径"):
            b = st[bn]
            print(f"  -- {bn}: {b['窗口']}  周五数 {b['决策日数']}  基准上涨占比 {b['基准_上涨占比']}")
            for k, v in b["口径"].items():
                lu, sh = v["看多"], v["看空"]
                print(f"     {k:>4} {v['名称'][:30]:<30} 多 {lu['命中']:>3}/{lu['样本数']:>3}={lu['胜率']}  "
                      f"空 {sh['命中']:>3}/{sh['样本数']:>3}={sh['胜率']}")


if __name__ == "__main__":
    main()