import os
getenv = os.environ.get
# -*- coding: utf-8 -*-
"""缠论 × 大六壬 · 周度方向合并飞书卡片（单聊私发）。

结构（按用户口径）：
  上半部分 = 缠论（均线版）· 五大宽基下周方向，只保留两个层级
             （日线级别 = 日线纯口径 DP；多级别联立 = 日线+60 分 T4），取值仅 看多/看空/震荡
  下半部分 = 大六壬 · 中证500 ｜ 科创50 两栏（逐日 + 周度多数）
颜色语义：红涨绿跌（A 股惯例，与合并 HTML 报告一致）；震荡/不确定用中性粗体。
对齐：方向表与命中率表均按"每行一个 column_set、各行列宽权重一致"渲染，保证列对齐。
若飞书不接受 column_set 结构，自动回退为单栏 markdown 卡片。

数据来源：weekly_merged/out/weekly_stats.json（缠论）+ liuren_weekly/out/六壬周频预测_*.md（六壬）。
用法：python3 push_merged.py            # 干跑，打印卡片文本
      python3 push_merged.py --push     # 单聊私发
      python3 push_merged.py --push --push-group
"""
import argparse, glob, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "out")
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
LIUREN_DIR = os.path.join(ROOT, "liuren_weekly", "out")
LIUREN_SCRIPTS = os.path.join(ROOT, "liuren_weekly", "scripts")
CFG_DIR = os.path.join(ROOT, "skills", "user", "momentum-risk-control")
for _p in (HERE, LIUREN_SCRIPTS, CFG_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import make_merged_report as MMR  # 复用六壬 md 解析（与 HTML 报告同一口径）

# 缠论覆盖五大宽基；六壬仍为原两指数
CHAN_CODES = ["sh000016", "sh000300", "sh000905", "sh000852", "sh000688"]
LIUREN_CODES = ["sh000905", "sh000688"]
LEVELS = ["日线级别", "多级别联立"]

# 列宽权重（同一张表的每一行必须完全一致，才能保证纵向对齐）
W_DIR = [3, 4, 4, 5]          # 指数 / 收盘 / 日线级别 / 多级别联立
W_HIT = [3, 4, 5]             # 指数 / 日线级别（看多·看空） / 多级别联立（看多·看空）


def sgn(sig):
    if "跌" in str(sig):
        return "跌"
    if "涨" in str(sig):
        return "涨"
    return "不确定"


def mark(direction):
    """飞书 lark_md 着色：红涨绿跌（A 股惯例，与合并 HTML 报告同一语义）。"""
    if direction in ("涨", "看多", "偏多", "多"):
        return f"<font color='red'>**{direction}**</font>"
    if direction in ("跌", "看空", "偏空", "空"):
        return f"<font color='green'>**{direction}**</font>"
    return f"**{direction}**"


def _cell(content, weight):
    return {"tag": "column", "width": "weighted", "weight": weight,
            "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": content}}]}


def _row(cells, weights):
    return {"tag": "column_set", "flex_mode": "none",
            "columns": [_cell(c, w) for c, w in zip(cells, weights)]}


def _hit_txt(e):
    """命中率单元格：x/y · z%。"""
    if not e or not e.get("样本数"):
        return "无样本"
    return f"{e['命中']}/{e['样本数']} · {e['胜率']*100:.1f}%"


def liuren_weekly(L, nm):
    days = [d for d in L["daily"] if d["idx"] == nm]
    up = sum(1 for d in days if sgn(d["sig"]) == "涨")
    dn = sum(1 for d in days if sgn(d["sig"]) == "跌")
    flat = len(days) - up - dn
    wk_dir = "涨" if up > dn else ("跌" if dn > up else "不确定")
    return days, up, dn, flat, wk_dir


def build(S, L, friday):
    """返回 (elements, flat_markdown)。"""
    names = {c: S[c]["指数"] for c in CHAN_CODES}
    liu_names = {c: S[c]["指数"] for c in LIUREN_CODES}
    NW = S[CHAN_CODES[0]]["最新决策日"]["下周窗口"]

    els, flat_parts = [], []

    # ---------------- 头部 ----------------
    head = (f"决策日 **{friday}（周五收盘）** → 预判周 **{NW}**\n"
            "颜色：<font color='red'>红 = 看多 / 涨</font>　"
            "<font color='green'>绿 = 看空 / 跌</font>　粗体黑 = 震荡 / 不确定")
    els.append({"tag": "div", "text": {"tag": "lark_md", "content": head}})
    flat_parts.append(head)
    els.append({"tag": "hr"})

    # ---------------- 一、缠论方向表（五大宽基 × 两层级） ----------------
    chan_intro = ("**一、缠论（均线版）· 五大宽基 下周方向**\n"
                  "日线级别 = 日线纯口径（DP）；多级别联立 = 日线定趋势 + 60 分定结构（T4）。"
                  "两级互相抵消时输出「震荡」＝不判断。")
    els.append({"tag": "div", "text": {"tag": "lark_md", "content": chan_intro}})
    flat_parts.append(chan_intro)

    els.append(_row(["**指数**", "**收盘**", "**日线级别**", "**多级别联立**"], W_DIR))
    flat_dir = ["指数｜收盘｜日线级别｜多级别联立"]
    for c in CHAN_CODES:
        m = S[c]["最新决策日"]
        d = m["对外方向"]
        els.append(_row([f"**{names[c]}**", f"{m['收盘']:.2f}",
                         mark(d["日线级别"]), mark(d["多级别联立"])], W_DIR))
        flat_dir.append(f"{names[c]}｜{m['收盘']:.2f}｜{d['日线级别']}｜{d['多级别联立']}")
    flat_parts.append("\n".join(flat_dir))

    # ---------------- 命中率表 ----------------
    hit_intro = ("**历史命中率（周五口径 · T+5）**　单元格 = 命中/样本 · 胜率；"
                 "日线窗口 228 个周五，60 分窗口 69 个周五")
    els.append({"tag": "div", "text": {"tag": "lark_md", "content": hit_intro}})
    flat_parts.append(hit_intro)
    els.append(_row(["**指数**", "**日线级别 看多 / 看空**", "**多级别联立 看多 / 看空**"], W_HIT))
    flat_hit = ["指数｜日线级别(看多｜看空)｜多级别联立(看多｜看空)"]
    for c in CHAN_CODES:
        h = S[c]["最新决策日"]["对外命中率"]
        els.append(_row([f"**{names[c]}**",
                         f"{_hit_txt(h['日线级别']['看多'])}　|　{_hit_txt(h['日线级别']['看空'])}",
                         f"{_hit_txt(h['多级别联立']['看多'])}　|　{_hit_txt(h['多级别联立']['看空'])}"],
                        W_HIT))
        flat_hit.append(f"{names[c]}｜{_hit_txt(h['日线级别']['看多'])} | {_hit_txt(h['日线级别']['看空'])}"
                        f"｜{_hit_txt(h['多级别联立']['看多'])} | {_hit_txt(h['多级别联立']['看空'])}")
    flat_parts.append("\n".join(flat_hit))
    els.append({"tag": "hr"})

    # ---------------- 二、六壬两栏 ----------------
    liu_intro = (f"**二、大六壬 · 中证500 / 科创50 下周方向**\n"
                 f"起课日 {friday} 15:00 申时；逐日预测 {NW}，按逐日多数取周度方向。")
    els.append({"tag": "div", "text": {"tag": "lark_md", "content": liu_intro}})
    flat_parts.append(liu_intro)

    cols, flat_liuren = [], []
    for c in LIUREN_CODES:
        nm = liu_names[c]
        days, up, dn, flat, wk_dir = liuren_weekly(L, nm)
        lines = [f"**{nm}**　下周 **{mark(wk_dir)}**",
                 f"逐日：涨 {up} / 跌 {dn} / 不确定 {flat}"]
        for d in days:
            lines.append(f"{d['date'][5:]} {d['wk']}　{mark(sgn(d['sig']))}（{d['score']}）")
        cols.append({"tag": "column", "width": "weighted", "weight": 1,
                     "elements": [{"tag": "div", "text": {"tag": "lark_md",
                                                          "content": "\n".join(lines)}}]})
        flat_liuren.append("\n".join(lines))
    els.append({"tag": "column_set", "flex_mode": "none", "columns": cols})
    els.append({"tag": "hr"})

    # ---------------- 尾部：复盘 + 声明 ----------------
    tot = L.get("week_tot")
    rv_dates = sorted(r["date"] for r in L.get("review", []))
    rv = f"{rv_dates[0][5:]} ~ {rv_dates[-1][5:]}" if rv_dates else "—"
    review = (f"六壬上周复盘（{rv}）：对 <font color='red'>**{tot[0]}**</font> / "
              f"错 <font color='green'>**{tot[1]}**</font>（{tot[2]}%）") if tot else "六壬上周复盘：—"
    tail = (f"{review}\n"
            "_缠论与六壬历史命中率均无统计显著性，属待验证假设；仅供研究，非交易依据。_")
    els.append({"tag": "div", "text": {"tag": "lark_md", "content": tail}})
    flat_parts.append(tail)

    flat = "\n\n".join(flat_parts) + "\n\n" + "\n\n".join(flat_liuren)
    return els, flat


def _post(title, elements, fc, tok):
    import requests
    import push_feishu as PF
    body = {"receive_id": fc.OPEN_ID, "msg_type": "interactive",
            "content": json.dumps({
                "config": {"wide_screen_mode": True},
                "header": {"template": "turquoise",
                           "title": {"tag": "plain_text", "content": title}},
                "elements": elements}, ensure_ascii=False)}
    r = requests.post(PF.MSG_URL, params={"receive_id_type": "open_id"},
                      headers={"Authorization": f"Bearer {tok}",
                               "Content-Type": "application/json"},
                      json=body, timeout=30)
    return r.json()


def push(title, els, flat):
    try:
        import feishu_config as fc  # 任务目录内通常无此模块
    except ImportError:
        from types import SimpleNamespace as _NS
        fc = _NS(APP_ID=os.environ.get("FEISHU_APP_ID", ""),
                 APP_SECRET=os.environ.get("FEISHU_APP_SECRET", ""),
                 WEBHOOK_URL=os.environ.get("FEISHU_WEBHOOK", ""))
    import push_feishu as PF
    tok = PF._tenant_token(fc.APP_ID, fc.APP_SECRET)
    d = _post(title, els, fc, tok)
    if d.get("code") != 0:
        print(f"[回退] 多栏卡片被拒（code={d.get('code')} {d.get('msg')}），改用单栏卡片")
        d = _post(title, [{"tag": "div", "text": {"tag": "lark_md", "content": flat}}], fc, tok)
    if d.get("code") != 0:
        raise RuntimeError(f"飞书私聊推送失败: {d.get('code')} {d.get('msg')}")
    print("飞书私聊已推送 message_id =", d["data"]["message_id"])
    return d["data"]["message_id"]


def push_group(title, els, flat):
    import requests
    try:
        import feishu_config as fc  # 任务目录内通常无此模块
    except ImportError:
        from types import SimpleNamespace as _NS
        fc = _NS(APP_ID=os.environ.get("FEISHU_APP_ID", ""),
                 APP_SECRET=os.environ.get("FEISHU_APP_SECRET", ""),
                 WEBHOOK_URL=os.environ.get("FEISHU_WEBHOOK", ""))
    card = {"config": {"wide_screen_mode": True},
            "header": {"template": "turquoise",
                       "title": {"tag": "plain_text", "content": title}},
            "elements": els}
    r = _app_post( json={"msg_type": "interactive", "card": card},
                      headers={"Content-Type": "application/json"}, timeout=30)
    d = r.json()
    if d.get("code") not in (0, None) and d.get("StatusCode") not in (0, None):
        print(f"[回退] 群多栏卡片被拒（{d.get('msg') or d.get('StatusMessage')}），改用单栏卡片")
        r = _app_post(
                          json={"msg_type": "interactive",
                                "card": {"config": {"wide_screen_mode": True},
                                         "header": card["header"],
                                         "elements": [{"tag": "div", "text": {"tag": "lark_md",
                                                                               "content": flat}}]}},
                          headers={"Content-Type": "application/json"}, timeout=30)
        d = r.json()
        if d.get("code") not in (0, None) and d.get("StatusCode") not in (0, None):
            raise RuntimeError(f"飞书群推送失败: {d.get('msg') or d.get('StatusMessage')}")
    print("飞书群已推送")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--push", action="store_true", help="单聊私发交互式卡片")
    ap.add_argument("--push-group", action="store_true", help="同时推送到群机器人")
    ap.add_argument("--md", default=None, help="指定六壬 md（默认按最新周五匹配）")
    args = ap.parse_args(argv)

    with open(os.path.join(OUT, "weekly_stats.json"), encoding="utf-8") as f:
        S = json.load(f)
    friday = next(iter(S.values()))["最新决策日"]["日期"]

    md_path = args.md or os.path.join(LIUREN_DIR, f"六壬周频预测_中证500_科创50_{friday}.md")
    if not os.path.exists(md_path):
        cand = sorted(glob.glob(os.path.join(LIUREN_DIR, "六壬周频预测_中证500_科创50_*.md")))
        if not cand:
            print("找不到六壬预测 md，无法生成合并卡片")
            return 2
        md_path = cand[-1]
        print(f"[提示] 未找到 {friday} 的六壬 md，改用最新一份：{os.path.basename(md_path)}")

    L = MMR.parse_liuren(md_path)
    els, flat = build(S, L, friday)
    title = f"缠论×六壬·五大宽基下周方向 | {friday} | 来自 DoMate"

    if not (args.push or args.push_group):
        print("=" * 62)
        print(title)
        print("=" * 62)
        print(flat)
        print("=" * 62)
        print("（干跑：未推送。加 --push 单聊私发，--push-group 同时群发）")
        return 0

    if args.push:
        push(title, els, flat)
    if args.push_group:
        push_group(title, els, flat)
    return 0

def _app_post(*_a, **_kw):
    """webhook 直发改走自建应用（2026-12-26 用户口径：webhook 关停，统一 app，能带图）。
    兼容三种入参：卡片 payload（含 card）、纯文本 payload、裸卡片；保留
    .status_code / .text / .json() 形态，调用方判断逻辑不用改。"""
    import json as _json
    payload = _kw.get("json") or (_a[0] if _a else None)
    ok = False
    try:
        from data_hub.notify import legacy_send
        text = ""
        if isinstance(payload, dict) and "card" not in payload:
            msg_type = payload.get("msg_type")
            content = payload.get("content")
            if msg_type == "text" or isinstance(content, str):
                try:
                    text = _json.loads(content).get("text", "") if isinstance(content, str) else str(content)
                except Exception:                              # noqa: BLE001
                    text = str(content or "")
        if text:
            ok, _res = legacy_send.send_text(text)
        else:
            ok, _res = legacy_send.send_card(payload)
    except Exception as exc:                                   # noqa: BLE001
        print("[_app_post] 发送失败：%s" % str(exc)[:160])

    class _R:
        status_code = 200 if ok else 500
        text = "app:%s" % ("ok" if ok else "fail")

        @staticmethod
        def json():
            return {"code": 0 if ok else -1, "msg": "app"}
    return _R()


if __name__ == "__main__":
    raise SystemExit(main())
