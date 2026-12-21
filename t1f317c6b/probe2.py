# -*- coding: utf-8 -*-
import json, urllib.request, urllib.error, time

def fetch_raw(symbol, datalen=10, api=False):
    base = ("https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService."
            "getKLineData?symbol={s}&scale=240&ma=no&datalen={d}")
    if api:
        base = ("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService."
                "getKLineData?symbol={s}&scale=240&ma=no&datalen={d}")
    url = base.format(s=symbol, d=datalen)
    req = urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0','Referer':'https://finance.sina.com.cn'})
    try:
        txt = urllib.request.urlopen(req, timeout=15).read().decode('utf-8','ignore')
        return txt[:200]
    except Exception as e:
        return f"ERR {e}"

# 1) 申万指数用两种接口看原始返回
for sym in ['sh801030', '801030']:
    print(f"--- 申万 {sym} jsonp_v2:", fetch_raw(sym))
    time.sleep(0.2)
print(f"--- 申万 sh801030 json_v2:", fetch_raw('sh801030', api=True))

# 2) 中证一级 000929 vs 000928 差异确认
print("--- 000928 能源 jsonp:", fetch_raw('sh000928'))
print("--- 000929 材料 jsonp:", fetch_raw('sh000929'))

# 3) 国证行业指数
print("--- 399998 中证? / 国证行业:", fetch_raw('sz399998'))
time.sleep(0.2)
print("--- 399394 国证医药:", fetch_raw('sz399394'))
time.sleep(0.2)
print("--- 399808 中证800一级?:", fetch_raw('sh399808'))

# 4) 上证/中证风格行业类 0009xx 系列
for c in ['000986','000987','000988','000989','000990','000991']:
    print(f"--- {c}:", fetch_raw('sh'+c))
    time.sleep(0.15)
