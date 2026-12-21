# -*- coding: utf-8 -*-
"""分图排序与分图规则的唯一实现（供 select_stocks / universe_chain / gen_chart / gate_table 共用）

买点等级：三买5 > 二买4 > 一买3 > 突破中枢2 > 中枢内部1 > 其他0
出图顺序：按买点等级降序；每图最多 max_stocks_per_chart（默认 6＝2 列 × 3 行）只，超出按“第k张共n张”拆分。
单子图的画布尺寸有下限（gen_chart：5.6×4.8 英寸），整图尺寸＝子图尺寸×排数＋对照表＋抬头脚注，随子图数增长，不设上限。
"""
import json
import math
import os

BUY_NAME = {"B1": "一买", "B2": "二买", "B3": "三买"}
DEFAULT_CAP = 6   # 每图 2 列 × 3 行；列数越少→整图越窄→缩放到屏幕后每个子图里的字越大
ORDER_RULE = ("出图顺序：按个股买点等级降序——三买 > 二买 > 一买 > 突破中枢 > 中枢内部 > 其他；"
              "每图最多 %d 只个股子图（2 列 × 3 行，单子图不小于 5.6×4.8 英寸、字号按子图尺寸配），"
              "超出按“第k张共n张”拆分；每图底部均带全市场收敛对照表。" % DEFAULT_CAP)


def bp_rank(s):
    """个股买点等级（用于分图排序，有买点者靠前）"""
    ch = s.get("chan") or {}
    lb = str(ch.get("最近买点") or "")
    st = str(ch.get("状态") or ch.get("位置") or "")
    if "三买" in lb:
        return 5
    if "二买" in lb:
        return 4
    if "一买" in lb:
        return 3
    if st == "突破中枢":
        return 2
    if st == "中枢内部":
        return 1
    return 0


RANK_NAME = {5: "三买", 4: "二买", 3: "一买", 2: "突破中枢", 1: "中枢内部", 0: "其他"}


def plan(directions, cap=DEFAULT_CAP):
    """生成分图计划：按买点等级降序排列 + 每图最多 cap 只切分"""
    items = []
    for d in directions:
        for s in d.get("stocks", []):
            items.append({"direction": d["direction"], "code": s["code"], "name": s["name"],
                          "rank": bp_rank(s)})
    items.sort(key=lambda x: -x["rank"])  # 稳定排序，同级保持原顺序
    chunks = [items[i:i + cap] for i in range(0, len(items), cap)] or [[]]
    return {"cap": cap,
            "rule": ORDER_RULE,
            "order": items,
            "n_images": len(chunks),
            "per_image": [len(c) for c in chunks],
            "images": [[{"direction": x["direction"], "code": x["code"], "name": x["name"],
                         "rank": x["rank"]} for x in c] for c in chunks]}


def write_plan(task_dir, directions, cap=DEFAULT_CAP):
    """生成分图计划并落盘 data/chart_plan.json（唯一落盘入口）

    必须在 directions 定稿之后调用（select_stocks 末尾）；下游 gen_chart / gate_table 只读本文件，
    不得在选股前用上一轮名单抢先写入，否则分图计划只数与排序会和最终名单失配。
    """
    p = plan(directions, cap)
    os.makedirs(os.path.join(task_dir, "data"), exist_ok=True)
    with open(os.path.join(task_dir, "data", "chart_plan.json"), "w", encoding="utf-8") as fh:
        json.dump(p, fh, ensure_ascii=False, indent=1)
    return p


def n_images(n_stocks, cap=DEFAULT_CAP):
    return max(1, math.ceil(n_stocks / cap)) if cap else 1
