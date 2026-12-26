# -*- coding: utf-8 -*-
import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
"""两融余额活跃度监控 - 主程序

活跃度 = 全市场两融余额(亿元) / 全A总市值(亿元)，日频。
异常规则（任一命中发邮件，均未命中静默）：
  ① 同周同比：最新活跃度 相对 去年同一 ISO 周最后一个交易日的活跃度，
     变化率 < -30% 或 > +30%  → 告警
  ② 历史分位：最新活跃度处于全历史经验分位的 20% 以下或 80% 以上 → 告警
用法：
  python rzrq_monitor.py            # 正常运行（触发才发邮件）
  python rzrq_monitor.py --dry-run  # 只计算打印，不发送
  python rzrq_monitor.py --since 2020-01-01   # 指定历史回填起点
  也可从外部调用 run(since, dry_run, force) 复用（tucker 工程入口已接入）。
"""
import argparse
import datetime
import importlib.util
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rzrq_config import (CACHE_FILE, EMAIL_SUBJECT_PREFIX, MACRO_REPORT_DIR,
                         PCTILE_HIGH, PCTILE_LOW, STATE_FILE,
                         YOY_CHANGE_LIMIT, ensure_dirs)
from rzrq_data_fetcher import (init_pro, latest_trade_date, load_cache,
                               update_cache)

# 复用宏观月报工程的双通道邮件（dws 主通道 + 163 SMTP 回退）
sys.path.insert(0, MACRO_REPORT_DIR)
from pusher import send_email  # noqa: E402


def iso_week_key(date_str):
    d = datetime.date.fromisoformat(date_str)
    y, w, _ = d.isocalendar()
    return (y, w)


def rolling_yoy(df, limit=YOY_CHANGE_LIMIT):
    """同周同比：对每个交易日找去年同一 ISO 周最后一个交易日，计算变化率。"""
    df = df.copy()
    df['iso'] = df['trade_date'].apply(iso_week_key)
    week_last = {}
    for _, r in df.iterrows():
        week_last[r['iso']] = r['activity']  # 序列升序，自然覆盖为该周最后一个
    df['yoy_activity'] = df['iso'].map(
        lambda k: week_last.get((k[0] - 1, k[1])))
    df['yoy_chg'] = (df['activity'] - df['yoy_activity']) / df['yoy_activity']
    return df


def percentile_rank(series, value):
    if len(series) == 0:
        return None
    below = (series <= value).sum()
    return below * 100.0 / len(series)


# ---------------- 飞书推送（复用已有 webhook 配置，不新造凭据） ----------------
def _feishu_hook():
    """读取已有飞书配置中的 webhook；无配置则返回环境变量，再没有返回 None。"""
    try:
        for cand in [
            (WS + "/ses_gffe5fb973b4beffe8IdHR8Rmy21klf/feishu_config.py"),
            os.path.expanduser("~/.dumate-config/feishu_config.py"),
        ]:
            if os.path.exists(cand):
                spec = importlib.util.spec_from_file_location("feishu_cfg", cand)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                if getattr(mod, "WEBHOOK_URL", ""):
                    return mod.WEBHOOK_URL
    except Exception:
        pass
    return os.environ.get("FEISHU_HOOK", "")


def _md(s):
    return {'tag': 'div', 'text': {'tag': 'lark_md', 'content': s}}


def build_feishu_payload(ltd, row, act, pct, yoy_chg, yoy_base, n_hist,
                         trig_txt, trig):
    """构造两融活跃度快照卡片 payload。"""
    tpl = 'red' if trig else 'blue'
    lines = [
        f'**最新交易日**：{ltd}',
        f'**活跃度（两融余额/全A市值）**：{act*100:.3f}%　**历史分位**：{pct:.1f}%（窗口 {n_hist} 个交易日）',
    ]
    if yoy_chg is not None:
        lines.append(f'**同周同比**（去年同ISO周 {yoy_base*100:.3f}%）：{yoy_chg*100:+.2f}%')
    else:
        lines.append('同周同比：无去年同周数据')
    lines.append(f'两融余额：**{row["margin_balance"]:.2f} 亿元**｜全A总市值：{row["market_cap"]:.0f} 亿元')
    elements = [_md(l) for l in lines]
    elements.append({'tag': 'hr'})
    elements.append(_md('触发：' + ('；'.join(trig_txt) if trig_txt else '**无（静默）**')))
    elements.append({'tag': 'note',
                     'elements': [{'tag': 'plain_text',
                                   'content': '数据来源：tushare（两融余额=沪深北交易所融资融券合计；全A市值=逐日求和）。规则化快照，非投资建议。'}]})
    return {
        'msg_type': 'interactive',
        'card': {
            'config': {'wide_screen_mode': True},
            'header': {'template': tpl,
                       'title': {'tag': 'plain_text',
                                 'content': f'【两融余额活跃度】{ltd} | {"触发" if trig else "正常"}'}},
            'elements': elements,
        },
    }


def push_feishu(payload, label='rzrq'):
    """推送飞书卡片（自建应用通道 app-only；webhook 已关停）。"""
    import os as _os, sys as _sys
    d = _os.path.dirname(_os.path.abspath(__file__))
    for _ in range(8):
        cand = _os.path.join(d, 'case', '_lib', 'feishu_push.py')
        if _os.path.isfile(cand):
            lib = _os.path.dirname(cand)
            if lib not in _sys.path:
                _sys.path.insert(0, lib)
            break
        parent = _os.path.dirname(d)
        if parent == d:
            break
        d = parent
    try:
        from feishu_push import app_post
        resp = app_post(payload, timeout=15)
        ok = bool(resp.ok)
        print(f'[feishu] {label} 推送{"成功" if ok else "失败: " + str(resp.json())}',
              flush=True)
        return ok
    except Exception as e:
        print(f'[feishu] 推送异常: {e}', flush=True)
        return False


def run(since=None, dry_run=False, force=False, feishu=True, max_mcap_days=None):
    """两融余额活跃度监控主逻辑；返回退出码（0 正常/静默，1 失败）。"""
    ensure_dirs()
    pro = init_pro()
    df = update_cache(pro, since=since, max_mcap_days=max_mcap_days)
    if df is None or len(df) == 0:
        print('[监控] 缓存未就绪（回填进行中，进度见 data/mcap_progress.csv）')
        return 1

    ltd = latest_trade_date(pro)
    last = df[df['trade_date'] == ltd]
    if last.empty:
        # 最新交易日数据可能尚未入库，取缓存最后一个
        last = df.tail(1)
        ltd = last.iloc[0]['trade_date']
    row = last.iloc[0]
    act = row['activity']
    if act is None or act != act:  # NaN（当日数据未入库），回退到最近有效日
        valid = df[df['activity'].notna()]
        if valid.empty:
            print('[监控] 无有效活跃度数据，跳过')
            return 1
        row = valid.iloc[-1]
        ltd = row['trade_date']
        act = row['activity']
        print(f'[监控] 最新交易日 {last.iloc[0]["trade_date"]} 数据缺失，回退到 {ltd}')

    # 历史分位（全部可得历史，不含未来）
    hist = df[df['trade_date'] <= ltd]['activity'].dropna()
    pct = percentile_rank(hist, act)

    # 同周同比
    df2 = rolling_yoy(df[df['trade_date'] <= ltd])
    r2 = df2[df2['trade_date'] == ltd]
    yoy_chg = r2.iloc[0]['yoy_chg'] if len(r2) and r2.iloc[0]['yoy_activity'] is not None else None
    yoy_base = r2.iloc[0]['yoy_activity'] if len(r2) else None

    trig_yoy = (yoy_chg is not None
                and (yoy_chg < -YOY_CHANGE_LIMIT or yoy_chg > YOY_CHANGE_LIMIT))
    trig_pct = pct is not None and (pct <= PCTILE_LOW or pct >= PCTILE_HIGH)
    trig = trig_yoy or trig_pct

    print('== 两融余额活跃度快照 ==')
    print(f'最新交易日: {ltd}')
    print(f'两融余额: {row["margin_balance"]:.2f} 亿元 | 全A总市值: {row["market_cap"]:.0f} 亿元')
    print(f'活跃度: {act*100:.3f}%')
    if yoy_chg is not None:
        print(f'同周同比(去年同ISO周 {yoy_base*100:.3f}%): {yoy_chg*100:+.2f}%')
    else:
        print('同周同比: 无去年同周数据')
    print(f'历史分位: {pct:.1f}% (窗口 {len(hist)} 个交易日)')
    trig_txt = []
    if trig_yoy:
        trig_txt.append(f'同周同比变化 {yoy_chg*100:+.2f}% (|Δ|>{YOY_CHANGE_LIMIT*100:.0f}%)')
    if trig_pct:
        trig_txt.append(f'历史分位 {pct:.1f}% (<={PCTILE_LOW:.0f}% 或 >={PCTILE_HIGH:.0f}%)')
    print('触发: ' + ('; '.join(trig_txt) if trig_txt else '无（静默）'))

    if dry_run:
        print('[监控] dry-run，不发送')
        return 0

    # 飞书快照卡片（每次运行均推送，告警状态在卡片内体现）
    if feishu:
        payload = build_feishu_payload(ltd, row, act, pct, yoy_chg, yoy_base,
                                       len(hist), trig_txt, trig)
        push_feishu(payload)

    state = {}
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, encoding='utf-8') as f:
                state = json.load(f)
        except (OSError, ValueError):
            state = {}

    if not trig:
        with open(STATE_FILE, 'w', encoding='utf-8') as f:
            json.dump({'last_date': ltd, 'last_sent': state.get('last_sent')},
                      f, ensure_ascii=False, indent=2)
        print('[监控] 未触发异常，静默退出')
        return 0

    if not force and state.get('last_sent') == ltd:
        print(f'[监控] {ltd} 已发送过，跳过（--force 可强制重发）')
        return 0

    subject = f'{EMAIL_SUBJECT_PREFIX}{ltd} 触发告警（活跃度 {act*100:.3f}%）'
    body = (
        '**两融余额活跃度告警**\n\n'
        f'最新交易日：{ltd}\n'
        f'两融余额：**{row["margin_balance"]:.2f} 亿元**\n'
        f'全A总市值：{row["market_cap"]:.0f} 亿元\n'
        f'活跃度（两融余额/全A市值）：**{act*100:.3f}%**\n'
        + (f'同周同比（去年同ISO周 {yoy_base*100:.3f}%）：{yoy_chg*100:+.2f}%\n'
           if yoy_chg is not None else '同周同比：无去年同周数据\n')
        + f'历史分位：{pct:.1f}%（窗口 {len(hist)} 个交易日）\n'
          f'触发规则：{"；".join(trig_txt)}\n\n'
          '数据来源：tushare（两融余额=沪深北交易所融资融券合计；全A市值=全A股总市值逐日求和）\n'
          f'生成时间：{datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}\n'
          '本通知为规则化告警，非投资建议。'
    )
    ok = send_email(subject, body)
    if ok:
        with open(STATE_FILE, 'w', encoding='utf-8') as f:
            json.dump({'last_date': ltd, 'last_sent': ltd}, f,
                      ensure_ascii=False, indent=2)
        print('[监控] 邮件已发送 ->', subject)
        return 0
    else:
        print('[监控] 邮件发送失败')
        return 1


def main():
    ap = argparse.ArgumentParser(description='两融余额活跃度监控')
    ap.add_argument('--since', default=None,
                    help='历史回填起点 YYYY-MM-DD（默认2015-01-01）')
    ap.add_argument('--dry-run', action='store_true', help='只计算打印，不发送')
    ap.add_argument('--force', action='store_true', help='忽略同日幂等，强制重发')
    args = ap.parse_args()
    sys.exit(run(since=args.since, dry_run=args.dry_run, force=args.force))


if __name__ == '__main__':
    main()