#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""FRED 数据获取模块：拉取宏观流动性相关 8 个序列，落盘 JSON。

序列:
  WALCL     美联储总资产
  WTREGEN   财政部一般账户 TGA
  RRPONTSYD 隔夜逆回购 ON RRP
  DGS10     10 年期美债收益率
  DGS2      2 年期美债收益率
  SOFR      担保隔夜融资利率
  IORB      准备金余额利率
  FEDFUNDS  联邦基金有效利率

Key 从环境变量 FRED_API_KEY 或同目录 .env 读取，代码内不写死明文。
"""
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request

SERIES = [
    "WALCL", "WTREGEN", "RRPONTSYD", "DGS10",
    "DGS2", "SOFR", "IORB", "FEDFUNDS",
]

API_BASE = "https://api.stlouisfed.org/fred/series/observations"


def load_api_key():
    key = os.environ.get("FRED_API_KEY", "").strip()
    if key:
        return key
    # 尝试读取同目录 .env
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("FRED_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def fetch_series(api_key, series_id, limit=30, retries=2):
    """拉取单个序列最近 limit 条观测，失败重试，返回原始 JSON dict。"""
    params = {
        "series_id": series_id,
        "api_key": api_key,
        "file_type": "json",
        "sort_order": "desc",
        "limit": str(limit),
    }
    url = API_BASE + "?" + urllib.parse.urlencode(params)
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "DuMate/MacroLiq/1.0"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError("series=%s fetch failed: %s" % (series_id, last_err))


def parse_observations(raw):
    """提取观测列表，跳过缺失值 '.', 返回按时间升序的 [{date, value(float)}]"""
    out = []
    if not raw or "observations" not in raw:
        return out
    for obs in raw["observations"]:
        val = obs.get("value", ".")
        if val in (".", ""):
            continue
        try:
            out.append({"date": obs["date"], "value": float(val)})
        except (ValueError, KeyError):
            continue
    out.reverse()  # 升序
    return out


def main():
    parser = argparse.ArgumentParser(description="FRED 宏观流动性八个序列获取")
    parser.add_argument("--json", default="data/fred_data.json", help="输出 JSON 路径")
    parser.add_argument("--limit", type=int, default=30, help="每序列保留观测条数")
    args = parser.parse_args()

    api_key = load_api_key()
    if not api_key:
        print("[ERROR] 未找到 FRED_API_KEY（环境变量或 .env）", file=sys.stderr)
        sys.exit(2)

    result = {"fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"), "series": {}}
    for sid in SERIES:
        raw = fetch_series(api_key, sid, limit=args.limit)
        obs = parse_observations(raw)
        if not obs:
            result["series"][sid] = {"error": "no valid observations", "observations": []}
            print(f"[WARN] {sid}: 无有效观测")
            continue
        latest = obs[-1]
        result["series"][sid] = {
            "latest_date": latest["date"],
            "latest_value": latest["value"],
            "observations": obs,
        }
        print(f"[OK]   {sid}: {latest['date']} = {latest['value']}")

    out_path = args.json
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    print(f"JSON 已落盘: {out_path}")


if __name__ == "__main__":
    main()