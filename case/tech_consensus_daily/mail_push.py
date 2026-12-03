# -*- coding: utf-8 -*-
"""邮件推送：当日汇总图 + 文字报告 → 邮箱（钉钉企业邮箱 dws 主通道）

正文为纯文本/Markdown，使用 LF 换行（\n），dws 自动转 HTML 时保持换行结构；
汇总图以内联附件形式插入正文（[inline:文件名] 占位符，图片附在文首）。

用法：
  from mail_push import send_mail
  ok = send_mail(img_path, subject, markdown_body, inline_img=True)
"""
import json

# ---- 统一配置（DataHub config / notify；真实值在本机 config.local.json，不入库）----
def _dh_secret(_name, _default=""):
    try:
        from data_hub import get_secret as _gs
        return _gs(_name, _default)
    except Exception:
        return _default


def _dh_cfg(_key, _default=None):
    try:
        from data_hub import cfg as _cfg
        return _cfg(_key, _default)
    except Exception:
        return _default


def _dh_tushare(_default=""):
    try:
        from data_hub import get_tushare_token as _gt
        return _gt() or _default
    except Exception:
        return _default
# ---------------------------------------------------------------------------
import os
import subprocess

# 钉钉企业邮箱（用户已授权，无额外凭据）
EMAIL_FROM = _dh_secret("DINGTALK_MAIL_USER")   # 发件人
EMAIL_TO = _dh_secret("MAIL_DEFAULT_TO")               # 收件人

DWS_CLI = os.path.expanduser("~/.local/bin/dws")


def send_mail(subject, markdown_body, img_path=None, inline_img=True):
    """通过钉钉企业邮箱发送邮件。

    Args:
        subject: 邮件标题
        markdown_body: 正文（LF 换行，可含 [inline:文件名] 占位符）
        img_path: 汇总图路径；inline_img=True 时作为内联图片放文首
    Returns:
        bool
    """
    lib = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "_lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    try:
        import mail_exit
        # 飞书用的那张汇总图原样给邮件；没有图时通知库自动画摘要卡
        ok, msg = mail_exit.send(subject, body=markdown_body,
                                 images=[img_path] if (img_path and inline_img) else None,
                                 task="tech_consensus_daily")
    except Exception as e:                                   # noqa: BLE001
        print(f"[邮件] 统一出口不可用: {e}")
        return False
    print(f"[邮件] {'已发' if ok else '失败'}: {msg}")
    return ok