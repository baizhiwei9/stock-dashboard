# -*- coding: utf-8 -*-
import json, urllib.request, time

def fetch_df(symbol, datalen=1500):
    url = (f"https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService."
           f"getKLineData?symbol={symbol}&scale=240&ma=no&datalen={datalen}")
    req = urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0','Referer':'https://finance.sina.com.cn'})
    txt = urllib.request.urlopen(req, timeout=15).read().decode('utf-8','ignore')
    s = txt.find('([')
    if s < 0: return None
    arr = json.loads(txt[s:txt.rfind(')')])
    return arr

def probe(code, name, prefix='sh'):
    arr = fetch_df(prefix + code)
    if not arr:
        print(f"{code} {name}: NULL"); return
    first, last = arr[0]['day'], arr[-1]['day']
    n = len(arr)
    fresh = last >= '2026-06-01'
    print(f"{code} {name}: {n}条 {first}~{last} {'【最新】' if fresh else '【停滞】'}")
    return (code, name, n, first, last)

# A. 沪深300行业指数 000914-000924
h300_ind = [('000914','300能源'),('000915','300材料'),('000916','300工业'),('000917','300可选'),
            ('000918','300消费'),('000919','300医药'),('000920','300金融'),('000921','300信息'),
            ('000922','300电信'),('000923','300公用'),('000924','300二级?')]
print("=== A. 沪深300行业指数 ===")
a_ok = []
for c, n in h300_ind:
    r = probe(c, n); time.sleep(0.1)
    if r and r[3] >= '2020-07-01' and '【最新】' in r[4] if False else True:
        pass
# 上面逻辑乱,重写:
print()
print("=== B. 中证800行业指数 0009xx / 中证一级复测 ===")
# 原中证一级: 000928 能源(新) 000929 材料(停) 000930 工业(停) 000931 可选(停) 000932 消费(新) 000933 医药(新) 000934 金融(新) 000935 信息(新) 000936 电信(停) 000937 公用(停)
for c in ['000928','000929','000930','000931','000932','000933','000934','000935','000936','000937']:
    probe(c, '中证一级'); time.sleep(0.1)
