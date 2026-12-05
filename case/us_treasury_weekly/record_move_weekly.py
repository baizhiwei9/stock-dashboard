#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ICE MOVE（美债波动率指数）逐周记录脚本。

历史序列无免费 API 可用（Yahoo/Stooq/CBOE CDN/investing 均被反爬），
从本期起每次运行：
  1) 通过 CNBC quote API 获取 .MOVE 最新值
  2) 读取 data/ice_move_record.json（不存在则视为首次）
  3) 若当日尚未记录则追加，并计算：
       - 周环比：本期 vs 上期
       - 基线变动：本期 vs 首期（用于“下周记录同比”）
  4) 写回 JSON，输出一句话总结

用途：每周运行一次（建议周一美股开盘前），持续积累后即可形成周同比序列。
"""
import argparse
import json
import os
import ssl
import sys
import time
import urllib.request

CNBC_URL = (
    "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol?"
    "symbols=.MOVE&requestMethod=itv&noform=1&partnerId=2&fund=1&exthrs=1&output=json"
)
DEFAULT_OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "ice_move_record.json")
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"


def fetch_move(retries=2):
    """返回 (value:float, last_time:str, change:str, change_pct:str, prev_close:float)。"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(CNBC_URL, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=25, context=ctx) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            q = data["FormattedQuoteResult"]["FormattedQuote"][0]
            symbol = q.get("symbol", "")
            if symbol.lower() == ".move":
                return (
                    float(q["last"]),
                    q["last_time"],
                    q.get("change", ""),
                    q.get("change_pct", ""),
                    float(q["previous_day_closing"]),
                )
            raise RuntimeError("symbol mismatch: %s" % symbol)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("fetch MOVE failed: %s" % last_err)


def pct(a, b):
    """百分比变动，ab 为 None 时返回 None。"""
    if a is None or b is None or b == 0:
        return None
    return round((a - b) / b * 100, 2)


def main():
    parser = argparse.ArgumentParser(description="ICE MOVE 逐周记录")
    parser.add_argument("--json", default=DEFAULT_OUT, help="记录 JSON 路径")
    parser.add_argument("--date", default=None, help="记录日期 YYYY-MM-DD（默认取行情时间）")
    args = parser.parse_args()

    value, last_time, change, change_pct, prev_close = fetch_move()
    date = args.date or (last_time[:10] if last_time else time.strftime("%Y-%m-%d"))

    os.makedirs(os.path.dirname(os.path.abspath(args.json)), exist_ok=True)
    record = {"symbol": ".MOVE", "name": "ICE BofA US Bond Market Option Volatility Estimate Index", "history": []}
    if os.path.exists(args.json):
        with open(args.json, "r", encoding="utf-8") as fh:
            record = json.load(fh)
    history = record.setdefault("history", [])

    if history and history[-1]["date"] == date:
        print(f"[SKIP] {date}: 当日已记录（value={history[-1]['value']}），未重复追加")
        return

    entry = {
        "date": date,
        "value": value,
        "change": change,
        "change_pct": change_pct,
        "prev_close": prev_close,
        "source": "CNBC quote API (.MOVE)",
    }
    history.append(entry)

    prev = history[-2]["value"] if len(history) >= 2 else None
    base = history[0]["value"]
    entry["wow_pct"] = pct(value, prev)          # 周环比
    entry["base_pct"] = pct(value, base)          # 相对首期（同比基线）

    with open(args.json, "w", encoding="utf-8") as fh:
        json.dump(record, fh, ensure_ascii=False, indent=2)

    print(f"[OK] {date}: MOVE = {value} ({change_pct})")
    print(f"     周环比: {entry['wow_pct']}%（vs {prev}）" if prev is not None else "     首期基线，无周环比")
    print(f"     相对首期: {entry['base_pct']}%（vs {base} @ {history[0]['date']}）")
    print(f"JSON 已落盘: {args.json}（累计 {len(history)} 期）")


if __name__ == "__main__":
    main()