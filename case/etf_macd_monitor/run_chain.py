# -*- coding: utf-8 -*-
"""ETF存量资金 MACD 栏目 · 每日编排（供「市场融资风险扫描日报」合并链路调用）
=====================================================================
单次执行即完成：
  数据采集（DataHub EDB）→ 五宽基各自独立的总市值/净申赎序列（近100个交易日，**每日重算**）
  → MACD(10,20,5) 信号（零轴上金叉/零轴下死叉/上穿零轴/跌破零轴）
  → 机会/风险分类 → 双面板图
  → 落盘 data/macd_module.json（归一化快照，供合并日报读取；数字与 alerts.json 同源）

分位数（85% 大额申购共振 / 15% 大额赎回）在每次运行时基于最新近100日净申赎额**重新计算并暂存**，
不沿用上一次的旧分位；窗口与 as_of 一并写入 macd_module.json，便于报告标注数据日期。
"""
import os
import sys
import json
import argparse
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_series      # noqa: E402
import fetch_index       # noqa: E402
import macd_signals      # noqa: E402
import classify          # noqa: E402
import plot_macd         # noqa: E402

D = os.path.join(HERE, "data")


def run(no_fresh=False, start=None, end=None, plot=True):
    build_series.build(start=start, end=end, prefer_fresh=not no_fresh)
    # 合并图左列主轴＝宽基指数行情：按刚更新的 series 窗口取指数收盘点位（DataHub EDB INDEX.DAILY）
    # 取数失败不影响链路：plot_macd_all 会自动回退为「仅总市值」单轴口径。
    try:
        fetch_index.build()
    except Exception as e:                                    # noqa: BLE001
        print(f"[warn] 指数行情取数失败，合并图左列回退为仅总市值口径：{str(e)[:120]}")
    macd_signals.main()
    alerts = classify.classify()
    if plot:
        plot_macd.main()

    audit = json.load(open(os.path.join(D, "series_audit.json"), encoding="utf-8"))
    charts = (json.load(open(os.path.join(D, "charts_list.json"), encoding="utf-8"))
              if os.path.exists(os.path.join(D, "charts_list.json")) else [])
    chart_map = {os.path.basename(c).replace("_macd.png", ""): c for c in charts}
    comb_path = os.path.join(D, "charts", "all_bases_macd.png")
    combined_chart = comb_path if os.path.exists(comb_path) else None

    ok_audit = [v for v in audit["indices"].values() if v.get("ok")]
    if not ok_audit:
        raise RuntimeError(f"{len(audit['indices'])} 个宽基全部取数失败：栏目四不出数")
    missing_bases = {}
    for name, v in audit["indices"].items():
        if v.get("ok"):
            continue
        item = {"error": v.get("error") or "未产出序列"}
        if v.get("missing_codes"):
            item["missing_codes"] = v["missing_codes"]
        missing_bases[name] = item
    rows = [v["rows"] for v in ok_audit]
    first = max(v["first"] for v in ok_audit)
    last = max(v["last"] for v in ok_audit)

    mod = {
        "as_of": last,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "window": {"n_trading_days": max(rows), "first_date": first, "last_date": last,
                   "percentile_window": "近100个交易日净申赎额"},
        "pct_as_of": last,
        "n_bases": alerts["n_bases"],
        "n_triggered": alerts["n_triggered"],
        "opportunity": alerts["opportunity"],
        "risk": alerts["risk"],
        "both_sides": alerts["both_sides"],
        "missing_bases": missing_bases,
        "charts": chart_map,
        "combined_chart": combined_chart,
        "bases": alerts["bases"],
    }
    json.dump(mod, open(os.path.join(D, "macd_module.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(f"\n[saved] data/macd_module.json  as_of={last}  窗口 {first}~{last}({max(rows)}交易日)  "
          f"触发 {alerts['n_triggered']}/{alerts['n_bases']}  机会{len(alerts['opportunity'])}·风险{len(alerts['risk'])}")
    return mod


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="ETF存量资金 MACD 栏目每日编排")
    ap.add_argument("--no-fresh", action="store_true", help="仅用本地缓存，不做新鲜取数")
    ap.add_argument("--no-plot", action="store_true", help="不出图")
    ap.add_argument("--start", default=None, help="起始日 YYYYMMDD（默认 end-220 天）")
    ap.add_argument("--end", default=None, help="截止日 YYYYMMDD（默认今天）")
    a = ap.parse_args()
    run(no_fresh=a.no_fresh, start=a.start, end=a.end, plot=not a.no_plot)