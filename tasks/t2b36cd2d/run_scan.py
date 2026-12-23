#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_scan —— 市场融资风险扫描日报：一次性启动 + 自投递 + 结构化摘要（2026-11-30 改造）

改造背景（P1）：原来调度是「后台启动 + 最多 4 次轮询」，一次任务 5 个模型回合；
整条管线常态 13–14 分钟，超过单条命令 5 分钟的时限，所以只能反复 sleep+tail。

现在改成：
    1. 一条命令启动（setsid 脱离，本进程最多等 --wait 秒）；
    2. 报告与邮件**由脚本自己投递**（run_daily.py --send 内部就是推送+分级邮件），
       不再依赖模型读 stdout 判断；
    3. 结束时写 data/last_run.json（状态/耗时/红标数/投递回执），并打印 SUMMARY 块；
    4. 用 flock 防重入：同一 --only 已有实例在跑时直接返回「已在跑」，不再起第二份。

用法：
    python3 run_scan.py --only margin --send            # 正式跑（两融专项）
    python3 run_scan.py --only other  --send            # 正式跑（资金流与宽度）
    python3 run_scan.py --only margin --send --wait 280 # 最多等 280s，未完则转为后台继续
    python3 run_scan.py --only margin --dry-run         # 只生成不推送（校验用）

退出码：0 完成（或已转后台）；2 上游无两融数据；其它 = run_daily 的退出码。
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, "data")
LOG = os.path.join(D, "run_stdout.txt")
STATUS = os.path.join(D, "last_run.json")


def _load(p, default=None):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return default


def _tail(n=6):
    try:
        lines = [x.rstrip() for x in open(LOG, encoding="utf-8", errors="ignore").read().splitlines() if x.strip()]
    except Exception:
        return []
    return lines[-n:]


def main(argv=None):
    ap = argparse.ArgumentParser(description="市场融资风险扫描日报（一次性启动 + 自投递）")
    ap.add_argument("--only", choices=["margin", "other", "all"], default="margin")
    ap.add_argument("--send", action="store_true", help="推送飞书并按红标分级发邮件（脚本内完成）")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--date", default="")
    ap.add_argument("--wait", type=int, default=260, help="本进程最多等待秒数，超时转后台")
    ap.add_argument("--log", default="", help="run_daily stdout 落盘路径（默认 data/run_stdout.txt）")
    ap.add_argument("--status", default="", help="状态 JSON 路径（默认 data/last_run.json）")
    a = ap.parse_args(argv)

    # 合并任务后两条 --only 进程并发跑，不能共用同一个日志/状态文件（会互相覆盖）
    global LOG, STATUS
    if a.log:
        LOG = a.log if os.path.isabs(a.log) else os.path.join(HERE, a.log)
    if a.status:
        STATUS = a.status if os.path.isabs(a.status) else os.path.join(HERE, a.status)
    for _p in (os.path.dirname(LOG), os.path.dirname(STATUS)):
        if _p:
            os.makedirs(_p, exist_ok=True)

    os.makedirs(D, exist_ok=True)
    lock_path = os.path.join(D, ".run_scan_%s.lock" % a.only)
    lf = open(lock_path, "w")
    try:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("[skip] 已有 --only=%s 的运行实例（锁 %s），本次不再启动" % (a.only, os.path.basename(lock_path)))
        print("\n".join(["SUMMARY_BEGIN", "status=already_running", "only=%s" % a.only, "SUMMARY_END"]))
        return 0

    cmd = [sys.executable, "-u", "run_daily.py", "--only", a.only]
    if a.send and not a.dry_run:
        cmd.append("--send")
    if a.dry_run:
        cmd.append("--dry-run")
    if a.force:
        cmd.append("--force")
    if a.date:
        cmd += ["--date", a.date]

    started = dt.datetime.now()
    print("[scan] %s 启动：%s" % (started.strftime("%H:%M:%S"), " ".join(os.path.basename(x) if i < 2 else x
                                                                       for i, x in enumerate(cmd))))
    with open(LOG, "w", encoding="utf-8") as fh:
        proc = subprocess.Popen(cmd, cwd=HERE, stdout=fh, stderr=subprocess.STDOUT, start_new_session=True)

    deadline = time.time() + max(0, a.wait)
    while proc.poll() is None and time.time() < deadline:
        time.sleep(5)
    rc = proc.poll()
    elapsed = round((dt.datetime.now() - started).total_seconds(), 1)
    state = "done" if rc is not None else "running"

    # 结构化状态：无论完成与否都落盘，次日/人工可直接读
    lr = _load(os.path.join(D, "last_report.json"), {}) or {}
    reports = lr.get("reports") or []
    status = {
        "only": a.only, "state": state, "rc": rc, "elapsed_sec": elapsed,
        "started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
        "base_date": lr.get("base_date"), "report_period": lr.get("report_period"),
        "reports": [{k: r.get(k) for k in ("name", "red_count", "severity", "feishu_sent",
                                            "email_sent", "email_image")}
                    for r in reports],
        "tail": _tail(4),
    }
    json.dump(status, open(STATUS, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    mine = [r for r in reports if ("两融" in str(r.get("name")) if a.only == "margin" else True)]
    red = "；".join("%s 红标 %s 项·%s" % (r.get("name", ""), r.get("red_count"), r.get("severity"))
                    for r in mine) or "—"
    print("[scan] 状态=%s rc=%s 用时 %ss" % (state, rc, elapsed))
    if state == "running":
        print("[scan] 超过 --wait=%ss 未结束，进程已转后台（setsid），完成后由脚本自行推送并写 %s"
              % (a.wait, os.path.relpath(STATUS, HERE)))
    print("\n".join([
        "SUMMARY_BEGIN",
        "only=%s" % a.only,
        "state=%s" % state,
        "rc=%s" % rc,
        "base_date=%s" % lr.get("base_date"),
        "report_period=%s" % lr.get("report_period"),
        "red=%s" % red,
        "delivered=%s" % ("—" if state == "running" else
                          ("；".join("%s feishu=%s email=%s%s" % (
                              r.get("name", "")[:12], r.get("feishu_sent"), r.get("email_sent"),
                              "" if r.get("email_image") is None else
                              ("（含图）" if r.get("email_image") else "（无图）")) for r in mine) or "—")),
        "elapsed_sec=%s" % elapsed,
        "status_file=%s" % os.path.relpath(STATUS, HERE),
        "SUMMARY_END",
    ]))
    return 0 if (rc in (0, None)) else int(rc)


if __name__ == "__main__":
    sys.exit(main())