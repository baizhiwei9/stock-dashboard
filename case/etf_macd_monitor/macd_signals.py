# -*- coding: utf-8 -*-
"""对五个宽基各自的总市值序列独立计算 MACD(10,20,5) 突破信号与净申赎85%分位共振"""
import os, sys, json
import numpy as np, pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
SER = os.path.join(HERE, "data", "series")
OUT = os.path.join(HERE, "data", "macd")

FAST, SLOW, SIGNAL = 10, 20, 5
PCT = 85.0


def ema(s, span):
    return s.ewm(span=span, adjust=False).mean()


def compute(df):
    mv = df["mktcap"].astype(float).reset_index(drop=True)
    net = df["net_sub"].astype(float).reset_index(drop=True)
    dif = ema(mv, FAST) - ema(mv, SLOW)
    dea = ema(dif, SIGNAL)
    bar = 2.0 * (dif - dea)

    sig = pd.Series("", index=df.index)
    for t in range(1, len(df)):
        tags = []
        # 金叉：仅保留零轴之上（DIF>0）的金叉，零轴以下的过滤
        if dif[t - 1] <= dea[t - 1] and dif[t] > dea[t] and dif[t] > 0:
            tags.append("金叉")
        # 死叉：仅保留零轴之下（DIF<0）的死叉，零轴以上的过滤
        if dif[t - 1] >= dea[t - 1] and dif[t] < dea[t] and dif[t] < 0:
            tags.append("死叉")
        # 上穿零轴：DIF 由 <=0 转为 >0
        if dif[t - 1] <= 0 and dif[t] > 0:
            tags.append("上穿零轴")
        # 跌破零轴：DIF 由 >0 转为 <=0
        if dif[t - 1] > 0 and dif[t] <= 0:
            tags.append("跌破零轴")
        sig.iloc[t] = "、".join(tags)

    win = net.dropna()
    p85 = float(np.percentile(win, PCT)) if len(win) else float("nan")
    p15 = float(np.percentile(win, 15.0)) if len(win) else float("nan")
    cur_net = float(net.iloc[-1]) if pd.notna(net.iloc[-1]) else float("nan")
    resonance = bool(pd.notna(cur_net) and cur_net > p85)
    redemption = bool(pd.notna(cur_net) and cur_net < p15)

    last = len(df) - 1
    signals_today = [s for s in sig.iloc[last].split("、") if s]
    return {
        "trade_date": int(df["trade_date"].iloc[-1]),
        "dates": [int(x) for x in df["trade_date"].tolist()],
        "mktcap": [float(x) for x in mv.tolist()],
        "dif": [round(float(x), 6) for x in dif.tolist()],
        "dea": [round(float(x), 6) for x in dea.tolist()],
        "bar": [round(float(x), 6) for x in bar.tolist()],
        "signal_flags": sig.tolist(),
        "signals_today": signals_today,
        "dif_now": round(float(dif.iloc[last]), 4),
        "dea_now": round(float(dea.iloc[last]), 4),
        "bar_now": round(float(bar.iloc[last]), 4),
        "net_sub_now": cur_net,
        "net_sub_p85": p85,
        "net_sub_p15": p15,
        "resonance": resonance,
        "redemption": redemption,
        "mktcap_now": float(mv.iloc[-1]),
        "triggered": bool(signals_today) or resonance or redemption,
    }


def main():
    os.makedirs(OUT, exist_ok=True)
    summary = {}
    for f in sorted(os.listdir(SER)):
        name = f[:-4]
        df = pd.read_csv(os.path.join(SER, f))
        res = compute(df)
        summary[name] = {k: res[k] for k in
                         ("trade_date", "dif_now", "dea_now", "bar_now", "signals_today",
                          "net_sub_now", "net_sub_p85", "net_sub_p15", "resonance",
                          "redemption", "triggered", "mktcap_now")}
        json.dump(res, open(os.path.join(OUT, f"{name}.json"), "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        print(f"{name:<6} {res['trade_date']} DIF={res['dif_now']:>14.4f} DEA={res['dea_now']:>14.4f} "
              f"柱={res['bar_now']:>14.4f} 信号={res['signals_today'] or '无'} "
              f"净申赎={res['net_sub_now']/1e8:>8.2f}亿 p85={res['net_sub_p85']/1e8:>8.2f}亿 "
              f"p15={res['net_sub_p15']/1e8:>8.2f}亿 共振={res['resonance']} 大额赎回={res['redemption']}")
    json.dump(summary, open(os.path.join(HERE, "data", "macd_summary.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    n_trig = sum(1 for v in summary.values() if v["triggered"])
    print(f"\n触发告警宽基数：{n_trig}/5")


if __name__ == "__main__":
    main()