# -*- coding: utf-8 -*-
try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
    from tasks._shared.csv_cache import read_csv_cached
import sys, os, glob, json, concurrent.futures as cf
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tsapi import call
import pandas as pd
D=os.path.join(os.path.dirname(os.path.abspath(__file__)),"data")
START="20260301"; END="20261022"
def merge(sub,out):
    fs=sorted(glob.glob(os.path.join(D,sub,"*.csv")))
    pd.concat([read_csv_cached(f) for f in fs],ignore_index=True).to_csv(os.path.join(D,out),index=False)
    print(out,"files",len(fs))
merge("md","margin_detail.csv"); merge("db","daily_basic.csv")

idx=[]
for code in ["000001.SH","399106.SZ"]:
    f,it=call("index_daily",{"ts_code":code,"start_date":START,"end_date":END})
    idx.append(pd.DataFrame(it,columns=f))
pd.concat(idx).to_csv(os.path.join(D,"index_amount.csv"),index=False); print("index_amount ok")

ETFS=["512480.SH","588200.SH","515880.SH","159819.SZ","512000.SH","512800.SH","512170.SH","159992.SZ",
      "516270.SH","159796.SZ","159928.SZ","515170.SH","515080.SH","563020.SH","515220.SH","512400.SH",
      "510300.SH","588000.SH","159915.SZ"]
def get_etf(c):
    f,it=call("fund_share",{"ts_code":c,"start_date":START,"end_date":END})
    return c, (pd.DataFrame(it,columns=f) if it else None)
rows=[]; miss=[]
with cf.ThreadPoolExecutor(max_workers=4) as ex:
    for c,df in ex.map(get_etf, ETFS):
        if df is None: miss.append(c)
        else: rows.append(df)
etf=pd.concat(rows,ignore_index=True); etf.to_csv(os.path.join(D,"etf_share.csv"),index=False)
print("etf rows",len(etf),"codes",etf.ts_code.nunique(),"miss",miss)

f,it=call("stock_basic",{"list_status":"L","fields":"ts_code,name,industry,market"})
pd.DataFrame(it,columns=f).to_csv(os.path.join(D,"stock_basic.csv"),index=False); print("stock_basic ok")

f,it=call("index_classify",{"level":"L1","src":"SW2021"})
cls=pd.DataFrame(it,columns=f)
def get_mem(code):
    f2,it2=call("index_member_all",{"l1_code":code})
    d2=pd.DataFrame(it2,columns=f2)
    if "is_new" in d2.columns: d2=d2[d2.is_new=="Y"]
    return d2[["ts_code","l1_name","name"]]
maps=[]
with cf.ThreadPoolExecutor(max_workers=4) as ex:
    for d2 in ex.map(get_mem, cls["index_code"].tolist()):
        maps.append(d2)
im=pd.concat(maps,ignore_index=True).drop_duplicates("ts_code")
im.to_csv(os.path.join(D,"industry_map.csv"),index=False)
print("industry_map rows",len(im),"industries",im.l1_name.nunique())
print("ALL DONE")
