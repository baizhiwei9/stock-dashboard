import os as _os
WS = (_os.environ.get("DUMATE_WORKSPACE") or "").rstrip("/")
import sys,os,time
BASE=(WS + "")
sys.path.insert(0, os.path.join(BASE,"pylibs")); sys.path.insert(0, os.path.join(BASE,"ses_gffe5f86bdd5bfffeXHo4SFOaOa2sWG","pylibs"))
import requests, pandas as pd
from ts_config import TS_TOKEN, TS_HTTP_URL
S=requests.Session()
def call(api, params, retry=1):
    last=None
    for i in range(retry+1):
        try:
            r=S.post(TS_HTTP_URL, json={"api_name":api,"token":TS_TOKEN,"params":params}, timeout=40); j=r.json()
            if j.get("code")==0: return j["data"]["fields"], j["data"]["items"]
            last=f"code={j.get('code')} msg={j.get('msg')}"
        except Exception as e: last=repr(e)[:200]
        if i<retry: time.sleep(2)
    raise RuntimeError(f"{api} FAILED: {last}")
for api,params in [("index_member_all",{"l1_code":"801080.SI"}),
                   ("stock_basic",{"list_status":"L","fields":"ts_code,name,industry"}),
                   ("index_classify",{"level":"L1","src":"SW2021"})]:
    try:
        f,it=call(api,params); df=pd.DataFrame(it,columns=f)
        print(f"[{api}] rows={len(df)} cols={f}")
        print(df.head(3).to_string())
    except Exception as e: print(f"[{api}] ERR", str(e)[:160])
