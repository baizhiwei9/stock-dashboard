# stock-dashboard

A 股三级监控看板。**Tab（大类）→ 子类（model）→ task（可定时）**，一套页面把指数结构、期货基差、期权定价、流动性与宏观放在同一口径下看。

数据全部来自同级 [dataHub](https://github.com/baizhiwei9/datahub-multi-tier) 的 `data_hub.tech` 统一接口，本仓库只负责**编排、渲染、发布**，不直连数据源。

---

## 目录

| 文件 | 作用 |
|---|---|
| `build.py` | 生成 `index.html`（唯一渲染入口，纯 Python，无前端框架） |
| `scheduler.py` | 任务调度器 + HTTP 控制台：按 `modules.json` + `case/*/task.json` 里每个 task 的启停时间跑；**业务任务不写 crontab**，只用一条 cron 巡检本进程存活（见「调度与守护」） |
| `sd_watchdog.sh` | scheduler 看门狗：cron 每分钟调一次，按心跳判定存活，未运行/僵死则拉起、重启，连续失败才告警 |
| `manager.py` | 命令行运维：模块清单 / 体检 / 手动跑 / 启停 / 板块显隐 |
| `modules.json` | 模块与调度配置（**不含任何口令**；口令/密钥见 `config/secrets.json`） |
| `sections.json` | Tab 与子类结构 |
| `registry.json` | 已注册 Worker 清单 |
| `publish.sh` | 发布到 Coze Pages |
| `run_daily.sh` | 旧版一次性全量刷新（仍跑 3 个旧 producer，不覆盖 case 任务；dumate 分支建议用 scheduler） |

## 快速开始

> **部署到新机器？先看 [DEPLOY.md](DEPLOY.md)，第一步必须跑 `python3 setup.py`。**
> 飞书凭据（APP ID / APP Secret / Webhook）已从代码中移除，改为安装门禁：凭据没配、
> 配错、或配了连不通飞书，`setup.py` 返回非 0，安装不应继续。运行期 `runner.py` 也会在
> 任务启动时预检凭据，避免跑到最后一步的推送阶段才失败。


```bash
./install.sh                # 首次安装：强制输入 api.password / api.registry_key 等敏感项，缺项不能继续

python3 scheduler.py fg     # 前台跑调度（同时起 HTTP 控制台，端口见 modules.json）
python3 build.py            # 或单次生成 index.html
python3 manager.py list     # 命令行运维：清单 / status / run / enable / disable
```

敏感配置默认放 `~/.config/stock-dashboard/secrets.json`（仓外最安全，权限 0600；文件名 `secrets.json`
命中 `.gitignore`），兼容旧部署的 `<repo>/config/secrets.json` 与 `<repo>/case/_lib/secrets.json`
也在查找路径里。字段清单见 [`docs/SECRETS.md`](docs/SECRETS.md)；仓库里唯一的占位模板是
[`case/_lib/secrets.example.json`](case/_lib/secrets.example.json)（`config/` 目录已不存在，
不要再去那里找模板）。
`./install.sh` 与 `scheduler.py` 启动前都会校验，缺必填项直接拒绝启动。

`manager.py` 是**命令行工具**，不监听端口；HTTP 控制台和注册接口都由 `scheduler.py`
提供（默认端口 `modules.json` 的 `api.port`，现为 `8767`）。

`build.py` 依赖 `data_hub`：**首选已安装的 `data_hub` 包**（`pip install -e` 之后直接可用，
见 [`DEPLOY.md` §2.1](DEPLOY.md)）；没装时才回落到 `DATA_HUB_PATH` / `DATAHUB_DIR` / `EDB_REPO`
或同级 `../datahub-multi-tier`（见 `datahub_path.py`）。

## 核心约定

### key 一律用指数，不用 ETF

看板的每个格子用**指数代码**当 key（`000300.SH`、`000905.SH`、`399006.SZ`、`000688.SH`、`000016.SH`、`000852.SH`），不用对应的 ETF。

指数与它的 ETF / 期权标的在 `data_hub.tech.registry` 里配成 pair，取值时哪边有数据用哪边。这样"看股市风险"时，缠论的结构分解和 ETF 期权的情绪定价能落在**同一个 key** 上，不会因为代码不同而拼不起来。

### 期货用品种主连当 key

`AU.SHF`（沪金主连）、`RB.SHF`（螺纹主连）…… 品种是 key，合约是属性。

`AU2412.SH` / `AU0` / `au` / `黄金` / `沪金` 全部归到 `AU.SHF`。看板显示的是**品种视角**：主连价、涨跌、当前主力合约、期限结构（主力−次主力）、基差（仅股指有现货指数）、持仓。

Tushare 主连后缀有坑，注意：SHFE→`.SHF`、DCE→`.DCE`、INE→`.INE`、**CZCE→`.ZCE`**、**CFFEX→`.CFX`**。

### 期权挂到指数上

`option.atm_iv` / `option.iv_skew` / `option.pcr_oi` / `option.pcr_vol` / `option.vix` 五个指标挂在指数 key 上，不单列期权标的。一个指数可能有多套期权（沪深300 既有 IO 股指期权也有 510300 ETF 期权），只取「现货与指数同一只」的那套，口径最干净。

IV / Skew 库内是小数，展示时 ×100 转 %。分位需要 ≥30 个样本才算，不够就 NA——**不编造、不拿旧值顶替**。

## dumate 分支：只展示，任务全部搬进 `case/`

`dumate` 分支把「计算」和「展示」分开：所有任务以独立目录搬进 `case/`，由 `scheduler.py`
按各自 `task.json` 的 `sched` 定时执行，产出写 DataHub 指标仓，`build.py` 再按 `section`
标签渲染。老的 producer 配置仍留在 `modules.json`（现 10 个 module，**全部 `enabled=true`**，
与 case 任务并存；`macro` / `liquidity` / `bond` 已迁 ak-data `config/tasks.toml`），
不要再按「producer 已全部停用」理解。

```
case/<task-key>/
├── task.json           任务元数据：section / metrics / sched / cmd / deliver
├── out/latest.json     本次产出的标准指标（运行后生成，不入库）
└── *.py                任务代码（白名单复制，不含数据与产物）
```

数据链路：

```
case 任务跑完 → out/latest.json → case/_lib/publish.py → data_hub.tech 指标仓 → build.py
                                          └─→ 总服务器 /api（多机汇总，见下）
```

### 多机汇总：落库后自动推总服务器

任务分散在多台机器上跑，每台只跑自己 `task.json` 里启用的那部分，所以**单机看板必然缺数据**。
`publish.publish_one` 在真落库成功之后，会把同一批行推一份到总服务器
`https://stock-dashboard.coze.site/api`，由总服务器统一入库、统一渲染。

```
任务跑完 → out/latest.json → publish.py → 写本地库
                                       └→ ingest_forward.forward() → POST /api → 总服务器入库 → 看板「外部推送」栏目
```

配置全部集中在 **`config/`** 两个文件里，改完下次任务触发即生效，不用重启：

| 文件 | 管什么 | 入库吗 |
|---|---|---|
| `config/ingest.json` | 总服务器 URL / token / 总开关 | **不入库**（已 gitignore，模板见 `config/ingest.example.json`） |
| `config/push.json` | 各模块飞书推送开关（模块名 / `default`） | 入库 |

```bash
cp config/ingest.example.json config/ingest.json   # 首次部署做一次
vi config/ingest.json                              # 填 token
```

| 点 | 行为 |
|---|---|
| 云主机（总服务器自己） | `hub_is_self()` 自动跳过，不推给自己 |
| 没配 token | 安静跳过并记一行日志，绝不硬发 |
| 总开关 | `config/ingest.json` 的 `enabled: false`，或 `DASH_INGEST_OFF=1` |
| 临时覆盖 | `DASH_INGEST_URL` / `DASH_INGEST_TOKEN` / `DASH_INGEST_DOMAIN` 环境变量 |
| 失败影响 | **零**。异常全吞只记日志，超时 5 秒，转发失败不等于任务失败 |
| 推哪些行 | 只推 `quality=ok`；`missing` 是合法 NA，不往总服务器灌 |
| 幂等 | 靠对端主键 `(date, domain, entity, metric)`，重发只是覆盖 |

### 提交次数限制（2026-12-03）

总服务器 `/api` 按 **client（domain = 任务 key）** 限流，`freq` 由推送方声明：

| freq | 谁 | 每天上限 | 看板「外部推送」栏目 |
|---|---|---|---|
| `daily` | 日更 / 周更 / 月更任务 | **成功 2 次** | 展示，附「今日 N/2 次」 |
| `intraday` | 分钟级任务（`sched.at` 一天 >2 个时间点） | 不限 | **不展示**，只在 `/v1/stats` 服务端看 |

第 3 次提交返回 `429`：

```json
{"detail": "超出次数限制，每天最多两次（clearance_cycle 今天已成功 2 次）"}
```

`freq` 由 `ingest_forward._task_freq()` 自动判，读 `case/<key>/task.json` 的 `sched.at`：
数组且长度 > 2 算分钟级，其余一律日更（读不到配置也按日更，保守）。
成功响应带 `today_count` / `daily_limit`，方便 client 自己感知还剩几次。

服务端 `/v1/stats` 的 `clients` 段列出每个 client 今天的次数与频率；本机 `pull.py`
另有硬闸——`ingest_client` 表里已满 2 次的日更 client，后续提交直接丢弃不落库。

### 本机页面（Async Dashboard）

stock-dashboard 继承 Async Dashboard：`sections.json` 的板块当标签、任务产出当窗口，本机起一页；
同一页里还带「中心 · 接收情况」，直接读总服务器 `/v1/stats`，看谁今天同步了几次、还剩几次。

```bash
./scripts/local_dashboard.sh start      # 起页面，默认 http://<本机IP>:8790/
./scripts/local_dashboard.sh status     # 健康检查
./scripts/local_dashboard.sh stop
./scripts/local_dashboard.sh render     # 静态页 dashboard/index.html
./scripts/local_dashboard.sh smoke      # 读中心 + 写中心自检
```

| 环境变量 | 默认 | 管什么 |
|---|---|---|
| `ASYNC_DASHBOARD_DIR` | 依次找 `../async-dashboard`、`../../async-dashboard` | 框架目录 |
| `ASYNC_DASHBOARD_STATE` | `dashboard/state.json` | 页面快照（重启不丢） |
| `ASYNC_DASHBOARD_SERVER` | 主机名 | 本机节点名（页面不渲染） |
| `ASYNC_DASHBOARD_CENTER` | `https://stock-dashboard.coze.site` | 中心地址，读 `/v1/stats` |
| `ASYNC_DASHBOARD_PORT` | `8790` | 端口 |

| 点 | 行为 |
|---|---|
| 没产出的任务 | 显示模板样例（「还没有 report/image 产出」），不整块消失 |
| 中心 tab | 日更显示「N/2 次」，分钟级显示「不限次」；中心读不到时显示原因，不影响本机页 |
| token | 与写入共用 `config/ingest.json`；没 token 时中心仍可读，写入安静跳过 |
| 多机 | 每台机器的窗口带 `machine`，页面不显示机器名，`/api/v1/machines` 可查 |

### 推送开关 `config/push.json`

```json
{"default": true}
```

`false` = 任务照常跑、照常落库，只是不发飞书。`default` 是没列出的模块的兜底值。
需要临时静音某个模块，加一条 `"模块名": false` 即可。

手动验证某一台机器通不通：

```bash
python3 case/_lib/publish.py --task clearance_cycle    # msg 末尾出现「已推送总服务器 N 行」即通
```

任务编排的**唯一执行入口**是本仓的 `case/_lib/runner.py`（fetch → check → render → emit →
push（可选）→ dispatch）。私有仓 `precious-task` 的 README 里引用的就是**这个文件**，它自己并没有
一份 `case/_lib/runner.py`；换机时只需拷本仓，不要把 runner 当成私有仓的资产。

任务按标签归类，`section` 同时决定面板 Tab 与投递行为。当前 `case/` 下共 56 个 `task.json`，
其中 `_template` 是模板（`_` 前缀不装载、不调度），实际装载 **55 个**：
股票 `stock` 23、期货 `futures` 4、`macro` 11、`liquidity` 5、期权 `option` 6、`bond` 3、
地产 `realestate` 2、`risk` 1；按各自 `task.json` 的 `enabled`，20 个启用、35 个默认停用。
这 55 个都是 `visibility=public`；更细的私有任务在私有仓 `precious-task`（现有 34 个
`task.json`），通过 `CASE_EXTRA_DIRS` 挂进来照常跑、照常落库，只是不上牌面。

常用命令：

```bash
python3 case/_lib/case_registry.py           # 列 case 任务与校验结果
python3 case/_tools/import_py.py --dry-run   # 预览从 _seed/tasks.json 导入
python3 case/_lib/publish.py --all -n        # 校验产出（缺 out/latest.json 时退出码非零）
python3 scheduler.py fg                      # 调度：内置 + case 一体
python3 manager.py list                      # 清单里 case 任务标 case
```

打包到其他服务器：整目录拷过去，`PYTHONPATH` 指到 DataHub 根，`python3 scheduler.py fg` 即可。
任务入口的 `cwd` 已相对化；但部分历史脚本仍引用迁移前 workspace 的绝对路径
（`/home/work/dumate/...`，含少量数据/字体/配置文件），换机首跑前需按实际路径改造或用
`BOND_STRATEGIES_DIR` 之类的环境变量覆盖。细节见 [case/README.md](case/README.md)。

## 调度

弃用 crontab。`scheduler.py` 读 `modules.json` + `case/*/task.json`，每个 task 有自己的启停时间和 enabled 开关，管理页能看到、能点。默认排程：

| 模块 | 时间 | 说明 |
|---|---|---|
| option | 18:10 | 期权日频落库 |
| risk | 21:50 | 风险 · 结构 |
| rmt | 22:10 | RMT 随机矩阵 |
| task_tags | 22:20 | 任务结论转录成带标签指标 |
| chanlun | 22:25 | 缠论 + 趋势 |
| dfa | 22:28 | DFA / Hurst |
| crowd | 22:32 | 拥挤度日报 |
| task_tags_notify | 22:35 | 读标签发飞书（alert 另发邮件） |
| tech_snapshot | 22:37 | 指标仓压成云盘 gzip 快照（换机/换会话恢复用） |
| build | 22:40 | 生成 index.html + 发布（等 build.depends 的 producer 落完数） |
| five_strategy | 08:30 | 五策略综合日报（产出由 task_tags 转录） |
| factor_daily | 08:30 | 资金面因子日报 |
| limit_up_morning | 09:00 | 涨停预测 · 早盘 |
| — | — | `macro` / `liquidity` / `bond` 已迁 ak-data `config/tasks.toml`（macro_daily 21:00、liquidity_daily 21:20、bond_daily 18:40），本仓不再调度 |
| limit_up_noon | 12:00 | 涨停预测 · 午盘（每日一次） |

后 4 个原来是 crontab 里的独立行，现在归 scheduler 管，统一包一层
`data_hub.tech.health_run`：单次失败静默、连败 5 次才发一封邮件、成功一次清零，
不需要额外的巡检 crontab。

## 注册机制

外部 Worker 想往看板加自己的数据：

1. 拿注册密钥调 `POST /api/register`，提交 Worker 名称、接口地址、指标声明
2. 进后台待审批列表
3. 管理页用管理密码批准 → 出现在看板

双密钥分开：`X-SD-PW` 管管理动作，`X-SD-KEY` 只管注册。两者都不在 `modules.json` 里，
也不写进生成的 `index.html`——统一放在部署机的
`~/.config/stock-dashboard/secrets.json` 的 `api` 段（`password` / `registry_key`，
别名 `scheduler` 段同样可读），由安装脚本 `python3 setup.py` 或 `./install.sh`
强制录入，弱口令直接拒收。审批面板要求现场输入管理密码，由同源调度器校验。
详见 [DEPLOY.md](DEPLOY.md)「敏感配置」与 [docs/SECRETS.md](docs/SECRETS.md)。

改密码：`python3 manager.py sections pw '<新密码>'`（调度器每次请求重读凭据，无需重启）。

## 给 Agent 读：JSON 快照

页面给人看，程序读 `snapshot.py`：

```bash
python3 snapshot.py --out snap.json      # 指数四模块 + 期权，一次拿全
python3 snapshot.py --futures            # 额外带期货实时快照（联网，慢）
```

复用 `build.py` 同一套 `data_hub.tech` 接口，口径与页面一致。数据契约（key 用指数、
缺的不补零、IV 已转 %、`direction` 只表达方向）见 [docs/agent_api.md](docs/agent_api.md)。

多 Agent 底座那边有对应的取数角色实现，见
[multi-agent#27](https://github.com/baizhiwei9/multi-agent/pull/27)。

## 发布

```bash
./publish.sh
```

先 `cp index.html` 到干净的 `pub/` 再打包（避开 `state.json.tmp` 的打包竞态），必须带 `--app-id`，否则 CLI 会新建一个错误的应用。
