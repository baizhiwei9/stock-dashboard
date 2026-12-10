#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""standalone/_shared.py · 自包含的共享小工具（**只依赖标准库**）

为什么要这个文件
================
2026-12-02 大佬：「不要薄壳转发，因为我现在就想把这东西都挪到其他机器上，
你一些依赖于本机的这些个库啊、函数啊，那肯定都不行……如果是写的一些函数依赖于
其他的，你都给我放到库里边，因为我在其他机器上，我就想执行 Standalone，
那个部署文档就一键执行。它可以在哪执行就在哪执行了。」

所以：以前散落在本机 `ocsecrets` / `~/.openclaw/workspace/bin` / techAnly `trade_day`
里的那几个小函数，**全部收进这里**，只用标准库实现，任何机器 clone 下来就能跑。

提供的函数
----------
    workspace()            运行期数据目录（缓存/日志/状态），env 可覆盖
    config()               读取 standalone/config.env（KEY=VALUE）
    feishu_hook()          飞书机器人 webhook（env → config.env → 常见配置文件）
    is_trade_day(date)     是否 A 股交易日（本地缓存 → akshare → 工作日兜底）
    prev_trade_day()       最近一个交易日
    tech_entry()           大盘技术拆解的调用方式（已安装包 → 源码目录 → 报错指引）
    datahub_import()       导入 data_hub（已安装包 → DATAHUB_WS 目录）
    fetch_repo_tarball()   从 GitHub 拉 tarball（可选 token），用于一键部署
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import urllib.request

# 容器/部分云主机 IPv6 不通，解析到 IPv6 会静默卡死
_orig_gai = socket.getaddrinfo
socket.getaddrinfo = lambda *a, **k: [r for r in _orig_gai(*a, **k)
                                      if r[0] == socket.AF_INET]

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                 # stock-dashboard 根
CONFIG_PATH = os.environ.get("STANDALONE_CONFIG") or os.path.join(HERE, "config.env")


# ────────────────────────────── 配置 ──────────────────────────────
def config() -> dict:
    """读 standalone/config.env（KEY=VALUE，# 注释）。文件不存在返回 {}。"""
    out = {}
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#") or "=" not in s:
                    continue
                k, v = s.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return out


def workspace() -> str:
    """运行期目录：缓存/日志/状态都写这里（不写进仓库）。

    优先级：环境变量 → config.env → ~/.openclaw/workspace（兼容老部署）。
    """
    for key in ("OPENCLAW_WORKSPACE", "STANDALONE_WORKSPACE"):
        v = os.environ.get(key, "").strip()
        if v:
            return v
    v = (config().get("WORKSPACE") or "").strip()
    if v:
        return os.path.expanduser(v)
    return os.path.expanduser("~/.openclaw/workspace")


def cache_dir(*parts) -> str:
    d = os.path.join(workspace(), ".cache", *parts)
    os.makedirs(d, exist_ok=True)
    return d


# ────────────────────────────── 飞书 ──────────────────────────────
def feishu_hook() -> str:
    """飞书自定义机器人 webhook。依次尝试：

    1. 环境变量 CRON_GUARD_FEISHU_HOOK / FEISHU_WEBHOOK
    2. standalone/config.env 的 FEISHU_WEBHOOK
    3. ~/.config/dumate/notify.json 的 feishu.webhook
    4. ~/.openclaw/openclaw.json 的 channels.feishu.webhook / accounts.*.webhook
    """
    for key in ("CRON_GUARD_FEISHU_HOOK", "FEISHU_WEBHOOK"):
        v = os.environ.get(key, "").strip()
        if v:
            return v
    v = (config().get("FEISHU_WEBHOOK") or "").strip()
    if v:
        return v

    p = os.path.expanduser("~/.config/dumate/notify.json")
    if os.path.exists(p):
        try:
            f = json.load(open(p, encoding="utf-8")).get("feishu") or {}
            v = f.get("webhook") or f.get("hook") or ""
            if v:
                return v
        except Exception:
            pass

    p = os.path.expanduser("~/.openclaw/openclaw.json")
    if os.path.exists(p):
        try:
            f = (json.load(open(p, encoding="utf-8")).get("channels") or {}).get("feishu") or {}
            if f.get("webhook"):
                return f["webhook"]
            for acc in (f.get("accounts") or {}).values():
                if isinstance(acc, dict) and acc.get("webhook"):
                    return acc["webhook"]
        except Exception:
            pass

    # 5) 老部署的 ocsecrets（可选依赖，新机器上没有就走不到这里，不影响）
    try:
        import ocsecrets
        v = ocsecrets.feishu_hook() or ""
        if v:
            return v
    except Exception:
        pass
    return ""


_MACHINE_ALIAS = {"DH4300PLUS": "NAS"}


def machine_name() -> str:
    """消息头里的机器名。

    硬规矩（2026-12-07 大佬定）：与 server/看板同步一律叫 ``NAS``，
    内核 hostname 是 DH4300PLUS，直接上报会被 403。
    """
    for key in ("STANDALONE_MACHINE", "ASYNC_DASHBOARD_MACHINE", "DASHBOARD_MACHINE"):
        v = os.environ.get(key, "").strip()
        if v:
            return v
    v = (config().get("MACHINE") or "").strip()
    if v:
        return v
    h = (socket.gethostname() or "").strip()
    return _MACHINE_ALIAS.get(h, h or "unknown")


def _notify_cfg() -> dict:
    """读 ~/.config/dumate/notify.json（不存在返回 {}）。"""
    p = os.path.expanduser("~/.config/dumate/notify.json")
    if not os.path.exists(p):
        return {}
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return {}


def feishu_private_chat() -> str:
    """系统告警的收件人（飞书私聊 chat_id，不是群）。

    顺序：env CRON_GUARD_FEISHU_CHAT / FEISHU_PRIVATE_CHAT → config.env
    → notify.json feishu.default_chat → feishu.open_id
    """
    for key in ("CRON_GUARD_FEISHU_CHAT", "FEISHU_PRIVATE_CHAT"):
        v = os.environ.get(key, "").strip()
        if v:
            return v
    v = (config().get("FEISHU_PRIVATE_CHAT") or config().get("ALERT_FEISHU_CHAT") or "").strip()
    if v:
        return v
    f = _notify_cfg().get("feishu") or {}
    return (f.get("default_chat") or f.get("open_id") or "").strip()


_TK = {"token": "", "exp": 0.0}


def _tenant_token(app_id: str, app_secret: str) -> str:
    """取 tenant_access_token（进程内缓存 25 分钟）。"""
    import time
    now = time.time()
    if _TK["token"] and now < _TK["exp"]:
        return _TK["token"]
    req = urllib.request.Request(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        data=json.dumps({"app_id": app_id, "app_secret": app_secret}).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    r = json.loads(urllib.request.urlopen(req, timeout=15).read().decode("utf-8", "replace"))
    if r.get("code") != 0 or not r.get("tenant_access_token"):
        raise RuntimeError("token: %s" % (r.get("msg") or r))
    _TK["token"] = r["tenant_access_token"]
    _TK["exp"] = now + 25 * 60
    return _TK["token"]


def send_feishu_private(title: str, text: str, template: str = "red",
                        timeout: int = 20) -> tuple:
    """发一条卡片到**飞书私聊**（自建应用 im/v1/messages）。

    ⚠️ 系统报警不许发群（2026-12-08 硬规矩 E）。自定义机器人 webhook
    **不看 receive_id、只会发进它绑定的群**，所以这里不走 webhook。
    凭据取 notify.json 的 feishu.app_id/app_secret + default_chat。
    返回 (ok, 说明)。
    """
    f = _notify_cfg().get("feishu") or {}
    app_id = (os.environ.get("FEISHU_APP_ID") or f.get("app_id") or "").strip()
    app_secret = (os.environ.get("FEISHU_APP_SECRET") or f.get("app_secret") or "").strip()
    chat = feishu_private_chat()
    if not (app_id and app_secret):
        return False, "飞书未发送：缺 app_id/app_secret（私聊不发 webhook）"
    if not chat:
        return False, "飞书未发送：缺私聊 chat_id（feishu.default_chat）"
    rid_type = "open_id" if chat.startswith("ou_") else "chat_id"
    card = {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
        "elements": [{"tag": "div", "text": {"tag": "lark_md", "content": text[:12000]}}],
    }
    body = {"receive_id": chat, "msg_type": "interactive",
            "content": json.dumps(card, ensure_ascii=False)}
    try:
        tok = _tenant_token(app_id, app_secret)
        req = urllib.request.Request(
            "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=%s" % rid_type,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer " + tok})
        r = json.loads(urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace"))
        if r.get("code") == 0:
            return True, "飞书私聊已发（%s）" % ((r.get("data") or {}).get("message_id") or "ok")
        return False, "飞书私聊失败：%s" % (r.get("msg") or r)
    except Exception as exc:
        return False, "飞书私聊失败：%s: %s" % (type(exc).__name__, exc)


# ──────────────────────────── 交易日历 ────────────────────────────
_CAL_CACHE = "trade_cal.json"


def _cal_path() -> str:
    return os.path.join(cache_dir("standalone"), _CAL_CACHE)


def _load_cal() -> dict:
    try:
        d = json.load(open(_cal_path(), encoding="utf-8"))
        if isinstance(d, dict) and d:
            return d
    except Exception:
        pass
    return {}


def _save_cal(d: dict) -> None:
    try:
        json.dump(d, open(_cal_path(), "w", encoding="utf-8"))
    except Exception:
        pass


def _refresh_cal() -> dict:
    """拉一次交易日历（akshare），缓存 30 天。拿不到返回 {}（调用方退化为工作日）。"""
    p = _cal_path()
    try:
        if os.path.exists(p) and (os.path.getmtime(p) >
                                  (dt.datetime.now() - dt.timedelta(days=30)).timestamp()):
            return _load_cal()
    except Exception:
        pass
    try:
        import akshare as ak
        df = ak.tool_trade_date_hist_sina()
        days = {}
        for v in df["trade_date"]:
            s = str(v).replace("-", "")[:8]
            if len(s) == 8:
                days[s] = 1
        if days:
            _save_cal(days)
            return days
    except Exception:
        pass
    return {}


def is_trade_day(day=None) -> bool:
    """是否 A 股交易日。

    顺序：DataHub 自带日历（若已安装）→ akshare 缓存 → 工作日兜底。
    """
    d = day or dt.date.today()
    if isinstance(d, str):
        d = dt.datetime.strptime(d.replace("-", "")[:8], "%Y%m%d").date()
    if d.weekday() >= 5:
        return False
    key = d.strftime("%Y%m%d")
    try:
        from data_hub.core import trade_calendar as TC      # 已安装时最准
        cal = TC.cal_days() or {}
        if key in cal:
            return int(cal[key] or 0) == 1
    except Exception:
        pass
    cal = _load_cal() or _refresh_cal()
    if cal:
        return key in cal
    return True


def prev_trade_day(day=None) -> dt.date:
    d = day or dt.date.today()
    if isinstance(d, str):
        d = dt.datetime.strptime(d.replace("-", "")[:8], "%Y%m%d").date()
    for _ in range(30):
        if is_trade_day(d):
            return d
        d -= dt.timedelta(days=1)
    return d


# ────────────────────────── 技术分析仓库 ──────────────────────────
TECH_DIST = "anchorstructor-techanly-summary"
TECH_REPO = "baizhiwei9/techAnly-summary"
TECH_MODULE = "strategies.market_tech_daily"


def as_root() -> str:
    """AnchorStructor 根目录（成员库都在它下面做兄弟目录）。

    优先级：AS_ROOT / ANCHORSTRUCTOR_ROOT → config.env 的 AS_ROOT
            → 本仓库的上一层（正常就是它）→ ~/AnchorStructor
    """
    for key in ("AS_ROOT", "ANCHORSTRUCTOR_ROOT"):
        v = os.environ.get(key, "").strip()
        if v:
            return os.path.expanduser(v)
    v = (config().get("AS_ROOT") or "").strip()
    if v:
        return os.path.expanduser(v)
    parent = os.path.dirname(ROOT)
    for name in ("techAnly-summary", "AnchorStructor"):
        if os.path.isdir(os.path.join(parent, name)):
            return parent
    return os.path.expanduser("~/AnchorStructor")


def tech_entry(extra_args=None):
    """返回能跑「大盘技术拆解」的 argv 列表（不含 python 前缀的差异已处理好）。

    优先级：
      1. 已安装的 console script `market-tech-daily`（pip install 后自带，**最可移植**）
      2. 已安装的包模块 `python -m strategies.market_tech_daily`
      3. 环境变量 / config.env 指定的 TECH_WS 源码目录
      4. 本地缓存里 clone 过的源码目录
    都不满足 → 抛错并给出 `standalone/install.sh` 的一键安装提示。
    """
    extra = list(extra_args or [])

    # 1) console script
    exe = shutil.which("market-tech-daily")
    if exe:
        return [exe] + extra

    # 2) 已安装模块
    try:
        import importlib.util as _ilu
        if _ilu.find_spec(TECH_MODULE) is not None:      # noqa: F821
            return [sys.executable, "-m", TECH_MODULE] + extra
    except Exception:
        pass

    # 3) 源码目录
    cands = []
    for key in ("TECH_WS", "TECHANLY_WS"):
        v = os.environ.get(key, "").strip()
        if v:
            cands.append(v)
    cfg = config()
    if cfg.get("TECH_WS"):
        cands.append(os.path.expanduser(cfg["TECH_WS"]))
    # AnchorStructor 布局：成员库都是同一个根下的兄弟目录
    root = as_root()
    cands += [
        os.path.join(root, "techAnly-summary"),
        os.path.expanduser("~/techAnly-summary"),
        os.path.join(os.path.dirname(workspace()), "techAnly-summary"),
    ]
    for p in cands:
        f = os.path.join(p, "strategies", "market_tech_daily.py")
        if os.path.exists(f):
            return [sys.executable, f] + extra

    raise SystemExit(
        "[standalone] 找不到「大盘技术拆解」实现。三种修法任选：\n"
        "  A) 一键安装（推荐）：bash standalone/install.sh\n"
        "  B) pip install 'anchorstructor-techanly-summary @ git+https://github.com/%s'\n"
        "  C) 把源码目录写进 standalone/config.env：TECH_WS=/path/to/techAnly-summary\n"
        "（已试：console script / %s / %s）"
        % (TECH_REPO, TECH_MODULE, [c for c in cands if c]))


# ───────────────────────────── DataHub ─────────────────────────────
def datahub_import():
    """导入 data_hub。已安装直接用；否则从 DATAHUB_WS / config.env 的目录挂 sys.path。"""
    try:
        import data_hub                       # noqa: F401
        return data_hub
    except Exception:
        pass
    cands = []
    for key in ("DATAHUB_WS", "DATAHUB_ROOT"):
        v = os.environ.get(key, "").strip()
        if v:
            cands.append(v)
    cfg = config()
    for key in ("DATAHUB_WS", "DATAHUB_ROOT"):
        if cfg.get(key):
            cands.append(os.path.expanduser(cfg[key]))
    cands += [os.path.join(as_root(), "datahub-multi-tier"),
              os.path.expanduser("~/datahub-multi-tier"),
              os.path.join(workspace(), "optstack")]
    for p in cands:
        if os.path.isdir(os.path.join(p, "data_hub")) and p not in sys.path:
            sys.path.insert(0, p)
            try:
                import data_hub               # noqa: F401
                return data_hub
            except Exception:
                continue
    raise ImportError(
        "data_hub 不可用：pip install 'anchorstructor-datahub @ git+https://github.com/"
        "baizhiwei9/datahub-multi-tier' 或在 config.env 设 DATAHUB_WS=/path")


# ───────────────────────── 一键部署辅助 ─────────────────────────
def _safe_extract_tar(tf: tarfile.TarFile, dest_dir: str) -> None:
    """解压前校验成员路径，防 tar-slip（Python 3.10 没有 filter= 参数）。"""
    dest = os.path.realpath(dest_dir)
    for m in tf.getmembers():
        name = m.name
        if os.path.isabs(name) or name.startswith(("/", "\\")):
            raise RuntimeError("tar 成员使用绝对路径：%s" % name)
        target = os.path.realpath(os.path.join(dest, name))
        if target != dest and not target.startswith(dest + os.sep):
            raise RuntimeError("tar 成员越出目标目录：%s" % name)
        if m.issym() or m.islnk():
            link = os.path.realpath(os.path.join(os.path.dirname(target), m.linkname))
            if link != dest and not link.startswith(dest + os.sep):
                raise RuntimeError("tar 链接越出目标目录：%s -> %s" % (name, m.linkname))
    if hasattr(tarfile, "data_filter"):   # 3.11.4+/3.12 再叠一层
        tf.extractall(dest_dir, filter="data")
    else:
        tf.extractall(dest_dir)


def fetch_repo_tarball(repo: str, dest_dir: str, ref: str = "main",
                       token: str = "") -> str:
    """下载 GitHub tarball 并解压到 dest_dir，返回解压根目录。

    token 为空时尝试 config.env 的 GH_TOKEN / GITHUB_TOKEN（私有库需要）。
    """
    token = token or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") \
        or config().get("GH_TOKEN") or config().get("GITHUB_TOKEN") or ""
    url = "https://api.github.com/repos/%s/tarball/%s" % (repo, ref)
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "standalone-deploy"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    raw = urllib.request.urlopen(req, timeout=180).read()
    os.makedirs(dest_dir, exist_ok=True)
    for old in os.listdir(dest_dir):
        p = os.path.join(dest_dir, old)
        shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
        _safe_extract_tar(tf, dest_dir)
    entries = [e for e in os.listdir(dest_dir) if os.path.isdir(os.path.join(dest_dir, e))]
    if not entries:
        raise RuntimeError("tarball 解压后为空：%s" % repo)
    return os.path.join(dest_dir, entries[0])


def git_cli_available() -> bool:
    return shutil.which("git") is not None


def run(cmd, **kw):
    kw.setdefault("check", False)
    return subprocess.run(cmd, **kw)
