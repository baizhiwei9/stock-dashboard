# 流动性数据链（本目录 data/ 为产物目录）

`liquidity_metrics.py` 与 `gen_liquidity_front.py` 读的是本目录 `data/` 下的落盘文件，
不再引用会话工作区 `../ses_gffe5ee1d17e02.../macroliq_fetcher/data`。`data/` 属于本机产物，
已被 `.gitignore` 的 `case/*/data/` 排除，不入库。

需要把数据放在别处时，用环境变量 `MACROLIQ_DATA_DIR` 指过去。

## 生成顺序

```bash
python3 fred_fetch.py                              # → data/fred_data.json（需 FRED_API_KEY）
python3 availability_report_gen.py                 # → data/availability_report.json
python3 record_move_weekly.py                      # → data/ice_move_record.json（CNBC .MOVE）
python3 liquidity_metrics.py                       # → liquidity_metrics.json
python3 gen_liquidity_front.py                     # → treasury_liquidity_front.json
```

`run_treasury_weekly.py` 的第 [0] 步就是 `record_move_weekly.py`（非致命），
[5]/[6] 步分别是 `liquidity_metrics.py` 与 `gen_liquidity_front.py`。

## 凭据

- `FRED_API_KEY`：环境变量优先，其次同目录 `.env`（模板见 `.env.example`，真实 key 不入库）。
- `send_move_card.py` 的飞书 webhook：读统一凭据库 `feishu.webhook`，可用 `FEISHU_WEBHOOK_URL` 覆盖；
  仓库里不写明文。

## 仍需注意

`data/` 里的原始文件（`acm_full.json`、`fx_bs_data.json`、`boj_m2_jpy_full.json`、`ecb_m2_eur_full.json` 等）
由历史探测轮次产出，其中的解析逻辑散落在 `probe_sources*.py`（一次性探测脚本，未入库）。
如果这些文件缺失，`liquidity_metrics.py` 会把对应字段标记为缺失，不会编造数值。