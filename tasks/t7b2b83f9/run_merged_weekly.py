# -*- coding: utf-8 -*-
"""每周五 15:10 · 六壬 × 缠论 合并周度任务编排（定时任务唯一入口）。

链路：
  1) 六壬：liuren_weekly/scripts/run_weekly.py（取数 + 起课 + 下周逐日 + 上周复盘 + 累计胜率）
  2) 缠论行情刷新：fetch_idx.py（新浪日线 / 60 分 / 30 分）
  3) 缠论周度：run_weekly.py（周五口径 T+5 · 日线 6 口径 + 三级联立 11 口径）
  4) 前视自检：verify_weekly.py（截断重算，产出 out/verify_weekly.json）
  5) 合并 HTML：make_merged_report.py（上部缠论、下部六壬两栏）
  6) 合并飞书卡片：push_merged.py --push（上半缠论、下半六壬两栏，单聊私发）

用法：
  python3 run_merged_weekly.py                # 全链路，不推送（本地验证）
  python3 run_merged_weekly.py --push         # 全链路 + 单聊私发合并卡片
  python3 run_merged_weekly.py --asof 2026-10-23 --no-fetch --push
"""
import argparse, datetime as _dt, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
LIUREN_WEEKLY = os.path.join(ROOT, "liuren_weekly")
LIUREN_SCRIPTS = os.path.join(LIUREN_WEEKLY, "scripts")
PY = sys.executable


def run(cmd, cwd, tag, must=False):
    print(f"\n===== {tag} =====\n$ {' '.join(cmd)}\n      cwd={cwd}", flush=True)
    rc = subprocess.run(cmd, cwd=cwd).returncode
    print(f"----- {tag} 退出码 {rc} -----", flush=True)
    if must and rc != 0:
        raise SystemExit(f"[中止] {tag} 失败（退出码 {rc}）")
    return rc


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", default=None, help="基准日（默认今天）；六壬据此推最近周五")
    ap.add_argument("--no-fetch", action="store_true", help="跳过两地行情刷新（用本地缓存）")
    ap.add_argument("--push", action="store_true", help="推送合并飞书卡片（单聊私发）")
    ap.add_argument("--push-group", action="store_true", help="同时推送到群机器人")
    ap.add_argument("--skip-verify", action="store_true", help="跳过前视自检")
    args = ap.parse_args(argv)

    asof = args.asof or _dt.date.today().isoformat()
    print(f"# 六壬 × 缠论 合并周度任务　基准日 {asof}")

    # 1) 六壬（不带 --push：六壬单独卡片由合并卡片取代，不再单发）
    six = [PY, os.path.join(LIUREN_SCRIPTS, "run_weekly.py")]
    if args.asof:
        six += ["--asof", asof]
    if args.no_fetch:                  # 强制离线时沿用本地缓存，否则六壬自行刷新行情
        six.append("--no-fetch")
    run(six, LIUREN_WEEKLY, "六壬周频预测（取数 / 起课 / 复盘 / 累计胜率）")

    # 2) 缠论行情刷新
    if not args.no_fetch:
        run([PY, os.path.join(HERE, "fetch_idx.py")], HERE, "缠论行情刷新（新浪 日线/60分/30分）")

    # 3) 缠论周度
    run([PY, os.path.join(HERE, "run_weekly.py")], HERE, "缠论周度（周五口径 T+5 · 三级联立）", must=True)

    # 4) 前视自检
    if not args.skip_verify:
        run([PY, os.path.join(HERE, "verify_weekly.py")], HERE, "前视自检（截断重算）")

    # 5) 合并 HTML
    run([PY, os.path.join(HERE, "make_merged_report.py")], HERE, "合并 HTML 报告", must=True)

    # 6) 合并飞书卡片
    pc = [PY, os.path.join(HERE, "push_merged.py")]
    if args.push:
        pc.append("--push")
    if args.push_group:
        pc.append("--push-group")
    rc = run(pc, HERE, "合并飞书卡片（缠论在上 / 六壬在下两栏）")

    print("\n# 链路完成")
    return 0 if rc == 0 else rc


if __name__ == "__main__":
    raise SystemExit(main())