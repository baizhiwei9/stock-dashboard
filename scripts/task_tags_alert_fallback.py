#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务标签 alert 级汇总：邮件兜底 + 飞书卡片报告。

2026-12-28 起恢复 22:35 的飞书群报告，格式与邮件一致：开头是红/绿分位
风险速览表，后面是逐条人话解读；目标群走 ``notify_init.resolve_chat("tags")``
（不写死 chat_id），发送走 ``data_hub.tech.notify --channel feishu`` 的
交互式卡片 + ``notify_log`` feishu 幂等。邮件仍保留原先的「只补未发 email
行」兜底语义。等价于飞书侧旧 CLI 的 ``--channel feishu --level alert``。

背景（2026-11-27，#149 之后）
──────────────────────────
`task_tags_notify` 原先在 22:35 把当天所有 alert 级结论凑成一封
「任务标签·严重」邮件。该统一邮件已改成「每个任务跑完当场发自己那封」，
前提是各适配器调用 data_hub 侧的逐任务发送器（`notify_now`）。

问题：`notify_now` 在本仓与 DataHub 的所有分支/提交里都不存在，
`data_hub.tech.tasks.*` / `producers.*` 也不发任何通知。也就是说
统一邮件删掉之后，alert 级结论的邮件通道会**静默归零** —— 报告照常
「成功」推飞书，邮件一封不发，没人发现。

本脚本只做一件事：**先查库，再决定要不要兜底发**
──────────────────────────────────────────────
读 notify_log 判断近 N 天的 alert 级记录里还有没有「没发过 email」的行：

- 全部已发（逐任务邮件确实在工作）→ 直接跳过，不重复发（保持 #149 的语义）；
- 还有没发的（逐任务发送器缺失 → 静默丢失）→ 走 `data_hub.tech.notify`
  发一封汇总兜底；该模块自身还有 notify_log 幂等，已发的行不会重发；
- 探测失败（DataHub 不可导入 / 库读不到）→ 保守发送，宁可多一封也不静默丢。

用法
────
    python3 scripts/task_tags_alert_fallback.py --to {{MAIL_DEFAULT_TO}}          # 判定 + 兜底发送
    python3 scripts/task_tags_alert_fallback.py --to {{MAIL_DEFAULT_TO}} --dry-run # 只打印判定，不发

退出码：0=跳过或已发送成功；非 0=发送失败（交给 health_run 判失败）。
"""
from __future__ import annotations

import argparse
import importlib
import os
import subprocess
import sys

CHANNEL = "email"


def _notify_mod():
    """按模块名取 data_hub.tech.notify（不能 `import ... as n`，tech/__init__ 里有同名函数）。"""
    return importlib.import_module("data_hub.tech.notify")


def default_to() -> str:
    """收件人：环境变量 → DataHub 配置 MAIL_DEFAULT_TO / MAIL_TO_ADDR。"""
    val = (os.environ.get("MAIL_DEFAULT_TO") or "").strip()
    if val:
        return val
    try:
        from data_hub import get_secret
        for key in ("MAIL_DEFAULT_TO", "MAIL_TO_ADDR"):
            v = (get_secret(key, "") or "").strip()
            if v:
                return v
    except Exception as e:                                    # noqa: BLE001
        print("[alert-email] 读取 MAIL_DEFAULT_TO 失败：%s: %s"
              % (type(e).__name__, e), flush=True)
    return ""


def pending_alert_rows(days: int):
    """返回 (alert 行数, 其中未发 email 的行数)。探测不了就抛异常，由调用方保守处理。"""
    n = _notify_mod()
    rows = n.fetch_tagged(level="alert", days=days, latest_only=True)
    conn = n._connect()
    try:
        n._ensure_log(conn)
        miss = [r for r in rows
                if not n._already_sent(conn, r["metric_key"], r["security_id"],
                                       r["obs_date"], CHANNEL)]
    finally:
        conn.close()
    return len(rows), len(miss)


def _case_lib_dir() -> str:
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "case", "_lib")


def resolve_tags_chat():
    """返回 ``(chat_id, source)``；统一由 case/_lib/notify_init 解析 tags 群。"""
    try:
        lib = _case_lib_dir()
        if lib not in sys.path:
            sys.path.insert(0, lib)
        import notify_init
        return notify_init.resolve_chat("tags")
    except Exception as e:                                    # noqa: BLE001
        print("[alert-feishu] 解析 tags 群失败：%s: %s"
              % (type(e).__name__, e), flush=True)
        return "", ""


def run_email_fallback(a, to: str) -> int:
    """邮件兜底：只有库里还有未发 email 的 alert 行时才补发汇总。"""
    try:
        n_rows, n_miss = pending_alert_rows(a.days)
    except Exception as e:                                    # noqa: BLE001
        print("[alert-email] 探测 notify_log 失败（%s: %s）→ 保守发送汇总邮件"
              % (type(e).__name__, e), flush=True)
    else:
        print("[alert-email] 近 %d 天 alert 记录 %d 条，其中未发过 email 的 %d 条"
              % (a.days, n_rows, n_miss), flush=True)
        if n_miss == 0:
            print("[alert-email] 已由逐任务邮件覆盖，跳过兜底（不重复发）", flush=True)
            return 0

    cmd = [sys.executable, "-u", "-m", "data_hub.tech.notify",
           "--channel", CHANNEL, "--to", to, "--level", "alert",
           "--days", str(a.days), "--title", a.title,
           "--subject-prefix", a.subject_prefix]
    print("[alert-email] 兜底发送：%s" % " ".join(cmd[3:]), flush=True)
    if a.dry_run:
        print("[alert-email] dry-run，未真发", flush=True)
        return 0
    return subprocess.call(cmd)


def send_feishu_report(days: int, title: str, subject_prefix: str) -> int:
    """把近 days 天 alert 结论按同款风险速览+逐条解读卡片发到 tags 群。"""
    chat_id, source = resolve_tags_chat()
    if not chat_id:
        print("[alert-feishu] 未配置任务标签飞书群（tags），无法发送报告", flush=True)
        return 1
    print("[alert-feishu] 飞书报告目标群 tags（来源 %s），近 %d 天 alert 行"
          % (source or "未知", days), flush=True)
    try:
        n = _notify_mod()
        # 与旧飞书汇总等价的 level=alert；卡片渲染/幂等都由 data_hub.tech.notify 负责
        res = n.notify(channel="feishu", days=days, level="alert",
                       latest_only=True, title=title,
                       subject_prefix=subject_prefix, chat_id=chat_id)
    except Exception as e:                                    # noqa: BLE001
        print("[alert-feishu] 飞书报告发送异常：%s: %s"
              % (type(e).__name__, e), flush=True)
        return 1
    if not res.get("ok"):
        print("[alert-feishu] 飞书报告未发出：%s"
              % (res.get("reason") or res), flush=True)
        return 1
    print("[alert-feishu] 飞书报告已发：%s（%s）"
          % (res.get("subject") or "", res.get("reason") or ""), flush=True)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="alert 级结论汇总：邮件兜底 + 飞书卡片报告")
    ap.add_argument("--to", default="", help="收件人（逗号分隔）；缺省读 MAIL_DEFAULT_TO")
    ap.add_argument("--days", type=int, default=7, help="回看天数，默认 7")
    ap.add_argument("--title", default="任务结论标签汇总")
    ap.add_argument("--subject-prefix", default="【任务标签·严重】")
    ap.add_argument("--feishu-subject-prefix", default="【任务标签】")
    ap.add_argument("--no-feishu", action="store_true",
                    help="只跑邮件兜底，不发飞书群报告")
    ap.add_argument("--dry-run", action="store_true", help="只打印判定，不发送")
    a = ap.parse_args(argv)

    to = (a.to or "").strip() or default_to()
    if to:
        rc_email = run_email_fallback(a, to)
    else:
        print("[alert-email] 未配置收件人（MAIL_DEFAULT_TO），无法兜底", flush=True)
        rc_email = 1

    rc_feishu = 0
    if not a.no_feishu:
        if a.dry_run:
            chat_id, source = resolve_tags_chat()
            if chat_id:
                print("[alert-feishu] 飞书报告目标群 tags（来源 %s），dry-run，未真发"
                      % (source or "未知"), flush=True)
            else:
                print("[alert-feishu] 未配置任务标签飞书群（tags），dry-run，未真发",
                      flush=True)
        else:
            rc_feishu = send_feishu_report(a.days, a.title,
                                           a.feishu_subject_prefix)
    return 1 if (rc_email or rc_feishu) else 0


if __name__ == "__main__":
    sys.exit(main())