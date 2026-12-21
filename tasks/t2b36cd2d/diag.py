try:
    from tasks._shared.csv_cache import read_csv_cached
except ImportError:
    import sys as _sys, pathlib as _pl
    _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[2]))
    from tasks._shared.csv_cache import read_csv_cached
import os, pandas as pd
D=os.path.join(os.path.dirname(os.path.abspath(__file__)),"data")
md=read_csv_cached(os.path.join(D,"margin_detail.csv")); im=read_csv_cached(os.path.join(D,"industry_map.csv")); sb=read_csv_cached(os.path.join(D,"stock_basic.csv"))
latest=md[md.trade_date==md.trade_date.max()]
miss=latest[~latest.ts_code.isin(set(im.ts_code))]
print("missing leaf: none")
print("missing industry codes sample:", miss.ts_code.head(15).tolist())
print("missing suffix dist:", miss.ts_code.str.split('.').str[1].value_counts().to_dict())
print("missing also not in stock_basic:", (~miss.ts_code.isin(set(sb.ts_code))).sum(), "of", len(miss))
