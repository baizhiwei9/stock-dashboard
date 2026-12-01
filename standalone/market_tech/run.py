#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""market_tech · 大盘技术拆解日报（StandAlone，**自包含**）

为什么这样写
============
大佬 2026-12-02：
  「大盘技术拆解，它的应该是一个定时任务，你把这个定时任务得放在那个 Standalone，
    因为我要把这东西要挪到别的机器上，整体。」
  「不要薄壳转发……你一些依赖于本机的这些个库啊、函数啊，那肯定都不行……
    如果是写的一些函数依赖于其他的，你都给我放到库里边，因为我在其他机器上，
    我就想执行 Standalone，那个部署文档就一键执行。它可以在哪执行就在哪执行了。」

所以本文件**不写死任何本机路径**，解析顺序是：

  1. 已安装的 console script `market-tech-daily`
     （来自 `pip install anchorstructor-techanly-summary`，部署时 install.sh 会装）
  2. 已安装的模块 `python -m strategies.market_tech_daily`
  3. `TECH_WS` 环境变量 / `standalone/config.env` 里指定的源码目录
  4. 常见目录兜底（~/techAnly-summary 等）

找不到就报错，并直接给出**一键安装**命令，不猜、不静默。

本文件只做四件事：
  ① 解析调用方式（见上）；② 起子进程跑；③ **校验这次真的推送出去了**；
  ④ 把失败原因写成能被 cron_guard 的 err_scan 抓到的一行。

「真的推出去了」的判定（任一命中即成功）：
  · 退出码 0，且输出里有成功标记（`feishu push: 0 success` / `[card] sent` /
    `[qq-md-card] True` / `sent（notify）`）
  · 或本次运行新产出了 `.cache/market_tech_<date>_<hhmm>.txt`
      （只在 --no-push 调试时豁免）

用法
====
    python3 standalone/market_tech/run.py                  # 正常跑 + 推送
    python3 standalone/market_tech/run.py --no-push        # 只生成不推送（调试）
    python3 standalone/market_tech/run.py --no-chart --force
    TECH_WS=/opt/techAnly-summary python3 standalone/market_tech/run.py

退出码：0 成功 / 原样透传子进程 / 124 超时 / 3 无报告 / 4 有报告未推送
"""
from __future__ import annotations

import argparse
import glob
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))          # stock-dashboard/standalone
import _shared as S                                 # noqa: E402

SUCCESS_MARKS = ("feishu push: 0 success", "[card] sent", "[qq-md-card] True",
                 "sent（notify）")


def _report_files() -> set:
    return set(glob.glob(os.path.join(S.workspace(), ".cache", "market_tech_*.txt")))


def main() -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--timeout", type=int, default=4200)
    ap.add_argument("-h", "--help", action="store_true")
    known, passthrough = ap.parse_known_args()

    if known.help:
        print(__doc__)
        return 0

    try:
        argv = S.tech_entry(passthrough)
    except SystemExit as e:
        print(e, file=sys.stderr, flush=True)
        return 2

    before = _report_files()
    env = dict(os.environ)
    env.setdefault("OPENCLAW_WORKSPACE", S.workspace())
    env.setdefault("PYTHONUNBUFFERED", "1")

    t0 = time.time()
    print("[market_tech] cmd=%s" % " ".join(argv), flush=True)
    out = ""
    try:
        r = subprocess.run(argv, env=env, timeout=max(60, known.timeout),
                           capture_output=True, text=True)
        rc = r.returncode
        out = (r.stdout or "") + (r.stderr or "")
        print(out[-8000:] if out else "", flush=True)
    except subprocess.TimeoutExpired as e:
        rc = 124
        out = ((e.stdout or "") if isinstance(e.stdout, str) else "") + \
              ((e.stderr or "") if isinstance(e.stderr, str) else "")
        print("[market_tech] ❌ 超时 %ds 被 kill" % known.timeout, flush=True)
    except Exception as e:                                      # noqa: BLE001
        print("[market_tech] ❌ 启动失败: %r" % (e,), flush=True)
        return 2
    elapsed = time.time() - t0

    new_reports = _report_files() - before
    pushed = any(m in out for m in SUCCESS_MARKS)
    print("[market_tech] 用时 %.0fs rc=%s 新报告=%d 推送标记=%s"
          % (elapsed, rc, len(new_reports), pushed), flush=True)

    if rc != 0:
        print("[market_tech] ❌ 失败退出 rc=%s（报告可能没发出）" % rc, flush=True)
        return rc
    if "--no-push" in passthrough:
        return 0
    if not pushed and not new_reports:
        print("[market_tech] ❌ 跑完了但既没有推送标记、也没有新报告文件 → 判失败",
              flush=True)
        return 3
    if not pushed:
        print("[market_tech] ⚠️ 有新报告文件但没有推送成功标记（查飞书/QQ 通道）",
              flush=True)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
