# -*- coding: utf-8 -*-
"""cron_guard 的「最后一次运行」窗口回归测试（离线，纯桩）。

背景（2026-12-22）：term_premium 的日志是 append 的，12-18 那次 JSONDecodeError
的 Traceback 一直留在文件里；#332 给该 job 加了 err_window/err_run_min，靠行首
`[YYYY-MM-DD HH:MM:SS]` 把「最后一次运行」截出来，误报才止住。

但 last_run_lines 原来的实现在「整份日志没有一处行首时间戳」时会把**全部行**都
收进来（docstring 却说返回 []），于是 err_window 的「最后 N 行」回退永远走不到，
等于扫整份日志 —— 旧的 Traceback 照样被反复报。这里同时锁住两侧：
  1) 有行首时间戳：旧运行的 Traceback 不该报，最后一次运行自己出错必须报；
  2) 没有行首时间戳：last_run_lines 返回 []，退回行数窗口。
"""
import importlib.util
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "standalone", "cron_guard", "guard.py")

# 账本（#332 里给 term_premium 加的那组参数）
OK_MARKS = ("'ok': True",)
ERR_MARKS = ("'ok': False, 'reason'",)
ERR_WINDOW = 200
ERR_RUN_MIN = 10


def _load_guard():
    """加载 guard.py。

    顶层会 `import _shared` 取 workspace/凭据；测试只跑纯函数，放一个只提供
    workspace() 的桩，避免依赖运行期配置与真实凭据。
    """
    if "_shared" not in sys.modules:
        stub = types.ModuleType("_shared")
        stub.workspace = lambda: HERE
        sys.modules["_shared"] = stub
    spec = importlib.util.spec_from_file_location("cron_guard_under_test", GUARD)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


G = _load_guard()


def _tail(tmp_path, text):
    p = tmp_path / "term_premium.log"
    p.write_text(text, encoding="utf-8")
    return G.tail_error(str(p), ok_marks=OK_MARKS, err_marks=ERR_MARKS,
                        err_window=ERR_WINDOW, err_run_min=ERR_RUN_MIN)


# ── 日志样例：precious_node 写出的形态（header/footer 带行首时间戳） ──────────
OLD_FAIL = """[2026-12-18 08:35:01] 开始 term_premium（计划点 2026-12-18 08:35）
fetch: 载入 yield_curve 1998-2026
render: 30Y CS 360 期
Traceback (most recent call last):
  File "/root/ghwork/precious-task/case/term_premium/tp/run.py", line 206, in build
json.decoder.JSONDecodeError: Expecting value: line 1 column 1 (char 0)
[2026-12-18 08:36:20] 退出码 1（计划点 2026-12-18 08:35）
"""

GOOD_LAST = """[2026-12-21 08:35:02] 开始 term_premium（计划点 2026-12-21 08:35）
fetch: 载入 yield_curve 1998-2026
emit: 映射出 24 条期限溢价/对账指标（as_of=2026-11-30）
dispatch: {'ok': True, 'sent': 1}
[2026-12-21 08:37:42] 退出码 0（计划点 2026-12-21 08:35）
"""


def test_old_traceback_not_reported_after_good_run(tmp_path):
    """12-18 的旧 Traceback 不该让 12-21 的成功运行被判错。"""
    assert _tail(tmp_path, OLD_FAIL + "\n" + GOOD_LAST) == ""


def test_last_run_traceback_still_reported(tmp_path):
    """最后一次运行自己崩了，必须报出来（不能为除误报而放过）。"""
    bad = GOOD_LAST.replace("dispatch: {'ok': True, 'sent': 1}",
                            "Traceback (most recent call last):\nfetch failed: HTTP 502")
    bad = bad.replace("退出码 0", "退出码 1")
    assert _tail(tmp_path, OLD_FAIL + "\n" + bad) != ""


def test_last_run_ok_false_still_reported(tmp_path):
    """最后一次运行自己的判定词 'ok': False 也要报。"""
    bad = GOOD_LAST.replace("{'ok': True, 'sent': 1}",
                            "{'ok': False, 'reason': 'fetch_failed'}")
    assert _tail(tmp_path, OLD_FAIL + "\n" + bad) != ""


def test_last_run_lines_without_timestamp_returns_empty():
    """整份日志没有行首时间戳时返回 []（交给调用方走行数回退）。"""
    txt = "\n".join("plain line %d" % i for i in range(50))
    assert G.last_run_lines(txt, ERR_RUN_MIN) == []


def test_no_timestamp_falls_back_to_last_n_lines(tmp_path):
    """无时间戳日志里，距尾部 200 行之外的旧 Traceback 应被行数窗口撇掉。"""
    old = "Traceback (most recent call last):\njson.decoder.JSONDecodeError\n"
    pad = "\n".join("filler line %d" % i for i in range(300))
    last = "\n".join("run out %d" % i for i in range(80)) + "\ndispatch: {'ok': True, 'sent': 1}\nexit 0"
    assert _tail(tmp_path, old + pad + "\n" + last) == ""


def test_no_timestamp_old_error_within_window_is_known_limitation(tmp_path):
    """边界（不修，只锁行为）：无时间戳且旧错落在最后 200 行内 → 仍会报。

    这类日志本身没有时间戳，行数窗口是唯一判据；要彻底消除只能让写日志的一方
    补行首时间戳（precious_node 已经有，纯 crontab 直写的没有）。
    """
    old = "Traceback (most recent call last):\njson.decoder.JSONDecodeError\n"
    last = "\n".join("run out %d" % i for i in range(30)) + "\ndispatch: {'ok': True, 'sent': 1}\nexit 0"
    assert _tail(tmp_path, old + last) != ""