#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重算 wd 家族（.cache/wide_daily/h<H>_<code>.csv）的指定周期

为什么单独拎出来
----------------
compare_horizon.py 一次跑 H=1..5 共 25 个任务（约 10 分钟），
日频只需要 T+1，周频只需要 T+5，全跑太浪费。
本脚本复用 compare_horizon.train_one（同一套特征/walk-forward/5种子），
只跑指定 H，落盘文件名与原来完全一致，下游 unified_select 无感。

⚠️ wd 家族的 csv 里 bagged 就是当日 score，它由 walk-forward 重训得到，
   不重算就会一直停在旧日期（踩过：日频卡用了 3 天前的信号）。

用法：
  python3 bin/wide_ens/wd_refresh.py --h 1          # 5 指数 × T+1（约 4 分钟）
  python3 bin/wide_ens/wd_refresh.py --h 5          # 5 指数 × T+5
  python3 bin/wide_ens/wd_refresh.py --h 1,5 -p 4
"""
import os
import sys
import time
import argparse
from multiprocessing import Pool

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    from wsenv import WS                     # case/_shared/wide_ens_lib/wsenv.py
except ImportError:                              # 单独拷出去跑时退到文件所在仓根
    WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 2026-12-01：compare_horizon.py 在 <WS>/wide_daily（不是 <WS>/bin/wide_daily），
# 原来只插了旧路径 → import compare_horizon 直接 ModuleNotFoundError，
# wide_ens_weekly / wide_t5 的 render 全挂在第一步。两个位置都插，兼容两种布局。
for _sub in ('wide_daily', 'bin/wide_daily'):
    _p = os.path.join(WS, _sub)
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

import warnings
warnings.filterwarnings('ignore')

import compare_horizon as CH


def _run_jobs(func, jobs, procs):
    """跑训练任务：优先多进程，沙箱里 /dev/shm 不可用时自动降级线程池。

    2026-11-30：沙箱内 multiprocessing 建池会抛
    ``PermissionError: [Errno 1] Operation not permitted``（SemLock 依赖 /dev/shm），
    wide_ens_weekly / wide_t1 / wide_t5 三个任务因此整体挂掉。降级线程池后至少能跑完，
    取数占大头的批任务用线程并不会明显变慢。
    返回 (ok, failed, mode)。
    """
    ok = 0
    failed = 0
    try:
        with Pool(procs) as pool:
            for r in pool.imap_unordered(func, jobs):
                # train_one 数据不足/取数失败时返回 None —— 不能当成功计数，
                # 否则「全部没数据」也会打印 完成 N/N、rc=0，把失败抹成成功。
                if r is None:
                    failed += 1
                else:
                    ok += 1
        return ok, failed, "multiprocessing"
    except (PermissionError, OSError) as exc:
        print("[wd_refresh] 多进程不可用（%r），降级线程池" % (exc,), flush=True)

    from concurrent.futures import ThreadPoolExecutor
    ok = failed = 0
    with ThreadPoolExecutor(max_workers=procs) as ex:
        for r in ex.map(func, jobs):
            if r is None:
                failed += 1
            else:
                ok += 1
    return ok, failed, "threadpool"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--h', default='1', help='周期，逗号分隔，如 1 或 1,5')
    ap.add_argument('-p', '--procs', type=int, default=4)
    a = ap.parse_args()
    hs = [int(x) for x in a.h.split(',') if x.strip()]
    jobs = [(code, name, fn, H) for H in hs for code, name, fn in CH.C.INDICES]
    # 2026-12-01 幂等：同一天重复调用（如补跑 select/signal）不必重训 15 分钟。
    # WD_SKIP_IF_FRESH_HOURS>0 时，输出 csv 的 mtime 在窗口内即跳过该 (code,H)。
    skip_h = float(os.environ.get('WD_SKIP_IF_FRESH_HOURS') or 0)
    if skip_h > 0:
        keep, skipped = [], 0
        for job in jobs:
            code, name, fn, H = job
            p = os.path.join(CH.C.STATE_DIR, 'h%d_%s.csv' % (H, code))
            try:
                fresh = (time.time() - os.path.getmtime(p)) < skip_h * 3600
            except OSError:
                fresh = False
            if fresh:
                skipped += 1
            else:
                keep.append(job)
        if skipped:
            print('[wd_refresh] 跳过 %d 个（%.1f 小时内已算过）' % (skipped, skip_h),
                  flush=True)
        jobs = keep
    if not jobs:
        print('[wd_refresh] 全部命中新鲜缓存，无需重算', flush=True)
        return 0
    print('[wd_refresh] %d 任务（%d 指数 × H=%s），%d 并发' % (
        len(jobs), len(CH.C.INDICES), hs, a.procs), flush=True)
    t0 = time.time()
    ok, failed, mode = _run_jobs(CH.train_one, jobs, a.procs)
    print('[wd_refresh] 完成 %d/%d（失败 %d），%.0fs，%s'
          % (ok, len(jobs), failed, time.time() - t0, mode), flush=True)
    return 0 if (ok == len(jobs) and failed == 0) else 1


if __name__ == '__main__':
    sys.exit(main())
