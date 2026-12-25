# -*- coding: utf-8 -*-
"""机会 / 风险合并判定（位置5）
=================================
把每个宽基当日的 MACD 突破信号与净申赎共振，按「机会（偏多）」与「风险（偏空）」
两个方向归并成可提醒的提示项，输出 data/alerts.json。

判定依据（与 macd_signals.py 的原始事实一致，不新增阈值）：
  机会：
    - 零轴上金叉  DIF>0 时上穿 DEA
    - 上穿零轴    DIF 由 <=0 转为 >0
    - 大额申购共振  当日净申赎额 > 该宽基近 100 日净申赎额 85% 分位
  风险：
    - 零轴下死叉  DIF<0 时下穿 DEA
    - 跌破零轴    DIF 由 >0 转为 <=0
    - 大额赎回  当日净申赎额 < 该宽基近 100 日净申赎额 15% 分位

已按用户口径过滤：零轴之下的金叉、零轴之上的死叉均不记录、不触发、不发送。

一个宽基可同时进入机会与风险两侧（此时标注「双面」，需人工确认）。
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
MACD = os.path.join(HERE, "data", "macd")
SUMMARY = os.path.join(HERE, "data", "macd_summary.json")
OUT = os.path.join(HERE, "data", "alerts.json")

YI = 1e8  # 元 -> 亿元


def _yi(v, nd=4):
    return round(float(v) / YI, nd) if v is not None and v == v else None


def classify():
    summary = json.load(open(SUMMARY, encoding="utf-8"))
    bases, opp, risk = {}, [], []

    for name in summary:
        s = summary[name]
        sigs = list(s.get("signals_today") or [])

        opp_reasons, risk_reasons = [], []
        if "金叉" in sigs:
            opp_reasons.append("零轴上金叉（DIF 在零轴上方上穿 DEA）")
        if "上穿零轴" in sigs:
            opp_reasons.append("上穿零轴（DIF 由负转正）")
        if "死叉" in sigs:
            risk_reasons.append("零轴下死叉（DIF 在零轴下方下穿 DEA）")
        if "跌破零轴" in sigs:
            risk_reasons.append("跌破零轴（DIF 由正转负）")
        if s.get("resonance"):
            opp_reasons.append(
                f"大额申购共振（净申赎 {_yi(s['net_sub_now']):.4f} 亿元 > 近100日85%分位 "
                f"{_yi(s['net_sub_p85']):.4f} 亿元）")
        if s.get("redemption"):
            risk_reasons.append(
                f"大额赎回（净申赎 {_yi(s['net_sub_now']):.4f} 亿元 < 近100日15%分位 "
                f"{_yi(s['net_sub_p15']):.4f} 亿元）")

        item = {
            "name": name,
            "trade_date": s["trade_date"],
            "signals_today": sigs,
            "dif_now_yi": _yi(s["dif_now"]),
            "dea_now_yi": _yi(s["dea_now"]),
            "bar_now_yi": _yi(s["bar_now"]),
            "mktcap_now_yi": _yi(s["mktcap_now"], 2),
            "net_sub_now_yi": _yi(s["net_sub_now"]),
            "net_sub_p85_yi": _yi(s["net_sub_p85"]),
            "net_sub_p15_yi": _yi(s["net_sub_p15"]),
            "resonance": bool(s.get("resonance")),
            "redemption": bool(s.get("redemption")),
            "triggered": bool(s.get("triggered")),
            "opportunity_reasons": opp_reasons,
            "risk_reasons": risk_reasons,
        }
        bases[name] = item
        if opp_reasons:
            opp.append(name)
        if risk_reasons:
            risk.append(name)

    td = next((v["trade_date"] for v in summary.values()), None)
    both = [n for n in opp if n in risk]
    alerts = {
        "trade_date": td,
        "n_bases": len(summary),
        "n_triggered": sum(1 for v in summary.values() if v.get("triggered")),
        "opportunity": opp,
        "risk": risk,
        "both_sides": both,
        "bases": bases,
    }
    json.dump(alerts, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return alerts


def main():
    a = classify()
    print(f"基准日 {a['trade_date']}  触发 {a['n_triggered']}/{a['n_bases']} 宽基")
    print(f"[机会] {len(a['opportunity'])} 项: {a['opportunity'] or '无'}")
    for n in a["opportunity"]:
        for r in a["bases"][n]["opportunity_reasons"]:
            print(f"    - {n}：{r}")
    print(f"[风险] {len(a['risk'])} 项: {a['risk'] or '无'}")
    for n in a["risk"]:
        for r in a["bases"][n]["risk_reasons"]:
            print(f"    - {n}：{r}")
    if a["both_sides"]:
        print(f"[双面，需人工确认] {a['both_sides']}")


if __name__ == "__main__":
    main()