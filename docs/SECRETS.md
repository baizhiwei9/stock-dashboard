> 唯一真源：`case/_lib/app_secrets.py`（读取）、`case/_lib/secrets.example.json`（模板）、
> `setup.py` / `install.sh`（安装门禁）。本文件是字段说明，供人工查阅。

# 敏感配置（secrets）

## 规则

1. **敏感值只放 `~/.config/stock-dashboard/secrets.json`**，代码、`modules.json`、`sections.json`、
   `task.json`、HTML 里都不许写明文。
2. `~/.config/stock-dashboard/secrets.json` 已 `.gitignore`，权限必须是 `600`。
3. 仓库只提交 `case/_lib/secrets.example.json`（占位值，字段清单）。
4. 安装/启动门禁：``python3 setup.py`（或 `./install.sh`）强制补齐必填项；缺项时安装不通过，
   调度器启动前也会再校验一次。

## 字段

| key | 必填 | 说明 |
|---|---|---|
| `api.password` | 是 | 看板管理密码 / 调度器 HTTP 鉴权（`X-SD-PW`）。≥12 位、含两类字符（大小写/数字/符号任两类），弱口令直接拒收。 |
| `api.registry_key` | 是 | 外部模块注册密钥（`X-SD-KEY`）。≥16 位，不要与管理密码相同。 |
| `feishu.app_id` | 否 | 飞书自建应用 App ID（发应用消息/上传图片时需要）。 |
| `feishu.app_secret` | 否 | 飞书应用 App Secret。 |
| `feishu.webhook` | 否 | 群机器人 Webhook。 |
| `feishu.chat_id` | 否 | 发送目标会话（`oc_...`）。 |
| `feishu.chats.<key>` | 否 | 具名群（`stocks` / `tugou` / `tags`）。由 `case/_lib/notify_init.py:chat_id(key)` 读取；缺配时**回落到** `feishu.chat_id`（默认群）。 |
| `tushare.token` | 否 | Tushare Pro token。 |
| `tushare.official_token` | 否 | Tushare 官方站 token（备用通道）。 |
| `email.smtp_host` | 否 | SMTP 主机，默认 `smtp.163.com`。 |
| `email.smtp_port` | 否 | SMTP 端口，默认 `465`（SSL）。`25` 是明文端口，多数云主机已封。 |
| `email.username` | 否 | SMTP 账号。 |
| `email.password` | 否 | SMTP 授权码（**不是**登录密码）。 |
| `email.sender` | 否 | 发件人地址。 |
| `email.recipients` | 否 | 收件人，多个用逗号分隔。 |
| `fred.api_key` | 否 | FRED API key（美债信用利差；缺省走无 key CSV）。 |
| `treasury.client_id` | 否 | 美财政部回购结果 API 的 client_id（缺省跳过回购明细）。 |
| `treasury.client_secret` | 否 | 同上，client_secret。 |
| `center.url` | 否 | 看板中心（Async Dashboard Server）地址。客户端写数据、`ingest_forward` 转发、传 HTML 报告都用它；环境变量 `ASYNC_DASHBOARD_URL` / `ASYNC_DASHBOARD_CENTER` / `DASH_INGEST_URL` 可覆盖。 |
| `center.token` | 否 | 中心 admin token（`POST /api` 与 `/api/v1/*` 共用）。中心与客户端填**同一份**；不进代码、不进仓库。 |
| `center.password` | 否 | 看板页面口令（只挡读）。本机预览可弱一点，公网必须换强口令。 |
| `center.dashboard_url` | 否 | 看板页面地址（给报告里的链接用，可选）。 |
| `center.client_id` | 否 | 客户端 ID（走密钥制时用，每个 client 自己的，不共用 token）。 |
| `center.client_secret` | 否 | 客户端密钥（签发时只显示一次）。 |
| `alert.webhook` | 否 | 任务失败/告警 webhook。 |

## 飞书群目标（chat_id）

仓库里**不写死** chat_id —— 写死等于把「发哪个群」进了公开仓。所有发送入口统一调
`case/_lib/notify_init.py`：

```python
from notify_init import chat_id, chat_hint
chat = chat_id("stocks")        # 具名群；缺配回落默认群，连默认群都没有才返回空串（chat_hint 给指引）
```

取值顺序：`NOTIFY_APP_STOCK_DASHBOARD_FEISHU_CHAT_ID[_<KEY>]` → secrets 的
`feishu.chats.<key>` → 默认群（`NOTIFY_APP_STOCK_DASHBOARD_FEISHU_CHAT_ID` →
DataHub 通知模块 app profile 的 `apps.stock-dashboard.feishu.chat_id` → secrets 的
`feishu.chat_id`）。具名群（`stocks` / `tugou` / `tags`）没配时**回落到默认群** ——
宁可发错群也要把报告发出去；只有连默认群都没有才跳过并报缺。

排查「这条发到哪个群」用 `resolve_chat(key)`，或在命令行看 `status`：

```bash
python3 case/_lib/notify_init.py status        # 各群的来源（不打印 id 明文）
```

shell 与 `modules.json` 里取（缺配退出码 1，错误提示写 stderr）：

```bash
python3 case/_lib/notify_init.py chat stocks   # 打印 chat_id
python3 case/_lib/notify_init.py status        # 只看通道有没有值
```

## 配置文件查找顺序（含兼容位）

`case/_lib/app_secrets.py:file_candidates()` 按下面顺序找，**第一个存在的生效**：

| 优先级 | 路径 | 定位 |
|---|---|---|
| 1 | `$COZE_SECRETS` / `$APP_SECRETS_FILE` | 显式指定，命中即止，不静默回退 |
| 2 | `~/.config/stock-dashboard/secrets.json` | **主位，新部署只用这个** |
| 3 | `<仓库>/config/secrets.json` | 兼容位（旧文档时代的部署） |
| 4 | `<仓库>/case/_lib/secrets.json` | 兼容位（更旧） |
| 5 | `~/.config/stock-dashboard/feishu_secret.json` | 旧版单文件（只有飞书 4 项） |
| 6 | `<仓库>/case/_lib/feishu_secret.json` | 旧版单文件 |

**新部署请只用第 2 位。** 3–6 留着是为了让按旧文档装好的机器不用改就能继续跑，
不代表推荐做法——如果你在仓库里建回 `config/secrets.json` 放凭据，它照样会被读到，
但那样既容易误提交，也让「凭据在仓外」这条规则形同虚设。

排查「为什么我改了文件没生效」时，先跑：

```bash
python3 case/_tools/check_secrets.py --paths
```

它会列出全部候选**文件**路径、哪些存在、当前生效的是哪个（`✓` 生效 / `·` 不存在）。
环境变量那一路不在此列，用 `echo $COZE_SECRETS` 自查。

## 环境变量覆盖

临时覆盖不用改文件，环境变量优先于配置文件：

```bash
# 通用写法
export COZE_SEC_FEISHU_WEBHOOK='https://...'
export COZE_SEC_TUSHARE_TOKEN='...'
# 常用项的传统别名
export FEISHU_WEBHOOK='...'
export TUSHARE_TOKEN='...'
export SMTP_PASSWORD='...'
```

`$COZE_SECRETS` 可以显式指定另一个配置文件路径（设置后就只用它，不静默回退）。

无 TTY 的机器（CI / 批量装机 / agent 设备）用环境变量喂值，`setup.py --init`
会把它们落盘到配置文件，后续启动不用再带同样的环境变量：

```bash
export COZE_SEC_API_PASSWORD='<至少12位，含两类字符>'
export COZE_SEC_API_REGISTRY_KEY='<至少16位>'
export COZE_SEC_FEISHU_APP_ID='cli_xxx'
export COZE_SEC_FEISHU_APP_SECRET='xxx'
export COZE_SEC_FEISHU_WEBHOOK='https://open.feishu.cn/open-apis/bot/v2/hook/xxx'
python3 setup.py --init            # 落盘 + 完整校验，不交互
```

`--init` 只补**文件里还没有**的项，已有值不覆盖，所以重复跑是幂等的。
`check_secrets.py --init` 也保留（交互式补齐，有终端时更省事），但它只判
`REQUIRED_KEYS`（api.password / api.registry_key），**不能当安装门禁用**——
飞书在选填组里，装过了但推送必失败。安装门禁一律用 `setup.py --check --file-only`。

### 门禁校验的是磁盘，不是环境变量

`--file-only` 只认凭据文件：校验时把 `COZE_SEC_` 前缀和 `ENV_ALIASES` 里的值注入变量
临时从 `os.environ` 摘掉，校验完恢复。`COZE_SECRETS` / `APP_SECRETS_FILE` 这类
**指定文件位置**的变量会保留 —— 它们不是值，摘掉就读不到文件了。

不带 `--file-only` 时校验的是「环境变量 ∪ 文件」。装机脚本里刚 `export` 的 `COZE_SEC_*`
还在环境里，于是文件压根没写成功也会全绿 —— 装完磁盘空空如也，等第一次启动才
fail-closed。这种假通过比直接失败贵得多。

`--init` 自带的校验也是走 `--file-only` 口径，所以落盘后立刻就能发现「写进去的是弱口令」。

### 维护须知：新增「能提供凭据值」的环境变量入口

值注入来源目前只有两处，合起来是全部：

| 来源 | 定义位置 |
| --- | --- |
| `COZE_SEC_` 前缀 | `app_secrets._env_names()` 自动派生 |
| `ENV_ALIASES` 里的裸名（`FEISHU_APP_ID` / `SCHEDULER_PASSWORD` …） | `app_secrets.ENV_ALIASES` |

`setup.py` 的 `_VALUE_ENV_NAMES` 直接从 `ENV_ALIASES` 派生，所以往 `ENV_ALIASES` 里
加别名会自动被 `--file-only` 摘掉，不用改两处。

**但引入新前缀时（不是 `COZE_SEC_`）必须同时改 `setup.py:_state()`**：

```python
if k.startswith("COZE_SEC_") or k in _VALUE_ENV_NAMES:
```

不改这行，新变量不会被摘掉，`--file-only` 会重新变成假通过。

自检（加完新变量跑一遍，空盘上应该 `exit 1`）：

```bash
TMP=$(mktemp -d)
env -i HOME=$TMP PATH=/usr/bin:/bin \
  COZE_SEC_API_PASSWORD='StrongPass2026ab' \
  COZE_SEC_API_REGISTRY_KEY='0123456789abcdef0123456789abcdef' \
  <你的新变量>='xxx' \
  python3 setup.py --check --file-only; echo "exit=$?"
# exit 0 = 新变量没被摘掉，门禁假通过
```

## 只认环境变量的老脚本

对读取 `FEISHU_WEBHOOK` / `SMTP_*` / `TUSHARE_TOKEN` 等环境变量的脚本：

```bash
eval "$(python3 case/_lib/app_secrets.py --env)"
```

调度器启动时会自动做同样的导出（api.password / registry_key 除外，不下发给任务子进程）。

## 历史泄露处置

这些凭据曾经以明文进过 git 历史（即使现在删掉，历史仍可检出）：

- 飞书 App Secret / 群机器人 Webhook
- Tushare token（含官方站备用 token）
- 163 邮箱 SMTP 授权码
- 看板管理密码 / 注册密钥

**必须全部轮换**（飞书后台重置 App Secret、群机器人重建、Tushare 重置 token、
邮箱重置授权码、安装时重新输入新的 api.password / registry_key）。
轮换后旧值作废，历史里的明文即失效。
