#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把日更生成的页面推到 stock-center（服务型站点）。

run_daily.sh 在 publish.sh 之前调它：推成功看板直接出新页；推失败只告警，
Pages 那条老路继续跑，站点不会空。

    python3 push_page.py                  # index.html + 最新一份日期快照
    python3 push_page.py --all            # 目录下全部页面（首次迁移用）
    python3 push_page.py index.html 2026-12-05.html
    python3 push_page.py --dry-run        # 只列要推什么，不发请求

地址/token 取法（前面的优先）：

    STOCK_CENTER_URL     默认 https://stock-dashboard.coze.site
    STOCK_CENTER_TOKEN   再用 secrets.json 的 center.url / center.token
                         最后读 DASHBOARD_TOKEN

token 只放请求头，日志里不出现。
"""
import argparse
import base64
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CASE_LIB = os.path.join(os.path.dirname(HERE), "case", "_lib")
if os.path.isdir(CASE_LIB):
    sys.path.insert(0, CASE_LIB)

DEFAULT_URL = "https://stock-dashboard.coze.site"
PAGE_RE = re.compile(r"^(?:index|\d{4}-\d{2}-\d{2})\.html$")
MAX_PAGE = 12 * 1024 * 1024


def _section(name):
    try:
        from app_secrets import section
        return section(name) or {}
    except Exception:                                    # noqa: BLE001
        return {}


def _url() -> str:
    got = (os.environ.get("STOCK_CENTER_URL")
           or _section("center").get("url") or DEFAULT_URL)
    return str(got).rstrip("/")


def _token() -> str:
    got = (os.environ.get("STOCK_CENTER_TOKEN")
           or _section("center").get("token")
           or os.environ.get("DASHBOARD_TOKEN") or "")
    return str(got)


def _pages(names, here: str):
    if names:
        out = []
        for name in names:
            path = name if os.path.isabs(name) else os.path.join(here, name)
            out.append((os.path.basename(path), path))
        return out
    out = [("index.html", os.path.join(here, "index.html"))]
    dated = sorted(
        (n for n in os.listdir(here)
         if PAGE_RE.match(n) and n != "index.html"), reverse=True)
    if dated:
        out.append((dated[0], os.path.join(here, dated[0])))
    return out


def _post(url: str, token: str, name: str, data: bytes,
          timeout: float = 30.0) -> dict:
    payload = json.dumps({
        "name": name,
        "html_b64": base64.b64encode(data).decode("ascii"),
        "sha256": hashlib.sha256(data).hexdigest(),
        "data_date": "" if name == "index.html" else name[:-5],
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url.rstrip("/") + "/api/v1/pages", data=payload, method="POST",
        headers={"Content-Type": "application/json",
                 "X-Dashboard-Token": token})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="推送日更页面到 stock-center")
    ap.add_argument("names", nargs="*", help="页面文件名，默认 index + 最新日期页")
    ap.add_argument("--all", action="store_true", help="推目录下全部合法页面")
    ap.add_argument("--dir", default=HERE, help="页面目录（默认脚本所在目录）")
    ap.add_argument("--url", default="", help="覆盖站点地址")
    ap.add_argument("--dry-run", action="store_true", help="只列清单")
    args = ap.parse_args(argv)

    here = os.path.abspath(args.dir)
    if args.all:
        names = sorted(n for n in os.listdir(here) if PAGE_RE.match(n))
    else:
        names = []
    url = (args.url or _url()).rstrip("/")
    token = _token()
    pages = _pages(names or args.names, here)
    if not args.dry_run and not token:
        print("[push_page] 没有 token（STOCK_CENTER_TOKEN / secrets center）",
              file=sys.stderr)
        return 2

    bad = 0
    for name, path in pages:
        if not PAGE_RE.match(name):
            print("[push_page] 跳过非法页面名：%s" % name, file=sys.stderr)
            bad += 1
            continue
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            print("[push_page] 读不到 %s：%s" % (path, e), file=sys.stderr)
            bad += 1
            continue
        if not data or len(data) > MAX_PAGE:
            print("[push_page] %s 大小不合法（%d 字节）" % (name, len(data)),
                  file=sys.stderr)
            bad += 1
            continue
        if args.dry_run:
            print("[push_page] dry-run %s -> %s/api/v1/pages（%d 字节）"
                  % (name, url, len(data)))
            continue
        try:
            got = _post(url, token, name, data)
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:200]
            except OSError:
                pass
            print("[push_page] %s 失败 HTTP %s：%s" % (name, e.code, body),
                  file=sys.stderr)
            bad += 1
            continue
        except Exception as e:                           # noqa: BLE001
            print("[push_page] %s 失败：%s: %s"
                  % (name, type(e).__name__, str(e)[:200]), file=sys.stderr)
            bad += 1
            continue
        print("[push_page] %s 已推送（%d 字节，sha %s…）"
              % (name, len(data), str(got.get("sha256") or "")[:12]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
