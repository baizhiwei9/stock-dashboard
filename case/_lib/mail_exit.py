# -*- coding: utf-8 -*-
"""Dashboard 统一邮件出口 —— 所有 case 的邮件提醒都走 data_hub.notify。

规则（2026-12-03 定）
--------------------
- **邮件必须带机器名和图片**：机器名与「没有图时的摘要卡」由
  ``data_hub.notify.email`` 统一保证，调用方不用自己拼 SMTP；
- **图片优先复用推飞书的那张**：调用方把已传给飞书的图片路径原样传进
  ``images``，邮件就内联同一张；没有图就传空，通知库自动画摘要卡；
- 飞书侧不强制机器名，邮件标题一定带【机器名·任务】。

失败不抛异常，返回 ``(ok, msg)``，由调用方决定是否记失败。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

__all__ = ["send"]


def send(title: str, body: str = "", body_html: str = "",
         images=None, task: str = "", dry_run: bool = False):
    """发一封统一出口邮件。``images`` 传与飞书相同的那张图；没有就留空。"""
    try:
        import notify_init
        try:
            notify_init.init()
        except Exception:
            pass
        from data_hub import notify
    except Exception as exc:                                 # noqa: BLE001
        return False, "统一通知库不可用：%s" % exc

    imgs = [p for p in (images or []) if p]
    try:
        r = notify.send(title, body or "", channels=("email",), images=imgs,
                        body_html=body_html or "", task=task or None,
                        dry_run=dry_run)
    except Exception as exc:                                 # noqa: BLE001
        return False, "统一邮件出口异常：%s" % exc
    ch = (r.get("channels") or {}).get("email") or {}
    return bool(ch.get("ok")), str(ch.get("msg") or r.get("reason") or "")