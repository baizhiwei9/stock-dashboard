# -*- coding: utf-8 -*-
"""挂牌数量口径护栏回归测试（纯逻辑，不联网）。

背景（2026-12-08）：中国房价行情移动端给的「挂牌数量」不是**在售存量**，量级比京沪
真实二手房挂牌存量（十万套级）小 20~30 倍（实测 2026-10 北京 5,869、上海 6,514），
月间波动主要来自采样。3,922 套 / -33.17% 这种假信号不该进告警。

跑法：``python3 test_listings_floor.py``
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import run as R  # noqa: E402


def _hist(prev_list, cur_list, prev_price=53000, cur_price=54000):
    return {"北京": {"2026-10": {"listings": prev_list, "price_yuan": prev_price},
                     "2026-11": {"listings": cur_list, "price_yuan": cur_price}}}


def test_low_listings_not_alerted():
    """3,922 套 / -33.17%（真实抓到的样本）→ 不告警，只写 notes。"""
    alerts, notes = R.change_items("BJ", "北京", "北京存量房网签（不含商业）", 10.0,
                                   [], _hist(5869, 3922))
    assert alerts == [], "低量级挂牌数不该进告警：%s" % alerts
    assert len(notes) == 1 and "未告警" in notes[0] and "低于" in notes[0]
    assert "-33.17%" in notes[0]


def test_normal_listings_still_alerts():
    """量级正常（十万套级）且跌 >10% → 照常告警。"""
    alerts, notes = R.change_items("BJ", "北京", "北京存量房网签（不含商业）", 10.0,
                                   [], _hist(120000, 100000))
    assert len(alerts) == 1, alerts
    a = alerts[0]
    assert a["code"] == "listings" and a["change_pct"] == -16.67
    assert a["latest"] == 100000 and a["prev"] == 120000
    assert notes == []


def test_price_alert_unaffected():
    """挂牌均价不受挂牌数量护栏影响（价格量级本身正常）。"""
    alerts, notes = R.change_items("BJ", "北京", "北京存量房网签（不含商业）", 10.0, [],
                                   _hist(3922, 3922, prev_price=50000, cur_price=58000))
    assert len(alerts) == 1 and alerts[0]["code"] == "price"
    assert alerts[0]["change_pct"] == 16.0
    assert notes == []


def test_both_low_no_alert():
    """两期都低于下限 → 同样不告警（不因上月高、本月低就放行）。"""
    alerts, notes = R.change_items("SH", "上海", "上海二手网签（含商业车位）", 10.0,
                                   [], {"上海": {"2026-10": {"listings": 6514,
                                                            "price_yuan": 60392},
                                                "2026-11": {"listings": 3000,
                                                            "price_yuan": 60478}}})
    assert alerts == []
    assert len(notes) == 1


def test_weekly_area_alert_unaffected():
    """周度成交面积告警不受影响。"""
    weekly = [{"label": "11-16~11-22", "days": 7, "partial": False,
               "area": 400000.0, "deals": 5000},
              {"label": "11-23~11-29", "days": 7, "partial": False,
               "area": 460000.0, "deals": 5600}]
    alerts, _ = R.change_items("SH", "上海", "上海二手网签（含商业车位）", 10.0,
                               weekly, {})
    codes = sorted(a["code"] for a in alerts)
    assert codes == ["area", "deals"], alerts
    assert all(a["period"].startswith("周") for a in alerts)


def test_suspect_helper():
    """护栏函数本身：低于下限 suspect、无值 suspect、正常不 suspect。"""
    assert R.listings_suspect("北京", 3922)[0] is True
    assert R.listings_suspect("北京", 120000)[0] is False
    assert R.listings_suspect("北京", None)[0] is True
    assert R.listings_floor("北京") == 50000
    assert R.listings_floor("深圳") == R.LISTINGS_MIN_DEFAULT   # 未配置城市走默认


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS %s" % name)
            except AssertionError as exc:
                fails += 1
                print("FAIL %s: %s" % (name, exc))
    print("\n%s" % ("ALL PASS" if not fails else "%d FAILED" % fails))
    raise SystemExit(1 if fails else 0)
