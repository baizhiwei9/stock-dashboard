#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把主看板推到 stock-center（stock-dashboard.coze.site 主站）。

    python3 push_main.py                 # main.html + etf_fund_watch.json
    python3 push_main.py --dry-run       # 只列要推什么，不发请求
    python3 push_main.py --only main     # 只推 main.html
    python3 push_main.py --only etf      # 只推 etf_fund_watch.json

服务端把 main.html 映射到 `/`，etf_fund_watch.json 映射到
`/etf_fund_watch.json`；日更页仍由 daily-dashboard/push_page.py 推
index.html + 日期页（服务端映射到 `/daily/`）。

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
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CASE_LIB = os.path.join(HERE, "case", "_lib")
if os.path.isdir(CASE_LIB):
    sys.path.insert(0, CASE_LIB)

DEFAULT_URL = "https://stock-dashboard.coze.site"
MAX_PAGE = 12 * 1024 * 1024

#: 本地文件 → 中心页面名
FILES = {
    "main": ("index.html", "main.html"),
    "etf": ("etf_fund_watch.json", "etf_fund_watch.json"),
}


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


def _post(url: str, token: str, name: str, data: bytes,
          timeout: float = 30.0) -> dict:
    payload = json.dumps({
        "name": name,
        "html_b64": base64.b64encode(data).decode("ascii"),
        "sha256": hashlib.sha256(data).hexdigest(),
        "data_date": "",
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url.rstrip("/") + "/api/v1/pages", data=payload, method="POST",
        headers={"Content-Type": "application/json",
                 "X-Dashboard-Token": token})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="推送主看板到 stock-center")
    ap.add_argument("--only", choices=sorted(FILES), default="",
                    help="只推一个文件（默认 main + etf）")
    ap.add_argument("--dir", default=HERE, help="页面目录（默认脚本所在目录）")
    ap.add_argument("--url", default="", help="覆盖站点地址")
    ap.add_argument("--dry-run", action="store_true", help="只列清单")
    args = ap.parse_args(argv)

    here = os.path.abspath(args.dir)
    keys = [args.only] if args.only else ["main", "etf"]
    url = (args.url or _url()).rstrip("/")
    token = _token()
    pages = []
    for key in keys:
        local_name, remote_name = FILES[key]
        path = os.path.join(here, local_name)
        if key == "etf" and not os.path.isfile(path):
            # ETF 快照可选：缺失不阻塞主看板发布。
            continue
        pages.append((local_name, remote_name, path))
    if not args.dry_run and not token:
        print("[push_main] 没有 token（STOCK_CENTER_TOKEN / secrets center）",
              file=sys.stderr)
        return 2

    bad = 0
    for local_name, remote_name, path in pages:
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            print("[push_main] 读不到 %s：%s" % (path, e), file=sys.stderr)
            bad += 1
            continue
        if not data or len(data) > MAX_PAGE:
            print("[push_main] %s 大小不合法（%d 字节）"
                  % (local_name, len(data)), file=sys.stderr)
            bad += 1
            continue
        if args.dry_run:
            print("[push_main] dry-run %s -> %s（%d 字节）"
                  % (local_name, remote_name, len(data)))
            continue
        try:
            got = _post(url, token, remote_name, data)
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", "replace")[:200]
            except OSError:
                pass
            print("[push_main] %s 失败 HTTP %s：%s"
                  % (local_name, e.code, body), file=sys.stderr)
            bad += 1
            continue
        except Exception as e:                           # noqa: BLE001
            print("[push_main] %s 失败：%s: %s"
                  % (local_name, type(e).__name__, str(e)[:200]), file=sys.stderr)
            bad += 1
            continue
        print("[push_main] %s -> %s 已推送（%d 字节，sha %s…）"
              % (local_name, remote_name, len(data),
                 str(got.get("sha256") or "")[:12]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
