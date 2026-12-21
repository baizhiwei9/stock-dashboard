# -*- coding: utf-8 -*-
import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
"""两融余额活跃度监控 - 配置

活跃度 = 全市场两融余额 / 全A总市值（日频）。
数据: tushare 代理（margin 沪深北三所 + daily_basic 全A市值逐日求和）。
邮件: 复用 macro_monthly_report 工程的 pusher（dws 主通道 + 163 SMTP 回退）。
规则: ① 同周同比变化 |Δ| > 30%  → 告警
      ② 历史经验分位 <= 20% 或 >= 80% → 告警
      任一触发发邮件，均未触发静默。
"""
import os

WS = (WS + "")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")

# ---- tushare（复用 15k 积分代理；token 优先环境变量，其次既有 ts_config.py，本工程不新落盘密钥）----
TS_TOKEN_ENV = "TUSHARE_TOKEN"
TS_HTTP_URL = "https://ttx.dailyfetch.top/"
LEGACY_TS_CONFIG = os.path.join(
    WS, "ses_gffe5f86bdd5bfffeXHo4SFOaOa2sWG", "pylibs", "ts_config.py")


def get_tushare_token():
    tok = os.environ.get(TS_TOKEN_ENV, "").strip()
    if tok:
        return tok
    try:
        with open(LEGACY_TS_CONFIG, encoding="utf-8") as f:
            src = f.read()
        import re
        m = re.search(r"TS_TOKEN\s*=\s*['\"]([^'\"]+)['\"]", src)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


# ---- 邮件：复用宏观月报工程 pusher ----
MACRO_REPORT_DIR = os.path.join(WS, "macro_monthly_report")
EMAIL_SUBJECT_PREFIX = "【两融余额活跃度】"

# ---- 规则参数 ----
YOY_CHANGE_LIMIT = 0.30      # 同周同比变化阈值（绝对变化率），默认 ±30%
PCTILE_LOW = 20.0            # 低分位阈值
PCTILE_HIGH = 80.0           # 高分位阈值

# ---- 缓存与状态 ----
CACHE_FILE = os.path.join(DATA_DIR, "rzrq_activity_daily.csv")
STATE_FILE = os.path.join(DATA_DIR, "rzrq_alert_state.json")
MCAP_PROGRESS_FILE = os.path.join(DATA_DIR, "mcap_progress.csv")  # 市值逐日拉取断点续传

# 默认历史回填起点（两融余额 2010 年才起步，保证分位稳健建议 2015 起；可 --since 调整）
DEFAULT_SINCE = "2015-01-01"


def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)