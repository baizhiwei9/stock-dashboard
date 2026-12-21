# -*- coding: utf-8 -*-
"""完整探测: 中证全指行业(000986-000996) + 中证一级(000928-000937) + 宽基复核, 拉全量验证覆盖"""
import json, urllib.request, time

def fetch_df(symbol, datalen=1500):
    url = (f"https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService."
           f"getKLineData?symbol={symbol}&scale=240&ma=no&datalen={datalen}")
    req = urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0','Referer':'https://finance.sina.com.cn'})
    txt = urllib.request.urlopen(req, timeout=20).read().decode('utf-8','ignore')
    s = txt.find('([')
    if s < 0: return None
    return json.loads(txt[s:txt.rfind(')')])

def probe(code, name, prefix='sh'):
    arr = fetch_df(prefix + code)
    if not arr:
        print(f"{code} {name}: NULL"); return None
    first, last, n = arr[0]['day'], arr[-1]['day'], len(arr)
    ok = (n >= 700 and last >= '2026-09-20' and first <= '2020-07-01')
    print(f"{code} {name}: {n}条 {first}~{last} {'YES' if ok else 'NO'}")
    return (code, name) if ok else None

print("=== 中证全指一级行业 (000986-000996) ===")
zzq2 = [('000986','全指能源'),('000987','全指材料'),('000988','全指工业'),('000989','全指可选'),
        ('000990','全指消费'),('000991','全指医药'),('000992','全指金融'),('000993','全指信息'),
        ('000994','全指电信'),('000995','全指公用')]
ok_full = []
for c, n in zzq2:
    r = probe(c, n); time.sleep(0.12)
    if r: ok_full.append(r)

print("\n=== 中证一级行业 (000928-000937) 复核 ===")
zz1 = [('000928','一级能源'),('000929','一级材料'),('000930','一级工业'),('000931','一级可选'),
       ('000932','一级消费'),('000933','一级医药'),('000934','一级金融'),('000935','一级信息'),
       ('000936','一级电信'),('000937','一级公用')]
ok_zz1 = []
for c, n in zz1:
    r = probe(c, n); time.sleep(0.12)
    if r: ok_zz1.append(r)

import json as j
j.dump({'quanzhi': ok_full, 'yiji': ok_zz1}, open('data/industry_probe4.json','w'), ensure_ascii=False, indent=2)
print(f"\n全指可用 {len(ok_full)}/10, 中证一级可用 {len(ok_zz1)}/10")
