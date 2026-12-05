#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coze 对象存储的最小客户端（S3 兼容代理）。

只读环境变量，不读任何密钥文件：

    COZE_BUCKET_ENDPOINT_URL / COZE_BUCKET_NAME
    COZE_WORKLOAD_IDENTITY_TOKEN_ENDPOINT / _CLIENT_ID / _CLIENT_SECRET

鉴权用 workload 身份换 access_token（缓存到快过期），放进 ``X-Storage-Token``。
没配齐三项就认为「没启用」：``configured()`` 为假，调用方据此跳过镜像，
容器里没有桶也能正常跑。
"""
import base64
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Dict, List, Optional

_tok_lock = threading.Lock()
_tok_cache = {"token": "", "exp": 0.0}

IMAGE_PREFIX = "dashboard-images/"


def _endpoint() -> str:
    return (os.environ.get("COZE_BUCKET_ENDPOINT_URL") or "").rstrip("/")


def _bucket_name() -> str:
    return os.environ.get("COZE_BUCKET_NAME") or ""


def configured() -> bool:
    return bool(_endpoint() and _bucket_name()
                and os.environ.get("COZE_WORKLOAD_IDENTITY_TOKEN_ENDPOINT"))


def _storage_token() -> str:
    """workload 身份 → access_token；带缓存，快过期才换。"""
    with _tok_lock:
        now = time.time()
        if _tok_cache["token"] and _tok_cache["exp"] - now > 120:
            return _tok_cache["token"]
        ep = os.environ.get("COZE_WORKLOAD_IDENTITY_TOKEN_ENDPOINT") or ""
        form = urllib.parse.urlencode({
            "grant_type": "client_credentials",
            "client_id": os.environ.get("COZE_WORKLOAD_IDENTITY_CLIENT_ID") or "",
            "client_secret": os.environ.get("COZE_WORKLOAD_IDENTITY_CLIENT_SECRET") or "",
        }).encode()
        req = urllib.request.Request(
            ep, data=form, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=10) as r:
            token = (json.loads(r.read().decode("utf-8")) or {}).get("access_token") or ""
        if not token:
            raise RuntimeError("未取到 access_token")
        exp = now + 600
        try:
            part = token.split(".")[1]
            part += "=" * (-len(part) % 4)
            exp = float(json.loads(base64.urlsafe_b64decode(part)).get("exp") or exp)
        except Exception:                                   # noqa: BLE001
            pass
        _tok_cache.update(token=token, exp=exp)
        return token


def _call(method: str, key: Optional[str], data: Optional[bytes] = None,
          ctype: str = "", query: str = "", timeout: int = 30):
    """调桶，返回 (status, body)；404 不抛异常，key=None 表示桶根。"""
    url = "%s/%s" % (_endpoint(), _bucket_name())
    if key:
        url += "/" + urllib.parse.quote(key, safe="/")
    if query:
        url += "?" + query
    headers = {"X-Storage-Token": _storage_token()}
    if ctype:
        headers["Content-Type"] = ctype
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return 404, b""
        raise


def put(key: str, data: bytes, ctype: str = "application/octet-stream") -> bool:
    """写一个对象；未配置桶时返回 False（不抛，方便调用方降级）。"""
    if not configured() or not data:
        return False
    st, _ = _call("PUT", key, data=data, ctype=ctype)
    return 200 <= int(st) < 300


def put_json(key: str, obj) -> bool:
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return put(key, body, "application/json")


def get(key: str) -> Optional[bytes]:
    if not configured():
        return None
    st, body = _call("GET", key)
    return body if st == 200 and body else None


def delete(key: str) -> bool:
    if not configured():
        return False
    st, _ = _call("DELETE", key)
    return st in (200, 204, 404)


def list_objects(prefix: str = "") -> List[Dict[str, object]]:
    """S3 ListObjectsV2，自动翻页；返回 [{key,size,modified}]。"""
    if not configured():
        return []
    out: List[Dict[str, object]] = []
    marker = ""
    while True:
        q = "list-type=2&prefix=" + urllib.parse.quote(prefix, safe="")
        if marker:
            q += "&continuation-token=" + urllib.parse.quote(marker, safe="")
        _, body = _call("GET", None, query=q)
        root = ET.fromstring(body)
        ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
        for c in root.findall(ns + "Contents"):
            out.append({"key": c.findtext(ns + "Key") or "",
                        "size": int(c.findtext(ns + "Size") or 0),
                        "modified": c.findtext(ns + "LastModified") or ""})
        truncated = (root.findtext(ns + "IsTruncated") or "").lower() == "true"
        marker = root.findtext(ns + "NextContinuationToken") or ""
        if not truncated or not marker:
            return out


__all__ = ["IMAGE_PREFIX", "configured", "put", "put_json", "get", "delete",
           "list_objects"]
