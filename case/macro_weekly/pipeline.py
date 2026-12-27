# -*- coding: utf-8 -*-
"""macro_weekly 的框架适配（周频跟踪）

取数与推送分开两步：
  · fetch   —— 只取数出报（--no-feishu），保证产物落在 out/ 供管理端展示；
  · dispatch —— 只推送（--push-only），读 fetch 阶段留下的 data/key_numbers.json，
                不重复取数（EDB 是 force_refresh 全量拉，重跑没必要）。

阶段：fetch → check → emit → dispatch（顺序见 task.json 的 pipeline）
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.normpath(os.path.join(HERE, "..", "_lib"))
for _p in (HERE, LIB):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import casedb   # noqa: E402  统一数据标准：只读 SQLite

PY = 'PYTHONPATH="${PYLIBS_DIR:+$PYLIBS_DIR:}${PYTHONPATH:+$PYTHONPATH:}." python3 -u '
CMD_FETCH = PY + "weekly_track.py --no-feishu --no-email"
CMD_SEND = PY + "weekly_track.py --push-only"
SEC = "CN.MACRO"
TIMEOUT = 1800


def fetch(ctx):
    ctx.sh(CMD_FETCH, timeout=TIMEOUT, check=True)


_KEY_NUMBERS = [
    ("inv_yoy", "macro.inv.yoy"), ("real_inv", "macro.inv.real"), ("ppi", "macro.ppi"),
    ("rev_yoy", "macro.rev.yoy"), ("inv_days", "macro.inv.days"), ("ar_days", "macro.ar.days"),
    ("opm", "macro.opm"), ("pmi", "macro.pmi"), ("m1", "macro.m1"),
    # 2026-12-27：利润三项原先只声明在 task.json（macro_weekly.key_numbers.*）、从不
    # emit，面板三格长期为空；这里补齐，让 task.json 声明的 12 个指标都有落库序列。
    ("cum_yoy", "macro.profit.cum_yoy"), ("month_yoy", "macro.profit.month_yoy"),
    ("new_order", "macro.pmi.new_order"),
]


def _points_from_key_numbers():
    """2026-12-01：本任务写的是 data/key_numbers.json（含 NaN 权重类字段），
    out/latest.json 里的 NaN 会被 publish 以「不是有限数」拒写。这里只交有限值。"""
    import calendar
    import json
    import os
    f = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "key_numbers.json")
    if not os.path.exists(f):
        return []
    d = json.load(open(f, encoding="utf-8"))
    s = str(d.get("last") or "").replace("-", "")
    if len(s) < 6 or not s[:6].isdigit():
        return []
    y, mm = int(s[:4]), int(s[4:6])
    if not 1 <= mm <= 12:
        return []
    obs = "%04d-%02d-%02d" % (y, mm, calendar.monthrange(y, mm)[1])
    out = []
    for src, key in _KEY_NUMBERS:
        v = d.get(src)
        if isinstance(v, (int, float)) and v == v:
            out.append({"key": key, "value_num": float(v), "obs_date": obs})
    return out


def _ingest(ctx, conn):
    """key_numbers.json → SQLite points；weekly_metrics.csv → SQLite series（按日期）。"""
    import calendar
    import csv
    import json
    import os
    import casedb
    d_dir = os.path.join(ctx.dir, "data")
    f = os.path.join(d_dir, "key_numbers.json")
    n = 0
    if os.path.exists(f):
        d = json.load(open(f, encoding="utf-8"))
        s = str(d.get("last") or "").replace("-", "")
        if len(s) >= 6 and s[:6].isdigit():
            y, mm = int(s[:4]), int(s[4:6])
            obs = "%04d-%02d-%02d" % (y, mm, calendar.monthrange(y, mm)[1])
            rows = []
            for src, key in _KEY_NUMBERS:
                v = d.get(src)
                if isinstance(v, (int, float)) and v == v:
                    rows.append({"key": key, "value_num": float(v), "obs_date": obs})
            n = casedb.upsert_points(conn, rows, source="key_numbers.json")
    csv_f = os.path.join(d_dir, "weekly_metrics.csv")
    if os.path.exists(csv_f):
        try:
            with open(csv_f, encoding="utf-8-sig") as fh:
                rd = list(csv.DictReader(fh))
            if rd:
                dcol = next((c for c in rd[0] if c.lower() in ("date", "obs_date", "日期", "month")), None)
                for col in rd[0]:
                    if col == dcol:
                        continue
                    ser = []
                    for r in rd:
                        dd = str(r.get(dcol) or "").strip()
                        if len(dd) == 7 and dd[4] == "-":
                            dd = dd + "-01"
                        elif len(dd) == 6 and dd.isdigit():
                            dd = "%s-%s-01" % (dd[:4], dd[4:])
                        if len(dd) != 10:
                            continue
                        try:
                            v = float(r.get(col) or "")
                        except (TypeError, ValueError):
                            continue
                        ser.append((dd, v))
                    if ser:
                        casedb.upsert_series(conn, "weekly.%s" % col, ser)
        except Exception as e:                                # noqa: BLE001
            print("[ingest] weekly_metrics.csv 读失败：%s" % e)
    return n


def _finite(points):
    """丢掉 NaN/Inf —— publish.normalize 会以「不是有限数」整批拒写。"""
    import math
    out = []
    for p in points or []:
        v = p.get("value_num", p.get("value"))
        if isinstance(v, float) and not math.isfinite(v):
            continue
        out.append(p)
    return out


def emit(ctx):
    from extract import auto_extract

    # 2026-12-01：统一读 SQLite（data/macro_weekly.db）。ingest 负责把
    # key_numbers.json / weekly_metrics.csv 按日期写库，emit 只从库里读最新一日。
    conn = casedb.connect(ctx.dir, ctx.key)
    try:
        n = _ingest(ctx, conn)
        points = casedb.read_latest(conn, [k for _, k in _KEY_NUMBERS])
        ctx.log("入库 %d 行，读库输出 %d 条指标" % (n, len(points)))
    finally:
        conn.close()
    if not points:
        points = _finite(auto_extract(ctx, sec=SEC))
    if not points:
        ctx.warn("没有抽到可展示的指标", [
            "out/ 下没有可解析的 json 产物",
            "任务还在跑的话，面板这一格会是空的"], "warn")
    return points


def dispatch(ctx):
    ctx.sh(CMD_SEND, timeout=600, check=False)