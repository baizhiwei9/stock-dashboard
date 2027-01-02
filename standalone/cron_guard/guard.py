#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cron 任务「停摆 / 跑了但没推送」看门狗（纯脚本 0 token）

📁 归属：**本文件就是真源**（stock-dashboard `standalone/cron_guard/guard.py`，2026-12-02 大佬定）
   大佬原话：「如果是产生监控和报告，那你就放到 Standalone 里边」
   部署副本：`~/.openclaw/workspace/scripts/ops/cron_freshness_guard.py`（薄壳转发）

为什么需要
==========
2026-11-14 查出：crontab 里 `liq_credit_weekly.py` 的条目一直在，
但日志 27 天没有新写入，没人发现。

cron 报错不会通知任何人，日志不写也没人看。这个脚本就是那道闸：
**该跑的时段没写日志 / 写了日志但报错退出 → 推飞书告警。**

判定口径（2026-12-01 升级）
--------------------------
1. **按排程时段判定**（主判据）：每个任务声明 `slots=[('weekday','20:25'), ...]`，
   找出最近一个应跑时段，日志在它之后没写过且已过容忍时长 → 告警。
   跨周末/节假日按交易日历跳过（`trade_days=True`），不会误报。
2. **跑了但没推送**（`err_scan=True`）：日志尾部「最后一次成功标记之后」还有
   Traceback / RuntimeError → 告警。2026-11-30/12-01 大盘技术拆解就是
   跑完 69 分钟、最后异常退出、一条没发，靠这条抓出来的。
3. 兜底：固定 `max_age_h` 阈值，抓「连日志都不写」的极端情况。
4. 同一任务同一自然日只告警一次（state 去重），避免刷屏。
5. 01:00–07:00 静默不推送（`CRON_GUARD_QUIET_START/END` 可调）。

用法
----
    python3 standalone/cron_guard/guard.py            # 检查 + 告警
    python3 standalone/cron_guard/guard.py --dry      # 只看状态，不推送
    python3 standalone/cron_guard/guard.py --list     # 列出受监控任务与阈值
    python3 standalone/cron_guard/guard.py --force    # 忽略去重/静默，强制推
    python3 standalone/cron_guard/guard.py --json     # 机器可读
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import socket
import sys

# ⚠️ 硬规矩：容器 IPv6 不通，解析出 IPv6 会静默卡死，必须强制 IPv4
_orig_gai = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **k: [r for r in _orig_gai(*a, **k) if r[0] == socket.AF_INET]

# 2026-12-01 修正：本文件在 scripts/ops/ 下，旧公式只退 2 层 → WS 变成 workspace/scripts，
# 导致所有日志路径全部「不存在」，一跑就报 10 个假警。改为按 workspace 根锚点探测。
_here = os.path.dirname(os.path.abspath(__file__))
WS = os.environ.get('OPENCLAW_WORKSPACE') or os.environ.get('OPENCLAW_WS') or ''
if not WS or not os.path.isdir(WS):
    # 退化：从当前位置往上找「同时有 .cache 和 scripts」的目录
    _d = _here
    while _d != os.path.dirname(_d):
        if os.path.isdir(os.path.join(_d, '.cache')) and os.path.isdir(os.path.join(_d, 'scripts')):
            break
        _d = os.path.dirname(_d)
    WS = _d if os.path.isdir(os.path.join(_d, '.cache')) else None
if not WS:
    sys.path.insert(0, os.path.dirname(_here))
    import _shared as _S
    WS = _S.workspace()
CACHE = os.path.join(WS, '.cache')
STATE = os.path.join(CACHE, 'cron_guard_state.json')
HEARTBEAT = os.path.join(CACHE, 'cron_guard_heartbeat.txt')
# 「已知且已修」的静默名单：{任务名: 'YYYY-MM-DD'}，到该日期（含）前不再报
ACK = os.path.join(CACHE, 'cron_guard_ack.json')

# 2026-12-02：不再依赖本机 ocsecrets —— 统一走 standalone/_shared.py
# （env → config.env → 常见配置文件 → 可选 ocsecrets），任何机器都能跑
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import _shared as S  # noqa: E402

# 2026-12-10：系统报警**只发飞书私聊**（硬规矩 E），且消息头带机器名+任务名（硬规矩 D）。
# 自定义机器人 webhook 不看 receive_id，只会进它绑定的群，所以这里不再用 webhook。
def source_head() -> str:
    return f"📎 来自 {S.machine_name()} · 定时任务看门狗（cron_guard）"

# ============================================================
# 受监控任务表
#   name        : 展示名
#   log         : 日志绝对/相对路径（相对 workspace）
#   sched       : 人类可读排程，仅用于告警文案
#   max_age_h   : 容忍小时数（超过就报）
#   note        : 出问题时的处理提示
# ============================================================
# 雪球精简简报的失败行（xq_brief.py 的 log() 成功/失败都写，所以只能按行文判推送结果）：
#   build <组合> err ... / push <组合> code=<非0> ... / publish dash ok=False ... / write case artifacts err ...
#   / [publish] ERROR ...（publish 抛异常：缺 token、网络、写库失败）
# 成功行长 `push <组合> code=0 ` 与 `publish dash ok=True ...`，不会被这条正则命中。
# ⚠️ 2026-12-07 实测：feishu_push 异常时 log() 写的是 `code=err`（不是数字），
#    原先只写 code=(?!0)\d+ 会漏掉它 —— 两个组合都没推出去、publish 又成功时
#    看门狗会误判 ✅（当天 14:52 的真实日志就是 code=err）。所以 'err' 必须显式匹配。
# ⚠️ 2026-12-08：publish 抛异常时 xq_brief 写的是 `[publish] ERROR <异常>`（随后 return 2），
#    这一轮不会再有 `publish dash ok=` 行，旧正则对它完全瞎 —— 必须显式加进来。
_XQ_ERR_RE = (r'build \S+ err|push \S+ code=(?:err|(?!0(?:\s|$))\S+)'
              r'|publish dash ok=False|write case artifacts err|\[publish\] ERROR')

JOBS = [
    # ---- 债券 / 流动性（这次的重点）----
    # 2026-12-07 对齐 crontab：只有 08:30（CN，liq-credit-weekly-cn.sh）和 11:00（US，-us.sh），
    # 从来没有 08:00 这一班（旧文案记错了）。两份写同一日志，靠 11:00 那次兜底。
    # ⚠️ 2027-01-02：wrapper 自己 `cd workspace && ... >> .cache/liq_credit_weekly.log`，
    #    不再写 stock-dashboard/logs/ 那份旧日志（文件从来不存在 → 看门狗判定「从未跑过」）。
    #    且 12-20 crontab 注释「交给 TaskManager」后 case 里没建 task.json → 12-21 起真没跑，
    #    已补 case/liq_credit_weekly_{cn,us}（precious-task）。
    dict(name='流动性·信用风险周报', log='.cache/liq_credit_weekly.log',
         sched='周日 08:30(CN)/11:00(US)', max_age_h=200, slots=[('sun', '11:00')], tol_h=3,
         note='⚠️ 08:30 落在周日 04:00–09:00 停摆窗口内，靠 11:00 那次兜底'),
    dict(name='中美信用压力周报', log='.cache/credit_monitor_cron.log',
         sched='周日 10:00', max_age_h=200, slots=[('sun', '10:00')],
         note='检查 bin/credit_monitor.py 与 market.db 取数'),
    # 实际排程以 case/wealth_monitor/task.json + crontab.txt 为准：20:15 开跑（原写 20:05
    # 是迁移前的旧时间，会让 20:15 那次跑完后仍被判「错过 20:05」——2026-12-04 对齐）。
    # ⚠️ 2026-12-21：wealth_monitor 已改由 precious-task 节点调度（case/wealth_monitor/run_daily.sh），
    #    不再经过 standalone 的「财富监控日报.sh」tee 那一层 → 旧的 .cache/wealth_monitor_daily.log
    #    从 12-18 起不再更新，看门狗连着误报「错过 20:15」。改盯 precious_node 的正式日志。
    #    （任务 12-21 20:15 实跑成功，mtime 20:20；pipeline 正常，只是监控看错了文件。）
    dict(name='银行理财/中债MA20监测', log='/root/ghwork/precious-task/dashboard/logs/wealth_monitor.log',
         sched='工作日 20:15', max_age_h=96, slots=[('weekday', '20:15')],
         note='含中债新综合 MA20 方向转斜预警，挂了等于债券预警全瞎（日志走 precious_node）'),
    # 2026-12-07 对齐 crontab（三个脚本共用一份日志）：
    #   liquidity 16:15 工作日（旧文案写 12:16，错）
    #   fred+ust  08:25 周二~周六（不是"工作日"）
    #   macro     10:20 每月 1 号和 15 号
    # 之前没有 slots，只剩 96h 兜底 —— 日更任务挂 3 天才会报（2026-11-14 事故就是这种）。
    # 现在按 16:15 这个每个工作日都跑的班次卡；周二~六 08:25 那次写日志只会让日志更新，
    # 不会掩盖 16:15 漏跑（16:15 之后日志仍停在前一次 → 超 2h 就报）。
    dict(name='market.db 流动性采集', log='.cache/marketdb_cron.log',
         sched='工作日 16:15（+ 周二~六 08:25 fred/ust、1·15号 10:20 macro）',
         max_age_h=96, slots=[('weekday', '16:15')], tol_h=2,
         note='OMO/SHIBOR/回购/LPR/中债曲线全靠它；日志 状态=partial 说明有子组失败（当前 l3 缺文件）'),

    # ---- 期权 / 行情 ----
    dict(name='期权日报', log='.cache/option_daily_cron.log',
         sched='工作日 22:20', max_age_h=96, slots=[('weekday', '22:20')],
         tol_h=2, note='crontab 是 20 22 * * 1-5，旧文案写 22:00 偏早 20 分钟'),
    # ⚠️ 2026-12-07 起雪球日报换精简版（precious-task case/xq_brief，工作日 15:40 一天一条）：
    #    旧的 xq_watch 早晚报已停用（case/xq_watch/task.json `enabled=false`），
    #    xq_daily.log 只被 15:10 的 check 刷新，再盯它必然每晚误报「错过 19:50」。
    #    改盯 xq_brief.log 时**不能只看 mtime**：xq_brief.py 的 log() 成功失败都写这份日志
    #    （`push <组合> code=<非0>` / `build ... err` / `publish dash ok=False`），
    #    失败也照样刷新 mtime。所以必须同时开 err_scan，否则「跑了但一份都没推出去」会被掩盖。
    #    另：一次运行不只一个「结论行」，所以不能按「最后一次 code=0 之后」定位 ——
    #    否则 默尔根 推失败、雅丽 推成功时会被后一条挡住。用 err_run_min=10 从日志尾部
    #    按行首时间戳截出「最后一次运行」（两次运行的间隔是 1 个工作日，远大于 10 分钟）。
    #    ⚠️ 2026-12-08 修正：原先用 err_window=3 假设「一轮固定 3 行」，但 precious-task #369
    #    给 xq_brief 加了 `[publish] dash_publish=...` 一行，一轮实际 4 行 → 窗口把第 1 行
    #    （默尔根 build/push 失败）永久挤出扫描范围，「一份失败、另一份成功」又回到漏报。
    #    行数窗口不可靠，故改为按运行分隔；err_window=3 仅作「日志无时间戳」时的回退。
    dict(name='雪球日报', log='.cache/xq_brief.log',
         sched='工作日 15:40', max_age_h=96,
         slots=[('weekday', '15:40')], err_scan=True,
         err_re=_XQ_ERR_RE, err_window=3, err_run_min=10,
         note='日志里出现 push code=<非0/err> / build err / publish dash ok=False / [publish] ERROR 即没推出去'),
    dict(name='TDA 60因子日报', log='.cache/tda_60_daily_cron.log',
         sched='工作日 20:05', max_age_h=96, slots=[('weekday', '20:05')], note=''),
    # ⚠️ 2026-12-01 事故：20:25 跑完但「[saved] 之后 Traceback 退出」→ 一条没推出去，
    #    连续 2 个交易日没人发现。所以这条除了「写没写日志」，还要看「最后有没有报错退出」。
    # ❌ 2026-12-16 停用（大佬 12-16 13:59 要求停「大盘技术拆解」）：task.json enabled=false，
    #    crontab 20:25 那条 market-tech-daily.sh 已注释 → 日志自然停在 12-15 20:39。
    #    这里同步从监控表摘掉，否则每晚误报「错过 20:25」。恢复：取消注释 + 恢复 task/cron。
    # dict(name='市场技术面日报', log='.cache/market_tech_cron.log',
    #      sched='工作日 20:25（跑完约 21:15）', max_age_h=96,
    #      slots=[('weekday', '20:25')], tol_h=3, err_scan=True,
    #      note='超预算/取数卡住会导致不推送；查 .cache/market_tech_cron.log 尾部 Traceback'),
    # 2026-12-04 新增：wealth_monitor 的「利率还有没有下降空间」要读 term_premium
    # 的 out/payload.json；这个任务曾建了却**从没挂过 crontab**，页面那格永远是「暂缺」。
    # ⚠️ 2026-12-21：term_premium 已改由 precious-task 节点调度（case/term_premium），
    #    日志写到 precious-task/dashboard/logs/term_premium.log，不再走 .cache/term_premium_cron.log。
    #    改盯正式日志，止住 12-21 这晚的「错过 08:35」误报（当晚 guard 日志里 3 项异常只推了 2 条）。
    dict(name='国债期限溢价日报', log='/root/ghwork/precious-task/dashboard/logs/term_premium.log',
         sched='工作日 08:35', max_age_h=96, slots=[('weekday', '08:35')], tol_h=2,
         # 2026-12-04：该任务 08:35 跑完并落库，但 dispatch 推飞书时 ImportError 静默失败
         # （日志照写、报告没发出去）。日志尾部是 tp.run 打印的 {'ok': True/False, ...}，
         # 用 per-job 标记判定推送结果，别把不通用的标记写进全局 ER_MARKS 去误伤别的任务。
         err_scan=True, ok_marks=("'ok': True",), err_marks=("'ok': False, 'reason'",),
         # 2026-12-22：日志是 append 的，12-18 那次 JSONDecodeError 的 Traceback 还在文件里
         # → 12-21 跑成功后仍被判「上次运行报错退出」。按「最后一次运行」截窗口再扫。
         err_window=200, err_run_min=10,
         note='挂了 → wealth_monitor 的期限溢价一节会退化成「暂缺」（不拿旧值顶）'),

    # ---- 告警链路本身（2026-11-27 新增）----
    # ⚠️ 日志 mtime 只能证明「跑了」，不能证明「数据是新的」。
    #    ETF 净申赎曾一直输出 11-18 的旧数据但每天照写日志；
    #    RMT 斜率告警曾每天 ImportError 退出（日志也在写）。
    #    所以「数据新鲜度 + 连续失败」另由 bin/job_health.py 管
    #    （`python3 bin/job_health.py --status` 可查），这里只兜
    #    「连日志都不写了」的极端情况。ETF 与大盘日报共用一个日志，不重复挂。
    dict(name='RMT λ1/λ2 告警', log='.cache/rmt_alert_cron.log',
         sched='工作日 20:45', max_age_h=96,
         note='曾连挂两天 ImportError 没人知道；现由 job_health 连续失败报警'),

    # ---- 周频 ----
    # ⚠️ 2027-01-02：同上，wrapper 日志在 workspace .cache/cftc_cot_weekly.log；
    #    旧路径 stock-dashboard/logs/cftc_cot_weekly.log 从来不存在。补 slots 才能按「周六 09:00」卡点。
    dict(name='CFTC 持仓周报', log='.cache/cftc_cot_weekly.log',
         sched='周六 09:00', max_age_h=220, slots=[('sat', '09:00')], tol_h=2,
         note='日志走 workspace .cache（wrapper 重定向）；已补 case/cftc_cot_weekly（precious-task）'),

    # ---- 自身 ----
    dict(name='本看门狗', log='.cache/cron_guard_heartbeat.txt',
         sched='每 30 分钟（08:00–23:30）', max_age_h=50, slots=[('daily', '08:30')],
         note='看门狗自己没跑 → 其它告警也不可信'),
]

# 静默窗口可调：默认只静默凌晨 01:00–07:00（2026-12-01 改，原 23–08 会把晚间告警全擑到第二天）
QUIET_START = int(os.environ.get('CRON_GUARD_QUIET_START', '1'))
QUIET_END = int(os.environ.get('CRON_GUARD_QUIET_END', '7'))
LEVEL_WARN = 1.0                         # 超出阈值的 1.0 倍即 warn
LEVEL_CRIT = 2.0                         # 超出 2 倍算严重


def now() -> dt.datetime:
    return dt.datetime.now()


def human_age(hours: float) -> str:
    if hours < 1:
        return f'{hours * 60:.0f} 分钟'
    if hours < 48:
        return f'{hours:.1f} 小时'
    return f'{hours / 24:.1f} 天'


# ──────────────────────────────────────────────
# 2026-12-01 新增：按「排程时段」判定，而不是固定小时数
#
# 老口径（age_h > max_age_h=96h）对日报太宽：周二该发没发，要等到周六才报，
# 而且跨周末的任务（周五→周一 75h）没法用一个小阈值。
# 新口径：每个任务声明 slots=[('weekday'|'daily'|'sat'|'sun', 'HH:MM')]，
# 找出「最近一个应跑时段」，若日志在它之后没写过，且已超过 tol_h → 告警。
# trade_days=True 的任务会跳过非交易日（节假日不误报）。
# ──────────────────────────────────────────────
def _is_trade_day(d: dt.date) -> bool:
    # 走 standalone/_shared.is_trade_day：DataHub 日历 → akshare 缓存 → 工作日
    try:
        return bool(S.is_trade_day(d))
    except Exception:
        return d.weekday() < 5


def _slot_date_ok(dayspec: str, d: dt.date, trade_only: bool) -> bool:
    wd = d.weekday()
    ok = {'daily': True, 'weekday': wd < 5, 'sat': wd == 5, 'sun': wd == 6}.get(dayspec, True)
    if not ok:
        return False
    return _is_trade_day(d) if trade_only else True


def latest_slot(job: dict, t0: dt.datetime):
    """返回 <= t0 的最近一个应跑时段（datetime）；无 slots 返回 None。"""
    slots = job.get('slots') or []
    best = None
    for dayspec, hhmm in slots:
        try:
            h, m = (int(x) for x in hhmm.split(':'))
        except Exception:
            continue
        for back in range(0, 15):
            d = (t0 - dt.timedelta(days=back)).date()
            if not _slot_date_ok(dayspec, d, job.get('trade_days', False)):
                continue
            t = dt.datetime.combine(d, dt.time(h, m))
            if t <= t0:
                if best is None or t > best:
                    best = t
                break
    return best


SUCCESS_MARKS = ('[saved]', 'feishu push: 0 success', 'card send: 0 success',
                 '[qq-md-card] True', 'sent（notify）')
ERR_MARKS = ('Traceback (most recent call last)', 'RuntimeError', 'MemoryError')


_LOG_TS_RE = re.compile(r'^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]')


def last_run_lines(txt: str, gap_min: int) -> list:
    """从日志尾部截出「最后一次运行」的所有行。

    以行首 `[YYYY-MM-DD HH:MM:SS]` 为界：从尾部往前收行，遇到与上一行时间戳
    相差超过 gap_min 分钟就停。一次运行几秒内写完，同一天两次运行也会被切开。
    日志里没有任何行首时间戳时返回 []，由调用方退回「最后 N 行」的旧窗口。
    """
    lines = [ln for ln in txt.splitlines() if ln.strip()]
    out, prev = [], None
    for ln in reversed(lines):
        m = _LOG_TS_RE.match(ln)
        ts = None
        if m:
            try:
                ts = dt.datetime.strptime(m.group(1), '%Y-%m-%d %H:%M:%S')
            except ValueError:
                ts = None
        if ts is not None:
            if prev is not None and (prev - ts).total_seconds() > gap_min * 60:
                break
            prev = ts
        out.append(ln)
    if prev is None:
        # 整份日志没有一处行首时间戳：不能把「全部行」当成一次运行返回，
        # 否则 err_window 的「最后 N 行」回退永远走不到，旧的 Traceback 会被反复报。
        return []
    return list(reversed(out))


def tail_error(path: str, limit: int = 400_000, ok_marks=(), err_marks=(),
               err_re: str = '', err_window: int = 0, err_run_min: int = 0) -> str:
    """日志尾部「最后一次成功标记之后是否还有报错」→ 有则返回错误那一行。

    ok_marks / err_marks：按任务追加的判定词（如 tp.run 打印的 'ok': True/False），
    避免把不通用的标记写进全局 SUCCESS_MARKS / ERR_MARKS 而误伤其它任务。
    err_re：per-job 正则判据，给「码值非 0」这类固定子串表达不了的失败形态用；
    命中位置在最后一次成功标记之后就报，报错文案取命中行的正文。
    err_window：只看日志最后 N 个非空行，且**不看成功标记位置**。
    给「一次运行里有多份推送」的任务用：前一份失败、后一份成功时，按位置判定会被
    后面那条 code=0 挡住（雪球日报 默尔根 失败 + 雅丽 成功就是这种）。
    err_run_min：按「一次运行」截窗口（比固定行数可靠）—— 从尾部按行首时间戳收行，
    相邻时间戳跳开超过 err_run_min 分钟即视为上一次运行。运行里行数变化（上游加一行
    日志）不会再让窗口漏掉第一行；日志无时间戳时自动退回 err_window 的行数窗口。
    """
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            if size > limit:
                f.seek(-limit, os.SEEK_END)
            txt = f.read().decode('utf-8', 'replace')
    except Exception:
        return ''
    ok_all = tuple(SUCCESS_MARKS) + tuple(ok_marks)
    err_all = tuple(err_marks) + tuple(ERR_MARKS)
    if err_window and err_window > 0:
        # 窗口模式：只看「最后一次运行」的行，这样「第一份失败、第二份成功」也能报出来，
        # 跨运行的旧错误不会被重复扫到。优先按行首时间戳切运行（行数会随上游日志增减而变，
        # 固定行数会被新加的一行撑破）；没有时间戳时才退回最后 N 行。
        keep = last_run_lines(txt, err_run_min) if err_run_min and err_run_min > 0 else []
        if not keep:
            keep = [ln for ln in txt.splitlines() if ln.strip()][-err_window:]
        txt = '\n'.join(keep)
    last_ok = max((txt.rfind(m) for m in ok_all), default=-1) if not err_window else -1
    best = -1
    msg = ''
    for m in err_all:
        i = txt.rfind(m)
        if i > best:
            best, msg = i, ''
    if err_re:
        # 正则判据（per-job）：某些任务的失败是「码值非 0」这类不好用固定子串表达的形态
        for mm in re.finditer(err_re, txt):
            if mm.start() > best:
                end = txt.find('\n', mm.start())
                best = mm.start()
                msg = txt[best:end if end > 0 else best + 200].strip()
    if best > last_ok:
        if msg:
            return msg[:160]
        line = txt[best:best + 300].splitlines()
        return (line[-1] if line and line[-1].strip() else (line[0] if line else '')).strip()[:160]
    return ''


def check_one(job: dict, t0: dt.datetime) -> dict:
    p = job['log']
    if not os.path.isabs(p):
        p = os.path.join(WS, p)
    rec = dict(name=job['name'], sched=job['sched'], log=os.path.relpath(p, WS),
               max_age_h=job['max_age_h'], note=job.get('note', ''),
               exists=os.path.exists(p), age_h=None, stale=False, level='ok',
               last_write=None, error='')
    if not rec['exists']:
        rec.update(stale=True, level='crit', error='日志文件不存在（任务可能从未跑过）')
        return rec
    try:
        mt = dt.datetime.fromtimestamp(os.path.getmtime(p))
    except OSError as e:
        rec.update(stale=True, level='warn', error=f'读 mtime 失败: {e}')
        return rec
    age_h = max(0.0, (t0 - mt).total_seconds() / 3600.0)
    ratio = age_h / job['max_age_h'] if job['max_age_h'] else 0
    rec.update(age_h=round(age_h, 1), last_write=mt.strftime('%Y-%m-%d %H:%M'))

    # ── ① 排程时段判定（优先）──────────────────
    slot = latest_slot(job, t0)
    if slot is not None:
        rec['tol_h'] = job.get('tol_h', 2)
        tol = dt.timedelta(hours=rec['tol_h'])
        missed = mt < slot - dt.timedelta(minutes=1)
        rec['slot'] = f'{slot:%m-%d %H:%M}'
        if missed and t0 >= slot + tol:
            rec.update(stale=True, level='crit',
                       error=f'错过 {slot:%m-%d %H:%M} 那次运行'
                             f'（已超容忍 {rec["tol_h"]}h，最后写入 {rec["last_write"]}）')
            return rec
        if missed:
            rec['pending'] = f'还没到 {slot:%m-%d %H:%M} 的容忍期'

    # ── ② 日志尾部报错（“跑了但推不出去”）────────
    if job.get('err_scan'):
        err = tail_error(p, ok_marks=job.get('ok_marks', ()),
                         err_marks=job.get('err_marks', ()),
                         err_re=job.get('err_re', ''),
                         err_window=job.get('err_window', 0),
                         err_run_min=job.get('err_run_min', 0))
        if err:
            rec.update(stale=True, level='crit',
                       error=f'上次运行报错退出（可能没推送）：{err}')
            return rec

    # ── ③ 兵底：固定小时数阈值 ──────────────
    if ratio >= LEVEL_CRIT:
        rec.update(stale=True, level='crit')
    elif ratio >= LEVEL_WARN:
        rec.update(stale=True, level='warn')
    return rec


def load_ack() -> dict:
    try:
        return json.load(open(ACK, encoding='utf-8'))
    except Exception:
        return {}


def save_ack(d: dict) -> None:
    os.makedirs(CACHE, exist_ok=True)
    json.dump(d, open(ACK, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


def load_state() -> dict:
    try:
        return json.load(open(STATE, encoding='utf-8'))
    except Exception:
        return {}


def save_state(st: dict) -> None:
    os.makedirs(CACHE, exist_ok=True)
    # 只留最近 30 天
    cutoff = (now() - dt.timedelta(days=30)).strftime('%Y-%m-%d')
    st = {k: v for k, v in st.items() if str(v.get('at', ''))[:10] >= cutoff}
    json.dump(st, open(STATE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


def in_quiet(t0: dt.datetime) -> bool:
    # 支持两种窗口：跨零点（如 23–8）与非跨零点（如 1–7）
    if QUIET_START <= QUIET_END:
        return QUIET_START <= t0.hour < QUIET_END
    return t0.hour >= QUIET_START or t0.hour < QUIET_END


def build_card(stale: list, t0: dt.datetime) -> tuple:
    n_crit = sum(1 for r in stale if r['level'] == 'crit')
    title = f"{'🔴' if n_crit else '🟠'} 定时任务停摆告警 · {t0:%m-%d %H:%M}"
    lines = [source_head(), '',
             f"**{len(stale)} 个任务日志超期未更新**（其中 {n_crit} 个严重）", '']
    for r in sorted(stale, key=lambda x: -(x['age_h'] or 1e9)):
        icon = '🔴' if r['level'] == 'crit' else '🟠'
        age = r['age_h'] if r['age_h'] is not None else -1
        age_txt = human_age(age) if age >= 0 else '从未跑过'
        lines.append(f"{icon} **{r['name']}**")
        lines.append(f"　排程：{r['sched']}　容忍：{_tol_text(r)}")
        lines.append(f"　最后写入：{r['last_write'] or '—'}（已 **{age_txt}**）")
        if r['error']:
            lines.append(f"　⚠️ {r['error']}")
        if r['note']:
            lines.append(f"　💡 {r['note']}")
        lines.append(f"　日志：{r['log']}")
        lines.append('')
    lines.append('<font color="grey">阈值与任务表见 stock-dashboard/standalone/cron_guard/；'
                 '同一任务每天只报一次。</font>')
    return title, '\n'.join(lines)


def _tol_text(r: dict) -> str:
    """告警文案里的「容忍」：有排程时以 slot 容忍为准，别只显示 96h 兜底。"""
    t = r.get('tol_h')
    if t is not None:      # 0 是合法容忍值，别当 falsy 回落到兜底口径
        return f"{t}h（兜底 {r['max_age_h']}h）"
    return f"{r['max_age_h']}h"


def push_feishu(title: str, text: str) -> tuple:
    """推飞书**私聊**（系统报警不发群，硬规矩 E）。返回 (ok, 说明)。"""
    return S.send_feishu_private(title, text)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry', action='store_true', help='只看状态，不推送也不写 state')
    ap.add_argument('--list', action='store_true', help='列出受监控任务与阈值')
    ap.add_argument('--force', action='store_true', help='忽略去重与静默，强制推送')
    ap.add_argument('--json', action='store_true', help='输出 JSON')
    ap.add_argument('--ack', metavar='NAME', help='把某任务静默到 --until 指定日期')
    ap.add_argument('--until', metavar='YYYY-MM-DD', help='静默截止日（含当天）')
    ap.add_argument('--no-ack', action='store_true', help='忽略静默名单，全量检查')
    a = ap.parse_args()

    if a.ack:
        if not a.until:
            print('--ack 需要同时给 --until YYYY-MM-DD')
            return 2
        d = load_ack()
        d[a.ack] = a.until
        save_ack(d)
        print('已静默「%s」到 %s' % (a.ack, a.until))
        return 0

    if a.list:
        print(f'{"任务":<24}{"排程":<28}{"容忍h(排程/兜底)":>17}  日志')
        for j in JOBS:
            tol = (f'{j.get("tol_h", 2)}/{j["max_age_h"]}' if j.get('slots')
                   else str(j['max_age_h']))
            print(f'{j["name"]:<24}{j["sched"]:<28}{tol:>17}  {j["log"]}')
        return 0

    t0 = now()
    # 先写自己的心跳（放最前面：哪怕后面检查崩了，也证明脚本活着）
    if not a.dry:
        os.makedirs(CACHE, exist_ok=True)
        with open(HEARTBEAT, 'w', encoding='utf-8') as f:
            f.write(f'{t0:%Y-%m-%d %H:%M:%S} cron_freshness_guard ran\n')

    results = [check_one(j, t0) for j in JOBS]
    # --dry 不写心跳，所以「本看门狗」那条必然文件不存在，属预期，不算异常
    if a.dry:
        for r in results:
            if r['name'] == '本看门狗' and r['error']:
                r.update(stale=False, level='ok', error='')
    # 已通报/已修的静默名单（到期自动失效，避免永久闭嘴）
    _ack = {} if a.no_ack else load_ack()
    _today = t0.strftime('%Y-%m-%d')
    acked = {}
    for r in results:
        until = str(_ack.get(r['name']) or '')
        if r['stale'] and until and _today <= until:
            acked[r['name']] = until
    stale = [r for r in results if r['stale'] and r['name'] not in acked]
    if acked and not a.json:
        print('（已静默：%s）' % '、'.join('%s→%s' % kv for kv in acked.items()))

    if a.json:
        print(json.dumps({'checked_at': t0.isoformat(timespec='seconds'),
                          'total': len(results), 'stale': len(stale),
                          'results': results}, ensure_ascii=False, indent=1))
    else:
        print(f'cron 任务健康检查 · {t0:%Y-%m-%d %H:%M}')
        print('─' * 66)
        for r in results:
            if r['name'] in acked:
                icon, detail = '✅', '（已静默到 %s）%s' % (acked[r['name']],
                                                        (r.get('error') or '')[:60])
            elif r['error']:
                icon, detail = ('🔴' if r['level'] == 'crit' else '🟠'), r['error']
            elif r['stale']:
                icon = '🔴' if r['level'] == 'crit' else '🟠'
                detail = (f'{human_age(r["age_h"])}未更新 · 容忍 {_tol_text(r)}'
                          f' · 最后 {r["last_write"]}')
            elif r['age_h'] is None:
                icon, detail = '✅', f'— · 容忍 {_tol_text(r)}'
            else:
                icon, detail = '✅', f'{human_age(r["age_h"])}前 · 容忍 {_tol_text(r)}'
            print(f'{icon} {r["name"]:<22} {detail}')
        print('─' * 66)
        print(f'共 {len(results)} 项，异常 {len(stale)} 项')

    if not stale:
        if a.dry:
            print('\n[dry] 无异常，不推送')
        return 0

    # ---- 去重：同一任务同一自然日只报一次 ----
    st = load_state()
    today = t0.strftime('%Y-%m-%d')
    todo = []
    for r in stale:
        key = f'{r["name"]}:{today}'
        if a.force or key not in st:
            todo.append(r)
    if not todo:
        if not a.json:
            print('\n今日已报过，跳过推送（--force 可强推）')
        return 0

    if a.dry:
        print(f'\n[dry] 将推送 {len(todo)} 项（未实际发送）')
        return 0

    if in_quiet(t0) and not a.force:
        print(f'\n静默时段（{QUIET_START}:00–{QUIET_END}:00），不推送，明日 08:00 后补报')
        return 0

    title, text = build_card(todo, t0)
    ok, resp = push_feishu(title, text)
    print(f'\n[feishu] ok={ok} resp={resp[:200]}')
    if ok:
        for r in todo:
            st[f'{r["name"]}:{today}'] = {
                'at': t0.isoformat(timespec='seconds'),
                'last_write': r['last_write'], 'age_h': r['age_h']}
        save_state(st)
        return 0
    return 1


if __name__ == '__main__':
    sys.exit(main())
