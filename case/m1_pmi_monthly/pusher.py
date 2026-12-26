# -*- coding: utf-8 -*-
"""双通道推送脚本：飞书 webhook + 邮件（钉钉企业邮箱主通道，163 SMTP 回退）"""
import argparse
import os
import re
import smtplib
import subprocess
import sys
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import (DWS_CLI, EMAIL_FROM, EMAIL_HOST, EMAIL_PORT, EMAIL_TO,
                    EMAIL_USER, FEISHU_WEBHOOK, get_auth_code)


def build_feishu_card(title, md_content, max_len=3800):
    """构建飞书交互式卡片（interactive card）结构。

    标题置于卡片 header，正文以 lark_md 元素承载；去掉正文首行 H1 避免与标题重复。
    图片行先剔除：lark_md 只能渲染公网 URL，本地 PNG 在卡片里会变成坏图
    （图表走报告 HTML / 邮件内嵌，卡片只承载结论文字）。
    """
    body = re.sub(r"^#\s*.*\n?", "", md_content, count=1).strip()
    body = re.sub(r"^!\[[^\]]*\]\([^)]*\)\s*$", "", body, flags=re.M)
    body = re.sub(r"\n{3,}", "\n\n", body)
    if len(body) > max_len:
        body = body[:max_len] + "\n\n…（全文见邮件）"
    return {
        "config": {"wide_screen_mode": True, "update_multi": True},
        "header": {
            "template": "blue",
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": body}}
        ],
    }


def send_feishu_card(title, md_content, max_len=3800):
    """飞书交互式卡片消息（自建应用通道；webhook 已关停）。"""
    payload = {"msg_type": "interactive",
               "card": build_feishu_card(title, md_content, max_len=max_len)}
    try:
        import os as _os, sys as _sys
        _lib = _os.path.abspath(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), '..', "_lib"))
        if _lib not in _sys.path:
            _sys.path.insert(0, _lib)
        from feishu_push import app_post
        res = app_post(payload, timeout=30).json()
        if res.get("code") == 0 or res.get("StatusCode") == 0:
            print("[飞书] 交互式卡片发送成功")
            return True
        print("[飞书] 返回错误:", str(res)[:300])
        return False
    except Exception as e:
        print("[飞书] 发送失败:", str(e)[:200])
        return False


def send_via_dws(subject, markdown_body):
    """主通道：钉钉企业邮箱（dws CLI）。"""
    try:
        cmd = [DWS_CLI, "mail", "message", "send",
               "--from", EMAIL_FROM, "--to", EMAIL_TO,
               "--subject", subject, "--content", markdown_body,
               "--format", "json"]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        out = proc.stdout.strip()
        if '"success": "true"' in out or '"success":"true"' in out:
            print("[邮件] dws 主通道发送成功 ->", EMAIL_TO)
            return True
        print(f"[邮件] dws 返回异常: {(proc.stderr or out)[:200]}")
        return False
    except FileNotFoundError:
        print(f"[邮件] dws CLI 不存在: {DWS_CLI}")
        return False
    except Exception as e:
        print("[邮件] dws 调用失败:", str(e)[:200])
        return False


def send_via_smtp(subject, html_body):
    """回退通道：163 SMTP。"""
    code = get_auth_code()
    if not code:
        print("[邮件] 未取到 163 授权码，回退通道不可用")
        return False
    try:
        msg = MIMEText(html_body, "html", "utf-8")
        msg["Subject"] = Header(subject, "utf-8")
        msg["From"] = formataddr((str(Header("DuMate宏观月度报告", "utf-8")), EMAIL_USER))
        msg["To"] = EMAIL_TO
        server = smtplib.SMTP(EMAIL_HOST, EMAIL_PORT, timeout=30)
        server.starttls()
        server.login(EMAIL_USER, code)
        server.sendmail(EMAIL_USER, [EMAIL_TO], msg.as_string())
        server.quit()
        print("[邮件] 163 SMTP 回退通道发送成功 ->", EMAIL_TO)
        return True
    except Exception as e:
        print("[邮件] 163 SMTP 发送失败:", str(e)[:200])
        return False


def _inline_images(html_body, base_dir, max_bytes=3_000_000):
    """把 HTML 里的本地相对图片转成 base64 data URI。

    邮件客户端不认本地路径，报告 HTML 直接用 `<img src="xxx.png">` 会裂图；
    报告 md 与 png 同在 output/，这里按 base_dir + src 找文件并内嵌。
    超过 max_bytes 的单图不内嵌（避免邮件过大被退信），保留原标签由正文文字兜底。
    """
    import base64

    def repl(m):
        src = m.group("src")
        if re.match(r"^(https?:|data:)", src, flags=re.I):
            return m.group(0)
        p = os.path.normpath(os.path.join(base_dir, src))
        try:
            if not os.path.isfile(p) or os.path.getsize(p) > max_bytes:
                return m.group(0)
            with open(p, "rb") as fh:
                b64 = base64.b64encode(fh.read()).decode("ascii")
            mime = "image/png" if p.lower().endswith(".png") else "image/jpeg"
            return m.group(0).replace(src, f"data:{mime};base64,{b64}", 1)
        except Exception:  # 图片内嵌失败不应阻断邮件
            return m.group(0)

    return re.sub(r'<img[^>]*src="(?P<src>[^"]+)"[^>]*>', repl, html_body, flags=re.I)


def send_email(subject, markdown_body, html_body=None):
    """邮件发送：主通道 dws，失败回退 163 SMTP。"""
    # 2026-12-03 统一邮件出口：机器名 + 图片（飞书图优先，无图用摘要卡）
    try:
        import os as _os, sys as _sys
        _lib = _os.path.abspath(_os.path.join(_os.path.dirname(_os.path.abspath(__file__)), '..', "_lib"))
        if _lib not in _sys.path:
            _sys.path.insert(0, _lib)
        import mail_exit as _mail_exit
        _r = _mail_exit.send(subject, body=markdown_body, body_html=html_body, images=None, task='pusher')
        _ok = _r[0] if isinstance(_r, tuple) else bool(_r)
        if _ok:
            return _ok
        print("[邮件] 统一出口未成功，回落原通道：", _r[1] if isinstance(_r, tuple) else _r)
    except Exception as _e:
        print("[邮件] 统一出口不可用，回落原通道：", str(_e)[:120])

    if not (EMAIL_FROM and EMAIL_TO):
        print("[邮件] 未配置 email.sender/email.recipients（见 config/secrets.json），跳过发送")
        return False
    if send_via_dws(subject, markdown_body):
        return True
    print("[邮件] 主通道失败，尝试 163 SMTP 回退...")
    return send_via_smtp(subject, html_body or markdown_body)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--md", required=True, help="markdown 报告路径")
    ap.add_argument("--html", default="", help="html 报告路径（邮件回退通道用）")
    ap.add_argument("--feishu-md", default="", help="飞书卡片专用精简摘要路径（缺省用 --md）")
    ap.add_argument("--feishu-only", action="store_true")
    ap.add_argument("--email-only", action="store_true")
    args = ap.parse_args()

    with open(args.md, encoding="utf-8") as f:
        md = f.read()
    html_body = ""
    if args.html and os.path.exists(args.html):
        with open(args.html, encoding="utf-8") as f:
            html_body = f.read()
        # 邮件正文内嵌本地图（相对路径在客户端会裂图）
        html_body = _inline_images(html_body, os.path.dirname(os.path.abspath(args.html)))

    # 标题（首行）
    first = md.split("\n")[0].strip()
    title = re.sub(r"^#\s*", "", first) or "中国宏观月度展望"
    subject = f"[宏观月度展望] {title}"

    # 飞书消息：交互式卡片，正文取摘要（避免长文被截断丢失关键结论）
    feishu_body = md
    if args.feishu_md and os.path.exists(args.feishu_md):
        with open(args.feishu_md, encoding="utf-8") as f:
            feishu_body = f.read()
    ok = True
    if not args.email_only:
        ok &= send_feishu_card(title, feishu_body, max_len=4200)
    if not args.feishu_only:
        ok &= send_email(subject, md, html_body)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
