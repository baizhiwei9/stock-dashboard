# legacy_probe — 历史直连探测脚本（已停用）

本目录是从工程根目录归档出来的**历史诊断脚本**，它们原本自己读取
`ts_config.py` 里的 TuShare token/网关地址并直接 POST 取数，属于
「绕过 DataHub 的独立取数路径」。

按「取数统一收敛到 DataHub / EDB」的改造要求，这些脚本已移出流水线，
仅作为历史排查参考保留，**不要**在日更链路里调用，也不要在此基础上扩展。

现行取数入口：

- 工程侧：`dh.py`（业务函数：`trade_calendar` / `margin_summary` / `margin_detail_day` /
  `daily_basic_day` / `limit_counts_day` / `stock_basic` / `industry_map` /
  `etf_share` / `etf_price` / `index_daily`）
- DataHub 侧：`data_hub/edb/datasets.py`（数据集注册与 `get_dataset` 接口）
- 取数通道：`data_hub/edb/fetchers/tsp_proxy.py`（代理网关 HTTP）+ `market_flow.py`（口径）

如需继续做接口探查，请改用 `python -c "import dh; print(dh.probe())"` 或
`dh.dataset_result(...)`，不要新建直连脚本。