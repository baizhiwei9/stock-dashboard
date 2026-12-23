#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PCR-MACD —— 薄包装，算法在 options_utility 仓。"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(_HERE, "..", "_shared")))

from options_daily_runner import run  # noqa: E402

if __name__ == "__main__":
    # 先用本地 chain_daily 增量桥接 PCR 历史（无网络、幂等），避免批次监控
    # 读到迁移前的陈旧 series_store；失败即停，不带病跑监控。
    rc = run(["calc/chain_bridge.py"], args=("--series", "pcr"),
             crontab_name="PCR-MACD", title="PCR-MACD bridge")
    if rc:
        sys.exit(rc)
    sys.exit(run(["alert/tasks/pcr_macd_task.py"], args=("batch",),
                 crontab_name="PCR-MACD", title="PCR-MACD"))
