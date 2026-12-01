#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 task.json 的真实 timeout 跑批（2026-12-01）。

为什么要这个脚本
----------------
手工跑批时最容易被「图省事」的做法坑到：给所有任务套同一个上限（比如 900s），
于是 `limit_up_morning`（task.json timeout=3900）跑到 1020s 就被杀掉，日志里
记成 rc=124「超时」——看着像任务卡死，实际是观察窗设短了。

这个脚本的口径：
  · 每个任务的超时 = **它自己 task.json 的 timeout + 120s 余量**，不做全局压缩；
  · 只跑 fetch/check/render/emit，**跳过 dispatch**（不对外发飞书/邮件）；
  · 默认并发 2，可调；任务之间不共享 cache 的提醒写在 README，跑批不替你判断；
  · 结果逐条落 CSV，并区分通过 / 失败 / 真超时（运行时长触到上限才算超时）。

用法：
    python3 scripts/run_tasks_batch.py                        # 全部任务
    python3 scripts/run_tasks_batch.py --keys wide_t5,cycle_monitor
    python3 scripts/run_tasks_batch.py --jobs 3 --out /tmp/batch.csv
    python3 scripts/run_tasks_batch.py --skip limit_up_morning,limit_up_noon

退出码：全部通过 0；有失败 1；参数/环境错误 2。
"""
import argparse
import csv
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(HERE, "case", "_lib"))

MARGIN = 120          # 在 task.json timeout 之上再留的余量
STAGES = "fetch,check,render,emit"


def load_tasks(extra_dirs: str = ""):
    import case_registry                                    # noqa: PLC0415
    tasks = case_registry.load_tasks(HERE, only_enabled=False)
    out = []
    for t in tasks or []:
        key = t.get("key")
        if not key:
            continue
        out.append({
            "key": key,
            "timeout": int(t.get("timeout") or 600),
            "enabled": bool(t.get("enabled")),
            "metrics": len(t.get("metrics") or []),
            "dir": t.get("_dir") or "",
        })
    return out


def run_one(task: dict, do_publish: bool, run_dir: str) -> dict:
    key = task["key"]
    limit = task["timeout"] + MARGIN
    log = os.path.join(run_dir, "logs", "%s.log" % key)
    os.makedirs(os.path.dirname(log), exist_ok=True)
    cmd = [sys.executable, "-u", os.path.join(HERE, "case", "_lib", "runner.py"),
           "--task", key, "--only", STAGES]
    env = os.environ.copy()
    env.setdefault("PYTHONPATH", os.path.join(HERE, "..", "py_deps"))
    if not do_publish:
        env["CASE_NO_PUBLISH"] = "1"
    t0 = time.time()
    timed_out = False
    rc = 0
    with open(log, "w", encoding="utf-8") as fh:
        try:
            p = subprocess.run(cmd, cwd=HERE, env=env, stdout=fh,
                               stderr=subprocess.STDOUT, timeout=limit)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            rc = 124
    dur = round(time.time() - t0, 1)
    # 只有「时长触到上限」才叫超时；rc 非 0 但没到上限是普通失败
    verdict = "timeout" if timed_out else ("pass" if rc == 0 else "fail")
    return {"key": key, "rc": rc, "sec": dur, "limit": limit,
            "verdict": verdict, "log": log}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--keys", default="", help="只跑这些任务（逗号分隔）")
    ap.add_argument("--skip", default="", help="跳过这些任务（逗号分隔）")
    ap.add_argument("--jobs", type=int, default=2, help="并发数，默认 2")
    ap.add_argument("--out", default="/tmp/run_tasks_batch.csv")
    ap.add_argument("--run-dir", default="/tmp/run_tasks_batch")
    ap.add_argument("--no-publish", action="store_true",
                    help="只写 latest.json，不落指标仓（默认落库）")
    a = ap.parse_args()

    tasks = load_tasks()
    if not tasks:
        print("[batch] 没读到任何任务，检查 case_registry", file=sys.stderr)
        return 2
    want = {k.strip() for k in a.keys.split(",") if k.strip()}
    drop = {k.strip() for k in a.skip.split(",") if k.strip()}
    picked = [t for t in tasks if (not want or t["key"] in want) and t["key"] not in drop]
    if not picked:
        print("[batch] 过滤后没有任务可跑", file=sys.stderr)
        return 2

    os.makedirs(os.path.join(a.run_dir, "logs"), exist_ok=True)
    print("[batch] %d 个任务，并发 %d，超时按各自 task.json + %ds"
          % (len(picked), a.jobs, MARGIN), flush=True)

    rows = []
    with ThreadPoolExecutor(max_workers=max(1, a.jobs)) as ex:
        futs = {ex.submit(run_one, t, not a.no_publish, a.run_dir): t for t in picked}
        for f in futs:
            pass
        for f in futs:
            t = futs[f]
            try:
                r = f.result()
            except Exception as e:                          # noqa: BLE001
                r = {"key": t["key"], "rc": 99, "sec": 0, "limit": t["timeout"] + MARGIN,
                     "verdict": "error", "log": ""}
                print("[batch] %s 执行异常：%r" % (t["key"], e), flush=True)
            rows.append(r)
            print("  %-26s %-7s rc=%-3s %6.1fs / 上限 %ss"
                  % (r["key"], r["verdict"], r["rc"], r["sec"], r["limit"]), flush=True)

    with open(a.out, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["key", "rc", "sec", "limit", "verdict", "log"])
        w.writeheader()
        for r in sorted(rows, key=lambda x: x["key"]):
            w.writerow(r)

    n_pass = sum(1 for r in rows if r["verdict"] == "pass")
    n_fail = sum(1 for r in rows if r["verdict"] == "fail")
    n_to = sum(1 for r in rows if r["verdict"] == "timeout")
    print("\n[batch] 通过 %d / 失败 %d / 真超时 %d（共 %d）→ %s"
          % (n_pass, n_fail, n_to, len(rows), a.out), flush=True)
    if n_to:
        print("[batch] 真超时任务：%s"
              % ", ".join(r["key"] for r in rows if r["verdict"] == "timeout"))
    return 0 if n_fail == 0 and n_to == 0 else 1


if __name__ == "__main__":
    sys.exit(main())