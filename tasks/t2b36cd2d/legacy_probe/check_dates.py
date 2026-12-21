# -*- coding: utf-8 -*-
import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
import sys, os, time
BASE=(WS + "")
sys.path.insert(0, os.path.join(BASE,"pylibs")); sys.path.insert(0, os.path.join(BASE,"ses_gffe5f86bdd5bfffeXHo4SFOaOa2sWG","pylibs"))
import requests, pandas as pd
from ts_config import TS_TOKEN, TS_HTTP_URL
S=requests.Session()
def call(api, params, retry=2):
    last=None
    for i in range(retry+1):
        try:
            r=S.post(TS_HTTP_URL, json={"api_name":api,"token":TS_TOKEN,"params":params}, timeout=40); j=r.json()
            if j.get("code")==0: return j["data"]["fields"], j["data"]["items"]
            last=f"code={j.get('code')} msg={j.get('msg')}"
        except Exception as e: last=repr(e)[:200]
        if i<retry: time.sleep(2)
    raise RuntimeError(f"{api} {params} FAILED: {last}")

f,it=call("margin",{"start_date":"20261010","end_date":"20261023"})
df=pd.DataFrame(it,columns=f); df["trade_date"]=df["trade_date"].astype(str)
print("[margin] dates:", sorted(df.trade_date.unique()))
for d in ["20261023","20261022"]:
    f,it=call("margin_detail",{"trade_date":d})
    print(f"[margin_detail {d}] rows={len(it)}")
time.sleep(1)
# retry 20261023 once more
f,it=call("margin_detail",{"trade_date":"20261023"})
print("[margin_detail 20261023 retry] rows=",len(it))
# index 399106
for code in ["000001.SH","399106.SZ","399001.SZ"]:
    try:
        f,it=call("index_daily",{"ts_code":code,"start_date":"20261020","end_date":"20261023"})
        dd=pd.DataFrame(it,columns=f)
        print(f"[index_daily {code}] rows={len(dd)} last_amount={dd['amount'].iloc[0] if len(dd) else None}")
    except Exception as e: print(f"[index_daily {code}] ERR", e)
