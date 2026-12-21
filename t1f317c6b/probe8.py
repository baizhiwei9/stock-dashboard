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

print("=== 候选风格因子(不与宽基资产重复) ===")
facs = [('000015','上证红利'),('000922','中证红利'),('399001','深证成指'),('000009','上证380'),
        ('000906','中证800'),('399107','深证A指'),('000032','上证能源'),('000068','上证国企'),
        ('399330','深证100'),('000905','中证500(资产)'),('000852','中证1000(资产)'),('000001','上证指数(资产)')]
ok_f = []
for c, n in facs:
    r = probe(c, n); time.sleep(0.1)
    if r: ok_f.append(r)

print("\n=== 补充行业ETF探测(覆盖缺口行业) ===")
etfs = [('512400','有色ETF'),('159870','化工ETF'),('159996','家电ETF'),('516110','汽车ETF'),
        ('512980','传媒ETF'),('512720','计算机ETF'),('159611','电力ETF'),('515230','软件ETF'),
        ('159825','农业ETF'),('512200','房地产ETF(重)'),('562500','机器人ETF'),('159819','人工智能ETF'),
        ('512170','医疗ETF'),('512690','酒ETF(重)'),('516160','新能源ETF(重)'),('515050','5GETF(重)')]
ok_e = []
for c, n in etfs:
    r = probe(c, n, prefix=('sh' if c.startswith(('51','52','53','56','58')) else 'sz')); time.sleep(0.1)
    if r: ok_e.append(r)

json.dump({'factors': ok_f, 'etf_extra': ok_e}, open('data/industry_probe8.json','w'), ensure_ascii=False, indent=2)
print(f"\n因子可用 {len(ok_f)}: {ok_f}")
print(f"补充ETF可用 {len(ok_e)}: {ok_e}")
