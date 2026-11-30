#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""演示：stock-dashboard 作为「客户端」从 DataHub Web 取数并导出自包含页面
=====================================================================

这条脚本刻意**不 import data_hub**，只做两件事：

1. ``GET /app?raw=1`` 拿到 DataHub 托管的那份单文件模板（含占位符）；
2. ``GET /api/data/<name>`` 带上令牌取数，把结果填进占位符。

所以客户端只需要两样东西：**地址 + 令牌**。模板不在本地维护，
DataHub 改一次模板，所有客户端导出的页面自动跟着变。

用法::

    export DH_WEB_BASE=http://127.0.0.1:8787
    export DH_WEB_TOKEN=dhk_xxxxxxxx

    python demo/web_api/export_from_web.py --dataset margin_daily \\
        --out demo/web_api/dashboard_demo.html

    # 换数据集
    python demo/web_api/export_from_web.py --dataset edb_series \\
        --param series_id=US.IORB --out /tmp/edb.html
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PLACEHOLDER = "__DH_BOOTSTRAP__"


def _get(url: str, token: str = "", timeout: int = 20) -> bytes:
    req = urllib.request.Request(url)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status != 200:
            raise RuntimeError(f"HTTP {resp.status} ← {url}")
        return resp.read()


def export(base: str, token: str, dataset: str, params: dict, out: Path) -> dict:
    base = base.rstrip("/")
    query = urllib.parse.urlencode(params)
    data_url = f"{base}/api/data/{urllib.parse.quote(dataset)}"
    if query:
        data_url += "?" + query

    payload = json.loads(_get(data_url, token).decode("utf-8"))
    if not payload.get("ok"):
        raise RuntimeError(f"取数失败：{payload.get('error')}")

    template = _get(f"{base}/app?raw=1").decode("utf-8")
    if PLACEHOLDER not in template:
        raise RuntimeError("模板里没有缓存占位符，DataHub 版本可能过旧")

    html = template.replace(PLACEHOLDER, json.dumps(payload, ensure_ascii=False))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return {
        "ok": True,
        "out": str(out),
        "dataset": dataset,
        "rows": payload.get("row_count"),
        "data_date": payload.get("data_date"),
        "status": payload.get("status"),
        "bytes": len(html.encode("utf-8")),
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="从 DataHub Web 导出自包含页面")
    p.add_argument("--base", default=os.environ.get("DH_WEB_BASE", "http://127.0.0.1:8787"))
    p.add_argument("--token", default=os.environ.get("DH_WEB_TOKEN", ""))
    p.add_argument("--dataset", default="margin_daily")
    p.add_argument("--param", action="append", metavar="K=V",
                   help="数据集参数，可重复，如 --param limit=10")
    p.add_argument("--out", default=str(Path(__file__).with_name("dashboard_demo.html")))
    args = p.parse_args(argv)

    if not args.token:
        print("缺少令牌：设置 DH_WEB_TOKEN 或传 --token", file=sys.stderr)
        return 2

    params = dict(item.split("=", 1) for item in (args.param or []))
    try:
        got = export(args.base, args.token, args.dataset, params, Path(args.out))
    except (urllib.error.URLError, RuntimeError) as exc:
        print(f"导出失败：{exc}", file=sys.stderr)
        return 1

    print(json.dumps(got, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())