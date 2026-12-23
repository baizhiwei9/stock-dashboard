#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""run_both —— 一条任务、两个进程：两融专项 与 资金流与宽度 并行跑，各推各的报告。

为什么合并成一条
----------------
这两份报告本来就是同一条链路的两个栏目（同一个 run_daily，不同 --only），
过去拆成两条调度任务（7:30 两融专项 / 7:50 资金流与宽度）带来三个问题：
  1) 数据准备各做一遍：两次 --only 都取数、都合并 margin_detail.csv / daily_basic.csv；
  2) 互相干扰：一条崩了另一条照跑，一条写了「已推送」标记另一条也被跳过；
  3) 时间窗错开 20 分钟，晚的那条常常撞上数据还没发布。
现在只保留一个调度入口：本脚本并发拉起两个 --only 进程，各自投递自己的飞书卡片
与邮件（--send 由 run_daily 内部完成），互不代投、互不覆盖。

并发安全
--------
* 两个进程共用 data/ 下的明细与合并结果：run_daily 里用 data/.prep.lock 把
  「取数 + 合并 + 刷新」串行化（先到的做一次，后到的等它做完再计算），
  计算与推送仍并行。
* 两条进程各自写自己的日志与状态文件（run_stdout_<only>.txt / last_run_<only>.json），
  不再共写 data/run_stdout.txt 与 data/last_run.json；本脚本再把两侧结果汇总成
  一份 data/last_run.json 供 ak_run.tick 与人工读取。

用法
----
    python3 run_both.py --send --wait 260      # 正式跑（两个进程都推送）
    python3 run_both.py --dry-run              # 只生成不推送
    python3 run_both.py --send --force         # 忽略「当日已推送」标记

退出码：两个子进程里最大的那个（0 = 两条都完成）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(HERE, "data")
ONLY = ("margin", "other")
NAMES = {"margin": "市场融资风险扫描日报（两融专项）", "other": "市场融资风险扫描日报（资金流与宽度）"}


def _load(p, default=None):
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return default


def _tail_file(p, n=4):
    try:
        lines = [x.rstrip() for x in open(p, encoding="utf-8", errors="ignore").read().splitlines() if x.strip()]
    except Exception:
        return []
    return lines[-n:]


def main(argv=None):
    ap = argparse.ArgumentParser(description="市场融资风险扫描日报（两融专项 + 资金流与宽度，单任务双进程）")
    ap.add_argument("--send", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--date", default="")
    ap.add_argument("--wait", type=int, default=260, help="每条进程最多等待秒数，超时各自转后台")
    a = ap.parse_args(argv)

    os.makedirs(D, exist_ok=True)
    started = dt.datetime.now()

    procs, out_files, status_files = {}, {}, {}
    for only in ONLY:
        out_files[only] = os.path.join(D, "scan_stdout_%s.txt" % only)
        status_files[only] = os.path.join(D, "last_run_%s.json" % only)
        cmd = [sys.executable, "-u", "run_scan.py", "--only", only, "--wait", str(a.wait),
               "--log", os.path.join(D, "run_stdout_%s.txt" % only),
               "--status", status_files[only]]
        if a.send and not a.dry_run:
            cmd.append("--send")
        if a.dry_run:
            cmd.append("--dry-run")
        if a.force:
            cmd.append("--force")
        if a.date:
            cmd += ["--date", a.date]
        print("[both] 启动 %-6s %s" % (only, " ".join(cmd[2:])))
        fh = open(out_files[only], "w", encoding="utf-8")
        procs[only] = subprocess.Popen(cmd, cwd=HERE, stdout=fh, stderr=subprocess.STDOUT,
                                       start_new_session=True)
        procs[only]._fh = fh  # 持有句柄，避免被回收

    rcs = {}
    for only, p in procs.items():
        rcs[only] = p.wait()
        try:
            p._fh.close()
        except Exception:
            pass

    # 汇总两侧状态 -> data/last_run.json（tick 与人工都读这一份）
    reports, tails, states, periods, bases = [], [], {}, [], []
    for only in ONLY:
        st = _load(status_files[only], {}) or {}
        states[only] = st.get("state")
        if st.get("report_period"):
            periods.append(st["report_period"])
        if st.get("base_date"):
            bases.append(st["base_date"])
        for r in (st.get("reports") or []):
            if r.get("name") in NAMES.values():
                # 同名报告只留最新一条（两腿状态文件里可能各带一份旧记录）
                reports = [x for x in reports if x.get("name") != r.get("name")]
                reports.append(r)
        tails += _tail_file(out_files[only], 3)

    state = "done" if all(states.get(o) == "done" for o in ONLY) else "running"
    rc = max(rcs.values()) if rcs else 1
    elapsed = round((dt.datetime.now() - started).total_seconds(), 1)
    agg = {
        "only": "all", "state": state, "rc": rc, "elapsed_sec": elapsed,
        "started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
        "base_date": bases[-1] if bases else None,
        "report_period": periods[-1] if periods else None,
        "reports": reports,
        "legs": {o: {"rc": rcs.get(o), "state": states.get(o)} for o in ONLY},
        "tail": tails[-4:],
    }
    json.dump(agg, open(os.path.join(D, "last_run.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)

    red = "；".join("%s 红标 %s 项·%s" % (r.get("name", ""), r.get("red_count"), r.get("severity"))
                    for r in reports) or "—"
    if state == "running":
        delivered = "—"
    else:
        delivered = "；".join("%s feishu=%s email=%s" % (r.get("name", "")[:14], r.get("feishu_sent"),
                                                        r.get("email_sent")) for r in reports) or "—"

    print("[both] 两腿 rc=%s 状态=%s 用时 %ss" % (rcs, state, elapsed))
    print("\n".join([
        "SUMMARY_BEGIN",
        "only=all",
        "state=%s" % state,
        "rc=%s" % rc,
        "legs=%s" % json.dumps(agg["legs"], ensure_ascii=False),
        "base_date=%s" % agg["base_date"],
        "report_period=%s" % agg["report_period"],
        "red=%s" % red,
        "delivered=%s" % delivered,
        "elapsed_sec=%s" % elapsed,
        "status_file=data/last_run.json",
        "SUMMARY_END",
    ]))
    return 0 if rc == 0 else int(rc)


if __name__ == "__main__":
    sys.exit(main())