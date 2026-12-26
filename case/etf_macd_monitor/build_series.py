# -*- coding: utf-8 -*-
"""构建各宽基各自独立的总市值序列与净申赎额序列（近 100 个交易日）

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
    """把长表面板拼成该宽基的「总市值 / 净申赎」两列序列。

    只按**实际取到数据的 ETF** 构建（单只代码缺份额/行情时不再整只宽基丢弃），
    并仅在可用 ETF 当日都有数据的日期上求和，n_etf 记录实际参与只数。
    """
    present = set(panel["ts_code"].astype(str).unique()) if "ts_code" in panel else set()
    avail = [c for c in codes if str(c) in present]
    if not avail:
        return None
    nav = panel.pivot_table(index="trade_date", columns="ts_code", values="nav").sort_index()
    sh = panel.pivot_table(index="trade_date", columns="ts_code", values="share").sort_index()
    nav = nav.reindex(columns=avail).ffill()
    sh = sh.reindex(columns=avail).ffill()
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
        "n_etf": int(len(avail)),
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
        missing = [c for c in codes if c in set(meta.get("missing_codes") or [])]
        entry["missing_codes"] = missing
        entry["n_etf_configured"] = len(codes)
        if len(missing) == len(codes):
            entry["error"] = (f"配置 ETF 全部缺失（{len(codes)} 只：{','.join(codes)}）；"
                              f"缺少份额或行情数据")[:300]
            audit["indices"][idx_name] = entry
            _drop_stale(idx_name)
            print(f"!! {idx_name} 取数失败：{entry['error']}")
            continue
        out = _index_frame(r["panel"], codes)
        if out is None or len(out) < 30:
            reason = ("可用 ETF 无共同有效交易日（0 行）" if out is None
                      else f"有效交易日不足（{len(out)} 行）")
            extra = (f"；缺失 ETF 代码：{','.join(missing)}（{len(missing)}/{len(codes)} 只）"
                     if missing else "")
            entry["error"] = (f"{reason}{extra}")[:300]
            audit["indices"][idx_name] = entry
            _drop_stale(idx_name)
            print(f"!! {idx_name} 序列不足：{entry['error']}")
            continue
        out.to_csv(os.path.join(SER, f"{idx_name}.csv"), index=False)
        n_avail = int(len(meta["codes"]))
        entry.update({"ok": True, "rows": int(len(out)),
                      "first": int(out["trade_date"].iloc[0]),
                      "last": int(out["trade_date"].iloc[-1]),
                      "n_etf": n_avail,
                      "n_etf_configured": len(codes),
                      "coverage": round(n_avail / len(codes), 4) if codes else 0.0,
                      "missing_codes": missing,
                      "source": "DataHub EDB"})
        audit["indices"][idx_name] = entry
        print(f"{idx_name:<6} {entry['first']}~{entry['last']} {entry['rows']} 交易日 "
              f"ETF {n_avail}/{len(codes)} 覆盖 {entry['coverage'] * 100:.1f}%"
              + (f"（缺 {','.join(missing)}）" if missing else ""))

    json.dump(audit, open(os.path.join(HERE, "data", "series_audit.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    n_ok = sum(1 for v in audit["indices"].values() if v.get("ok"))
    print(f"[saved] {SER}/*.csv（{n_ok}/{len(cfg['indices'])} 个宽基）")
    if n_ok == 0:
        raise RuntimeError(f"{len(cfg['indices'])} 个宽基全部取数失败：DataHub 不可用，栏目四不出数")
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