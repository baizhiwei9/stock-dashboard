# -*- coding: utf-8 -*-
"""飞书图文投递：先发汇总图（image_key 卡片），再发文字说明卡片
凭据统一从 config/secrets.json 读取（不复制明文进本工程）
"""
import os
import sys

import requests

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
_LIB = os.path.join(_ROOT, "case", "_lib")
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

import app_secrets  # noqa: E402

TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
IMAGE_UPLOAD_URL = "https://open.feishu.cn/open-apis/im/v1/images"


def _config():
    return (app_secrets.get("feishu.app_id"),
            app_secrets.get("feishu.app_secret"),
            app_secrets.get("feishu.webhook"))


def _tenant_token(app_id, app_secret):
    r = requests.post(TOKEN_URL, json={"app_id": app_id, "app_secret": app_secret}, timeout=30)
    d = r.json()
    if d.get("code") != 0:
        raise RuntimeError(f"飞书token失败: {d.get('msg')}")
    return d["tenant_access_token"]


def upload_image(token, img_path):
    with open(img_path, "rb") as f:
        r = requests.post(IMAGE_UPLOAD_URL,
                          headers={"Authorization": f"Bearer {token}"},
                          files={"image": (os.path.basename(img_path), f, "image/png")},
                          data={"image_type": "message"}, timeout=60)
    d = r.json()
    if d.get("code") != 0:
        raise RuntimeError(f"图片上传失败: {d.get('msg')}")
    return d["data"]["image_key"]


def _send_card(webhook, card):
    r = _app_post( json=card, headers={"Content-Type": "application/json"}, timeout=30)
    d = r.json()
    if d.get("code") != 0 and d.get("StatusCode") != 0:
        raise RuntimeError(f"飞书推送失败: {d.get('msg') or d.get('StatusMessage')}")
    return True


def push_image_card(webhook, token, image_key, title):
    """先发图卡片"""
    card = {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {"template": "blue",
                       "title": {"tag": "plain_text", "content": title}},
            "elements": [
                {"tag": "img", "img_key": image_key,
                 "alt": {"tag": "plain_text", "content": "多空平汇总图"}},
            ],
        },
    }
    return _send_card(webhook, card)


def push_text_card(webhook, token, title, markdown):
    """再发文字说明卡片"""
    card = {
        "msg_type": "interactive",
        "card": {
            "config": {"wide_screen_mode": True},
            "header": {"template": "turquoise",
                       "title": {"tag": "plain_text", "content": title}},
            "elements": [
                {"tag": "div", "text": {"tag": "lark_md", "content": markdown}},
            ],
        },
    }
    return _send_card(webhook, card)


def _chunk_markdown(markdown, limit=3500):
    """长文按段拆分（保留行内完整性），每条消息内容 ≤ limit；
    若 markdown 本身不超过 limit 则整体返回。"""
    paras = [p for p in markdown.split("\n\n") if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        if len(cur) + len(p) + 2 > limit and cur:
            chunks.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        chunks.append(cur)
    return chunks or [""]


def send_report(img_path, header, markdown):
    """完整流程：上传图 -> 先发图卡片 -> 再发文字卡片（长文按段拆多条，每条都带消息头）"""
    app_id, app_secret, webhook = _config()
    tk = _tenant_token(app_id, app_secret)
    key = upload_image(tk, img_path)
    push_image_card(webhook, tk, key, header)
    for seg in _chunk_markdown(markdown):
        push_text_card(webhook, tk, header, seg)
    return True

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
