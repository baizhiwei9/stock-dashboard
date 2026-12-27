# -*- coding: utf-8 -*-
"""周更唯一入口：「将军成长股拓扑选股」×「预期差周报」合并版

顺序：
  ① 预期差打分（consensus_gap：行业 + 个股两档，明细落库 hub_points，本步不单独推卡）
  ② 将军成长股全市场链路（全市场取数 → 条件过滤 → 拓扑 → 缠论 → 选股 → 分图 → 硬门禁，本步不推卡）
  ③ 合并推送一块飞书卡片：开头先讲“选出了什么”，再接预期差 Top，最后附分图与逐行业明细

设计：两块算法各自沿用原实现（consensus_gap.py / run_report.py），本文件只做编排与合并卡片，
不改任何评分或选股逻辑；任何一块失败都不静默——缺哪块就在卡片与退出码上如实体现。

用法: python3 run_weekly.py [--task-dir DIR] [--no-push] [--skip-gap] [--skip-gg] [--skip-fetch]
退出码: 0=两块都成功; 1=将军选股失败（致命，无名单不出卡）; 3=预期差失败/未取到（卡片照发并注明缺口）
"""
import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
from ws_paths import pick_ws  # noqa: E402

WS = os.path.abspath(os.path.join(HERE, "..", ".."))
TITLE_TPL = "将军成长股拓扑选股 × 预期差周报 ｜ %s ｜ 来自 DoMate"


def find_gap_dir():
    """定位 consensus_gap 代码目录（合并后仍复用其实现，不复制算法）。"""
    cands = [
        os.environ.get("CONSENSUS_GAP_DIR"),
        os.path.join(HERE, "..", "consensus_gap"),                       # precious-task case 兄弟目录
        os.path.join(WS, "projects", "AnchorStructor", "precious-task", "case", "consensus_gap"),
        os.path.join(WS, "projects", "precious-task", "case", "consensus_gap"),
    ]
    for c in cands:
        if c and os.path.exists(os.path.join(c, "consensus_gap.py")):
            return os.path.abspath(c)
    return None


def find_datahub():
    cands = [
        os.environ.get("DATAHUB_PATH"),
        os.path.join(WS, "projects", "AnchorStructor", "datahub-multi-tier"),
        os.path.join(WS, "datahub-multi-tier"),
        os.path.join(WS, "datahub"),
    ]
    for c in cands:
        if c and os.path.isdir(os.path.join(c, "data_hub")):
            return os.path.abspath(c)
    return None


def run(cmd, cwd, env=None, label=""):
    print("--- %s ---" % label, flush=True)
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    out = (r.stdout or "").strip()
    print(out[-1200:] if out else (r.stderr or "").strip()[-600:], flush=True)
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task-dir", default=HERE)
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--skip-gap", action="store_true")
    ap.add_argument("--skip-gg", action="store_true")
    ap.add_argument("--skip-fetch", action="store_true", help="透传给 run_report.py（复用已缓存行情）")
    a = ap.parse_args()
    T = os.path.abspath(a.task_dir)
    # 子步骤统一拿到归一化后的工作区根（DUMATE_WORKSPACE 可能是 ses_* 会话目录，
    # 子进程不会继承 run_report 内部的改写，必须由编排层先归一化再传下去）。
    ws_root, _ = pick_ws(HERE)
    base_env = dict(os.environ)
    base_env["DUMATE_WORKSPACE"] = ws_root
    gap_out = os.path.join(T, "data", "gap")
    gap_json = os.path.join(gap_out, "summary.json")
    rc_gap = 0

    # ① 预期差（失败不致命：卡片里显式注明缺口，不用旧值顶替）
    if not a.skip_gap:
        gd = find_gap_dir()
        if not gd:
            print("[warn] 找不到 consensus_gap 目录（设 CONSENSUS_GAP_DIR 指过去）", flush=True)
            rc_gap = 3
        else:
            env = dict(base_env)
            env["PYTHONPATH"] = os.pathsep.join([gd, env.get("PYTHONPATH", "")]).strip(os.pathsep)
            dh = find_datahub()
            if dh:
                env["DATAHUB_PATH"] = dh
            rc_gap = run([sys.executable, os.path.join(gd, "consensus_gap.py"),
                          "--out-dir", gap_out, "--no-push"],
                         cwd=gd, env=env, label="① 预期差打分（行业 + 个股，落库 hub_points）")
            if rc_gap != 0:
                print("[warn] 预期差环节退出码 %s（落库/取数失败），卡片将注明缺口" % rc_gap, flush=True)

    # ② 将军成长股链路（致命：没有名单就不出卡）
    if not a.skip_gg:
        cmd = [sys.executable, os.path.join(T, "run_report.py"), "--task-dir", T, "--no-push"]
        if a.skip_fetch:
            cmd.append("--skip-fetch")
        rc_gg = run(cmd, cwd=T, env=base_env, label="② 将军成长股全市场链路（取数→选股→分图→门禁）")
        if rc_gg != 0:
            print("[fail] 将军链路失败（退出码 %s），中止，不推送" % rc_gg, flush=True)
            return 1
    else:
        print("[warn] --skip-gg：跳过将军链路", flush=True)

    # ③ 合并卡片
    cfg = json.load(open(os.path.join(T, "config.json"), encoding="utf-8"))
    asof = cfg.get("asof", "—")
    gap_arg = gap_json if os.path.exists(gap_json) else ""
    if not gap_arg:
        rc_gap = rc_gap or 3
    cmd = [sys.executable, os.path.join(T, "push_card.py"), "--task-dir", T,
           "--title", TITLE_TPL % asof.replace("-", "")]
    if gap_arg:
        cmd += ["--gap-json", gap_arg]
    if a.no_push:
        cmd.append("--dry-run")
    rc_push = run(cmd, cwd=T, env=base_env, label="③ 合并卡片（选出了什么 + 预期差 + 分图）")
    if rc_push != 0:
        print("[fail] 卡片推送失败（退出码 %s）" % rc_push, flush=True)
        return 1

    if rc_gap:
        print("完成（预期差缺口：rc=%s，已在卡片注明）" % rc_gap, flush=True)
        return 3
    print("完成：将军选股 + 预期差 已合并推送", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())