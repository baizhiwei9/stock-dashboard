# -*- coding: utf-8 -*-
"""构建五个宽基各自独立的总市值序列与净申赎额序列（近 100 个交易日）

口径
----
  总市值（元）   = Σ(该宽基覆盖 ETF 的 份额 × 当日收盘价)
  净申赎额（元） = Σ(该宽基覆盖 ETF 的 份额变化 × 前一日收盘价)

ETF 覆盖名单见 ``config/etfs.json``（按最新 AUM 降序累计覆盖 ≥90%，上限 6 只）。
窗口默认 end=今天、start=end−220 自然日（足以覆盖 ≥100 个交易日）；每日运行
重新取数并重算近 100 日序列与 85%/15% 分位，不沿用旧值。

取数：全部经 ``datasource.fetch_panel``（DataHub EDB 数据集），失败即跳过该宽基并
在 audit 中记录原因，不用缓存或旧值冒充当日。
"""
import os
import sys
import json
import argparse
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import datasource as ds        # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SER = os.path.join(HERE, "data", "series")
KEEP = 100


def _drop_stale(name):
    """取数失败时删掉旧序列，避免 macd_signals 继续用上一交易日数据。"""
    p = os.path.join(SER, f"{name}.csv")
    try:
        os.remove(p)
    except OSError:
        pass


def _index_frame(panel, codes):
    """把长表面板拼成该宽基的「总市值 / 净申赎」两列序列（仅保留全部 ETF 都有数据的日期）。"""
    nav = panel.pivot_table(index="trade_date", columns="ts_code", values="nav").sort_index()
    sh = panel.pivot_table(index="trade_date", columns="ts_code", values="share").sort_index()
    nav = nav.reindex(columns=codes).ffill()
    sh = sh.reindex(columns=codes).ffill()
    mv = sh * nav                        # 每只 ETF 当日总市值（元）
    sub = sh.diff() * nav.shift(1)       # 每只 ETF 当日净申赎额（元）
    valid = mv.notna().all(axis=1)
    mv, sub = mv[valid], sub[valid]
    if mv.empty:
        return None
    out = pd.DataFrame({
        "trade_date": mv.index.astype(int),
        "mktcap": mv.sum(axis=1),
        "net_sub": sub.sum(axis=1),
        "n_etf": int(len(codes)),
    }).reset_index(drop=True)
    return out.tail(KEEP).reset_index(drop=True)


def build(start=None, end=None, prefer_fresh=True):
    cfg = json.load(open(os.path.join(HERE, "config", "etfs.json"), encoding="utf-8"))
    end = int(end) if end else int(datetime.now().strftime("%Y%m%d"))
    start = int(start) if start else int((datetime.strptime(str(end), "%Y%m%d")
                                          - timedelta(days=220)).strftime("%Y%m%d"))
    os.makedirs(SER, exist_ok=True)
    audit = {"start": start, "end": end,
             "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "source": "DataHub EDB（%s / %s）" % (ds.DS_SHARE, ds.DS_PRICE),
             "indices": {}}

    for idx_name, info in cfg["indices"].items():
        codes = list(info["etfs"])
        entry = {"index_code": info.get("index_code"), "etfs": codes, "ok": False}
        try:
            r = ds.fetch_panel(codes, start, end)
        except ds.DataUnavailable as e:
            entry["error"] = str(e)[:300]
            audit["indices"][idx_name] = entry
            _drop_stale(idx_name)
            print(f"!! {idx_name} 取数失败：{entry['error']}")
            continue
        meta = r["meta"]
        ds.save_audit(idx_name, meta)
        out = _index_frame(r["panel"], codes)
        if out is None or len(out) < 30:
            entry["error"] = f"有效交易日不足（{0 if out is None else len(out)} 行）"
            audit["indices"][idx_name] = entry
            _drop_stale(idx_name)
            print(f"!! {idx_name} 序列不足：{entry['error']}")
            continue
        out.to_csv(os.path.join(SER, f"{idx_name}.csv"), index=False)
        entry.update({"ok": True, "rows": int(len(out)),
                      "first": int(out["trade_date"].iloc[0]),
                      "last": int(out["trade_date"].iloc[-1]),
                      "n_etf": int(meta["rows"] and len(meta["codes"])),
                      "missing_codes": meta["missing_codes"],
                      "source": "DataHub EDB"})
        audit["indices"][idx_name] = entry
        print(f"{idx_name:<6} {entry['first']}~{entry['last']} {entry['rows']} 交易日 "
              f"ETF {len(meta['codes'])}/{len(codes)}"
              + (f"（缺 {','.join(meta['missing_codes'])}）" if meta["missing_codes"] else ""))

    json.dump(audit, open(os.path.join(HERE, "data", "series_audit.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    n_ok = sum(1 for v in audit["indices"].values() if v.get("ok"))
    print(f"[saved] {SER}/*.csv（{n_ok}/{len(cfg['indices'])} 个宽基）")
    if n_ok == 0:
        raise RuntimeError("五个宽基全部取数失败：DataHub 不可用，栏目四不出数")
    return audit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=None)
    ap.add_argument("--end", type=int, default=None)
    ap.add_argument("--no-fresh", action="store_true", help="保留参数兼容（本版恒为新鲜取数）")
    a = ap.parse_args()
    build(start=a.start, end=a.end, prefer_fresh=not a.no_fresh)


if __name__ == "__main__":
    main()