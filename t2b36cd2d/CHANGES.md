# 取数层改造：融资风险监控统一收敛到 DataHub / EDB

**改造日期**：2026-11-13　**对象**：`margin_monitor`（市场融资风险扫描日报，报告A 两融专项 + 报告B 资金流与宽度）

---

## 1. 改造总览

| 项目 | 改造前 | 改造后 |
|---|---|---|
| 取数入口 | `tsapi.py` 自建 requests → TuShare 代理网关（自读 `ts_config.py`） | `dh.py` → `data_hub.edb.get_dataset` → EDB 数据集层 |
| 覆盖数据 | trade_cal / margin / margin_detail / daily_basic / fund_share / fund_daily / index_daily / limit_list_d / stock_basic / index_classify / index_member_all | 同一批数据，全部登记为 10 个 EDB 数据集 |
| 缺口能力归属 | 散落在工程各 `fetch_*.py` | 并入 DataHub `edb/fetchers/market_flow.py` + `edb/datasets.py` |
| 直连旁路 | 生产脚本 5 个 + 探测脚本 8 个 | 生产脚本 0 个；探测脚本归档到 `legacy_probe/` |

## 2. DataHub 侧改动

写入两处（用户指定「两处都同步」）：

- `projects/datahub-three-tier/data_hub/`（git 仓库本体）
- `ses_gffe5e3bd864efffe9ENnDdpdPZ1V6E/_dh/data_hub/`（macro_monthly_report 默认读取的部署副本）

**新增文件**

| 文件 | 作用 |
|---|---|
| `edb/datasets.py` | 数据集注册表与 `get_dataset` / `get_dataset_result` / `list_datasets` / `dataset_catalog` 接口；进程内 600s 记忆缓存；失败返回 `ok=False` + 原因，不返回假数据 |
| `edb/fetchers/tsp_proxy.py` | 代理网关 HTTP 抓取器（`requests` 直连，**不依赖 tushare SDK**）；全局串行 ≥0.55s、退避重试 3 次；token/网关地址从环境变量 → `~/.config/tushare/proxy_token` → 同工作区历史 `ts_config.py` 解析，不打印不落盘 |
| `edb/fetchers/market_flow.py` | 各数据集取数口径实现（两融汇总、个股两融明细、每日指标、涨跌停家数、股票基础信息、申万行业映射、ETF 份额与价格、指数日线、交易日历） |
| `edb/DATASETS.md` | 数据集层接口文档与口径说明 |

**改动文件（各 2 处小改，均为追加，不动既有序列）**

- `edb/registry.py`：`CATEGORIES` 增加 `"cn_market": "中国股市资金流与两融（数据集层）"`。
- `edb/__init__.py`：导入并导出数据集层 API（加入 `__all__`）。

**数据集清单（分类 `cn_market`）**

| dataset_id | 粒度（主键） | 必填参数 |
|---|---|---|
| `CN.MARKET.CAL.TRADE` | cal_date | start_date, end_date |
| `CN.MARKET.MARGIN.SUMMARY` | trade_date × exchange_id | start_date, end_date |
| `CN.MARKET.MARGIN.DETAIL` | trade_date × ts_code | trade_date |
| `CN.MARKET.BASIC.DAILY` | trade_date × ts_code | trade_date |
| `CN.MARKET.LIMIT.COUNTS` | trade_date | trade_date |
| `CN.MARKET.STOCK.BASIC` | ts_code | - |
| `CN.MARKET.INDUSTRY.SW` | ts_code | - |
| `CN.MARKET.ETF.SHARE` | trade_date × ts_code | codes, start_date, end_date |
| `CN.MARKET.ETF.PRICE` | trade_date × ts_code | codes, start_date, end_date |
| `CN.MARKET.INDEX.DAILY` | trade_date × ts_code | codes, start_date, end_date |

## 3. margin_monitor 侧改动

| 文件 | 改动 |
|---|---|
| `dh.py` | **新增**：DataHub/EDB 唯一取数入口（业务函数 + 兼容 `call(api, params)→(fields, items)`；失败抛 `DataUnavailable`，不返回空表冒充无数据） |
| `run_daily.py` | 交易日历、两融汇总、逐日明细（`fetch_days` 改为注入 `dh.*` 取数函数）、指数、ETF、涨跌停、静态表全部改走 `dh` |
| `refresh_series.py` | 交易日历、两融汇总、两市成交额、全市场流通市值改走 `dh` |
| `fetch_all.py` / `fetch_days.py` / `fetch_etfp.py` / `fetch_limit.py` | 重写为 `dh` 封装（保留原参数与落盘格式） |
| `tsapi.py` | 降级为**签名兼容适配层**，内部转发 `dh.call`，不再自读 token、不再自建请求 |
| `legacy_probe/`（新目录） | 8 个历史直连探测脚本归档停用（`check_dates.py`、`check_map.py`、`check_suffix.py`、`probe.py`、`rest.py`、`rest2.py`、`test_extra.py`、`test_range.py`），附 README 说明不得在流水线调用 |

计算层（`margin_module.py`、`breadth.py`、`ind_div.py`、`ratio_alert.py`）、报告层（`build_report.py`、`verify_report.py`）、推送层完全未改，报告结构、栏目口径、文件名、邮件/飞书逻辑保持不变。

## 4. 验证证据

1. **取数等价**：同一交易日分别用「原始网关直调」与「EDB 数据集」取数，逐列数值比对，差异列为空。
   - `margin` 20261105–20261111（15 行 × 9 列）
   - `margin_detail` 20261111（4490 行）
   - `daily_basic` 20261111（5574 行）
   - `index_daily` 20261105–20261111（10 行，含 `amount`）
   - `etf_price` 3 只 × 20261111；`limit_counts` 20261112（U37 / D5 / Z35 与原始一致）
2. **端到端**：`python run_daily.py --dry-run` 全链路跑通（199s），17 步日志齐全；报告A/B 生成、无 `nan/None` 占位；基准日 20261112、报告期 20261112（两融数据已更新，无回退）。
3. **数据自洽**：20261112 两融三所齐备（rzye 合计 22,738 亿）、个股两融明细 4490 行（沪 2019 / 深 2119 / 京 352）、每日指标 5573 行（流通市值 89.91 万亿）、19 只 ETF 收盘价无空值、两市成交额 19,320 亿。
4. **DataHub 无回归**：序列层接口照常（`CN.CPI.YOY` 226 行）；两副本 `list_datasets()` 均返回 10 项，`catalog()` 与既有 201/203 条序列并存。

> 说明：本次未能做「同基准日改造前后」逐字对比——早间那次运行基准日为 20261111，本次运行时 20261112 两融数据已发布，基准日自然前移一天，红标数由 1/1 变为 0/2 属数据更新所致；取数与计算两层已分别用上表的等价性比对与「计算层零改动」确认。

## 5. 遗留事项

- ~~`data_hub/core/margin_detail_db.py` 另有一套 SQLite 缓存的个股两融/每日指标接口~~ → 第二轮已收敛：`market_flow` 统一走 `core.sources.TushareSource`，与 `margin_detail_db` 共用同一凭据与代理层（见第 7 节）。
- 数据集层不在 EDB SQLite 落库（面板数据量大），增量缓存仍由 `margin_monitor/data/` 负责；若后续要让多工程共享面板缓存，可在 EDB 增设 parquet 存储层。
- EDB 数据集取数依赖代理网关可用性；网关不可用时 `get_dataset_result` 返回 `ok=False`，`run_daily` 会记录失败并按原有完整性规则剔除该日，不会补零。

## 6. 推送记录（2026-11-13）

| 项目 | 结果 |
|---|---|
| 远程仓库 | `github.com/baizhiwei9/datahub-three-tier`（私有，默认分支 `main`） |
| 提交 | `cd99faf feat(edb): 新增数据集层与融资监控取数接口`（父提交 `282191b`） |
| 推送 | `282191b..cd99faf  main -> main`，成功；`git ls-remote` 与 `gh api` 均确认远程已含 4 个新文件 |
| 提交范围 | 仅 `data_hub/edb/` 下 6 个文件（822 行新增），仓库内其它 41 个未跟踪模块（`collectors/`、`cache/`、`sources/`）与本次改造无关，**未纳入提交** |
| 部署副本 | `ses_gffe5e3bd864efffe9ENnDdpdPZ1V6E/_dh` 四个新文件与新提交内容 md5 一致；该副本 remote 无凭据，未单独推送 |
| 克隆验证 | 远程全新克隆可导入 `data_hub.edb`：10 个数据集 + 201 条序列；交易日历/两融汇总/涨跌停三接口实跑 `ok=True`（需设 `TS_TOKEN` 等环境变量，令牌不落盘） |
| 工程侧 | 按用户要求**仅更新本地**、不入库不推远程；`margin_monitor` 目录本身非 git 仓库 |
## 7. 第二轮改造（2026-11-13 夜）：取数全部改走 data_hub 统一数据源

按「以后不再自己写数据获取、统一用 data_hub 的数据接口」的要求，把上一轮自建的
HTTP 抓取器彻底去掉：

| 项目 | 上一轮 | 本轮 |
|---|---|---|
| 取数通道 | `edb/fetchers/tsp_proxy.py`（自建 requests + 自读 token + 自管限流） | `core.sources.TushareSource.query()`（data_hub 既有统一数据源） |
| 凭据/代理 | 自建解析（环境变量 → 私有文件 → 历史 ts_config） | `core.credentials` + `core.tushare_config` 的代理→官方自动降级 |
| 限流/重试 | 自建 0.55s 串行 + 3 次退避 | 统一源限流之上补 0.55s 串行；`ip超限/每分钟` 类错误等 20s 后重试（共 5 次） |
| 自建模块 | `tsp_proxy.py` 保留 | **`tsp_proxy.py` 已删除**，仓库内不再有自建 HTTP 取数实现 |

配套修复：

1. `core/tushare_config.py`：`TUSHARE_PROXY_TOKEN` 为空时回落 `core.credentials.get_tushare_token()`
   （此前 `get_secret` 的窄别名集合取不到值，导致探活判 `dead`、整条 Tushare 通道静默失效）。
2. `core/sources/tushare_source.py`：新增公开方法 `query(api_name, **params)`，供 EDB 等上层
   按接口名取数，复用统一凭据、统一代理地址、全局串行限流与 IP 超限重试。
3. `edb/fetchers/market_flow.py`：全部接口改调 `TushareSource.query`；日期列统一归一
   （`fund_nav` 的 `end_date/nav_date` → `trade_date`，丢空日期行），避免拼接后
   `astype(int)` 因 NaN 整批报错；`fund_daily` 取不到时用净值补 `close` 并在 `attrs`
   标明实际通道，不补零、不丢行。
4. `edb/DATASETS.md`、`dh.py` 文档同步；接口契约（`edb.get_dataset` / `get_dataset_result`）不变。

验证：

- 逐接口实跑（20261112）：两融汇总 3 行、个股明细 4490 行、每日指标 5573 行、涨跌停 1 行、
  股票基础 5579 行、申万映射 3454 行、指数日线与 ETF 份额/行情均正常返回。
- 取数等价：`margin_detail` 4490 行、`daily_basic` 5574 行与改造前缓存逐列比对，数值最大差异 0；
  两融汇总三所 9 列差异 0。
- 端到端：`python run_daily.py --dry-run` 全链路跑通（466s，失败行 0），报告A/B 与改造前
  **逐字节一致**（md5 `9d357825…` / `baf87602…`），基准日 20261112、红标 0 项 / 2 项不变。

> 面板数据（个股两融明细、每日指标、股票基础信息、申万映射）仍是 EDB 的**数据集接口**
> （`get_dataset`），序列接口只能承载单值时间序列；两条通道同在 `data_hub.edb` 下，
> 业务侧只认 `edb.*`，不再接触任何数据源细节。
