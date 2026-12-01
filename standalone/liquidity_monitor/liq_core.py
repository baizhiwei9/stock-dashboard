# -*- coding: utf-8 -*-
"""货币流动性核心逻辑（case/liquidity_monitor 专用）

来源：原 `scripts/ops/liquidity_monitor.py`（2026-12-01 收进 dashboard 任务框架）。
**只保留取数与计算**，推送交给框架的 dispatch 阶段（data_hub.notify）。

数据源：
  - 央行官网 PBC.gov.cn：公开市场操作 OMO / MLF
  - tushare pro：SHIBOR / 回购利率 / LPR
"""
import os, sys, socket, warnings, json, time, re
from datetime import datetime, date, timedelta

import numpy as np
import pandas as pd
import requests
import tushare as ts

warnings.filterwarnings('ignore')

# ── 强制IPv4 ──────────────────────────────────────────────
_orig_gi = socket.getaddrinfo
def _v4_gi(*args, **kw):
    try: return _orig_gi(*args, family=socket.AF_INET, **kw)
    except: return _orig_gi(*args, **kw)
socket.getaddrinfo = _v4_gi

# ── 配置 ───────────────────────────────────────────────────
# 2026-12-02：根目录改为 env 驱动（standalone 换机部署），默认沿用老路径。
WORKSPACE  = (os.environ.get('OPENCLAW_WORKSPACE')
              or os.environ.get('STANDALONE_WORKSPACE')
              or os.environ.get('WORKSPACE')
              or os.path.expanduser('~/.openclaw/workspace'))
DATA_DIR   = os.path.join(WORKSPACE, 'data')
# 2026-12-01：不再硬编码 webhook（避免入库泄露）；统一走 DataHub 通知库
FEISHU_WEBHOOK = os.environ.get("LIQUIDITY_FEISHU_WEBHOOK", "")
PBC_BASE   = 'https://www.pbc.gov.cn'
POLICY_RATE = 1.50   # 7天逆回购政策利率（%）
LPR_1Y_POLICY = 3.10 # 1年期LPR政策利率（%）

# ── 统一数据层（SQLite）：优先读 data/market.db，过期才回源 ──
# 见 bin/marketdb.py（schema） / bin/marketdb_fetch.py（采集） / bin/dbread.py（读库适配）
sys.path.insert(0, os.path.join(WORKSPACE, 'bin'))
try:
    import dbread as D
    USE_DB = True
except Exception as _e:
    D = None
    USE_DB = False
    print(f'[liquidity_monitor] 数据层不可用（{_e!r}），回退直连')

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36',
    'Accept-Encoding': 'gzip, deflate',
    'Accept-Language': 'zh-CN,zh;q=0.9',
}

_TS_PROXY_URL = "https://ttx.dailyfetch.top/"
_TS_OFFICIAL_ENVS = ("TUSHARE_OFFICIAL_TOKEN", "TS_OFFICIAL_TOKEN")
_TS_PROXY_ENVS = ("TUSHARE_TOKEN", "TS_TOKEN", "TS_PROXY_TOKEN", "TUSHARE_PROXY_TOKEN")


def _app_secrets():
    """case/_lib/app_secrets（secrets.json 单一真源）；取不到返回 None。"""
    try:
        _lib = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "case", "_lib")
        if _lib not in sys.path:
            sys.path.insert(0, _lib)
        import app_secrets
        return app_secrets
    except Exception:
        return None


def _resolve_ts_cred():
    """返回 (token, http_url)。绝不把 token 写进仓库。

    tushare 的 token 必须与端点配对：官方 token 只认默认端点，代理 token
    （secrets.json 的 tushare.token，也是 DataHub 里的那一把）只认
    ttx.dailyfetch.top。混用会报「您的token不对」。
    """
    for _n in _TS_OFFICIAL_ENVS:
        _v = (os.environ.get(_n) or "").strip()
        if _v:
            return _v, None
    for _n in _TS_PROXY_ENVS:
        _v = (os.environ.get(_n) or "").strip()
        if _v:
            return _v, _TS_PROXY_URL
    _sec = _app_secrets()
    if _sec is not None:
        try:
            _v = str(_sec.get("tushare.official_token", "") or "").strip()
            if _v:
                return _v, None
            _v = str(_sec.get("tushare.token", "") or "").strip()
            if _v:
                return _v, _TS_PROXY_URL
        except Exception:
            pass
    try:
        from data_hub.core.credentials import get_tushare_token
        _v = (get_tushare_token() or "").strip()
        if _v:
            return _v, _TS_PROXY_URL
    except Exception:
        pass
    return "", None


_pro = None
def get_pro():
    global _pro
    if _pro is None:
        _tok, _url = _resolve_ts_cred()
        if not _tok:
            raise RuntimeError(
                "缺少 tushare token：请设 TUSHARE_OFFICIAL_TOKEN / TUSHARE_TOKEN，"
                "或在 secrets.json 配置 tushare.official_token / tushare.token")
        _pro = ts.pro_api(_tok)
        if _url:
            _pro._DataApi__http_url = _url
    return _pro

# ═══════════════════════════════════════════════════════════════
#  一、央行官网数据（PBC.gov.cn）
# ═══════════════════════════════════════════════════════════════

def _fetch_text(url):
    r = requests.get(url, timeout=15, headers=HEADERS, verify=False)
    return r.content.decode('utf-8', errors='replace')

def _extract_money(text):
    ms = re.findall(r'([\d,\.]+)\s*亿元', text)
    return [float(m.replace(',', '')) for m in ms]

def _extract_rate(text):
    rs = re.findall(r'(\d+\.\d+)\s*%', text)
    return [float(r) for r in rs]

def _parse_omo_article(url):
    text = _fetch_text(url)
    result = {}

    dm = re.search(r'(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日', text)
    if dm:
        result['date'] = f"{dm.group(1)}-{dm.group(2).zfill(2)}-{dm.group(3).zfill(2)}"

    title_m = re.search(r'<title>([^<]+)</title>', text)
    title = title_m.group(1) if title_m else ''
    result['title'] = title.strip()

    if '逆回购' in title:
        result['type'] = '逆回购'
        am = re.search(r'开展了\s*([\d,\.]+)\s*亿元\s*(\d+)\s*天期逆回购', text)
        if am:
            result['omo_amount'] = float(am.group(1).replace(',', ''))
            result['term'] = int(am.group(2))
        rm = re.search(r'(\d+\.\d+)\s*%\s*([\d,\.]+)\s*亿元', text)
        if rm:
            result['omo_rate'] = float(rm.group(1))
        if 'omo_rate' not in result:
            rates = re.findall(r'(\d+\.\d+)\s*%\s*([\d,\.]+)\s*亿', text)
            if rates:
                result['omo_rate'] = float(rates[0][0])
    elif '买断式' in title:
        result['type'] = '买断式逆回购'
        am = re.search(r'开展了\s*([\d,\.]+)\s*亿元\s*(\d+)\s*天期买断式', text)
        if am:
            result['omo_amount'] = float(am.group(1).replace(',', ''))
            result['term'] = int(am.group(2))
    elif '国库现金' in title:
        result['type'] = '国库现金定存'
        am = re.search(r'实施了\s*([\d,\.]+)\s*亿元', text)
        if am:
            result['omo_amount'] = float(am.group(1).replace(',', ''))

    details = re.findall(r'(7天|14天|28天|91天|182天)\s*([\d\.]+)\s*%\s*([\d,\.]+)\s*亿', text)
    if details:
        result['details'] = [{'term': d[0], 'rate': float(d[1]), 'amount': float(d[2].replace(',',''))} for d in details]
        if 'omo_rate' not in result and details:
            result['omo_rate'] = float(details[0][1])

    return result

def fetch_latest_omo(n=5):
    """央行 OMO 公告（优先读 data/market.db 的 cn.pbc.omo.amount/rate）"""
    if USE_DB:
        try:
            recs = D.pbc_omo(n)
            if recs:
                return [{'date': x['date'], 'amount': x['amount'], 'rate': x.get('rate'),
                         'type': '逆回购', 'term': 7,
                         'omo_amount': x['amount'], 'omo_rate': x.get('rate')}
                        for x in recs]
        except Exception as e:
            print(f'[omo] 库读取失败，回源: {e!r}')
    r = requests.get(PBC_BASE + '/zhengcehuobisi/125207/125213/125431/125475/index.html',
                     timeout=15, headers=HEADERS, verify=False)
    links = re.findall(r'href=["\'](/zhengcehuobisi/125207/125213/125431/125475/\d+//index\.html)["\']', r.text)
    links = sorted(set(links), reverse=True)[:n]
    results = []
    for link in links:
        url = PBC_BASE + link
        try:
            info = _parse_omo_article(url)
            results.append({
                'date': info.get('date'),
                'url': url,
                'type': info.get('type', '未知'),
                'omo_amount': info.get('omo_amount'),
                'omo_rate': info.get('omo_rate'),
                'term': info.get('term'),
                'summary': info.get('summary', ''),
                'title': info.get('title', ''),
            })
        except Exception as e:
            results.append({'date': '', 'url': url, 'error': str(e)})
        time.sleep(0.3)
    return results

def fetch_latest_mlf():
    r = requests.get(PBC_BASE + '/', timeout=15, headers=HEADERS, verify=False)
    links = re.findall(r'href=["\'](/zhengcehuobisi/125207/125213/125431/125469/\d+/index\.html)["\']', r.text)
    results = []
    for link in links[:3]:
        url = PBC_BASE + link
        try:
            text2 = _fetch_text(url)
            title_m = re.search(r'<title>([^<]+)</title>', text2)
            title = title_m.group(1) if title_m else ''
            amounts = _extract_money(text2)
            rates = _extract_rate(text2)
            dm = re.search(r'(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日', text2)
            d = f"{dm.group(1)}-{dm.group(2).zfill(2)}-{dm.group(3).zfill(2)}" if dm else ''
            results.append({'title': title, 'date': d, 'amounts': amounts, 'rates': rates, 'url': url})
        except Exception as e:
            results.append({'error': str(e)})
        time.sleep(0.3)
    return results

# ═══════════════════════════════════════════════════════════════
#  二、tushare 数据（替代 akshare）
# ═══════════════════════════════════════════════════════════════

def fetch_shibor():
    """获取SHIBOR数据（优先读 data/market.db，过期才回源 tushare）"""
    if USE_DB:
        try:
            df = D.shibor_df(days=400)
            if not df.empty:
                return df.tail(5)
        except Exception as e:
            print(f'[shibor] 库读取失败，回源: {e!r}')
    pro = get_pro()
    df = pro.shibor()
    df['date'] = pd.to_datetime(df['date'])
    return df.sort_values('date').tail(5)


def fetch_repo_rate():
    """获取质押式回购利率（优先读库，回源 tushare repo_daily）"""
    if USE_DB:
        try:
            rows001 = D.repo_rate('R001', days=30)
            rows007 = D.repo_rate('R007', days=30)
            if rows001 or rows007:
                recs = []
                if rows001:
                    d, v = rows001[-1]
                    recs.append({'ts_code': 'R001.IB', 'close': v, 'trade_date': pd.to_datetime(d)})
                if rows007:
                    d, v = rows007[-1]
                    recs.append({'ts_code': 'R007.IB', 'close': v, 'trade_date': pd.to_datetime(d)})
                return pd.DataFrame(recs)
        except Exception as e:
            print(f'[repo] 库读取失败，回源: {e!r}')
    pro = get_pro()
    today_str = date.today().strftime('%Y%m%d')
    start = (date.today() - timedelta(days=7)).strftime('%Y%m%d')
    df = pro.query('repo_daily', start_date=start, end_date=today_str)
    df = df[df['ts_code'].str.contains('R00[17]')]
    if df.empty:
        return pd.DataFrame()
    df['trade_date'] = pd.to_datetime(df['trade_date'])
    df = df.sort_values(['ts_code', 'trade_date']).groupby('ts_code').tail(1).reset_index(drop=True)
    return df


def fetch_interbank():
    """银行间加权平均利率（≈DR001）：优先读库（R001 代理）"""
    if USE_DB:
        try:
            rows = D.repo_rate('R001', days=30)
            if rows:
                df = pd.DataFrame([{'trade_date': pd.to_datetime(d), 'close': v}
                                   for d, v in rows])
                return df.sort_values('trade_date').tail(5)
        except Exception as e:
            print(f'[interbank] 库读取失败，回源: {e!r}')
    pro = get_pro()
    today_str = date.today().strftime('%Y%m%d')
    start = (date.today() - timedelta(days=30)).strftime('%Y%m%d')
    df = pro.query('repo_daily', start_date=start, end_date=today_str)
    df_r001 = df[df['ts_code'] == 'R001.IB'].copy()
    if df_r001.empty:
        return pd.DataFrame()
    df_r001['trade_date'] = pd.to_datetime(df_r001['trade_date'])
    return df_r001.sort_values('trade_date').tail(5)


def fetch_lpr():
    """获取LPR数据（优先读库，回源 tushare shibor_lpr）"""
    if USE_DB:
        try:
            df = D.lpr_df()
            if not df.empty:
                return df.tail(5)
        except Exception as e:
            print(f'[lpr] 库读取失败，回源: {e!r}')
    pro = get_pro()
    df = pro.query('shibor_lpr')
    df['date'] = pd.to_datetime(df['date'])
    return df.sort_values('date').tail(5)

# ═══════════════════════════════════════════════════════════════
#  三、核心函数
# ═══════════════════════════════════════════════════════════════

def get_latest_row(df, date_col):
    df = df.sort_values(date_col)
    return df.iloc[-1]

def calc_bp(rate, policy):
    return round((rate - policy) * 100, 1)

def trend(series, n=3):
    vals = series.dropna().tail(n).values
    if len(vals) < 2: return '持平'
    delta = vals[-1] - vals.mean()
    if delta > 0.5: return '↑上行'
    if delta < -0.5: return '↓下行'
    return '→平稳'

def judge_money_market(dr001, dr007, on, fr007):
    scores = []
    dev = abs(dr007 - POLICY_RATE)
    if dev < 10: scores.append('宽松')
    elif dev < 30: scores.append('中性')
    else: scores.append('收紧')
    if on < 1.5: scores.append('宽松')
    elif on > 2.5: scores.append('紧张')
    if fr007 < 1.8: scores.append('宽松')
    elif fr007 > 2.5: scores.append('偏紧')
    宽松 = sum(1 for s in scores if '宽松' in s)
    偏紧 = sum(1 for s in scores if '紧' in s)
    if 宽松 >= 3: return '宽松延续'
    if 偏紧 >= 2: return '边际收紧'
    return '待观察'

# ═══════════════════════════════════════════════════════════════
#  四、报告生成
# ═══════════════════════════════════════════════════════════════

def build_report():
    today_d = date.today()
    today_str = today_d.strftime('%Y-%m-%d')
    lines = [f"【每日货币流动性日报】{today_str}", "=" * 52]

    # ── OMO ──────────────────────────────────────────────
    try:
        omo_list = fetch_latest_omo(n=5)
        latest_omo = next((r for r in omo_list if r.get('date')), None)
        if latest_omo:
            d = latest_omo
            lines.append(f"\n【一、公开市场操作(OMO)】({d.get('date','')})")
            if d.get('omo_amount'):
                lines.append(f"  操作类型: {d['type']}")
                lines.append(f"  投放量: {d['omo_amount']:.0f}亿元")
                if d.get('omo_rate'):
                    lines.append(f"  中标利率: {d['omo_rate']:.2f}%")
                if d.get('term'):
                    lines.append(f"  期限: {d['term']}天")
            total_5d = sum(r.get('omo_amount', 0) or 0 for r in omo_list)
            lines.append(f"  近5交易日逆回购合计: {total_5d:.0f}亿元")
            omo_str = f"净投放{total_5d:.0f}亿元" if total_5d > 0 else f"净回笼{abs(total_5d):.0f}亿元"
            lines.append(f"  判断: {omo_str}")
            omo_net = total_5d
        else:
            lines.append(f"\n【一、公开市场操作】获取失败（央行网站无最新公告）")
            omo_net = None
    except Exception as e:
        lines.append(f"\n【一、公开市场操作】错误: {e}")
        omo_net = None

    # ── SHIBOR ──────────────────────────────────────────
    on = r7d = r3m = r1y = None
    try:
        sh = fetch_shibor()
        lat = get_latest_row(sh, 'date')
        pre = sh.iloc[-2] if len(sh) >= 2 else lat
        on  = float(lat['on']);   on_chg  = round((lat['on'] - pre['on']) * 100, 1)
        r7d = float(lat['1w']);   r7d_chg = round((lat['1w'] - pre['1w']) * 100, 1)
        r14 = float(lat['2w'])
        r1m = float(lat['1m'])
        r3m = float(lat['3m']);   r3m_chg = round((lat['3m'] - pre['3m']) * 100, 1)
        r1y = float(lat['1y']);   r1y_chg = round((lat['1y'] - pre['1y']) * 100, 1)
        sh_date = str(lat['date'].date())

        lines.append(f"\n【二、SHIBOR基准利率】({sh_date})")
        lines.append(f"  O/N(隔夜): {on:.3f}%  {trend(sh['on'])}  {on_chg:+.1f}bp")
        lines.append(f"  1W(1周):   {r7d:.3f}%  {trend(sh['1w'])}  {r7d_chg:+.1f}bp")
        lines.append(f"  2W(2周):   {r14:.3f}%")
        lines.append(f"  1M(1月):   {r1m:.3f}%")
        lines.append(f"  3M(3月):   {r3m:.3f}%  {trend(sh['3m'])}  {r3m_chg:+.1f}bp")
        lines.append(f"  1Y(1年):   {r1y:.3f}%  {trend(sh['1y'])}  {r1y_chg:+.1f}bp")
    except Exception as e:
        lines.append(f"\n【二、SHIBOR】获取失败: {e}")

    # ── 回购利率 ──────────────────────────────────────
    fr001 = fr007 = None
    try:
        repo = fetch_repo_rate()
        if not repo.empty:
            r001 = repo[repo['ts_code'] == 'R001.IB']
            r007 = repo[repo['ts_code'] == 'R007.IB']
            if not r001.empty:
                fr001 = float(r001.iloc[-1]['close'])
                lines.append(f"\n【三、质押式回购加权平均】")
                lines.append(f"  R001(1天):  {fr001:.3f}%")
            if not r007.empty:
                fr007 = float(r007.iloc[-1]['close'])
                lines.append(f"  R007(7天):  {fr007:.3f}%  偏离政策利率 {calc_bp(fr007, POLICY_RATE):+.0f}bp")
            if not r007.empty and not r001.empty:
                lines.append(f"  数据日期: {str(r007.iloc[-1]['trade_date'].date())}")
        else:
            lines.append(f"\n【三、质押式回购】暂无可用的回购数据")
    except Exception as e:
        lines.append(f"\n【三、质押式回购】失败: {e}")

    # ── 银行间加权平均(DR近似) ─────────────────────────
    dr = dr_chg = None
    try:
        ib = fetch_interbank()
        if not ib.empty and len(ib) >= 2:
            lat_i = ib.iloc[-1]
            dr = float(lat_i['close'])
            dr_chg = round((lat_i['close'] - ib.iloc[-2]['close']) * 100, 1)
            lines.append(f"\n【四、银行间加权平均利率(≈DR001)】")
            lines.append(f"  加权平均: {dr:.3f}%  较上日 {dr_chg:+.1f}bp ({str(lat_i['trade_date'].date())})")
        elif not ib.empty:
            dr = float(ib.iloc[-1]['close'])
            lines.append(f"\n【四、银行间加权平均利率(≈DR001)】")
            lines.append(f"  加权平均: {dr:.3f}% ({str(ib.iloc[-1]['trade_date'].date())})")
        else:
            lines.append(f"\n【四、银行间利率】暂无数据")
    except Exception as e:
        lines.append(f"\n【四、银行间利率】失败: {e}")

    # ── NCD同业存单(代理) ─────────────────────────────
    ncd_rate = ncd_chg = ncd_date = None
    try:
        # 用 SHIBOR 1Y 作为 AAA 同业存单利率的近似代理
        sh = fetch_shibor()
        if not sh.empty:
            lat_n = get_latest_row(sh, 'date')
            ncd_rate = float(lat_n['1y'])
            prev_n = sh.iloc[-2] if len(sh) >= 2 else lat_n
            ncd_chg = round((lat_n['1y'] - prev_n['1y']) * 100, 1)
            ncd_date = str(lat_n['date'].date())
            ncd_trend = '↑上行' if ncd_chg > 1 else ('↓下行' if ncd_chg < -1 else '→平稳')
            lines.append(f"\n【五、一年期AAA同业存单利率(NCD近似)】")
            lines.append(f"  利率(≈SHIBOR 1Y): {ncd_rate:.3f}%  {ncd_trend}  较上日 {ncd_chg:+.1f}bp ({ncd_date})")
        else:
            lines.append(f"\n【五、NCD同业存单】数据获取失败")
    except Exception as e:
        lines.append(f"\n【五、NCD同业存单】失败: {e}")

    # ── MLF ────────────────────────────────────────────
    try:
        mlf_list = fetch_latest_mlf()
        if mlf_list and 'error' not in mlf_list[0]:
            m = mlf_list[0]
            lines.append(f"\n【六、MLF中期借贷便利】")
            lines.append(f"  最新公告: {m.get('title','N/A')} ({m.get('date','')})")
            amounts = m.get('amounts', [])
            rates = m.get('rates', [])
            if amounts:
                lines.append(f"  金额: {amounts[0]:.0f}亿元")
            if rates:
                lines.append(f"  利率: {rates[0]:.2f}%")
        else:
            lines.append(f"\n【六、MLF】暂未获取到数据")
    except Exception as e:
        lines.append(f"\n【六、MLF】失败: {e}")

    # ── LPR ────────────────────────────────────────────
    lpr1y = lpr5y = None
    try:
        lpr = fetch_lpr()
        if not lpr.empty:
            lat_l = get_latest_row(lpr, 'date')
            lpr1y = float(lat_l['1y'])
            lpr5y = float(lat_l['5y'])
            lpr_date = str(lat_l['date'].date())
            lines.append(f"\n【七、贷款市场报价利率(LPR)】({lpr_date})")
            lines.append(f"  1YLPR: {lpr1y:.2f}%  较政策利率 {calc_bp(lpr1y, LPR_1Y_POLICY):+.0f}bp")
            lines.append(f"  5YLPR: {lpr5y:.2f}%")
        else:
            lines.append(f"\n【七、LPR】暂无数据")
    except Exception as e:
        lines.append(f"\n【七、LPR】失败: {e}")

    # ── 综合判断 ───────────────────────────────────────
    judgment = judge_money_market(
        dr if dr else 1.5,
        r7d if r7d else 1.5,
        on if on else 1.5,
        fr007 if fr007 else (r7d if r7d else 1.5)
    )
    j_map = {'宽松延续': '🟢', '边际收紧': '🔴', '待观察': '🟡'}
    lines.append(f"\n【综合判断】{j_map.get(judgment,'⚪')} {judgment}")
    if dr and r7d:
        lines.append(f"  DR001 ≈ {dr:.3f}% | DR007 ≈ {r7d:.3f}% | 偏离 {calc_bp(r7d, POLICY_RATE):+.0f}bp")

    lines.append("\n" + "=" * 52)
    lines.append("数据来源：央行官网 PBC.gov.cn | tushare pro | SHIBOR")

    return "\n".join(lines), {
        'omo_net': omo_net,
        'on': on, 'r7d': r7d, 'r3m': r3m, 'r1y': r1y,
        'fr001': fr001, 'fr007': fr007,
        'dr': dr, 'dr_chg': dr_chg if dr_chg else 0,
        'lpr1y': lpr1y, 'lpr5y': lpr5y,
        'ncd_rate': ncd_rate, 'ncd_chg': ncd_chg,
        'judgment': judgment,
    }

# ═══════════════════════════════════════════════════════════════
#  主入口
# ═══════════════════════════════════════════════════════════════

def main():
    print("=" * 52)
    print("💧 每日货币流动性监控 v3 (tushare)")
    print("=" * 52)
    report, data = build_report()
    print("\n" + report)
    return report, data

if __name__ == '__main__':
    main()
