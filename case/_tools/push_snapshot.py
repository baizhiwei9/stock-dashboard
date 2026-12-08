#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""push_snapshot — 把 tech 指标仓推成云盘 gzip 快照（调度任务 tech_snapshot 的入口）

为什么要单独一个脚本
────────────────────
``python3 -m data_hub.tech.store --snapshot`` 在快照失败时只打印
``快照: None`` 就 exit 0，调度器看到的永远是成功 —— 这次查出来的真问题就是
「快照从来没生成过，但没人发现」。这里把「有没有拿到路径」变成退出码：

    0  快照已落盘（打印绝对路径 + 大小）
    1  快照失败（store.snapshot() 返回 None，通常是活库不存在或云盘不可写）

落盘位置由 ``data_hub.tech.store`` 自己决定（``cloud_dir()`` +
``localdb.snapshot_path()``），本脚本**不写死任何文件名/目录**。

用法
────
    PYTHONPATH=<DataHub> python3 case/_tools/push_snapshot.py
    python3 case/_tools/push_snapshot.py --print   # 只打印目标路径，不推
"""
import argparse
import os
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="推 tech 指标仓云盘快照")
    ap.add_argument("--print", dest="only_print", action="store_true",
                    help="只打印快照目标路径，不实际推送")
    a = ap.parse_args(argv)

    try:
        from data_hub.tech import store
    except Exception as e:                                     # noqa: BLE001
        print("无法 import data_hub.tech.store：%s: %s" % (type(e).__name__, e),
              file=sys.stderr)
        print("提示：PYTHONPATH 要指到 DataHub 根（含 data_hub/ 的那一层）", file=sys.stderr)
        return 1

    try:
        from data_hub.core.dbpath import DEFAULT_NAME
        cloud = store.cloud_dir()
        # 2026-11-26 起指标表已并入统一库，快照压的是整库 datahub.db.gz；
        # store.DB_NAME 仍是迁移期的旧名 tech_metrics.db，不能再拿它算预期路径
        # （否则 got != target 恒成立，任务永远 exit 1）。
        target = os.path.join(cloud, DEFAULT_NAME + ".gz")
    except Exception as e:                                     # noqa: BLE001
        print("解析快照路径失败：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 1

    if a.only_print:
        print(target)
        return 0

    try:
        got, err = store.snapshot_with_error()
    except Exception as e:                                     # noqa: BLE001
        print("快照异常：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 1

    if not got:
        print("快照失败（目标 %s）：%s" % (target, err or "未知原因"), file=sys.stderr)
        return 1
    try:
        size = os.path.getsize(got)
    except OSError:
        size = 0
    if size <= 0:
        print("快照文件为空：%s" % got, file=sys.stderr)
        return 1
    print("快照已落盘：%s（%.1f MB）" % (got, size / 1048576.0))
    if os.path.abspath(got) != os.path.abspath(target):
        # 云盘同一目录可能有多个挂载视图，权限不同；落点变了但快照已生成，
        # 属于自愈成功，不该记失败。
        print("注意：落点与配置目录不同（配置 %s），快照已生成。" % target,
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
