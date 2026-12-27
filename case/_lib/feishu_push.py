# -*- coding: utf-8 -*-
"""feishu_push —— case 任务侧统一的飞书投递入口。

口径（2026-12 起）：**发送只有一份实现**——``data_hub.notify.feishu``
（lark-cli → 自定义机器人 webhook → 自建应用 tenant_access_token 三路回退），
本模块不再自带 token / URL / requests 调用，只做三件本地的事：

1. 把任务侧的调用习惯（``push_card_to_feishu`` / ``push_to_feishu`` /
   ``send_report`` 等）翻译成 datahub 的调用；
2. 拼装本任务的**配置差异**（目标群 chat_id 覆盖、旧 secrets 字段回退）；
3. 渲染卡片（Markdown → 飞书 interactive 卡片）。

凭据来源：``data_hub.notify`` 配置（NOTIFY_CONFIG / ``~/.config/dumate/notify.json``
/ 仓库 notify.json / 环境变量）优先，缺字段回退 ``feishu_creds``（secrets.json）。

**投递失败不抛异常**：打印一行说明并返回 False —— 取数与落库不该因为「没配推送」
或「群 ID 不对」整体失败。
"""
from __future__ import annotations

import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

try:                                              # 统一通知库（发送实现所在）
    from data_hub import notify as _notify
    from data_hub.notify import feishu as _fs
except Exception:                                 # noqa: BLE001
    _notify = None
    _fs = None

try:                                              # 旧 secrets.json（回退用）
    import feishu_creds as _fc
except Exception:                                 # noqa: BLE001
    _fc = None

try:                                              # 群目标的唯一取值口径（chat_id 不写死）
    import notify_init as _ni
except Exception:                                 # noqa: BLE001
    _ni = None

_KEYS = ("app_id", "app_secret", "webhook_url", "chat_id")

# 2026-12-05 定：期货 / 宏观 类任务统一投「债券宏观」群，不再落 AI股票消息群。
# 群 id 不写死在仓库里：走 notify_init 的具名群口径（secrets 的 feishu.chats.bond_macro，
# 或环境变量 NOTIFY_APP_STOCK_DASHBOARD_FEISHU_CHAT_ID_BOND_MACRO）；没配就回落默认群。
_BOND_MACRO_KEY = "bond_macro"
# 2026-12-26：bond / fiscal 也算宏观类，一同发「债券宏观」群（此前只认 futures/macro，
# 美债周报、财政类任务因此落到默认股票群）。
_BOND_MACRO_SECTIONS = {"futures", "macro", "bond", "fiscal"}


def _task_key() -> str:
    """当前 case 任务名：CASE_TASK 优先，其次从入口脚本路径里认 case/<key>/。"""
    key = (os.environ.get("CASE_TASK") or "").strip()
    if key:
        return key
    import inspect
    for frame in inspect.stack():
        p = (frame.filename or "").replace("\\", "/")
        if "/case/" in p:
            rest = p.split("/case/", 1)[1].split("/")
            if len(rest) > 1 and rest[0] not in ("_lib", "_shared", "_tools", "_template"):
                return rest[0]
    return ""


def _task_section(key: str) -> str:
    p = os.path.join(os.path.dirname(_HERE), key, "task.json")
    try:
        with open(p, encoding="utf-8") as f:
            t = json.load(f)
        return str(t.get("section") or t.get("section_domain") or "").strip()
    except Exception:                             # noqa: BLE001
        return ""


def default_chat() -> str:
    """本任务的默认目标群；不需要改群的返回空串（沿用 datahub 默认）。

    期货 / 宏观任务 → 具名群 ``bond_macro``（「债券宏观」群）。群 id 统一由
    :func:`notify_init.resolve_chat` 从部署配置 / secrets / 环境变量取，仓库里不写死；
    具名群没配时它会回落默认群（宁可发错群也要发），这里打一行提示说明是回落。
    """
    key = _task_key()
    # 任务级改道（2026-12-26 用户口径 B）：env FEISHU_ROUTE=macro|stock|dm 优先，
    # 命中时不再看 section——周报按类别分流（宏观群/股票群/单聊）。
    route = (os.environ.get("FEISHU_ROUTE") or "").strip().lower()
    if route in ("macro", "stock", "dm") and _ni is not None:
        cid, _src = _ni.resolve_chat({"macro": "bond_macro", "stock": "stocks",
                                      "dm": "private"}[route])
        if cid:
            return cid
    if not key or _task_section(key) not in _BOND_MACRO_SECTIONS:
        return ""
    if _ni is None:
        print("[feishu_push] notify_init 不可用，%s 任务沿用默认群" % key, flush=True)
        return ""
    cid, source = _ni.resolve_chat(_BOND_MACRO_KEY)
    if not cid:
        print("[feishu_push] 未配置任何飞书群目标（%s）"
              % _ni.chat_hint(_BOND_MACRO_KEY), flush=True)
        return ""
    named = (source.endswith("_" + _BOND_MACRO_KEY.upper())
             or source == "secrets:feishu.chats." + _BOND_MACRO_KEY)
    if not named:
        print("[feishu_push] %s 任务要发「债券宏观」群，但具名群 %s 没配，"
              "已回落默认群（来源 %s）" % (key, _BOND_MACRO_KEY, source), flush=True)
    return cid


def _noop(reason: str) -> bool:
    print("[feishu_push] 跳过推送（%s），按 no-op 处理" % reason, flush=True)
    return False


def _legacy_creds() -> dict:
    if _fc is None:
        return {}
    return {"app_id": _fc.APP_ID or "", "app_secret": _fc.APP_SECRET or "",
            "webhook_url": _fc.WEBHOOK_URL or "", "chat_id": _fc.CHAT_ID or ""}


def _cfg(chat_id=None) -> dict:
    """datahub 配置 + 本任务差异（chat_id 覆盖、旧 secrets 补空字段）。"""
    try:
        base = dict(_notify.load()) if _notify is not None else {}
    except Exception:                             # noqa: BLE001
        base = {}
    feishu = dict(base.get("feishu") or {})
    target = str(chat_id).strip() if chat_id else default_chat()
    if target:
        feishu["chat_id"] = target
    if not (feishu.get("app_id") or feishu.get("webhook_url") or feishu.get("lark_cli")):
        for k, v in _legacy_creds().items():
            if v and not feishu.get(k):
                feishu[k] = v
    base["feishu"] = feishu
    return base


def _channel_ok(cfg: dict) -> bool:
    """有没有可用通道（与 datahub 发送口径一致）。"""
    if _fs is not None:
        f = cfg.get("feishu") or {}
        cli = _fs.resolve_lark_cli(cfg)
        has_target = bool(f.get("chat_id") or f.get("open_id"))
        return bool(f.get("webhook_url")
                    or (f.get("app_id") and f.get("app_secret") and has_target)
                    or (cli and has_target))
    return False


def ready() -> tuple:
    """推送通道是否就绪：``(ok, 说明)``，供 runner 启动预检。"""
    if _notify is None:
        return (False, "data_hub.notify 不可用：发送实现缺失")
    try:
        return _notify.routing.ready()
    except Exception as exc:                      # noqa: BLE001
        return (False, "读取通知配置失败：%s" % exc)


# ── 渲染（本地职责）────────────────────────────────────────────────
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


# ── 发送（统一实现）────────────────────────────────────────────────
def push_card_to_feishu(card_dict: dict, chat_id=None, app_only: bool = False) -> bool:
    """发交互式卡片。card_dict 既可以是整卡，也可以是 ``{"card": {...}}`` 包装。

    ``app_only=True``：明确只走自建应用（禁用 webhook / lark-cli 回退），
    用于 webhook 通道已关停、统一走应用身份的任务。
    """
    if not isinstance(card_dict, dict):
        return _noop("card_dict 不是 dict")
    card = card_dict.get("card") if "card" in card_dict else card_dict
    cfg = _cfg(chat_id)
    if app_only:
        if _notify is None:
            return _noop("data_hub.notify 不可用：发送实现缺失")
        target = (cfg.get("feishu") or {}).get("chat_id") or None
        try:
            results = _notify.routing.push_card(card, chat_id=target, cfg=cfg,
                                                app_only=True)
            ok = bool(results) and all(r.get("ok") for r in results)
            if not ok:
                detail = "｜".join(str(r.get("msg") or r.get("error") or "") for r in results)
                print("[feishu_push] 应用通道卡片未发出去：%s" % detail[:160], flush=True)
            return ok
        except Exception as e:                               # noqa: BLE001
            print("[feishu_push] 卡片推送失败，已忽略：%s" % str(e)[:160], flush=True)
            return False
    if not _channel_ok(cfg):
        return _noop("未配置飞书通道（app_id/app_secret/chat_id、webhook_url 或 lark-cli）")
    try:
        ok, msg = _fs.send_feishu_card(card, cfg, prefer_app=True)
        if not ok:
            print("[feishu_push] 卡片未发出去：%s" % str(msg)[:160], flush=True)
        return bool(ok)
    except Exception as e:                                   # noqa: BLE001
        print("[feishu_push] 卡片推送失败，已忽略：%s" % str(e)[:160], flush=True)
        return False


def push_to_feishu(text: str, chat_id=None) -> bool:
    """发纯文本消息（失败不抛异常，只返回 False）。

    datahub 的文本接口是「标题 + 正文」，这里按第一个空行拆一次：首段当标题，
    其余当正文，视觉上与直接发整段文本一致。
    """
    if not (text or "").strip():
        return _noop("文本为空")
    cfg = _cfg(chat_id)
    if not _channel_ok(cfg):
        return _noop("未配置飞书通道（app_id/app_secret/chat_id、webhook_url 或 lark-cli）")
    head, _, body = text.partition("\n\n")
    try:
        ok, msg = _fs.send_feishu(head.strip(), body or "", cfg)
        if not ok:
            print("[feishu_push] 文本未发出去：%s" % str(msg)[:160], flush=True)
        return bool(ok)
    except Exception as e:                                   # noqa: BLE001
        print("[feishu_push] 文本推送失败，已忽略：%s" % str(e)[:160], flush=True)
        return False


def upload_image(token: str = "", img_path: str = "") -> str:
    """兼容旧签名（token 已不再需要，内部用应用身份上传）。返回 image_key 或空串。"""
    if _fs is None or not img_path:
        return ""
    try:
        return _fs.upload_image(str(img_path), (_cfg().get("feishu") or {})) or ""
    except Exception as e:                                   # noqa: BLE001
        print("[feishu_push] 图片上传失败：%s" % str(e)[:160], flush=True)
        return ""


class AppPostResponse:
    """兼容 requests.Response 的最小返回形态（.status_code / .text / .json()）。"""

    def __init__(self, ok: bool, msg: str = ""):
        self.ok = bool(ok)
        self._msg = msg or "app"
        self.status_code = 200 if self.ok else 500
        self.text = json.dumps(self.json(), ensure_ascii=False)

    def json(self) -> dict:
        return {"code": 0 if self.ok else -1,
                "msg": "app" if self.ok else self._msg}


def _extract_text_payload(payload) -> str:
    """从历史 webhook payload 中提取纯文本正文；卡片或非法结构返回空串。

    兼容 ``{"msg_type":"text","content":{"text":"正文"}}`` 与
    ``content`` 为 JSON 字符串的两种历史写法。
    """
    if not isinstance(payload, dict) or "card" in payload:
        return ""
    msg_type = payload.get("msg_type")
    content = payload.get("content")
    if isinstance(content, dict):
        text = content.get("text")
        return text if msg_type == "text" and isinstance(text, str) else ""
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
        except Exception:                                     # noqa: BLE001
            parsed = None
        if isinstance(parsed, dict) and isinstance(parsed.get("text"), str):
            return parsed["text"] if msg_type == "text" else ""
        return content if msg_type == "text" else ""
    return ""


def app_post(*_a, **_kw) -> AppPostResponse:
    """自建应用发送 drop-in（历史 sender 的 ``_app_post`` 统一实现）。

    兼容卡片 payload（含 ``card``）、裸卡片、纯文本 payload。目标群走
    :func:`default_chat`（section → 债券宏观群 / ``FEISHU_ROUTE`` 分流）；
    它解析出目标时用 ``data_hub.notify.routing`` 显式发到该群（app-only），
    未设路由时退回 ``data_hub.notify.legacy_send``（app-only）。
    不抛异常，失败体现在返回对象的 ``status_code`` / ``json()`` 中。
    """
    payload = _kw.get("json")
    if payload is None and _a:
        payload = _a[0]
    ok = False
    msg = ""
    try:
        if payload is None:
            raise ValueError("缺少 payload")
        text = _extract_text_payload(payload)
        card = payload.get("card") if (isinstance(payload, dict)
                                       and isinstance(payload.get("card"), dict)) else payload
        target = default_chat()
        routing = getattr(_notify, "routing", None) if _notify is not None else None
        sender = getattr(routing, "push_text" if text else "push_card", None)
        if target and sender is not None:
            if text:
                res = sender(text, chat_id=target, cfg=_cfg(target), app_only=True)
            else:
                res = sender(card, chat_id=target, cfg=_cfg(target), app_only=True)
            ok = bool(res) and all(r.get("ok") for r in res)
            if ok:
                msg = "ok"
            else:
                msg = "｜".join(str(r.get("msg") or r.get("error") or "")
                               for r in (res or [])).strip("｜") or "app send failed"
        else:
            from data_hub.notify import legacy_send
            if text:
                ok, _res = legacy_send.send_text(text)
            else:
                ok, _res = legacy_send.send_card(payload)
            msg = "ok" if ok else "app send failed"
    except Exception as exc:                                 # noqa: BLE001
        msg = str(exc)[:160]
        print("[app_post] 发送失败：%s" % msg, flush=True)
    return AppPostResponse(ok, msg)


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
    """图文投递：先把图嵌进首张卡片，再按段发文字卡（每条都带消息头）。"""
    cfg = _cfg()
    if not _channel_ok(cfg):
        return _noop("未配置飞书通道（app_id/app_secret/chat_id、webhook_url 或 lark-cli）")
    feishu = cfg.get("feishu") or {}
    ok_all = True
    if img_path and os.path.exists(str(img_path)) and feishu.get("app_id") and feishu.get("app_secret"):
        try:
            card, _note = _fs.attach_images_to_card(markdown_to_card("", header),
                                                   feishu, [str(img_path)])
            ok0, msg0 = _fs.send_feishu_card(card, cfg, prefer_app=True)
            if not ok0:
                print("[feishu_push] 图卡未发出去：%s" % str(msg0)[:160], flush=True)
            ok_all = bool(ok0)
        except Exception as e:                               # noqa: BLE001
            print("[feishu_push] 图片发送失败，改发文字：%s" % str(e)[:160], flush=True)
    for seg in _chunk_markdown(markdown):
        ok_all = push_card_to_feishu(markdown_to_card(seg, header)) and ok_all
    return ok_all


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
    """发单张图片消息。失败不抛异常，返回 False。"""
    if not img_path or not os.path.exists(str(img_path)):
        return _noop("图片不存在：%s" % img_path)
    cfg = _cfg(chat_id)
    feishu = cfg.get("feishu") or {}
    if not (feishu.get("app_id") and feishu.get("app_secret")):
        return _noop("发图需要自建应用身份（app_id/app_secret）")
    try:
        ok, msg = _fs.send_feishu_image([str(img_path)], feishu)
        if not ok:
            print("[feishu_push] 图片未发出去：%s" % str(msg)[:160], flush=True)
        return bool(ok)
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
        ok = True
        for i, seg in enumerate(_chunk_markdown(txt)):
            title = header if i == 0 else "%s（续 %d）" % (header, i)
            ok = push_card_to_feishu(markdown_to_card(seg, title), chat_id) and ok
        return ok
    except Exception as e:                                   # noqa: BLE001
        print("[feishu_push] 全文报告推送失败，已忽略：%s" % str(e)[:160], flush=True)
        return False


__all__ = ["ready", "markdown_to_card", "push_card_to_feishu", "push_to_feishu",
           "send_report", "push_image_to_feishu", "push_report_full_to_feishu",
           "upload_image", "app_post", "AppPostResponse"]