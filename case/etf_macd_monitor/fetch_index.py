# -*- coding: utf-8 -*-
"""五宽基「指数行情」序列采集（合并图左列主轴用）
==================================================
左列改用指数行情后，需要每个宽基对应指数的**收盘点位**序列，窗口与
``data/series/<宽基>.csv`` 的 100 个交易日严格同口径（按 trade_date 对齐）。

取数：DataHub EDB ``CN.MARKET.INDEX.DAILY``（由 DataHub 统一凭据与降级），
      不直连新浪/东财等网页行情。

落盘：``data/index/<宽基>.csv``（trade_date, close）
      并以 ``data/series/<宽基>.csv`` 的交易日为基准对齐（缺日 ffill，仍缺留 NaN 由绘图跳过）

用法：
  python fetch_index.py                # 刷新全部宽基
  python fetch_index.py --start 20260501
"""
import os
import sys
import json
import argparse
from datetime import datetime, timedelta

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import datasource as ds          # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SER = os.path.join(HERE, "data", "series")
IDX = os.path.join(HERE, "data", "index")


def _drop_stale(name):
    """指数取数失败时删掉旧序列，绘图回退为仅总市值口径，避免沿用旧点位。"""
    p = os.path.join(IDX, f"{name}.csv")
    try:
        os.remove(p)
    except OSError:
        pass


def align(df, dates):
    """把指数序列对齐到 series 的交易日网格：缺日 ffill（停牌/无行情沿用前值）。"""
    d = df.set_index("trade_date")["close"].reindex(dates)
    return d.ffill()


def build(start=None, end=None):
    cfg = json.load(open(os.path.join(HERE, "config", "etfs.json"), encoding="utf-8"))
    os.makedirs(IDX, exist_ok=True)
    end = int(end) if end else int(datetime.now().strftime("%Y%m%d"))
    start = int(start) if start else int((datetime.strptime(str(end), "%Y%m%d")
                                          - timedelta(days=300)).strftime("%Y%m%d"))
    audit = {}
    for name, info in cfg["indices"].items():
        code = info.get("index_code")
        sp = os.path.join(SER, f"{name}.csv")
        if not code:
            _drop_stale(name)
            print(f"[skip] {name} 未配置 index_code")
            continue
        if not os.path.exists(sp):
            _drop_stale(name)
            print(f"[skip] {name} 缺 series 文件")
            continue
        dates = pd.read_csv(sp).trade_date.astype(int).tolist()
        try:
            raw = ds.fetch_index([code], min(start, dates[0]), max(end, dates[-1]))
        except ds.DataUnavailable as e:
            _drop_stale(name)
            print(f"!! {name} 指数行情取数失败：{str(e)[:160]}")
            audit[name] = {"index_code": code, "ok": False, "error": str(e)[:200]}
            continue
        ser = align(raw[raw["ts_code"] == code], dates)
        out = pd.DataFrame({"trade_date": dates, "close": ser.values})
        out.to_csv(os.path.join(IDX, f"{name}.csv"), index=False)
        ok = int(out["close"].notna().sum())
        audit[name] = {"index_code": code, "ok": bool(ok), "n": len(out), "n_ok": ok,
                       "first": int(out.trade_date.iloc[0]), "last": int(out.trade_date.iloc[-1]),
                       "close_last": (None if pd.isna(out["close"].iloc[-1])
                                      else round(float(out["close"].iloc[-1]), 2))}
        print(f"{name:<6} {code} rows={len(out)} 有效={ok} "
              f"{int(out.trade_date.iloc[0])}~{int(out.trade_date.iloc[-1])} "
              f"最新={audit[name]['close_last']}")
    json.dump(audit, open(os.path.join(IDX, "index_audit.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"[saved] {IDX}/*.csv, index_audit.json")
    return audit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=None)
    ap.add_argument("--end", type=int, default=None)
    a = ap.parse_args()
    build(a.start, a.end)


if __name__ == "__main__":
    main()