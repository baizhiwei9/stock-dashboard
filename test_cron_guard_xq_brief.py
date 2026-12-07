#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""雪球日报看门狗：改盯 xq_brief.log 后必须能抓住「跑了但一份没推出去」

2026-12-07 事故：xq 换成精简版（precious-task `case/xq_brief`，工作日 15:40 一天一条），
旧的 xq_watch 早晚报已停用，看门狗却还盯 `xq_daily.log` + 19:50 时段 → 每晚必然误报
「错过 19:50」。改盯 `xq_brief.log` 是对的，但如果只看 mtime 又走到另一个极端：

    xq_brief.py 的 log() 成功失败都写同一份日志
    （`push <组合> code=<非0>` / `build <组合> err` / `publish dash ok=False`），
    失败也照样刷新 mtime —— 一份都没推出去，看门狗照样报 ✅。

这里直接驱动 `guard.check_one()`，只用日志正文和 mtime 说话：不联网、不读生产日志。
"""
import datetime as dt
import importlib.util
import os
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD_PATH = os.path.join(HERE, 'standalone', 'cron_guard', 'guard.py')


def _load_guard(ws, monkeypatch):
    """按指定 workspace 加载 guard.py（WS 在 import 期定值，所以先设环境变量）。"""
    os.makedirs(os.path.join(ws, '.cache'), exist_ok=True)
    os.makedirs(os.path.join(ws, 'scripts'), exist_ok=True)
    monkeypatch.setenv('OPENCLAW_WORKSPACE', str(ws))
    _gai = socket.getaddrinfo                 # guard 会把 getaddrinfo 钉成 IPv4
    spec = importlib.util.spec_from_file_location('cron_guard_under_test', GUARD_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules['cron_guard_under_test'] = mod
    spec.loader.exec_module(mod)
    socket.getaddrinfo = _gai                 # 别污染同进程里的其它测试
    return mod


def _job(mod):
    return [j for j in mod.JOBS if j['name'] == '雪球日报'][0]


def _write_log(ws, lines, mtime):
    """写一份 xq_brief.log 并把 mtime 钉到指定时刻（mtime 就是看门狗唯一的时间证据）。"""
    p = os.path.join(ws, '.cache', 'xq_brief.log')
    with open(p, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')
    ts = dt.datetime.strptime(mtime, '%Y-%m-%d %H:%M').timestamp()
    os.utime(p, (ts, ts))
    return p


# 一次运行的真实行数（2026-12-08 核对 current main）：
#   push moergen / push yali / [publish] dash_publish=... / publish dash ok=...
# 第 3 行是 precious-task #369 新增的对账行，会让「最后 N 行」的固定窗口漏掉第 1 行，
# 所以看门狗改成按运行分隔（err_run_min），这里的样本必须跟生产一样是 4 行。
OK_RUN = [
    '[2026-12-09 15:41:07] push moergen code=0 ',
    '[2026-12-09 15:41:09] push yali code=0 ',
    '[2026-12-09 15:41:10] [publish] dash_publish=/opt/x/dash_publish.py',
    '[2026-12-09 15:41:11] publish dash ok=True status=ok ',
]


def test_entry_follows_xq_brief(tmp_path, monkeypatch):
    """条目本身的口径：日志、时段、以及 err_scan 必须一起换。"""
    mod = _load_guard(tmp_path, monkeypatch)
    job = _job(mod)
    assert job['log'] == '.cache/xq_brief.log'
    assert job['slots'] == [('weekday', '15:40')]
    assert job['err_scan'] is True, 'xq_brief 失败也写日志，只盯 mtime 会漏报'
    assert job.get('err_re')
    assert job.get('err_run_min'), '一轮 4 行，不能再用固定行数窗口（会被新加的行撑破）'


def test_clean_run_is_ok(tmp_path, monkeypatch):
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, OK_RUN, '2026-12-09 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 45))
    assert rec['stale'] is False and rec['level'] == 'ok', rec['error']


def test_all_push_failed_is_crit(tmp_path, monkeypatch):
    """两个组合都推失败：mtime 是新的，但一份也没出去 → 必须报。"""
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, [
        '[2026-12-09 15:41:07] push moergen code=19001 参数错误',
        '[2026-12-09 15:41:09] push yali code=19001 参数错误',
        '[2026-12-09 15:41:10] publish dash ok=True status=ok ',
    ], '2026-12-09 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 45))
    assert rec['stale'] is True and rec['level'] == 'crit', rec
    assert 'code=19001' in rec['error']


def test_push_code_err_string_is_crit(tmp_path, monkeypatch):
    """feishu_push 异常时写的是 `code=err`（不是数字）：两个都失败也必须报。"""
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, [
        '[2026-12-09 15:41:07] push moergen code=err HTTP Error 400: Bad Request',
        '[2026-12-09 15:41:09] push yali code=err HTTP Error 400: Bad Request',
        '[2026-12-09 15:41:10] publish dash ok=True status=200 ',
    ], '2026-12-09 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 45))
    assert rec['stale'] is True and rec['level'] == 'crit', rec
    assert 'code=err' in rec['error']


def test_first_card_failed_second_ok_is_crit(tmp_path, monkeypatch):
    """默尔根 推失败、雅丽 推成功：后面那条 code=0 不能把前面的失败挡掉。

    一次运行按 PORTFOLIOS 顺序写 push 行，所以「第一份失败、第二份成功」时
    失败行在前面 —— 按「最后一次成功标记之后」定位会整段漏掉。
    """
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, [
        '[2026-12-09 15:41:07] push moergen code=err HTTP Error 400: Bad Request',
        '[2026-12-09 15:41:09] push yali code=0 ',
        '[2026-12-09 15:41:10] publish dash ok=True status=200 ',
    ], '2026-12-09 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 45))
    assert rec['stale'] is True and rec['level'] == 'crit', rec
    assert 'moergen' in rec['error'] and 'code=err' in rec['error']


def test_first_line_failed_with_publish_line_is_crit(tmp_path, monkeypatch):
    """生产日志是 4 行（多一条 [publish] dash_publish）：第 1 行失败不能被挤掉。

    issue #294：err_window=3 时窗口只留后 3 行，默尔根 的 build/push 失败行
    （第 1 行）永远不在扫描范围 → 「一份失败、另一份成功」又回到漏报。
    """
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, [
        '[2026-12-09 15:41:07] push moergen code=err HTTP Error 400: Bad Request',
        '[2026-12-09 15:41:09] push yali code=0 ',
        '[2026-12-09 15:41:10] [publish] dash_publish=/opt/x/dash_publish.py',
        '[2026-12-09 15:41:11] publish dash ok=True status=200 ',
    ], '2026-12-09 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 45))
    assert rec['stale'] is True and rec['level'] == 'crit', rec
    assert 'moergen' in rec['error'] and 'code=err' in rec['error']


def test_build_err_first_line_with_publish_line_is_crit(tmp_path, monkeypatch):
    """默尔根 build 失败（该组合不 push）也会把首行挤掉：同样必须报。"""
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, [
        '[2026-12-09 15:41:03] build moergen err KeyError: last_snapshot.json',
        '[2026-12-09 15:41:09] push yali code=0 ',
        '[2026-12-09 15:41:10] [publish] dash_publish=/opt/x/dash_publish.py',
        '[2026-12-09 15:41:11] publish dash ok=True status=200 ',
    ], '2026-12-09 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 45))
    assert rec['stale'] is True and rec['level'] == 'crit', rec
    assert 'build moergen err' in rec['error']


def test_publish_error_line_is_reported(tmp_path, monkeypatch):
    """publish 抛异常（缺 token / 网络）：只写 `[publish] ERROR ...`，没有 ok= 行。"""
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, [
        '[2026-12-09 15:41:07] push moergen code=0 ',
        '[2026-12-09 15:41:09] push yali code=0 ',
        '[2026-12-09 15:41:10] [publish] dash_publish=/opt/x/dash_publish.py',
        '[2026-12-09 15:41:11] [publish] ERROR RuntimeError: DASH_TOKEN 未配置',
    ], '2026-12-09 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 45))
    assert rec['stale'] is True and rec['level'] == 'crit', rec
    assert 'DASH_TOKEN 未配置' in rec['error'], rec['error']   # 报的是异常正文，不必带行首标记


def test_old_failure_not_resurrected_by_next_clean_run(tmp_path, monkeypatch):
    """上一次的失败被新一次成功运行盖掉后，不该继续报（跨运行按时间戳切开）。"""
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, [
        '[2026-12-08 15:41:07] push moergen code=err HTTP Error 400: Bad Request',
        '[2026-12-08 15:41:09] push yali code=err HTTP Error 400: Bad Request',
        '[2026-12-08 15:41:10] publish dash ok=True status=200 ',
    ] + OK_RUN, '2026-12-09 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 45))
    assert rec['stale'] is False, rec['error']


def test_build_error_is_reported(tmp_path, monkeypatch):
    """取数/生成阶段就炸了：日志只有 build err，也得报。"""
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, [
        '[2026-12-09 15:41:03] build moergen err KeyError: last_snapshot.json',
        '[2026-12-09 15:41:05] build yali err KeyError: last_snapshot.json',
    ], '2026-12-09 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 45))
    assert rec['stale'] is True and rec['level'] == 'crit', rec
    assert 'build yali err' in rec['error']      # 报最后一次失败行


def test_publish_failed_is_reported(tmp_path, monkeypatch):
    """卡片推出去了、看板没入库：publish dash ok=False 同样算失败。"""
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, OK_RUN[:2] + [
        '[2026-12-09 15:41:10] publish dash ok=False status=error boom',
    ], '2026-12-09 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 45))
    assert rec['stale'] is True and rec['level'] == 'crit', rec
    assert 'publish dash ok=False' in rec['error']


def test_missed_slot_is_reported(tmp_path, monkeypatch):
    """当天 15:40 过了 2h 还没写日志 → 报「错过」。"""
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, OK_RUN, '2026-12-08 15:41')
    rec = mod.check_one(_job(mod), dt.datetime(2026, 12, 9, 17, 40))
    assert rec['stale'] is True and rec['level'] == 'crit'
    assert '错过 12-09 15:40' in rec['error']


def test_weekend_and_monday_morning_are_quiet(tmp_path, monkeypatch):
    """15:40 一天一条：周末与周一 15:40 之前都只应看上一个工作日那次。"""
    mod = _load_guard(tmp_path, monkeypatch)
    _write_log(tmp_path, OK_RUN, '2026-12-11 15:41')          # 周五跑过
    for now in ('2026-12-12 10:00', '2026-12-13 20:00', '2026-12-14 10:00'):
        t0 = dt.datetime.strptime(now, '%Y-%m-%d %H:%M')
        rec = mod.check_one(_job(mod), t0)
        assert rec['stale'] is False, (now, rec['error'])