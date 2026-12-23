#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
"""市场融资风险扫描日报 · 邮件发送模块

复用 macro_monthly_report 既有邮件通道与凭据（不复制密钥进本工程）：
  主通道：dws 钉钉企业邮箱（dws CLI）
  回退通道：163 SMTP
两通道均失败时整体重试一次（默认 retries=1）。

带图（--image / images=[...]）：两条通道都按**内联图片**发送，正则正文里直接可见：
  · dws 主通道：--inline-attachment <png> + 正文占位符 [inline:<文件名>]（CLI 自动转 HTML 注入 <img>）
  · 163 SMTP 回退：multipart/related，图片以 Content-ID 内联，HTML 正文用 cid:<文件名> 引用
硬性约束：**传入图片就必须内联进信体**——图片不存在、为空或类型不支持时直接判失败，
不降级为纯文本发信，避免「有数据却无图」还能报成功。
为规避中文文件名在 Content-ID / 内联参数上的兼容风险，发送前把图片暂存为 ASCII 文件名
（chart1.png…），正文另附原始中文文件名说明。

调用方：run_daily.py 按红标项数分级调用（≥1 发提醒，≥2 发强提醒），并传入合并大图。

独立入口：
  import email_push
  ok = email_push.send_email(subject, text_body, html_body=None, images=[png_path])

CLI:
  python email_push.py --subject "..." --body-file body.txt [--html-file body.html]
                       [--image chart.png ...] [--dry-run]
"""
import argparse
import json
import mimetypes
import os
import shutil
import smtplib
import subprocess
import sys
import tempfile
from email import encoders
from email.header import Header
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from html import escape

MACRO_DIR = os.environ.get("MACRO_DIR") or ""
if not (MACRO_DIR and os.path.isfile(os.path.join(MACRO_DIR, "config.py"))):
    # DUMATE_WORKSPACE 启调度时指向会话目录，不能直接拼；先找仓库内 case/macro_monthly
    _repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    MACRO_DIR = next((p for p in (os.path.join(_repo, "case", "macro_monthly"),
                                  (WS + "/macro_monthly_report" if WS else ""))
                      if p and os.path.isfile(os.path.join(p, "config.py"))), "")
if MACRO_DIR and MACRO_DIR not in sys.path:
    sys.path.insert(0, MACRO_DIR)
# 进程内可能已导入过同名 config（仓库根/其他 case 的 config），会把这里的解析 결과顶掉，
# 表现为 ImportError: cannot import name 'DWS_CLI' from 'config' (unknown location)
_prev = sys.modules.get("config")
if _prev is not None:
    _pf = os.path.dirname(os.path.abspath(getattr(_prev, "__file__", "") or "/"))
    if not (MACRO_DIR and _pf == os.path.abspath(MACRO_DIR)):
        sys.modules.pop("config", None)

from config import (DWS_CLI, EMAIL_FROM, EMAIL_HOST, EMAIL_PORT, EMAIL_TO,
                    EMAIL_USER, get_auth_code)  # noqa: E402

SENDER_NAME = "DuMate市场融资风险扫描日报"

# 内联图片允许的扩展名（dws 内联附件只支持图片类型，SMTP 侧同理按图片内联）
INLINE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg")

IMAGE_SECTION_TITLE = "—— 附图：ETF存量资金MACD全部子图合并大图 ——"


def _stage_images(images):
    """把待内联图片复制到临时目录并改成 ASCII 文件名。

    返回 (staged, tmpdir)，staged = [(staged_path, ascii_name, display_name)]。
    任一张不存在 / 为空 / 类型不支持都抛异常，由调用方判失败（不降级发纯文本）。
    """
    tmpdir = tempfile.mkdtemp(prefix="margin_mail_img_")
    staged = []
    for i, p in enumerate([x for x in (images or []) if x], 1):
        if not os.path.exists(p):
            raise FileNotFoundError(f"内联图片不存在：{p}")
        if not os.path.isfile(p):
            raise FileNotFoundError(f"内联图片不是文件：{p}")
        ext = os.path.splitext(p)[1].lower()
        if ext not in INLINE_EXTS:
            raise ValueError(f"内联图片类型不支持：{p}（仅支持 {'/'.join(INLINE_EXTS)}）")
        if os.path.getsize(p) == 0:
            raise ValueError(f"内联图片为空文件：{p}")
        name = f"chart{i}{ext}"
        dst = os.path.join(tmpdir, name)
        shutil.copyfile(p, dst)
        staged.append((dst, name, os.path.basename(p)))
    return staged, tmpdir


def _dws_content(text_body, staged):
    """dws 正文：原文 + 附图说明 + [inline:<ascii名>] 占位符（CLI 据此注入 <img>）。"""
    if not staged:
        return text_body
    parts = [text_body.rstrip(), "", IMAGE_SECTION_TITLE]
    for _p, name, disp in staged:
        parts.append(f"图：{disp}")
        parts.append(f"[inline:{name}]")
    return "\n".join(parts)


def _html_with_images(html_body, text_body, staged):
    """HTML 正文：无 HTML 时把纯文本包成 <pre> 风格，并在 </body> 前插入 cid: 图片块。"""
    html = html_body or (
        '<html><body style="margin:0;padding:12px;font-family:monospace;'
        f'white-space:pre-wrap;">{escape(text_body)}</body></html>')
    blocks = []
    for _p, name, disp in staged:
        blocks.append(
            '<div style="margin:14px 0">'
            f'<div style="color:#666;font-size:12px;margin-bottom:4px">{escape(disp)}</div>'
            f'<img src="cid:{name}" alt="{escape(disp)}" style="max-width:100%">'
            '</div>')
    add = "".join(blocks)
    if "</body>" in html:
        return html.replace("</body>", add + "</body>", 1)
    return html + add


def _build_message(subject, text_body, html_body, staged):
    """构造待发邮件：无图沿用原样（单段 html/plain）；有图用 multipart/related + 内联图。"""
    if not staged:
        msg = MIMEText(html_body or text_body, "html" if html_body else "plain", "utf-8")
    else:
        msg = MIMEMultipart("related")
        alt = MIMEMultipart("alternative")
        alt.attach(MIMEText(text_body, "plain", "utf-8"))
        alt.attach(MIMEText(_html_with_images(html_body, text_body, staged), "html", "utf-8"))
        msg.attach(alt)
        for path, name, disp in staged:
            ctype = mimetypes.guess_type(name)[0] or "image/png"
            maintype, subtype = ctype.split("/", 1)
            with open(path, "rb") as f:
                part = MIMEBase(maintype, subtype)
                part.set_payload(f.read())
            encoders.encode_base64(part)
            part.add_header("Content-ID", f"<{name}>")
            part.add_header("Content-Disposition", "inline", filename=("utf-8", "", disp))
            msg.attach(part)
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((str(Header(SENDER_NAME, "utf-8")), EMAIL_USER))
    msg["To"] = EMAIL_TO
    return msg


def send_via_dws(subject, text_body, staged=None):
    """主通道：dws 钉钉企业邮箱。成功判定：stdout 含 "success": "true"。

    staged 非空时追加 --inline-attachment，正文带 [inline:<名>] 占位符，实现图文内联。
    """
    try:
        cmd = [DWS_CLI, "mail", "message", "send",
               "--from", EMAIL_FROM, "--to", EMAIL_TO,
               "--subject", subject, "--content", _dws_content(text_body, staged),
               "--format", "json"]
        for path, _name, _disp in staged or []:
            cmd += ["--inline-attachment", path]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        out = proc.stdout.strip()
        # dws --format json 的 success 有时是布尔 true、有时是字符串 "true"。只匹配字面量
        # '"success": "true"' 会把布尔输出误判为失败并重试（2026-12-23 带图邮件被发重两次）。
        ok = False
        try:
            ok = json.loads(out).get("success") in (True, "true")
        except Exception:
            ok = '"success": "true"' in out or '"success":"true"' in out
        if ok:
            print(f"[邮件] dws 主通道发送成功 -> {EMAIL_TO}（内联图 {len(staged or [])} 张）")
            return True
        print(f"[邮件] dws 返回异常: {(proc.stderr or out)[:200]}")
        return False
    except FileNotFoundError:
        print(f"[邮件] dws CLI 不存在: {DWS_CLI}")
        return False
    except Exception as e:
        print(f"[邮件] dws 调用失败: {str(e)[:200]}")
        return False


def send_via_smtp(subject, text_body, html_body=None, staged=None):
    """回退通道：163 SMTP。有图时走 multipart/related，图片以 cid: 内联。"""
    code = get_auth_code()
    if not code:
        print("[邮件] 未取到 163 授权码，回退通道不可用")
        return False
    try:
        msg = _build_message(subject, text_body, html_body, staged)
        server = smtplib.SMTP(EMAIL_HOST, EMAIL_PORT, timeout=30)
        server.starttls()
        server.login(EMAIL_USER, code)
        server.sendmail(EMAIL_USER, [EMAIL_TO], msg.as_string())
        server.quit()
        print(f"[邮件] 163 SMTP 回退通道发送成功 -> {EMAIL_TO}（内联图 {len(staged or [])} 张）")
        return True
    except Exception as e:
        print(f"[邮件] 163 SMTP 发送失败: {str(e)[:200]}")
        return False


def send_email(subject, text_body, html_body=None, images=None, retries=1):
    """邮件发送：主通道 dws，失败回退 163 SMTP；双通道均失败后整体重试 retries 次。

    images 非空时必须内联进信体：图片缺失/为空/类型不支持直接判失败，不降级发纯文本。
    """
    staged, tmpdir = [], None
    try:
        if images:
            staged, tmpdir = _stage_images(images)
            print(f"[邮件] 待内联图片 {len(staged)} 张：" +
                  "；".join(f"{disp}（{os.path.getsize(p)} B）" for p, _n, disp in staged))
        for attempt in range(retries + 1):
            if send_via_dws(subject, text_body, staged):
                return True
            print("[邮件] 主通道失败，尝试 163 SMTP 回退...")
            if send_via_smtp(subject, text_body, html_body, staged):
                return True
            if attempt < retries:
                print(f"[邮件] 双通道失败，重试第 {attempt + 1} 次...")
        print("[邮件] 发送失败（双通道均不可用）")
        return False
    except Exception as e:
        # 图片暂存失败（不存在/为空/类型不支持）等前置问题：明确报出缺了什么，不发纯文本
        print(f"[邮件] 带图发送失败，未发送：{e}")
        return False
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser(description="市场融资风险扫描日报邮件发送入口")
    ap.add_argument("--subject", required=True, help="邮件主题")
    ap.add_argument("--body", default="", help="纯文本正文（与 --body-file 二选一）")
    ap.add_argument("--body-file", default="", help="纯文本正文本文件（dws 主通道用）")
    ap.add_argument("--html-file", default="", help="HTML 正文本文件（SMTP 回退用）")
    ap.add_argument("--image", action="append", default=[],
                    help="内联图片路径，可多次指定（如合并大图 png），缺失即判失败")
    ap.add_argument("--dry-run", action="store_true", help="只打印，不实际发送")
    args = ap.parse_args()

    text_body = args.body
    if args.body_file:
        with open(args.body_file, encoding="utf-8") as f:
            text_body = f.read()
    html_body = ""
    if args.html_file and os.path.exists(args.html_file):
        with open(args.html_file, encoding="utf-8") as f:
            html_body = f.read()

    images = [p for p in args.image if p]

    if args.dry_run:
        print(f"[dry-run] 主题: {args.subject}")
        print(f"[dry-run] 正文长度: text={len(text_body)}, html={len(html_body)} -> {EMAIL_TO}")
        print(f"[dry-run] 内联图片 {len(images)} 张：" + ("；".join(images) or "无"))
        miss = [p for p in images if not os.path.exists(p)]
        if miss:
            print(f"[dry-run] 图片缺失（实际发送时会判失败）：{'；'.join(miss)}")
        print("[dry-run] 通道: dws --inline-attachment（主）/ 163 SMTP multipart/related（回退）")
        sys.exit(0)

    ok = send_email(args.subject, text_body, html_body or None, images=images)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()