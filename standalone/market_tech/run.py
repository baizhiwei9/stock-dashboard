#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""market_tech · 大盘技术拆解日报（StandAlone）

为什么放这里
============
大佬 2026-12-02：「大盘技术拆解，它的应该是一个定时任务，你把这个定时任务得放在那个
Standalone，因为我要把这东西要挪到别的机器上，整体。」

→ 入口统一收敛到 `standalone/`：**迁机器时只搬这一层 + crontab，任务清单就是目录清单**，
  不用再满机器找散落在 techAnly-summary / workspace 各处的调用方式。

本文件只做三件事，**不含任何分析逻辑**：
  1. 定位 techAnly-summary（`TECH_WS` 环境变量 → 常见路径 → workspace 同级）；
  2. 起子进程跑 `strategies/market_tech_daily.py`（参数原样透传）；
  3. **校验这次是不是真的推送出去了**（这是 2026-11-30/12-01 事故的根因：
     跑满 69 分钟、最后异常退出、一条没发，而 cron 日志谁也没看）。

判定「推出去了」的口径（任一命中即算成功）：
  · 退出码 0，且 stdout/stderr 里出现成功标记
    （`feishu push: 0 success` / `[card] sent` / `[qq-md-card] True`）
  · 或者本次运行新产出了报告文件 `.cache/market_tech_<date>_<hhmm>.txt`
退出码非 0、或超时、或没有任何成功标记 → **非零退出 + 明确错误行**，
让 cron_guard（`standalone/cron_guard/`）的 err_scan 能抓到并报警。

用法
====
    python3 standalone/market_tech/run.py                  # 正常跑 + 推送
    python3 standalone/market_tech/run.py --no-push        # 只生成不推送（调试）
    python3 standalone/market_tech/run.py --no-chart --force
    TECH_WS=/root/techAnly-summary python3 standalone/market_tech/run.py

crontab（工作日 20:25）：
    25 20 * * 1-5 cd /root/ghwork/stock-dashboard && \\
      OPENCLAW_WORKSPACE=/root/.openclaw/workspace timeout 4200 \\
      python3 standalone/market_tech/run.py \\
      >> /root/.openclaw/workspace/.cache/market_tech_cron.log 2>&1
"""
from __future__ import annotations

import argparse
import glob
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.environ.get("OPENCLAW_WORKSPACE") or os.path.expanduser("~/.openclaw/workspace")

SUCCESS_MARKS = ("feishu push: 0 success", "[card] sent", "[qq-md-card] True",
                 "sent（notify）")


def find_tech() -> str:
    """找 techAnly-summary 根目录（迁机器时改环境变量即可）。"""
    cands = [
        os.environ.get("TECH_WS") or "",
        os.environ.get("TECHANLY_WS") or "",
        os.path.expanduser("~/techAnly-summary"),
        os.path.join(os.path.dirname(WS), "techAnly-summary"),
        "/root/techAnly-summary",
    ]
    for p in cands:
        if p and os.path.exists(os.path.join(p, "strategies", "market_tech_daily.py")):
            return os.path.abspath(p)
    raise SystemExit(
        "[market_tech] 找不到 techAnly-summary（已试 %s）\n"
        "           → 设置环境变量 TECH_WS=/path/to/techAnly-summary"
        % [p for p in cands if p])


def _report_files() -> set:
    return set(glob.glob(os.path.join(WS, ".cache", "market_tech_*.txt")))


def main() -> int:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--timeout", type=int, default=4200)
    ap.add_argument("-h", "--help", action="store_true")
    known, passthrough = ap.parse_known_args()

    if known.help:
        print(__doc__)
        return 0

    tech = find_tech()
    script = os.path.join(tech, "strategies", "market_tech_daily.py")
    before = _report_files()

    env = dict(os.environ)
    env.setdefault("OPENCLAW_WORKSPACE", WS)
    env["TECH_WS"] = tech
    # 容器 IPv6 不通：子进程继承，但这里也显式设一下 Py 层开关
    env.setdefault("PYTHONUNBUFFERED", "1")

    t0 = time.time()
    print("[market_tech] py=%s script=%s" % (sys.executable, script), flush=True)
    try:
        r = subprocess.run([sys.executable, script] + passthrough,
                           cwd=tech, env=env, timeout=max(60, known.timeout))
        rc, out = r.returncode, ""
    except subprocess.TimeoutExpired as e:
        rc = 124
        out = ((e.stdout or b"").decode("utf-8", "replace")
               if isinstance(e.stdout, bytes) else (e.stdout or ""))
        print("[market_tech] ❌ 超时 %ds 被 kill" % known.timeout, flush=True)
    except Exception as e:                                        # noqa: BLE001
        print("[market_tech] ❌ 启动失败: %r" % (e,), flush=True)
        return 2
    finally:
        elapsed = time.time() - t0

    new_reports = _report_files() - before
    pushed = any(m in out for m in SUCCESS_MARKS)
    print("[market_tech] 用时 %.0fs rc=%s 新报告=%d 推送标记=%s"
          % (elapsed, rc, len(new_reports), pushed), flush=True)

    if rc != 0:
        # 关键：明确说出「这次不成功」，并带一行可被 err_scan 抓到的错误
        print("[market_tech] ❌ 失败退出 rc=%s（报告可能没发出）" % rc, flush=True)
        return rc

    if "--no-push" in passthrough:
        return 0

    if not pushed and not new_reports:
        print("[market_tech] ❌ 跑完了但既没有推送标记、也没有新报告文件 → 判失败",
              flush=True)
        return 3

    if not pushed:
        print("[market_tech] ⚠️ 有新报告文件但没有推送成功标记（请查飞书/QQ 通道）",
              flush=True)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
