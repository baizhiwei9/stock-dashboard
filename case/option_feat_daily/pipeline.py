# -*- coding: utf-8 -*-
"""option_feat_daily —— 期权特征的计算层/校验层（2026-12-01 新增）

定位（按大佬口径：DataHub 取数 → 计算层 → 数据层落盘 → 渲染层读库）
====================================================================
* **真正的计算**在 DataHub 侧：``scripts/db_bridge_emit.py`` 把 ``chain_daily``
  逐合约快照算成 ``metric_points`` 的 option 域指标
  （``option.atm_iv / option.iv_skew / option.pcr_oi / option.pcr_vol``，
  口径：前月平值 call+put 的 iv 均值；偏度 = put@0.95S − call@1.05S）。
* **本任务不重复算**，它做两件事：
  1. 把指标仓里的 option.* 按 (key, sec, obs_date) 落到任务库
     ``data/option_feat_daily.db``（casedb 标准，obs_date 必填），
     让 wide_ens 侧和页面都从**库**取，不再读 ``opt_feat.csv`` 中间文件；
  2. 核对覆盖：每个标的有几个交易日、最新数据日是哪天，
     覆盖不足直接在报告里写明并告警（不补零、不编造），
     回答「期权特征到底缺到什么时候」。

关键事实（2026-12-01 实测）
==========================
本地 ``chain_daily`` 只有 2026-11-26 / 2026-11-30 两个交易日（1106 行），
``vix_daily`` 为空 → 指标仓 option 域也只有这两天。
walk-forward 训练需要数年历史，回补入口是
``data_hub.collectors.misc.option_chain_db.collect(start, end)``
（tushare 逐日 opt_daily，受「并发 ≤5、IP ≤10」限制；
当前 tushare 曾报 IP 超限进入 900s 冷却）。本任务不自己联网，只如实反映库里的覆盖。
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.normpath(os.path.join(HERE, "..", "_lib"))
for _p in (HERE, LIB):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import casedb                                                 # noqa: E402
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

KEY = "option_feat_daily"

KEYS = ("option.pcr_oi", "option.pcr_vol", "option.atm_iv", "option.iv_skew")
SECNM = {"000300.SH": "沪深300", "000905.SH": "中证500", "000688.SH": "科创50",
         "000016.SH": "上证50", "000852.SH": "中证1000", "399006.SZ": "创业板"}
MIN_DAYS_OK = 250            # 少于一年数据就告警：walk-forward 训练用不了


def _hub_path() -> str:
    return os.environ.get("DATAHUB_DB") or os.path.expanduser(
        "~/.local/share/datahub/datahub.db")


def _read_metric_points():
    """读指标仓 option 域（唯一真源：db_bridge_emit 生产）。"""
    p = _hub_path()
    if not os.path.isfile(p):
        raise RuntimeError("DataHub 指标库不存在：%s" % p)
    conn = akdb.connect(p, read_only=True)
    try:
        cols = [d[1] for d in conn.execute("PRAGMA table_info(metric_points)")]
        if not cols:
            raise RuntimeError("指标库没有 metric_points 表")
        rows = conn.execute(
            "SELECT metric_key, security_id, obs_date, value_num, quality "
            "FROM metric_points WHERE metric_key LIKE 'option.%' "
            "AND value_num IS NOT NULL ORDER BY obs_date").fetchall()
    finally:
        conn.close()
    return rows


def fetch(ctx):
    rows = _read_metric_points()
    conn = casedb.connect(ctx.dir, KEY)
    try:
        pts, series = [], {}
        for key, sec, obs, val, q in rows:
            if key not in KEYS:
                continue
            sec = sec or ""
            pts.append({"key": "%s@%s" % (key, sec), "obs_date": obs,
                        "value_num": val, "quality": q or "ok",
                        "meta_json": {"source": "datahub.metric_points"}})
            series.setdefault("%s|%s" % (key, sec), []).append((obs, val))
        n = casedb.upsert_points(conn, pts, source="datahub/metric_points")
        m = 0
        for name, srows in series.items():
            m += casedb.upsert_series(conn, name, sorted(srows))
    finally:
        conn.close()

    # 覆盖统计：每 (key, sec) 几天、最新哪天
    cov = {}
    for key, sec, obs, val, q in rows:
        if key not in KEYS:
            continue
        c = cov.setdefault((key, sec or ""), {"days": set(), "last": "", "last_val": None})
        c["days"].add(obs)
        if obs > c["last"]:
            c["last"], c["last_val"] = obs, val
    secs = sorted({s for (_k, s) in cov})
    all_days = sorted({d for c in cov.values() for d in c["days"]})

    os.makedirs(ctx.data_dir, exist_ok=True)
    with open(os.path.join(ctx.data_dir, "feat.json"), "w", encoding="utf-8") as f:
        json.dump({"n_points": len(pts), "n_series": m, "secs": secs,
                   "days": all_days, "n_days": len(all_days),
                   "cov": {"%s|%s" % k: {"days": len(v["days"]),
                                         "last": v["last"],
                                         "last_val": v["last_val"]}
                           for k, v in cov.items()}}, f, ensure_ascii=False, indent=1)
    ctx.log("指标仓 option 域 %d 行 → 落库 %d 点 / %d 序列；覆盖 %d 个交易日（%s ~ %s）"
            % (len(rows), n, m, len(all_days),
               all_days[0] if all_days else "-", all_days[-1] if all_days else "-"))
    if not rows:
        raise RuntimeError("指标仓 option 域没有任何数值（chain_daily 未采集或 db_bridge_emit 未跑）")
    if len(all_days) < MIN_DAYS_OK:
        ctx.warn("期权历史覆盖不足",
                 ["只有 %d 个交易日（%s ~ %s），walk-forward 用不了" %
                  (len(all_days), all_days[0], all_days[-1]),
                  "回补：data_hub.collectors.misc.option_chain_db.collect(start, end)"
                  "（tushare 逐日 opt_daily，并发≤5、IP≤10）"], "warn")

    # 报告：覆盖 + 最新一天数值
    last = all_days[-1] if all_days else ""
    md = ["# 期权特征（计算层/覆盖核对）· %s" % last, "",
          "**真源** DataHub `metric_points` option 域（`scripts/db_bridge_emit.py` 由 "
          "`chain_daily` 算出）→ 本任务库 `data/%s.db`" % KEY, "",
          "## 覆盖", "",
          "| 标的 | 天数 | PCR(OI) | PCR(成交额) | 平值 IV(%) | 偏度(pct) | 最新日 |",
          "|---|---|---|---|---|---|---|"]
    for sec in sorted({s for (_k, s) in cov} | set(SECNM)):
        days = max([len(cov[(k, sec)]["days"]) for k in KEYS if (k, sec) in cov] or [0])
        def _v(k):
            c = cov.get((k, sec))
            return "—" if not c else ("%s" % round(c["last_val"], 3) if c["last_val"] is not None else "—")
        lastd = max([cov[(k, sec)]["last"] for k in KEYS if (k, sec) in cov] or [""])
        md.append("| %s | %d | %s | %s | %s | %s | %s |"
                  % (SECNM.get(sec, sec or "(无sec)"), days,
                     _v("option.pcr_oi"), _v("option.pcr_vol"),
                     _v("option.atm_iv"), _v("option.iv_skew"), lastd or "—"))
    if len(all_days) < MIN_DAYS_OK:
        md += ["", "> ⚠️ 覆盖仅 %d 个交易日：`orth/opt` 这类特征族在 walk-forward 里"
               "需要长历史，当前只能反映库里有的最新一天。" % len(all_days)]
    os.makedirs(ctx.out_dir, exist_ok=True)
    with open(os.path.join(ctx.out_dir, "report.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(md) + "\n")
    ctx.log("报告 → out/report.md（%d 字）" % len("\n".join(md)))
    return 0


def emit(ctx):
    """读库交指标：每个 key×sec 取最新一日；无 → missing（不补零）"""
    keys = [(k, s) for k in KEYS for s in sorted(SECNM)]
    conn = casedb.connect(ctx.dir, KEY)
    try:
        rows = casedb.read_latest(conn, ["%s@%s" % (k, s) for k, s in keys])
    finally:
        conn.close()
    got = {}
    for r in rows:
        mk = r.get("key") or r.get("metric_key") or ""
        k, _, s = mk.partition("@")
        got[(k, s)] = r
    points, n_ok = [], 0
    for k, s in keys:
        r = got.get((k, s))
        if r is None or r.get("value_num") is None:
            points.append({"key": k, "sec": s, "obs_date": (r or {}).get("obs_date") or "",
                           "value_num": None, "quality": "missing",
                           "meta_json": {"reason": "指标仓无该标的该指标"}})
            continue
        n_ok += 1
        points.append({"key": k, "sec": s, "obs_date": r.get("obs_date") or "",
                       "value_num": r.get("value_num"), "quality": "ok"})
    ctx.log("读库输出 %d 条（ok %d / missing %d）"
            % (len(points), n_ok, len(points) - n_ok))
    return points


def dispatch(ctx):
    ctx.log("dispatch 跳过推送（只落库）")
    return 0