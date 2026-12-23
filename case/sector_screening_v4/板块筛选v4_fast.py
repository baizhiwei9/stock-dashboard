#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""A股板块筛选 v4（同花顺口径）

2026-12-23 切源：东财 push2 / push2his / push2delay 在本机全部 RemoteDisconnected，
原实现连续多日取到 0 个板块。改用 data_hub 统一源：
  · 板块列表 + 板块指数日线：data_hub.collectors.stocks.sector（同花顺 881xxx/885xxx）
  · 板块 3 日资金流：tushare moneyflow_ind_ths / moneyflow_cnt_ths（单位：亿元）
    tushare 不可用时回退同花顺实时快照 sector_spot（当日净流入，报告会标注）
输出固定落本任务 out/板块筛选v4_YYYY-MM-DD.md（产品校验认这里）。

用法：
    python3 -u 板块筛选v4_fast.py            # 全流程 + 飞书推送
    python3 -u 板块筛选v4_fast.py --no-push  # 只落盘，不推送
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.normpath(os.path.join(HERE, "..", "_lib"))
if LIB not in sys.path and os.path.isdir(LIB):
    sys.path.insert(0, LIB)

OUT_DIR = os.path.join(HERE, "out")
os.makedirs(OUT_DIR, exist_ok=True)
TODAY = datetime.now().strftime("%Y-%m-%d")
OUTPUT = os.path.join(OUT_DIR, f"板块筛选v4_{TODAY}.md")

MIN_KLINE = 81            # MA80 需要 81 根（算 ma80_prev）


def log(msg: str) -> None:
    print(msg, flush=True)


def _ts_code6(v) -> str:
    s = str(v or "").strip()
    return s.split(".")[0] if "." in s else s


# ---------------------------------------------------------------- 板块列表
def fetch_blocks():
    """同花顺概念/行业板块列表 → [{code, name, kind}]；取不到直接抛错，不静默空跑。"""
    from data_hub.collectors.stocks.sector import get_sector_list

    blocks = []
    for kind in ("概念", "行业"):
        df = get_sector_list(kind, force=True)
        if df is None or len(df) == 0:
            raise RuntimeError("同花顺%s板块列表为空（get_sector_list）" % kind)
        for r in df.to_dict("records"):
            code = str(r.get("code") or "").strip()
            name = str(r.get("name") or "").strip()
            if code and name:
                blocks.append({"code": code, "name": name, "kind": kind})
    if not blocks:
        raise RuntimeError("板块列表为空")
    return blocks


# ---------------------------------------------------------------- 资金流
def _aggregate_flow(df):
    """moneyflow_*_ths 多日结果 → ({code6: {m3, lead}}, 使用的交易日列表)。

    同一板块只取最近 3 个交易日 net_amount 合计；title 领涨股取最新一日。
    """
    out = {}
    if df is None or len(df) == 0:
        return out, []
    df = df.copy()
    df["trade_date"] = df["trade_date"].astype(str)
    dates = sorted(d for d in df["trade_date"].unique() if d)
    use_dates = dates[-3:]
    sub = df[df["trade_date"].isin(use_dates)]
    latest = df[df["trade_date"] == dates[-1]]
    for r in latest.to_dict("records"):
        code = _ts_code6(r.get("ts_code"))
        if code:
            out.setdefault(code, {})["lead"] = str(r.get("lead_stock") or "").strip()
    grouped = sub.groupby(sub["ts_code"].map(_ts_code6))["net_amount"].sum(min_count=1)
    for code, val in grouped.items():
        try:
            fv = float(val)
        except (TypeError, ValueError):
            continue
        if fv == fv:                        # 过滤 NaN
            out.setdefault(code, {})["m3"] = fv
    return out, use_dates


def fetch_flows():
    """返回 (flow_map, dates, flow_label)。Tushare 失败回退同花顺实时快照。"""
    try:
        from data_hub.core.sources.tushare_source import TushareSource

        end = datetime.now().date()
        start = end - timedelta(days=12)
        ts = TushareSource()
        merged, all_dates = {}, []
        for api in ("moneyflow_ind_ths", "moneyflow_cnt_ths"):
            df = ts.query(api, start_date=start.strftime("%Y%m%d"),
                          end_date=end.strftime("%Y%m%d"))
            part, dates = _aggregate_flow(df)
            merged.update(part)
            all_dates.extend(dates)
        if merged:
            dates = sorted(set(all_dates))[-3:]
            n = len(dates)
            label = "近3日主力净流入" if n >= 3 else "近%d日主力净流入" % max(1, n)
            return merged, dates, label
    except Exception as e:                                       # noqa: BLE001
        log("[warn] tushare 板块资金流失败，回退同花顺快照: %s" % str(e)[:160])

    try:
        from data_hub.collectors.stocks.sector_spot import fetch_sector_spot
    except Exception as e:                                       # noqa: BLE001
        raise RuntimeError("无法加载资金流数据源: %s" % str(e)[:160])

    merged = {}
    for kind in ("概念", "行业"):
        df = fetch_sector_spot(kind, force=True)
        if df is None or len(df) == 0:
            continue
        for r in df.to_dict("records"):
            code = _ts_code6(r.get("code"))
            try:
                fv = float(r.get("net_inflow"))
            except (TypeError, ValueError):
                continue
            if code and fv == fv:
                merged[code] = {"m3": fv, "lead": str(r.get("leader") or "").strip()}
    if not merged:
        raise RuntimeError("板块资金流全部数据源均取不到数据")
    return merged, [TODAY], "当日净流入(回退)"


# ---------------------------------------------------------------- 单板块
def _board_kline(code: str):
    """板块日线：先取当年（1 次请求），不够 81 根再取上一年。"""
    from data_hub.collectors.stocks.sector import get_sector_kline

    df = get_sector_kline(code, years_back=0)
    if df is None or len(df) < MIN_KLINE:
        df2 = get_sector_kline(code, years_back=1)
        if df2 is not None and len(df2) > (0 if df is None else len(df)):
            df = df2
    return df


def check_block(block, flow):
    """按 MA40/MA80 趋势 + 5 日涨幅 + 3 日净流入判定。

    返回 None（不入选）或 {name,type,top,m3,g5,marked}。
    marked=True：资金净流入但均线趋势未走强（观察/资金背离）。
    """
    fl = flow.get(block["code"])
    if not fl:
        return None
    try:
        m3 = float(fl.get("m3") or 0)
    except (TypeError, ValueError):
        return None
    if m3 <= 0:
        return None

    df = _board_kline(block["code"])
    if df is None or len(df) < MIN_KLINE:
        return None
    closes = [float(x) for x in df["close"].tolist()]
    cur = closes[-1]
    ma40 = sum(closes[-40:]) / 40
    ma40_prev = sum(closes[-41:-1]) / 40
    ma80 = sum(closes[-80:]) / 80
    ma80_prev = sum(closes[-81:-1]) / 80
    g5 = ((closes[-1] - closes[-5]) / closes[-5] * 100
          if len(closes) >= 5 and closes[-5] else 0.0)
    ma_ok = cur > ma40 and ma40 > ma40_prev and ma80 > ma80_prev
    item = {"name": block["name"], "type": block["kind"],
            "top": fl.get("lead") or "—", "m3": m3, "g5": g5}
    if ma_ok:
        if g5 > 2:
            item["marked"] = False
            return item
        return None
    item["marked"] = True
    return item


# ---------------------------------------------------------------- 报告
def build_report(all_blocks, filtered, qualified, marked, flow_label, dates, note=""):
    n = len(dates)
    scope = "近%d个交易日" % n if n else ""
    lines = [
        f"# A股板块筛选日报 - {TODAY}",
        "",
        f"**筛选条件**: 收盘价>MA40 & MA40向上 & MA80向上 & {flow_label}>0 & 近5日涨幅>2%",
        f"**筛选范围**: 概念+行业共 {len(all_blocks)} 个板块，进入资金流校验 {len(filtered)} 个",
        f"**通过数量**: {len(qualified)} 个（取前30）",
        "",
        "## 达标板块（按%s排序）" % flow_label,
        "",
        f"| # | 板块 | 类型 | 龙头股 | {flow_label}(亿) | 近5日涨幅 |",
        "|:-:|:---|:---:|:---|---:|---:|",
    ]
    for i, b in enumerate(qualified, 1):
        lines.append("| %d | %s | %s | %s | %.2f | %.2f%% |" % (
            i, b["name"], b["type"], b["top"], b["m3"], b["g5"]))

    if marked:
        lines += [
            "",
            "## ✖ 资金背离板块（%s为正但均线趋势未走强）" % flow_label,
            "",
            f"| 板块 | 类型 | 龙头股 | {flow_label}(亿) | 近5日涨幅 |",
            "|:---|:---:|:---|---:|---:|",
        ]
        for b in sorted(marked, key=lambda x: x["m3"], reverse=True)[:20]:
            lines.append("| %s | %s | %s | %.2f | %.2f%% |" % (
                b["name"], b["type"], b["top"], b["m3"], b["g5"]))

    lines += [
        "",
        "---",
        "数据源：同花顺板块指数 K 线（data_hub sector_kline）+ "
        "Tushare 同花顺行业/概念资金流（%s %s）" % (scope, "、".join(dates) if dates else "无"),
    ]
    if note:
        lines.append("说明：%s" % note)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser(description="A股板块筛选 v4（同花顺源）")
    ap.add_argument("--no-push", action="store_true", help="只落盘，不发飞书")
    args = ap.parse_args()

    print(f"=== 板块筛选v4 (加速版) {TODAY} ===")
    t0 = time.time()

    print("[1] 获取板块列表（同花顺）...")
    all_blocks = fetch_blocks()
    n_con = sum(1 for b in all_blocks if b["kind"] == "概念")
    n_ind = sum(1 for b in all_blocks if b["kind"] == "行业")
    print(f"  概念: {n_con}, 行业: {n_ind}")

    print("[2] 获取板块资金流（同花顺口径）...")
    flow, flow_dates, flow_label = fetch_flows()
    print(f"  资金流覆盖: {len(flow)} 个板块 | 口径: {flow_label} {flow_dates}")

    filtered = [b for b in all_blocks if b["code"] in flow]
    print(f"[3] 并发筛选中: {len(filtered)} 个板块...")
    qualified, marked = [], []
    done = 0
    with ThreadPoolExecutor(max_workers=8) as executor:
        futs = {executor.submit(check_block, b, flow): b for b in filtered}
        for fut in as_completed(futs):
            done += 1
            if done % 80 == 0:
                print(f"  进度: {done}/{len(filtered)}")
            try:
                result = fut.result()
            except Exception as e:                               # noqa: BLE001
                print(f"  [warn] 单板块失败: {str(e)[:120]}")
                continue
            if not result:
                continue
            if result["marked"]:
                marked.append(result)
            else:
                qualified.append(result)

    qualified.sort(key=lambda x: x["m3"], reverse=True)
    marked.sort(key=lambda x: x["m3"], reverse=True)
    qualified = qualified[:30]
    print(f"[4] 通过筛选: {len(qualified)} 个 | ✖资金背离: {len(marked)} 个")

    report = build_report(all_blocks, filtered, qualified, marked,
                          flow_label, flow_dates)
    with open(OUTPUT, "w", encoding="utf-8") as f:
        f.write(report)

    elapsed = time.time() - t0
    print(f"[5] 完成! 用时: {elapsed:.1f}秒")
    print(f"    输出: {OUTPUT}")

    if args.no_push:
        print("⏭️ --no-push：跳过飞书推送")
        return 0

    # 飞书推送：交互式卡片 + 三级降级机制（与原实现一致）
    push_success = False
    push_error = ""

    try:
        import sys as _sys
        _sys.path.insert(0, os.environ.get("CASE_WORKSPACE") or "/Coze/Drive/蓁宝/所有对话/主对话")
        from feishu_card_utils import build_sector_screening_card
        from feishu_push import push_card_to_feishu

        sectors_data = [{
            "name": b["name"],
            "change_pct": b["g5"],
            "hot_score": f"{b['m3']:.1f}亿",
            "stocks_count": b.get("type", ""),
        } for b in qualified[:20]]

        filters_info = {
            "筛选条件": "收盘价>MA40 & MA40向上 & MA80向上 & %s>0 & 近5日涨幅>2%%" % flow_label,
            "筛选范围": f"概念+行业共{len(all_blocks)}个板块",
            "资金流口径": f"{flow_label}（{'、'.join(flow_dates) if flow_dates else '—'}）",
        }
        card = build_sector_screening_card(
            TODAY, sectors_data, total_count=len(qualified), filters_info=filters_info)
        push_success = push_card_to_feishu(card_dict=card)
        if push_success:
            print("✅ 板块筛选卡片推送成功")
        else:
            push_error = "卡片推送返回失败"
    except Exception as e:                                       # noqa: BLE001
        push_error = f"卡片推送异常: {e}"
        print(f"⚠️ {push_error}")
        import traceback
        traceback.print_exc()

    if not push_success:
        try:
            import sys as _sys2
            _sys2.path.insert(0, os.environ.get("CASE_WORKSPACE") or "/Coze/Drive/蓁宝/所有对话/主对话")
            from feishu_push import push_to_feishu
            push_success = push_to_feishu(text=report)
            if push_success:
                print("⚠️ 已降级为纯文本推送")
        except Exception as e:                                   # noqa: BLE001
            print(f"❌ 纯文本推送也失败: {e}")

    if not push_success:
        try:
            import sys as _sys3
            _sys3.path.insert(0, os.environ.get("CASE_WORKSPACE") or "/Coze/Drive/蓁宝/所有对话/主对话")
            from feishu_push import push_to_feishu
            err_msg = f"[主人](at://owner) ⚠️ 板块筛选日报推送失败\n错误: {push_error or '未知原因'}\n本地文件: {OUTPUT}"
            push_to_feishu(text=err_msg)
            print("❌ 已发送失败通知")
        except Exception as e2:                                  # noqa: BLE001
            print(f"❌❌ 连失败通知都发不出去: {e2}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
