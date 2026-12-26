# etf_macd_monitor —— 栏目四引擎（ETF 存量资金 MACD）

「市场融资风险扫描日报」栏目四「ETF存量资金MACD突破监控」的独立引擎，入口 `run_chain.py`。
本目录由主链路 `run_daily.py` 的 7b 步骤以子进程调用，不单独调度。

## 目录

| 文件 | 作用 |
|---|---|
| `run_chain.py` | 每日编排：建序列 → 指数行情 → MACD 信号 → 机会/风险分类 → 双面板图 → 落 `data/macd_module.json` |
| `datasource.py` | **唯一取数层**：DataHub EDB 数据集（`CN.MARKET.ETF.SHARE` / `ETF.PRICE` / `INDEX.DAILY`） |
| `build_series.py` | 五宽基各自的总市值 / 净申赎序列（近 100 个交易日，每次重算） |
| `fetch_index.py` | 五宽基对应指数收盘点位（合并图左列主轴） |
| `macd_signals.py` | MACD(10,20,5) 信号与净申赎 85%/15% 分位 |
| `classify.py` | 机会（零轴上金叉 / 上穿零轴 / 大额申购共振）与风险（零轴下死叉 / 跌破零轴 / 大额赎回） |
| `plot_macd.py` / `plot_macd_all.py` | 单宽基双面板图 / 全部子图合并大图 |
| `_paths.py` | 依赖目录与字体自举（不写死机器路径） |
| `config/etfs.json` | 五宽基 → 覆盖 ETF 名单（按最新 AUM 降序累计覆盖 ≥90%，上限 6 只） |

## 口径

- 总市值 = Σ(份额 × 当日收盘价)；净申赎 = Σ(份额变化 × 前一日收盘价)，单位元，报告按亿元展示。
- MACD(10,20,5)：零轴**上**金叉、零轴**下**死叉才算有效信号；零轴下金叉、零轴上死叉不触发。
- 分位数（85% 大额申购共振 / 15% 大额赎回）每次运行基于最新近 100 日净申赎额**重算**，不沿用旧分位。

## 取数

全部经 DataHub EDB：

- 份额 `CN.MARKET.ETF.SHARE`（`fd_share`，万份，本层 ×1e4 换成份）
- 净值/价格 `CN.MARKET.ETF.PRICE`（`close`，DataHub 优先 `fund_daily`、缺失退 `fund_nav`）
- 指数 `CN.MARKET.INDEX.DAILY`（`close`）

本工程**不直连 AKShare / TuShare 网关、不内置任何 token**。`ak_data` / `data_hub`
仓库根复用 `case/_lib/akdata_root.py`、`case/_lib/hub_root.py` 的统一解析：
`AKDATA_ROOT` / `AK_DATA_ROOT` / `AK_DATA_DIR` / `EDB_REPO`、`DATAHUB_ROOT` 等环境变量
优先，其次仓库同级 `../ak-data` / `../datahub-multi-tier` 与工作区候选目录；调度环境里
`DUMATE_WORKSPACE` 指向 `ses_*` 会话目录时先剥到工作区根再定位。仓库本体的 `ak_data`
会被插到 `sys.path` 最前（`pylibs` 里的旧安装副本其 EDB 指向别的库文件，先 import 会
静默取到空表）。
DataHub 不可用或某宽基取数失败时跳过该宽基并在 `data/series_audit.json` 记录原因，
同时删掉该宽基旧序列、不用旧值冒充当日；全部宽基失败则整条链路报错，栏目四不出数。
单个 ETF 缺份额/行情时按可用 ETF 构建序列并记录 `missing_codes` / `coverage`，不再整只
宽基丢弃；有效交易日不足也在 audit 中写清缺失代码。指数取数失败时同样删掉旧指数序列，
合并图自动回退为仅总市值口径。

## 部署位置

`run_daily.py` 按以下候选顺序解析本目录，并把尝试路径写进失败日志：

1. 环境变量 `MACD_DIR`
2. `<主链路上级目录>/etf_macd_monitor`（打包布局：两目录同级）
3. `<仓库根>/case/etf_macd_monitor`（仓库布局）

## 产物

`data/macd_module.json`（归一化快照，供合并报告读取）、`data/alerts.json`、
`data/macd_summary.json`、`data/charts/*.png`、`data/series/*.csv`、`data/index/*.csv`、
`data/series_audit.json`。`data/` 属运行期产物，不入仓。