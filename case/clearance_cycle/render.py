# -*- coding: utf-8 -*-
"""render 阶段：算出清周期与情绪周期，产出指标数据（不落 HTML / Markdown）。

页面只从数据库读：指标在 emit 阶段入库，这里不再生成任何报告文件。
已经产生的旧 HTML 报告（out/*.html、output/report/*.html）只等清理，不再更新。
"""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "scripts")
SRC_DATA = os.path.join(HERE, "output", "data")

STEPS = [
    ("计算出清周期", "calc_cycle.py"),
    ("计算情绪周期", "calc_emotion.py"),
    ("双分位告警判定", "calc_alert.py"),
]


def run(name, script):
    print(f"--- [{name}] {script}", flush=True)
    r = subprocess.run([sys.executable, "-u", script], cwd=SCRIPTS)
    if r.returncode != 0:
        raise SystemExit(f"{name} 失败，退出码 {r.returncode}")


def _src_data():
    """取数产物优先读契约目录 data/，回退脚本原生目录 output/data/。"""
    for p in (os.path.join(HERE, "data"), SRC_DATA):
        if os.path.exists(os.path.join(p, "cycle.json")):
            return p
    return SRC_DATA


def load(name, default=None):
    p = os.path.join(_src_data(), name)
    if not os.path.exists(p):
        return default
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def main():
    for name, script in STEPS:
        run(name, script)
    print("周期与情绪计算完成（指标入库，不生成报告文件）")


if __name__ == "__main__":
    main()
