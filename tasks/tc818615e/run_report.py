# -*- coding: utf-8 -*-
"""周度执行入口（全市场口径）

链路：刷新全市场数据 → 全链路过滤（起点＝全市场行业+概念清单）→ 选股 → 合成图 → 硬门禁 → 推送飞书
顺序：fetch_full_market → screen_full_market → fetch_ths_topology → chan_full
      → universe_chain → select_stocks → gen_chart → gate_table → push_card
用法: python3 run_report.py [--task-dir DIR] [--no-push] [--skip-fetch]
"""
import argparse
import json
import os
import subprocess
import sys
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
CFG_SES = "ses_gffe5f86bdd5bfffeXHo4SFOaOa2sWG"


def pick_ws():
    """解析工作区根目录（含 pylibs / 凭据 py 的目录）。

    调度环境里 DUMATE_WORKSPACE 可能指向会话目录（.../workspace/ses_xxx），
    直接拼接 ses_*/pylibs 会 ModuleNotFoundError，故按候选逐级回溯。
    """
    env = (os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
    cands = []
    if env:
        cands += [env, os.path.dirname(env)]
    d = HERE
    for _ in range(10):
        d = os.path.dirname(d) or "/"
        if d in cands:
            if d == "/":
                break
            continue
        cands.append(d)
        if d == "/":
            break
    for c in cands:
        for sub in (os.path.join(c, CFG_SES, "pylibs"), os.path.join(c, "pylibs"),
                    os.path.join(c, "projects", "precious-task", "case", "_lib")):
            if os.path.isfile(os.path.join(sub, "ts_config.py")):
                return c, sub
    return env or HERE, os.path.join(env or HERE, CFG_SES, "pylibs")


WS, CFG = pick_ws()
PL = os.path.join(WS, "pylibs")
for p in (CFG, PL):
    if os.path.isdir(p) and p not in sys.path:
        sys.path.insert(0, p)
# 子脚本沿用 DUMATE_WORKSPACE + "ses_*/pylibs" 的写法：统一改写成工作区根，
# 否则会话目录错位会导致整条链路 import ts_config 失败。
os.environ["DUMATE_WORKSPACE"] = WS
import ts_config  # noqa

TOKEN, URL = ts_config.TS_TOKEN, ts_config.TS_HTTP_URL
S = requests.Session()


def call(api, params, retry=3):
    last = ""
    for i in range(retry + 1):
        try:
            time.sleep(0.8)
            r = S.post(URL, json={"api_name": api, "token": TOKEN, "params": params,
                                  "fields": ""}, timeout=45)
            j = r.json()
            if j.get("code") == 0:
                return j["data"]["fields"], j["data"]["items"]
            last = "code=%s msg=%s" % (j.get("code"), (j.get("msg") or "")[:60])
            if "过快" in (j.get("msg") or ""):
                time.sleep(10 + 8 * i)
                continue
        except Exception as e:  # noqa
            last = repr(e)[:120]
        time.sleep(2 + 2 * i)
    print("[warn] 接口失败", api, params, last)
    return [], []


def latest_trade_date():
    f, it = call("index_daily", {"ts_code": "000001.SH", "start_date": "20260901",
                                 "end_date": "20261231"})
    rows = [dict(zip(f, r)) for r in it] if f else []
    rows.sort(key=lambda x: x["trade_date"])
    return rows[-1]["trade_date"] if rows else None


def run_script(task_dir, name, extra=None, label=None, fatal=False):
    cmd = [sys.executable, os.path.join(task_dir, name)]
    if name in ("universe_chain.py", "select_stocks.py", "gen_chart.py", "gate_table.py",
                "push_card.py"):
        cmd += ["--task-dir", task_dir]
    if extra:
        cmd += extra
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=task_dir)
    tag = label or name
    print("--- %s ---" % tag)
    print((r.stdout or "").strip()[-1500:] or (r.stderr or "").strip()[-500:])
    if r.returncode != 0:
        if fatal:
            print("[fail] %s 失败，中止" % tag)
            sys.exit(1)
        print("[warn] %s 失败，继续（沿用上次结果）" % tag)
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--task-dir", default=HERE)
    ap.add_argument("--no-push", action="store_true")
    ap.add_argument("--skip-fetch", action="store_true")
    a = ap.parse_args()
    T = a.task_dir
    cfg_path = os.path.join(T, "config.json")
    # config.json 由链路自身生成（universe_chain 写 table/universe，select_stocks 写
    # directions），但本轮是全新任务目录时它不会存在；先落一份只含时点的种子，
    # 其余字段全部由实跑数据填充，不在这里写死任何名单。
    if os.path.isfile(cfg_path):
        cfg = json.load(open(cfg_path, encoding="utf-8"))
    else:
        print("[seed] config.json 不存在，先落种子（仅时点，名单由链路生成）")
        cfg = {}
    cfg["report_name"] = "将军成长股拓扑选股"
    tdate = latest_trade_date()
    if not tdate:
        print("[warn] 未取到最近交易日，沿用配置时点", cfg["asof"])
        tdate = cfg["asof"].replace("-", "")
    cfg["asof"] = "%s-%s-%s" % (tdate[:4], tdate[4:6], tdate[6:8])
    cfg["table_asof"] = cfg["asof"]
    json.dump(cfg, open(cfg_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print("数据时点:", cfg["asof"])

    if not a.skip_fetch:
        run_script(T, "fetch_full_market.py", label="① 取全市场行情/成分/估值/成交额")
        run_script(T, "screen_full_market.py", label="①b 全市场条件过滤（C1/C2/C3/C6）")
        run_script(T, "fetch_ths_topology.py", extra=["--n", "80"], label="② 概念指数拓扑")
        run_script(T, "chan_full.py", label="③ 行业/概念指数缠论")

    run_script(T, "universe_chain.py", label="④ 全市场链路汇总（对照表+重点行业核查）", fatal=True)
    run_script(T, "select_stocks.py", extra=["--top", "0", "--cand", "22"],
               label="⑤ 选股与个股缠论（全部全链通过对象）", fatal=True)
    run_script(T, "gen_chart.py", label="⑥ 合成图", fatal=True)
    run_script(T, "gate_table.py", label="⑦ 硬门禁", fatal=True)

    if a.no_push:
        print("[skip] 按要求不推送")
        return
    r = run_script(T, "push_card.py", label="⑧ 推送飞书", fatal=True)
    sys.exit(r)


if __name__ == "__main__":
    main()