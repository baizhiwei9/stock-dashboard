# -*- coding: utf-8 -*-
"""cycle_monitor 的 emit 钩子（2026-12-01：把它的结果接进指标仓）。

任务本体 ``scripts/cycle_monitor.py`` 只出 HTML 看板与 md 报告，结果落在自建
``data/cycle.db``（``economic_indicators`` 存 19 个宏观指标、``cycle_judgments``
存每期的信贷/库存周期判定），从不回交 ctx —— 所以页面上一直没有它的格，
每次运行 status.json 都是「写入 0 条指标」。

这里补两件事：
  1. 读 ``data/cycle.db`` 每个指标的最新观测值 + 最新一期周期判定，按统一标准
     写进任务库（``data/cycle_monitor.db`` 的 points 表，obs_date 强制 YYYY-MM-DD）
  2. 从任务库读最新值交回 runner → ``out/latest.json`` → 指标仓

口径：每个指标保留**各自的最新观测日**，不做跨指标对齐。宏观数据是月频且发布
滞后不同步（C007/C008 到 2026-11，C001/C006 只到 2026-04），对齐成一天会把
「本来就能更新」的指标一起标成旧的。页面按各自日期判断落后，旧的照常标红。
"""
import os
import sqlite3

import casedb   # case/_lib 已在 sys.path
# ── 库连接统一入口：case/_lib/akdb.py（内部走 AK-DBman，业务代码不再写 sqlite3.connect）──
import os as _akdb_os, sys as _akdb_sys
_akdb_root = _akdb_os.path.dirname(_akdb_os.path.abspath(__file__))
while (_akdb_root != _akdb_os.path.dirname(_akdb_root)
       and not _akdb_os.path.isfile(_akdb_os.path.join(_akdb_root, "case", "_lib", "akdb.py"))):
    _akdb_root = _akdb_os.path.dirname(_akdb_root)
_akdb_sys.path.insert(0, _akdb_os.path.join(_akdb_root, "case", "_lib"))
import akdb                                                       # noqa: E402

# 看板代号 → 指标键（代号与 scripts/generate_dashboard.py 的 INDICATOR_NAMES 一一对应）
#   (指标键, 小数位)  —— 名称在 task.json 的 metrics 里声明，避免两处不一致
IND = {
    "C001": ("cycle.C001", 1),   # 社融存量同比（看板实为滚动12月增量同比，报告已注明）
    "C002": ("cycle.C002", 1),   # M2同比
    "C003": ("cycle.C003", 1),   # 人民币贷款余额同比
    "C004": ("cycle.C004", 0),   # 企业中长期贷款增量
    "C005": ("cycle.C005", 0),   # 居民部门贷款增量
    "C006": ("cycle.C006", 1),   # 政府债券融资同比
    "C007": ("cycle.C007", 2),   # DR007月度均值
    "C008": ("cycle.C008", 2),   # 贷款加权平均利率
    "I001": ("cycle.I001", 1),   # 工业企业产成品存货同比
    "I002": ("cycle.I002", 1),   # 工业企业营业收入同比
    "I003": ("cycle.I003", 1),   # 工业企业利润总额同比
    "I004": ("cycle.I004", 1),   # PPI同比
    "I005": ("cycle.I005", 1),   # PPIRM同比
    "I006": ("cycle.I006", 1),   # 制造业PMI新订单指数
    "I007": ("cycle.I007", 1),   # 制造业PMI产成品库存指数
    "I008": ("cycle.I008", 1),   # 工业增加值同比
    "I009": ("cycle.I009", 1),   # 产成品存货同比
    "I010": ("cycle.I010", 1),   # 营业收入同比
    "V003": ("cycle.V003", 1),   # 出口同比
}

# 周期判定字段（cycle_judgments 每期一行）
JUDGE_KEYS = [
    "cycle.credit_cycle",           # 文本：信贷收缩期 / 信贷扩张期 / 数据不足
    "cycle.inventory_cycle",        # 文本：主动补库存 / 被动补库存 / 主动去库存 / 被动去库存
    "cycle.credit_months",          # 数值：本阶段已持续月数
    "cycle.inventory_months",       # 数值：本阶段已持续月数
    "cycle.judgment",               # 文本：综合判断（长句，仅供 latest.json/接口，不进页面）
]

# 交回 runner 的键：判定 4 项 + 19 个数值指标。`cycle.judgment` 是上百字长句，
# 只写库供接口取用，不进 out/latest.json —— 否则 publish 会把它回填成页面一格。
KEYS = [k for k, _ in IND.values()] + [k for k in JUDGE_KEYS if k != "cycle.judgment"]


def _opt(conn: sqlite3.Connection, sql: str, args=()):
    try:
        return conn.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


def _ingest(ctx, conn) -> int:
    """读 data/cycle.db 的最新值，写任务库。返回写入行数。"""
    src = os.path.join(ctx.dir, "data", "cycle.db")
    if not os.path.exists(src):
        ctx.warn("cycle.db 不存在", ["%s 缺失，本任务无法交指标" % src], "error")
        return 0

    rows = []
    quota = akdb.connect(src, read_only=True)
    try:
        # ① 19 个指标：各自最新一个观测日
        for code, (key, _dec) in IND.items():
            got = _opt(quota,
                       "SELECT date, value FROM economic_indicators "
                       "WHERE indicator_id=? AND value IS NOT NULL "
                       "ORDER BY date DESC LIMIT 1", (code,))
            if not got:
                continue
            date, val = got[0]
            rows.append({"key": key, "obs_date": str(date)[:10], "value_num": float(val)})

        # ② 最新一期周期判定
        got = _opt(quota,
                   "SELECT date, credit_cycle, inventory_cycle, "
                   "       credit_duration_months, inventory_duration_months, "
                   "       comprehensive_judgment "
                   "FROM cycle_judgments ORDER BY date DESC LIMIT 1")
        if got:
            date, cc, ic, cm, im, cj = got[0]
            obs = str(date)[:10]
            if cc:
                rows.append({"key": "cycle.credit_cycle", "obs_date": obs,
                             "value_text": str(cc)})
            if ic:
                rows.append({"key": "cycle.inventory_cycle", "obs_date": obs,
                             "value_text": str(ic)})
            for key, v in (("cycle.credit_months", cm), ("cycle.inventory_months", im)):
                if isinstance(v, (int, float)):
                    rows.append({"key": key, "obs_date": obs, "value_num": float(v)})
            if cj:
                rows.append({"key": "cycle.judgment", "obs_date": obs,
                             "value_text": str(cj)})
    finally:
        quota.close()

    if not rows:
        return 0
    return casedb.upsert_points(conn, rows, source="cycle.db")


def emit(ctx):
    conn = casedb.connect(ctx.dir, ctx.key)
    try:
        n = _ingest(ctx, conn)
        pts = casedb.read_latest(conn, KEYS)
        # 2026-12-01：页面按 task.json 声明的 (key, sec) 读库，而库里 cycle.* 的
        # security_id 一直是空串 → 23 格恒空。这里把声明里的分组 sec 挂回点位，
        # publish.normalize 会据此写成 security_id，页面才读得到。
        _sec = _sec_map(ctx)
        for p in pts:
            if not p.get("sec"):
                p["sec"] = _sec.get(p.get("key"), "")
        ctx.log("入库 %d 行，读库输出 %d 条指标" % (n, len(pts)))
        return pts
    finally:
        conn.close()


def _sec_map(ctx) -> dict:
    """task.json 里 metrics 的 key → 声明分组 sec（CYCLE.PHASE / CREDIT / STOCK）。"""
    import json
    try:
        with open(os.path.join(ctx.dir, "task.json"), encoding="utf-8") as f:
            ms = (json.load(f) or {}).get("metrics") or []
    except (OSError, ValueError):
        return {}
    out = {}
    for m in ms:
        if isinstance(m, dict) and m.get("key"):
            out[m["key"]] = (m.get("sec") or "").strip()
    return out