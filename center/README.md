# stock-center：股市看板的服务型中心

一个进程同时承担三件事，跑在 `stock-dashboard.coze.site`：

1. **站点页面**：`/` 是主看板 `main.html`，`/daily/` 是当天日更 `index.html`，
   `/daily/YYYY-MM-DD.html` 是日更历史快照（旧 `/YYYY-MM-DD.html` 继续兼容），
   `/etf_fund_watch.json` 是主看板资金快照；页面本体存在 state.db 的
   `stock_pages` 表里；
2. **外部推送**：`POST /api`（兼容 `/v1/ingest`、`/v2/ingest`）收指标，
   写 `stock_facts`，按 client + 日期记成功次数；
3. **看板管理**：`/dashboard` 是「外部推送」栏目，`/api/v1/health`、
   `/api/v1/stats`、`/api/v1/machines` 与 precious 中心同一套口径。

和 precious 中心共用 `async-dashboard` 框架的 `create_app()`：路由风格、鉴权头、
成功/错误信封、`/api/v1` 标准接口完全一致；子类只声明自己的表、入库逻辑和
项目路由。**每个服务一个 state.db**，表名带项目前缀，不跨服务共享数据库。

## 结构

```
center/
  __init__.py       包入口（StockCenter / build_center 按需导入）
  _fw.py            定位 async-dashboard（已安装 / ASYNC_DASHBOARD_DIR / 同级仓库）
  bucket.py         Coze 对象存储最小客户端（S3 兼容代理，只用标准库）
  stock_center.py   StockCenter 子类 + 历史兼容路由
  server.py         build_center / create_center_app（uvicorn 入口）
  migrate.py        旧 facts.db + 页面 → 新 state.db
  run.sh            本地/线上启动脚本
```

## 接口

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/`、`/index.html`、`/main.html` | 公开 | 主看板（`main.html`，没有则回退日更页/渲染看板） |
| GET | `/daily/`、`/daily/index.html` | 公开 | 当天日更页（`index.html`） |
| GET | `/daily/YYYY-MM-DD.html` | 公开 | 日更历史快照，保留份数可配 |
| GET | `/YYYY-MM-DD.html` | 公开 | 旧历史快照链接兼容 |
| GET | `/etf_fund_watch.json` | 公开 | 主看板 ETF 资金快照 |
| POST | `/api/v1/ingest`（别名 `/api`、`/v1/ingest`、`/v2/ingest`） | ingest/admin | 收指标，见下 |
| GET | `/api/v1/health`、`/api/v1/stats` | 公开 | 统一健康/统计 |
| GET | `/api/v1/state`、`/api/v1/facts`、`/api/v1/machines` | admin | 框架读接口 |
| GET | `/api/v1/pages`、`/api/v1/pages/<name>` | 公开 | 页面清单 / 单页 |
| POST/DELETE | `/api/v1/pages`、`/api/v1/pages/<name>` | admin | 推/删页面 |
| POST | `/api/v1/images/<tab>?name=x.png`（别名 `/v1/images/<tab>`） | ingest/admin | 原始字节或 JSON |
| GET | `/api/v1/images/<tab>/<name>` | 公开 | 读图（本地盘缺失时回对象存储） |
| DELETE | `/api/v1/images/<tab>/<name>` | admin | 删图（含 `dashboard-images/` 桶内副本） |
| GET | `/v1/images/list`、`/v1/images/drain` | admin | 图片清单（老 pull.py 兼容） |
| GET | `/v1/queue`、`/v1/drain` | 公开 / ingest | 写库失败兜底队列 |
| GET | `/upload` | 公开 | 网页上传图片 |

鉴权头沿用框架的 `extract_token`：`Authorization: Bearer …`，或
`X-Ingest-Token` / `X-Dashboard-Token` / `X-API-Token` / `X-Token`。
`DASHBOARD_TOKEN` 可做管理也可入库；`INGEST_TOKEN` 只能入库。都不设时入库开放、
管理接口 503（只为本地开发）。

### 推送格式

```json
POST /api
X-Ingest-Token: …
X-Dashboard-Server: nas        // 可选，机器名只用于管理

{"domain": "index", "source": "risk_daily", "freq": "daily",
 "entity": "沪深300",
 "rows": [
   {"date": "2026-12-05", "metric": "close", "value_num": 3912.3},
   {"date": "2026-12-05", "metric": "state", "value_text": "偏高"}
 ]}
```

- `domain`：`^[a-z][a-z0-9_]{0,31}$`；`entity` 行内优先，行内没有用请求里的；
- 日期必须是合法 `YYYY-MM-DD`，metric 限 `A-Z a-z 0-9 _ . -`，单次 ≤5000 行；
- `freq=intraday` 不占日更额度，也不进「外部推送」栏目以外的统计口径；
- 日更 client 每天最多成功 `STOCK_INGEST_DAILY_LIMIT`（默认 2）次，落
  `stock_clients` 表，重启不丢；
- 写库失败时整包入 `<HOME>/queue.jsonl`，下次启动 / `/v1/drain` 自动补写；
  仍失败的才交给老 `pull.py` 兜底。

成功响应 `{"ok": true, "ts": …, "written": n, "skipped": k, "today_count": c, …}`，
错误响应 `{"ok": false, "code": "quota_exceeded", "error": "…"}`（429/401/400/413）。

## state.db

| 表 | 归属 | 说明 |
| --- | --- | --- |
| `docs`、`meta`、`schema_migrations` | 框架 | 标签/窗口/图片/同步状态等 |
| `stock_facts` | 本项目 | 主键 `(date, domain, entity, metric)` |
| `stock_clients` | 本项目 | 主键 `(client, day)`，日更配额 |
| `stock_pages` | 本项目 | `name`（main/index/日期/etf_fund_watch.json）、BLOB、sha256 |

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `STOCK_CENTER_HOME` | `/tmp/stock-center` | 状态库、队列、网页包目录 |
| `STOCK_CENTER_STATE` | `dbman:sqlite://<HOME>/state.db` | 存储规格；支持 `sqlite:` / `pkl:` / `dbman:`（`dual:` 需项目表双库适配） |
| `STOCK_CENTER_STATE_DB` | `<HOME>/state.db` | SQLite 路径（显式兼容旧配置） |
| `STOCK_CENTER_STATE_KEY` | `stock-dashboard/state.db` | 对象存储中的库 key |
| `ASYNC_DASHBOARD_REQUIRE_DUAL` | 未设置 | 单库默认适配 stock-center 的 SQLite 项目表；显式设 `1` 仍强制双库 |
| `STOCK_CENTER_QUEUE` | `<HOME>/queue.jsonl` | 兜底队列路径 |
| `STOCK_CENTER_PUBLIC_URL` | `https://stock-dashboard.coze.site` | 帮助页展示地址 |
| `DASHBOARD_TOKEN` / `INGEST_TOKEN` | 空 | 管理 / 入库 token |
| `ASYNC_DASHBOARD_MACHINE` | `stock-center` | 本机机器名 |
| `STOCK_INGEST_DAILY_LIMIT` | `2` | 日更成功次数，`0`=不限 |
| `STOCK_PAGE_KEEP` | `60` | 日期快照保留份数 |
| `COZE_BUCKET_*` / `COZE_WORKLOAD_IDENTITY_*` | 空 | 配齐才启用状态库/图片镜像 |

容器盘是临时的，数据库靠 `StateMirror` 定期 `sqlite3.backup` 到
`stock-dashboard/state.db`，启动时先 `restore_state_db`；图片同时写
`dashboard-images/<tab>/<name>`（与旧 ingest_api 同前缀）和 `.meta.json`，
本地盘缺失时自动从桶里补回。没配对象存储时纯本地运行，适开发和测试。

## 启动与迁移

```bash
pip install -r requirements-center.txt          # fastapi + uvicorn
# 框架：与仓库同级的 ../async-dashboard，或 ASYNC_DASHBOARD_DIR=/srv/async-dashboard
./center/run.sh                                  # 默认 0.0.0.0:10117

python -m center.migrate --dry-run               # 看旧库有多少
python -m center.migrate --pages-dir /root/work/dashboard
```

迁移是幂等的；`facts → stock_facts`（machine 记为 `--machine`，默认 legacy）、
`ingest_client → stock_clients`、`index.html + 日期页 → stock_pages`。图片不搬：
新服务直接读同一个桶前缀，老库里只有文件没有登记行，搬进来反而会撑乱列表。

日更任务 `daily-dashboard/run_daily.sh` 在 `publish.sh` 之前调用
`push_page.py` 推 `index.html` + 日期页（服务端映射到 `/daily/`）；
主看板 `publish.sh` 在 Pages 发布前调用 `push_main.py` 推 `main.html` +
`etf_fund_watch.json`（`STOCK_CENTER_URL` / `STOCK_CENTER_TOKEN`，或
`~/.config/stock-dashboard/secrets.json` 的 `center.url` / `center.token`）；
推送失败只告警，Pages 继续发，原 URL 保持可用作兜底。

## 测试

```bash
pytest test_center.py -q
```

没有 fastapi / async_dashboard 时整文件 skip，不影响日更 CI。
