try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[3]))
    from tasks._shared.csv_cache import read_csv_cached
import os, sys, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tsapi import call
D=os.path.join(os.path.dirname(os.path.abspath(__file__)),"data")
md=read_csv_cached(os.path.join(D,"margin_detail.csv")); db=read_csv_cached(os.path.join(D,"daily_basic.csv"))
sb=read_csv_cached(os.path.join(D,"stock_basic.csv")); im=read_csv_cached(os.path.join(D,"industry_map.csv"))
for nm,df in [("margin_detail",md),("daily_basic",db),("stock_basic",sb),("industry_map",im)]:
    print(nm, df.ts_code.str.split(".").str[1].value_counts().to_dict())
# fetch BSE basic
try:
    f,it=call("stock_basic",{"list_status":"L","exchange":"BSE","fields":"ts_code,name,industry,market"})
    bse=pd.DataFrame(it,columns=f); print("BSE stock_basic rows",len(bse))
    allsb=pd.concat([sb,bse]).drop_duplicates("ts_code")
    allsb.to_csv(os.path.join(D,"stock_basic.csv"),index=False)
    print("merged stock_basic rows",len(allsb))
except Exception as e: print("BSE fetch ERR",str(e)[:120])
