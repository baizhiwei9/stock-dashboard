# -*- coding: utf-8 -*-
"""探测新浪接口对行业指数的覆盖: 申万一级(31) + 中证一级(11)"""
import json, urllib.request, time

def fetch(symbol, datalen=1500):
    url = (f"https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService."
           f"getKLineData?symbol={symbol}&scale=240&ma=no&datalen={datalen}")
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0', 'Referer': 'https://finance.sina.com.cn'})
    txt = urllib.request.urlopen(req, timeout=15).read().decode('utf-8', 'ignore')
    arr = json.loads(txt[txt.find('(')+1: txt.rfind(')')])
    return arr

# 申万2021版 31个一级行业: symbol 801010... 新浪前缀 sh
sw2021 = [
 ('801010','农林牧渔'),('801030','基础化工'),('801040','钢铁'),('801050','有色金属'),
 ('801080','电子'),('801110','家用电器'),('801120','食品饮料'),('801130','纺织服饰'),
 ('801140','轻工制造'),('801150','医药生物'),('801160','公用事业'),('801170','交通运输'),
 ('801180','房地产'),('801200','商贸零售'),('801210','社会服务'),('801230','综合'),
 ('801710','建筑材料'),('801720','建筑装饰'),('801730','电力设备'),('801740','国防军工'),
 ('801750','计算机'),('801760','传媒'),('801770','通信'),('801780','银行'),
 ('801790','非银金融'),('801880','汽车'),('801890','机械设备'),('801950','煤炭'),
 ('801960','石油石化'),('801970','环保'),('801980','美容护理'),
]
# 中证一级行业指数 (000928 起)
zz1 = [
 ('000928','中证能源'),('000929','中证材料'),('000930','中证工业'),('000931','中证可选'),
 ('000932','中证消费'),('000933','中证医药'),('000934','中证金融'),('000935','中证信息'),
 ('000936','中证电信'),('000937','中证公用'),('000938','中证全指一级?'),
]

def probe(symbol, name):
    for prefix in ('sh', 'sz'):
        try:
            arr = fetch(prefix + symbol, datalen=10)
            if arr:
                first, last = arr[0]['day'], arr[-1]['day']
                print(f"OK  {prefix}{symbol} {name}: {len(arr)}条示例 {first} ~ {last}")
                return ('sh' if prefix=='sh' else 'sz', name)
        except Exception as e:
            pass
    print(f"FAIL {symbol} {name}")
    return None

sw_ok = {}
print("=== 申万一级行业 (新浪前缀) ===")
for code, name in sw2021:
    r = probe(code, name)
    if r: sw_ok[r[0]+code] = r[1]
    time.sleep(0.15)

print("\n=== 中证一级行业 ===")
zz_ok = {}
for code, name in zz1:
    r = probe(code, name)
    if r: zz_ok[r[0]+code] = r[1]
    time.sleep(0.15)

print(f"\n申万可用: {len(sw_ok)}/31 -> {sorted(sw_ok)}")
print(f"中证一级可用: {len(zz_ok)}/{len(zz1)} -> {sorted(zz_ok)}")
import json as j
j.dump({'sw': sw_ok, 'zz': zz_ok}, open('data/industry_probe.json','w'), ensure_ascii=False, indent=2)
