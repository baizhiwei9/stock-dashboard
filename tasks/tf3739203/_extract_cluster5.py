# -*- coding: utf-8 -*-
"""复用 phase_transition_system_v2 数据管线，提取 cluster_5 完整成分。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phase_transition_system_v2 as pts

# Step 1: 获取价格数据
fetched = pts._fetch_price_data(include_volume=False)
price_df, stock_labels, stock_names = fetched
print(f"数据: {price_df.index[0].date()} ~ {price_df.index[-1].date()}, 股票 {price_df.shape[1]} 只")

# Step 2: 动态聚类
clusterer = pts.DynamicClusterer(cluster_window=120, n_clusters=6,
                                 recluster_freq=20, min_cluster_size=5)
cluster_history = clusterer.run_rolling(price_df)
last_date = max(cluster_history.keys())
latest_clusters = cluster_history[last_date]
print(f"聚类日期: {last_date}")
for name, stocks in latest_clusters.items():
    print(f"  {name}: {len(stocks)}")

# Step 3: 提取 cluster_5 完整成分
for name, stocks in latest_clusters.items():
    if 'cluster_5' in name:
        print(f"\n=== {name} 完整成分 ({len(stocks)} 只) ===")
        for i, code in enumerate(stocks, 1):
            nm = stock_names.get(code, code)
            ind = stock_labels.get(code, '?')
            print(f"{i:2d}. {code}  {nm}  [{ind}]")