# -*- coding: utf-8 -*-
import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
import sys, os, json, time
BASE=(WS + "")
sys.path.insert(0, os.path.join(BASE,"pylibs"))
sys.path.insert(0, os.path.join(BASE,"ses_gffe5f86bdd5bfffeXHo4SFOaOa2sWG","pylibs"))
import requests, pandas as pd
from ts_config import TS_TOKEN, TS_HTTP_URL
S=requests.Session()
def call(api, params, retry=1):
    last=None
    for i in range(retry+1):
        try:
            r=S.post(TS_HTTP_URL, json={"api_name":api,"token":TS_TOKEN,"params":params}, timeout=40)
            j=r.json()
            if j.get("code")==0:
                return j["data"]["fields"], j["data"]["items"]
            last=f"code={j.get('code')} msg={j.get('msg')}"
        except Exception as e:
            last=repr(e)[:200]
        if i<retry: time.sleep(2)
    raise RuntimeError(f"{api} {params} FAILED: {last}")

print("URL:", TS_HTTP_URL, "token_len:", len(TS_TOKEN))
# trade cal
try:
    f,it=call("trade_cal",{"exchange":"SSE","start_date":"20260901","end_date":"20261031"})
    df=pd.DataFrame(it,columns=f); op=df[df.is_open==1].cal_date.tolist()
    print("[trade_cal] open days Sep-Oct:", op[:5], "...", op[-8:])
except Exception as e: print("[trade_cal] ERR", e)
# margin range
try:
    f,it=call("margin",{"start_date":"20260601","end_date":"20261023"})
    df=pd.DataFrame(it,columns=f); print("[margin] rows",len(df),"cols",f); print(df.tail(3).to_string())
except Exception as e: print("[margin] ERR", e)
# margin_detail one day
for d in ["20261023","20261022"]:
    try:
        f,it=call("margin_detail",{"trade_date":d})
        df=pd.DataFrame(it,columns=f); print(f"[margin_detail {d}] rows",len(df),"cols",f)
    except Exception as e: print(f"[margin_detail {d}] ERR", e)
# daily_basic
for d in ["20261023","20261022"]:
    try:
        f,it=call("daily_basic",{"trade_date":d})
        df=pd.DataFrame(it,columns=f); print(f"[daily_basic {d}] rows",len(df),"cols",f)
    except Exception as e: print(f"[daily_basic {d}] ERR", e)
# index_daily for amount
try:
    f,it=call("index_daily",{"ts_code":"000001.SH","start_date":"20261001","end_date":"20261023"})
    df=pd.DataFrame(it,columns=f); print("[index_daily 000001.SH] cols",f); print(df.head(2).to_string())
except Exception as e: print("[index_daily] ERR", e)
# fund_share ETF
try:
    f,it=call("fund_share",{"ts_code":"512480.SH","start_date":"20260901","end_date":"20261023"})
    df=pd.DataFrame(it,columns=f); print("[fund_share 512480] rows",len(df),"cols",f); print(df.tail(3).to_string())
except Exception as e: print("[fund_share] ERR", e)
