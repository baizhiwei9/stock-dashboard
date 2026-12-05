# -*- coding: utf-8 -*-
"""us_treasury_weekly 的框架适配（自动生成，可直接改）

由 case/_tools/make_pipeline.py 按入口参数生成：
  · 原入口一体式（没有发送开关）：取数阶段一次跑完取数+出报告+自带发送，emit 之后只做产物复盘
  · 指标用 case/_lib/extract.py 扫 out/*.json 自动抽取，需要更细就改下面的 emit()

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

CMD_FETCH = 'python3 -u run_treasury_weekly.py'
CMD_SEND = ''
SEC = 'CN.BOND'
TIMEOUT = 1800

# 指标名中文化（2026-12-05 用户要求「每一个字段都是中文」）：
# auto_extract 的 name 默认是英文 key 路径，看板表格直接照抄，主看板上一片英文。
# 这里把指标名与常用字段名映射成中文，key 保持不变（key 是唯一标识，不能动）。
CN_NAMES = {
    "US_Net_Liquidity": "美国净流动性（美联储总资产−TGA−隔夜逆回购）",
    "SOFR_IORB": "SOFR−IORB 利差（美元资金价格）",
    "MOVE": "MOVE 美债波动率指数",
    "ACM_TermPremium_10Y": "ACM 10 年期期限溢价",
    "ECB_BS": "欧洲央行总资产",
    "BOJ_BS": "日本央行总资产",
    "Global_Liq": "全球流动性合计（美国净流动性＋欧央行＋日央行＋欧日M2）",
    "WALCL": "美联储总资产",
    "WTREGEN": "财政部一般账户（TGA）",
    "RRPONTSYD": "隔夜逆回购（RRP）",
    "SOFR": "SOFR 隔夜利率",
    "IORB": "准备金余额利率（IORB）",
    "FEDFUNDS": "联邦基金利率",
    "DGS2": "2 年期美债收益率",
    "DGS10": "10 年期美债收益率",
    "ECBASSETSW": "欧洲央行总资产",
    "JPNASSETS": "日本央行总资产",
}
CN_FIELDS = {
    "date": "数据日", "value": "数值", "unit": "单位", "obs_n": "观测数",
    "wow_pct": "周环比%", "wow_bp": "周环比bp", "wow_pts": "月环比pp",
    "wma20": "20 周均线", "wma20_bp": "20 周均线bp", "signal": "信号",
    "level": "级别", "label": "标签", "why": "原因", "note": "备注",
    "stage": "流动阶段", "alerts": "预警", "gaps": "数据缺口",
    "generated_at": "生成时间", "source": "数据来源", "latest_found": "最新可得值",
    "metrics": "指标", "fred": "美联储数据", "move": "美债波动率",
    "ecb_bs": "欧洲央行资产负债表", "boj_bs": "日本央行资产负债表",
    "ecb_m2": "欧洲央行M2", "boj_m2": "日本央行M2", "acm": "ACM期限溢价",
    "acmtp10": "ACM 10年期期限溢价", "pboc_gap": "人民银行数据缺口",
    "treasury_liquidity_front": "流动性速览", "liquidity_metrics": "流动性指标",
}


def _cn_name(path: str) -> str:
    """把指标 key 路径转成中文名：逐段映射，去掉任务 key 与容器层。

    例：us_treasury_weekly.treasury_liquidity_front.metrics.metrics.US_Net_Liquidity
        -> 流动性速览·美国净流动性（美联储总资产−TGA−隔夜逆回购）
    容器层（metrics）与相邻重复段跳过；映射不到的生字段保留原文，不编造译名。
    """
    parts = [p for p in str(path or "").split(".") if p]
    if parts and parts[0] == "us_treasury_weekly":
        parts = parts[1:]
    cn = []
    for p in parts:
        if p == "metrics":          # 容器层，不进展示名
            continue
        seg = CN_NAMES.get(p) or CN_FIELDS.get(p) or p
        if cn and cn[-1] == seg:    # metrics.metrics 这类相邻重复
            continue
        cn.append(seg)
    return "·".join(cn) if cn else str(path or "")


def fetch(ctx):
    ctx.sh(CMD_FETCH, timeout=TIMEOUT, check=False)


def emit(ctx):
    from extract import auto_extract
    points = auto_extract(ctx, sec=SEC)
    if not points:
        ctx.warn("没有抽到可展示的指标", [
            "out/ 下没有可解析的 json 产物",
            "任务还在跑的话，面板这一格会是空的"], "warn")
    # 落库前把 name 换成中文（key 不动），主看板/卡片不再显示英文 key
    for p in points:
        if isinstance(p, dict):
            p["name"] = _cn_name(p.get("name") or p.get("key") or "")
    return points


def dispatch(ctx):
    ctx.log("这个任务的发送内嵌在取数阶段（原入口无 --no-push 开关），dispatch 不重复发送")
