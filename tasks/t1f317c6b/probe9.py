# -*- coding: utf-8 -*-
import json, urllib.request, time

def fetch_df(symbol, datalen=1500):
    url = (f"https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_=/CN_MarketDataService."
           f"getKLineData?symbol={symbol}&scale=240&ma=no&datalen={datalen}")
    req = urllib.request.Request(url, headers={'User-Agent':'Mozilla/5.0','Referer':'https://finance.sina.com.cn'})
    try:
        txt = urllib.request.urlopen(req, timeout=20).read().decode('utf-8','ignore')
    except Exception as e:
        return None
    s = txt.find('(['); e = txt.rfind(']')
    if s < 0 or e < s: return None
    try:
        return json.loads(txt[s+1:e+1])
    except Exception:
        return None

def probe(code, name, prefix='sz'):
    arr = fetch_df(prefix + code)
    if not arr:
        print(f"{prefix}{code} {name}: NULL"); return None
    first, last, n = arr[0]['day'], arr[-1]['day'], len(arr)
    ok = (n >= 700 and last >= '2026-09-20')
    print(f"{prefix}{code} {name}: {n}条 {first}~{last} {'YES' if ok else 'NO'}")
    return (prefix+code, name) if ok else None

print("=== 深市候选风格因子(与宽基资产去重) ===")
cands = [('399001','深证成指'),('399005','中小板指'),('399106','深证综指'),('399330','深证100'),
         ('399975','证券公司'),('399986','中证银行'),('399989','中证医疗'),('399997','中证白酒?'),
         ('399998','证券公司(399998)')]
ok = []
for c, n in cands:
    r = probe(c, n); time.sleep(0.1)
    if r: ok.append(r)
print(f"可用: {ok}")
json.dump({'sz_factors': ok}, open('data/industry_probe9.json','w'), ensure_ascii=False, indent=2)
