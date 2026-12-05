#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MOVE 波动率专项监控报告：独立于美债监控任务。

读取 data/ice_move_record.json（逐周记录），把本次需求数据放在卡片最前，
通过飞书 webhook 推送 lark_md 卡片；同时输出 Markdown 报告文件。
"""
import json
import os
import sys
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RECORD_PATH = os.path.join(BASE_DIR, "data", "ice_move_record.json")
# 2026-12-05：原先把机器人 webhook 明文写在这里，不能入库。改为读统一凭据库
# （case/_lib/feishu_creds 的 feishu.webhook），也支持 FEISHU_WEBHOOK_URL 覆盖。
WEBHOOK = os.environ.get("FEISHU_WEBHOOK_URL", "")
if not WEBHOOK:
    try:
        sys.path.insert(0, os.path.abspath(os.path.join(BASE_DIR, "..", "_lib")))
        import feishu_creds
        WEBHOOK = feishu_creds.WEBHOOK_URL
    except Exception:
        WEBHOOK = ""
REPORT_OUT = os.path.join(os.path.dirname(BASE_DIR), "move_weekly_report.md")
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"


def load_record():
    with open(RECORD_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def build_md(rec):
    hist = rec.get("history", [])
    cur = hist[-1] if hist else None
    if not cur:
        return None
    first = hist[0]
    base_pct = cur.get("base_pct")
    base_txt = (f"相对首期 **{base_pct:+.2f}%**（vs {first['date']} 基线 {first['value']}）"
                if base_pct is not None
                else f"首期基线（{first['date']} = {first['value']}），下期起计算同比")
    lines = [
        f"**最新值：{cur['value']}**（{cur['date']}）",
        f"日变动：**{cur.get('change_pct', '-')}**（{cur.get('change', '-')}），前收 {cur.get('prev_close', '-')}",
        f"{base_txt}",
        f"数据源：{cur.get('source', 'CNBC quote API')}",
    ]
    return "\n".join("• " + ln for ln in lines)


def build_card(rec):
    md = build_md(rec)
    if md is None:
        return None
    header_md = "MOVE 波动率监控 | 来自 DoMate\n报告生成：2026-10-14 01:35（北京时间）"
    elems = [
        {"tag": "div", "text": {"tag": "lark_md", "content": header_md}},
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": "**⓵ 本次需求核心数据（MOVE 变动监控）**\n" + md}},
        {"tag": "div", "text": {"tag": "lark_md", "content": "**⓶ 历史序列探测结论**\n"
                                                          "• 已探测 11 个免费来源并记录失败原因：CBOE CDN(403)、Yahoo(403)、investing(400/403)、Barchart(403)、MarketWatch(401)、Stooq(反爬)、WSJ(不可达)、FRED(未收录)等\n"
                                                          "• MOVE 历史日线当前无免费程序化通道；如需回溯需 CBOE 官方付费或 Bloomberg/Refinitiv 终端"}},
        {"tag": "div", "text": {"tag": "lark_md", "content": "**⓷ 逐周同比记录安排**\n"
                                                          "• 定时任务「ICE MOVE 逐周记录」：每周一 09:00（北京时间）自动拉取并追加\n"
                                                          "• 下次运行：2026-10-19（周一）\n"
                                                          "• 每期自动计算周环比（vs 上期）＋相对首期变动，历史记录不覆盖"}},
        {"tag": "hr"},
        {"tag": "div", "text": {"tag": "lark_md", "content": "数据口径：CNBC 实时 quote（.MOVE）｜本报告独立于美债监控任务"}},
    ]
    return {"msg_type": "interactive", "card": {"header": {"title": {"tag": "plain_text", "content": "MOVE 波动率监控 | 来自 DoMate"}}, "elements": elems}}


def send(payload):
    req = urllib.request.Request(
        WEBHOOK,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def write_report(rec):
    md = build_md(rec)
    hist = rec.get("history", [])
    rows = "\n".join(
        f"| {h['date']} | {h['value']} | {h.get('change_pct', '-')} | "
        f"{h.get('wow_pct', '-') if h.get('wow_pct') is not None else '-'} | "
        f"{h.get('base_pct', '-') if h.get('base_pct') is not None else '-'} |"
        for h in hist
    )
    content = (
        "# MOVE 波动率监控（ICE BofA US Bond Market Option Volatility Estimate Index）\n\n"
        "> 独立于美债监控任务的专项报告｜数据源：CNBC 实时 quote（.MOVE）\n\n"
        "## 本次需求核心数据\n\n"
        + md.replace("• ", "- ") + "\n\n"
        "## 逐周记录明细\n\n"
        "| 日期 | MOVE | 当日变动 | 周环比 | 相对首期 |\n"
        "| --- | ---: | ---: | ---: | ---: |\n" + rows + "\n\n"
        "## 历史序列探测结论\n\n"
        "- 已探测 11 个免费来源：CBOE CDN(403)、Yahoo(403)、investing(400/403)、Barchart(403)、MarketWatch(401)、Stooq(反爬)、WSJ(不可达)、FRED(未收录) 等，均无法获取 MOVE 历史日线\n"
        "- 如需回溯历史，需 CBOE 官方付费下载或 Bloomberg/Refinitiv 等机构数据终端\n\n"
        "## 记录安排\n\n"
        "- 定时任务「ICE MOVE 逐周记录」：每周一 09:00（北京时间）自动拉取并追加\n"
        "- 下次运行：2026-10-19（周一）\n"
        "- 每期自动计算周环比（vs 上期）＋相对首期变动（vs 首期基线），历史记录不覆盖\n"
    )
    with open(REPORT_OUT, "w", encoding="utf-8") as f:
        f.write(content)
    return REPORT_OUT


def main():
    rec = load_record()
    payload = build_card(rec)
    report_path = write_report(rec)
    if payload is None:
        print("[FAIL] 记录为空，无法生成报告")
        sys.exit(1)
    last_err = None
    for attempt in range(2):
        try:
            resp = send(payload)
            print("[SEND] code=%s msg=%s" % (resp.get("code"), resp.get("msg")))
            if resp.get("code") == 0:
                print("[OK] 推送成功，报告落盘:", report_path)
                return 0
            last_err = "code=%s msg=%s" % (resp.get("code"), resp.get("msg"))
        except Exception as exc:  # noqa: BLE001
            last_err = repr(exc)
        time.sleep(3)
    print("[FAIL] 推送失败:", last_err)
    print("[FALLBACK] 报告内容已落盘:", report_path)
    return 1


if __name__ == "__main__":
    sys.exit(main())