# -*- coding: utf-8 -*-
"""取数：五大宽基指数 日线+60分+30分（新浪 K 线接口）。

上证50(sh000016) / 沪深300(sh000300) / 中证500(sh000905) / 中证1000(sh000852) / 科创50(sh000688)
落盘 data/{code}_daily.csv / {code}_60min.csv / {code}_30min.csv，
列：datetime,open,high,low,close,volume。datalen 上限 1500，无分页。
"""
import os, json, ssl, time
import urllib.request
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
os.makedirs(DATA, exist_ok=True)
CTX = ssl.create_default_context(); CTX.check_hostname=False; CTX.verify_mode=ssl.CERT_NONE

CODES = {"sh000016": "上证50", "sh000300": "沪深300", "sh000905": "中证500",
         "sh000852": "中证1000", "sh000688": "科创50"}

def get(url, timeout=25, retries=3):
    last=None
    for _ in range(retries):
        try:
            req=urllib.request.Request(url, headers={"User-Agent":"Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
                return r.read().decode("utf-8","ignore")
        except Exception as e:
            last=e; time.sleep(1.5)
    raise RuntimeError(f"请求失败 {url}: {last}")

def sina(code, scale, datalen=1500):
    url=("https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
         f"?symbol={code}&scale={scale}&ma=no&datalen={datalen}")
    data=json.loads(get(url))
    rows=[{"datetime":d["day"],"open":float(d["open"]),"high":float(d["high"]),
           "low":float(d["low"]),"close":float(d["close"]),"volume":float(d.get("volume",0))} for d in data]
    df=pd.DataFrame(rows)
    df["datetime"]=pd.to_datetime(df["datetime"])
    return df.drop_duplicates("datetime",keep="last").sort_values("datetime").reset_index(drop=True)

if __name__=="__main__":
    for code in CODES:
        for scale, tag in ((240,"daily"),("60","60min"),("30","30min")):
            df=sina(code,scale)
            p=os.path.join(DATA,f"{code}_{tag}.csv")
            df.to_csv(p,index=False)
            print(f"{code} {tag}: {len(df)} 行 {df.datetime.min()} ~ {df.datetime.max()} -> {p}")
