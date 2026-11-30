# -*- coding: utf-8 -*-
"""feishu_push —— case 任务侧统一的飞书投递入口（2026-11-30）

背景
────
各任务目录历史上各带一份 ``feishu_push.py``，接口互不相同（有的只有
``send_report``，有的只有 webhook 文本）。迁仓/换机后 ``case/_lib`` 里没有同名
文件，``from feishu_push import push_card_to_feishu`` 在 import 阶段就失败——
dashboard 侧第一批 11 个任务是这么挂的。

这里在 ``case/_lib`` 放一份统一实现，接口覆盖各任务实际用到的调用：
    push_card_to_feishu(card_dict=..., chat_id=None)
    push_to_feishu(text=..., chat_id=None)
    markdown_to_card(md, title=None)
    _extract_title_from_content(content)
    send_report(img_path, header, markdown)     # 图文：先图后文

凭据统一走 ``feishu_creds``（secrets.json，仓外）。**没有凭据时不抛异常、不发
消息，打印一行说明并返回 False** —— 取数与落库不该因为「没配推送」整体失败。
"""
from __future__ import annotations

import os
import sys

import requests

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:
    import feishu_creds as _fc
except Exception:                                            # noqa: BLE001
    _fc = None

_TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
_MSG_URL = "https://open.feishu.cn/open-apis/im/v1/messages"
_IMAGE_URL = "https://open.feishu.cn/open-apis/im/v1/images"


def _creds():
    if _fc is None:
        return "", "", "", ""
    return (_fc.APP_ID or "", _fc.APP_SECRET or "",
            _fc.WEBHOOK_URL or "", _fc.CHAT_ID or "")


def _noop(reason: str) -> bool:
    print("[feishu_push] 跳过推送（%s），按 no-op 处理" % reason, flush=True)
    return False


def _tenant_token(app_id: str, app_secret: str) -> str:
    r = requests.post(_TOKEN_URL, json={"app_id": app_id, "app_secret": app_secret},
                      timeout=30)
    d = r.json()
    if d.get("code") != 0:
        raise RuntimeError("飞书 token 获取失败: %s" % d.get("msg"))
    return d["tenant_access_token"]


def _send_app(token: str, chat_id: str, msg_type: str, content: dict) -> bool:
    import json as _json
    r = requests.post(
        _MSG_URL + "?receive_id_type=chat_id",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        json={"receive_id": chat_id, "msg_type": msg_type,
              "content": _json.dumps(content, ensure_ascii=False)},
        timeout=30,
    )
    d = r.json()
    if d.get("code") not in (0, None):
        raise RuntimeError("飞书消息发送失败: %s" % d.get("msg"))
    return True


def _send_webhook(webhook: str, payload: dict) -> bool:
    r = requests.post(webhook, json=payload,
                      headers={"Content-Type": "application/json"}, timeout=30)
    d = r.json()
    if d.get("code") not in (0, None) and d.get("StatusCode") not in (0, None):
        raise RuntimeError("飞书 webhook 推送失败: %s" % (d.get("msg") or d.get("StatusMessage")))
    return True


def _resolve_target(chat_id=None):
    """返回 (模式, 目标, 凭据)。模式 = 'app' / 'webhook' / ''。"""
    app_id, app_secret, webhook, default_chat = _creds()
    chat = (chat_id or default_chat or "").strip()
    if app_id and app_secret and chat:
        return "app", chat, (app_id, app_secret)
    if webhook:
        return "webhook", webhook, None
    return "", "", None


def markdown_to_card(md: str, title=None) -> dict:
    """Markdown → 飞书 interactive 卡片 dict。"""
    head = title or _extract_title_from_content(md) or "报告"
    return {
        "config": {"wide_screen_mode": True},
        "header": {"template": "blue",
                   "title": {"tag": "plain_text", "content": str(head)[:100]}},
        "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": md}}],
    }


def _extract_title_from_content(content: str) -> str:
    for line in (content or "").splitlines():
        s = line.strip().lstrip("#").strip()
        if s:
            return s[:100]
    return ""


def push_card_to_feishu(card_dict: dict, chat_id=None) -> bool:
    """发交互式卡片。card_dict 既可以是整卡，也可以是 {"card": {...}} 包装。

    2026-11-30：**投递失败不抛异常**，只打印并返回 False。取数与落库不该因为
    「飞书凭据失效/群 ID 不对/接口报 invalid param」整体失败 —— 之前
    circulation_daily 就是被这一行 RuntimeError 中断在 fetch 阶段。
    """
    if not isinstance(card_dict, dict):
        return _noop("card_dict 不是 dict")
    card = card_dict.get("card") if "card" in card_dict else card_dict
    try:
        mode, target, cred = _resolve_target(chat_id)
        if mode == "app":
            tk = _tenant_token(*cred)
            return _send_app(tk, target, "interactive", card)
        if mode == "webhook":
            return _send_webhook(target, {"msg_type": "interactive", "card": card})
        return _noop("未配置飞书凭据（app_id/app_secret/chat_id 或 webhook）")
    except Exception as e:                                   # noqa: BLE001
        print("[feishu_push] 卡片推送失败，已忽略：%s" % str(e)[:160], flush=True)
        return False


def push_to_feishu(text: str, chat_id=None) -> bool:
    """发纯文本消息（失败不抛异常，只返回 False）。"""
    if not (text or "").strip():
        return _noop("文本为空")
    try:
        mode, target, cred = _resolve_target(chat_id)
        if mode == "app":
            tk = _tenant_token(*cred)
            return _send_app(tk, target, "text", {"text": text})
        if mode == "webhook":
            return _send_webhook(target, {"msg_type": "text", "content": {"text": text}})
        return _noop("未配置飞书凭据（app_id/app_secret/chat_id 或 webhook）")
    except Exception as e:                                   # noqa: BLE001
        print("[feishu_push] 文本推送失败，已忽略：%s" % str(e)[:160], flush=True)
        return False


def upload_image(token: str, img_path: str) -> str:
    with open(img_path, "rb") as f:
        r = requests.post(
            _IMAGE_URL,
            headers={"Authorization": "Bearer " + token},
            files={"image": (os.path.basename(img_path), f, "image/png")},
            data={"image_type": "message"}, timeout=60,
        )
    d = r.json()
    if d.get("code") != 0:
        raise RuntimeError("图片上传失败: %s" % d.get("msg"))
    return d["data"]["image_key"]


def _chunk_markdown(markdown: str, limit: int = 3500):
    paras = [p for p in (markdown or "").split("\n\n") if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        if len(cur) + len(p) + 2 > limit and cur:
            chunks.append(cur)
            cur = p
        else:
            cur = (cur + "\n\n" + p) if cur else p
    if cur:
        chunks.append(cur)
    return chunks or [""]


def send_report(img_path: str, header: str, markdown: str) -> bool:
    """图文投递：先发图片卡，再发文字卡（长文按段拆，每条都带消息头）。"""
    mode, target, cred = _resolve_target()
    if mode == "":
        return _noop("未配置飞书凭据（app_id/app_secret/chat_id 或 webhook）")
    if mode == "webhook":
        # webhook 模式发不了图片，退化成纯文本卡
        for seg in _chunk_markdown(markdown):
            push_to_feishu(header + "\n\n" + seg)
        return True
    tk = _tenant_token(*cred)
    key = upload_image(tk, img_path)
    _send_app(tk, target, "interactive", {
        "config": {"wide_screen_mode": True},
        "header": {"template": "blue",
                   "title": {"tag": "plain_text", "content": str(header)[:100]}},
        "elements": [{"tag": "img", "img_key": key,
                      "alt": {"tag": "plain_text", "content": str(header)[:50]}}],
    })
    for seg in _chunk_markdown(markdown):
        _send_app(tk, target, "interactive", markdown_to_card(seg, header))
    return True

# ──────────────────────────────────────────────────────────────────────
# 2026-12-01：补齐两个被多个任务调用、但共享模块里没有的入口
#   push_image_to_feishu        —— 单图投递（cycle_monitor / oil_monitor /
#                                  circulation_daily 都在用）
#   push_report_full_to_feishu  —— 整份 md 报告全文投递，表格先转成文本行
#                                  （避免 lark_md 把 |管道符| 表格渲染成乱码）
# 两个入口都遵守本模块既有约定：**投递失败不抛异常**，只打印并返回 False，
# 取数/落库不因推送失败整体失败。
# ──────────────────────────────────────────────────────────────────────
def _md_tables_to_text(md: str) -> str:
    """把 markdown 表格块转成「a ｜ b ｜ c」文本行，其余原样保留。"""
    out, buf = [], []

    def flush():
        if not buf:
            return
        rows = [r for r in buf if not set(r.replace("|", "").strip()) <= {"-", ":", " "}]
        for r in rows:
            cells = [c.strip() for c in r.strip().strip("|").split("|")]
            out.append(" ｜ ".join(c for c in cells if c))
        buf.clear()

    for line in (md or "").splitlines():
        if line.strip().startswith("|"):
            buf.append(line)
        else:
            flush()
            out.append(line)
    flush()
    return "\n".join(out)


def push_image_to_feishu(img_path: str, chat_id=None) -> bool:
    """发单张图片卡片。失败不抛异常，返回 False。"""
    if not img_path or not os.path.exists(str(img_path)):
        return _noop("图片不存在：%s" % img_path)
    try:
        mode, target, cred = _resolve_target(chat_id)
        if mode == "":
            return _noop("未配置飞书凭据（app_id/app_secret/chat_id 或 webhook）")
        if mode == "webhook":
            return _noop("webhook 模式不支持发图")
        tk = _tenant_token(*cred)
        key = upload_image(tk, str(img_path))
        return _send_app(tk, target, "interactive", {
            "config": {"wide_screen_mode": True},
            "elements": [{"tag": "img", "img_key": key,
                          "alt": {"tag": "plain_text",
                                  "content": os.path.basename(str(img_path))[:50]}}],
        })
    except Exception as e:                                   # noqa: BLE001
        print("[feishu_push] 图片推送失败，已忽略：%s" % str(e)[:160], flush=True)
        return False


def push_report_full_to_feishu(report_path: str, chat_id=None) -> bool:
    """整份 md 报告全文投递（表格转文本行，长文按段拆，每段都带标题卡头）。"""
    if not report_path or not os.path.exists(str(report_path)):
        return _noop("报告不存在：%s" % report_path)
    try:
        with open(str(report_path), encoding="utf-8") as f:
            md = f.read()
        if not md.strip():
            return _noop("报告为空：%s" % report_path)
        txt = _md_tables_to_text(md)
        header = _extract_title_from_content(md) or os.path.basename(str(report_path))
        mode, target, cred = _resolve_target(chat_id)
        if mode == "":
            return _noop("未配置飞书凭据（app_id/app_secret/chat_id 或 webhook）")
        if mode == "webhook":
            for seg in _chunk_markdown(txt):
                if not push_to_feishu(header + "\n\n" + seg):
                    return False
            return True
        tk = _tenant_token(*cred)
        ok = True
        for i, seg in enumerate(_chunk_markdown(txt)):
            title = header if i == 0 else "%s（续 %d）" % (header, i)
            ok = _send_app(tk, target, "interactive", markdown_to_card(seg, title)) and ok
        return ok
    except Exception as e:                                   # noqa: BLE001
        print("[feishu_push] 全文报告推送失败，已忽略：%s" % str(e)[:160], flush=True)
        return False
