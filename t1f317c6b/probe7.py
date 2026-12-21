# -*- coding: utf-8 -*-
import json, urllib.request, time

def fetch_df(symbol, datalen=1500):
    url = (f"https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService."
           f"getKLineData?symbol={symbol}&scale=240&ma=no&datalen={datalen}")
    req = urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0','Referer':'https://finance.sina.com.cn'})
    try:
        txt = urllib.request.urlopen(req, timeout=20).read().decode('utf-8','ignore')
    except Exception as e:
        print(f"  [net] {symbol} {e}"); return None
    s = txt.find('(['); e = txt.rfind(']')
    if s < 0 or e < s: return None
    try:
        return json.loads(txt[s+1:e+1])
    except Exception as ex:
        return None

def probe(code, name, prefix='sh'):
    arr = fetch_df(prefix + code)
    if not arr:
        print(f"{code} {name}: NULL"); return None
    first, last, n = arr[0]['day'], arr[-1]['day'], len(arr)
    ok = (n >= 700 and last >= '2026-09-20')
    print(f"{code} {name}: {n}条 {first}~{last} {'YES' if ok else 'NO'}")
    return (prefix+code, name) if ok else None

print("=== 全指行业补充代码 000996-000999 ===")
for c, n in [('000996','全指地产?'),('000997','全指?'),('000998','全指?'),('000999','全指?')]:
    probe(c, n); time.sleep(0.1)

print("\n=== 行业ETF补齐候选 (工业/消费/电信/公用/地产/金融细分) ===")
etfs = [('512480','半导体ETF'),('512760','芯片ETF'),('515790','光伏ETF'),('512660','军工ETF'),
        ('512800','银行ETF'),('512880','证券ETF'),('512010','医药ETF'),('159928','消费ETF'),
        ('512690','酒ETF'),('515210','钢铁ETF'),('515220','煤炭ETF'),('512580','环保ETF'),
        ('516160','新能源ETF'),('515050','5GETF'),('512200','房地产ETF'),('510300','沪深300ETF'),
        ('159919','300ETF')]
ok_etf = []
for c, n in etfs:
    r = probe(c, n, prefix=('sh' if c.startswith(('51','52','53','56','58')) else 'sz')); time.sleep(0.08)
    if r: ok_etf.append(r)

json.dump({'full_extra': [], 'etf': ok_etf}, open('data/industry_probe7.json','w'), ensure_ascii=False, indent=2)
print(f"\nETF可用 {len(ok_etf)}: {ok_etf}")
