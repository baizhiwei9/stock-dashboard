#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""汇总第八/九轮探测结论，生成可获取性判定报告 availability_report.json。"""
import json
import os

REPORT = {
    "generated_at": "2026-10-13",
    "note": "全部判定由程序化探测脚本完成（probe_sources7/8/9.py），数据均来自真实响应验证",
    "sources": {
        "ice_move": {
            "label": "ICE MOVE 指数",
            "verdict": "partial",
            "channel": {"latest": "CNBC quote API https://quote.cnbc.com/..."},
            "latest_found": {"value": 100.68, "time": "2026-10-13 12:17 EDT", "name": "ICE BofA US Bond Market Option Volatility Estimate Index"},
            "history": {
                "verdict": "blocked",
                "detail": "Yahoo query2 403(crumb流程失败)、Stooq 被JS反爬、stockanalysis 无MOVE指数、investing.com API 400/403、NASDAQ期权不可用",
                "fallback": "TradingEconomics 页面HTTP 200可解析HTML，需写爬虫；或CNBC页面JS渲染，需浏览器自动化"
            }
        },
        "nyfed_acm": {
            "label": "NY Fed ACM Term Premium",
            "verdict": "ok",
            "channel": "https://www.newyorkfed.org/medialibrary/media/research/data_indicators/ACMTermPremium.csv (实际为xlsx容器，pandas read_excel可解析)",
            "latest_found": {"date": "30-Sep-2026", "acmy10": 5.25896, "acmtp10": 0.88501, "cols": ["DATE","ACMY01..10","ACMTP01..10","ACMRNY01..10"]}
        },
        "ecb_bs": {
            "label": "ECB 资产负债表（总资产）",
            "verdict": "ok",
            "channel": "FRED序列 ECBASSETSW（周频，百万欧元）",
            "latest_found": {"date": "2026-10-09", "value": 5943911.0},
            "alt_tried": "data-api.ecb.europa.eu SDMX BSI key 返回无观测/400/404；SDW旧域名DNS不可达"
        },
        "boj_bs": {
            "label": "BOJ 资产负债表（总资产）",
            "verdict": "ok",
            "channel": "FRED序列 JPNASSETS（月频，亿日元）",
            "latest_found": {"date": "2026-09-01", "value": 6250253}
        },
        "pboc_claims": {
            "label": "PBoC 对其他存款性公司债权",
            "verdict": "ok",
            "channel": "pbc.gov.cn eportal 货币当局资产负债表 HTML表格（GBK编码），行名：对其他存款性公司债权 Claims on Other Depository...",
            "sample": {"file": "2011s04.htm 为2011年数据", "row_sample": ["对其他存款性公司债权", 15912.63, 10478.06]},
            "implemented": "2026-12-20 起走 akshare macro_china_central_bank_balance（新浪财经转央行货币当局资产负债表），最新 2026-11 = 224587.76 亿元；脚本 china_liquidity_fetch.py"
        },
        "pboc_gold": {
            "label": "PBoC 黄金储备",
            "verdict": "ok",
            "channel": "pbc.gov.cn 黄金和外汇储备报表（GBK编码），行名：黄金储备（万盎司）",
            "sample": {"file": "2011s09.htm 为2011年数据", "row_sample": ["黄金储备（万盎司）", 3389]},
            "implemented": "2026-12-20 起走 akshare：macro_china_central_bank_balance 的「货币黄金」（2026-11 = 5824.84 亿元）+ macro_china_fx_gold 的「黄金储备」（2026-11 = 2883.98 亿美元）"
        },
        "global_m2": {
            "label": "GlobalM2_USD（美国+中国+日本+欧元区 M2 折算美元加总）",
            "verdict": "ok",
            "us": {"verdict": "ok", "channel": "Fed H.6 表1（SA）/ FRED M2SL（有 Key 时优先）", "latest": {"date": "2026-10", "value_billions_usd": 23532.8}},
            "cn": {"verdict": "ok", "channel": "akshare macro_china_money_supply（新浪财经·央行货币供应量）", "latest": {"date": "2026-11", "value_yi_cny": 3610439.85}},
            "jp": {"verdict": "ok", "channel": "BOJ 货币供应统计（已有落盘 boj_m2_jpy_full.json）"},
            "ea": {"verdict": "ok", "channel": "ECB BSI M2（已有落盘 ecb_m2_eur_full.json）"},
            "fx": {"verdict": "ok", "channel": "open.er-api.com（USD 基准，无需 Key）", "note": "FRED DEX* 本机易超时，改由 fx_latest.json 提供，缺失才回退"}
        }
    },
    "summary": {
        "ok": ["nyfed_acm", "ecb_bs", "boj_bs", "pboc_claims", "pboc_gold", "global_m2", "fx"],
        "partial_need_crawler": ["ice_move(历史，改本地逐周累积)"],
        "fail_reason": "无不可获取项；MOVE 历史商业源反爬，改每周落盘累积（data/ice_move_record.json）"
    }
}

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "availability_report.json")
os.makedirs(os.path.dirname(out), exist_ok=True)
with open(out, "w", encoding="utf-8") as fh:
    json.dump(REPORT, fh, ensure_ascii=False, indent=2)
print("availability_report.json 已生成:")
print(json.dumps(REPORT["summary"], ensure_ascii=False, indent=2))