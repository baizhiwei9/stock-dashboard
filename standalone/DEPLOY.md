# standalones 部署 · 一键执行

> 目标：**在一台新机器上，三条命令跑完，所有定时任务就能按点执行。**
> 不依赖开发机的目录结构、不依赖本机私有库、不靠「薄壳转发到某台机器」。

---

## 0. 三条命令

```bash
git clone https://github.com/baizhiwei9/stock-dashboard.git
cd stock-dashboard
bash standalone/install.sh
```

`install.sh` 会依次做：

| 步骤 | 做什么 | 失败时 |
|---|---|---|
| 1 | 检查 Python ≥ 3.10 | 明确报错并退出 |
| 2 | 创建虚拟环境（默认 `~/.standalone-venv`，可用 `--venv` 改） | 提示 `apt install python3-venv` |
| 3 | `pip install` 技术分析库（公开库，自带 `market-tech-daily` 命令） | 报错退出 |
| 4 | 有 `GH_TOKEN` 时顺带装 DataHub（私有库） | 警告，可改用 `DATAHUB_WS` 指源码 |
| 5 | 生成 `standalone/config.env`（首次） | — |
| 6 | 自检：看门狗 `--dry` + 打印大盘技术拆解入口 | 打印原因 |
| 7 | 安装 crontab 标记块（**只增不覆盖**） | 显示将写入的内容 |

可选参数：

```bash
bash standalone/install.sh --dry-run      # 只看会做什么，不落盘、不碰 crontab
bash standalone/install.sh --no-cron      # 只装环境，不动 crontab
bash standalone/install.sh --venv /opt/sa # 指定虚拟环境位置
```

---

## 1. 需要你填的两样东西

编辑 `standalone/config.env`（`install.sh` 首次会生成）：

```ini
# 必填：飞书告警 webhook（看门狗推送用）
FEISHU_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/xxxx

# 私有库 token（装 DataHub / 落库取数用；公开库不需要）
GH_TOKEN=ghp_xxx

# 可选：数据/缓存目录（默认 ~/.openclaw/workspace）
# WORKSPACE=/opt/openclaw-workspace
```

> 也可以全部用环境变量：`FEISHU_WEBHOOK=... GH_TOKEN=... bash standalone/install.sh`

---

## 2. 这一层里有什么

```
standalone/
├── install.sh              # 一键部署（本文件描述的那个）
├── crontab.jobs            # crontab 模板（install.sh 渲染后装进 crontab）
├── config.env.example      # 配置模板
├── _shared.py              # **自包含**共享工具（只用标准库）
├── market_tech/run.py      # 大盘技术拆解日报（工作日 20:25）
├── cron_guard/guard.py     # 定时任务停摆看门狗（每 30 分钟）
└── liquidity_monitor/      # 货币流动性监控（工作日 11:10 / 17:10）
```

**这些脚本里没有任何开发机路径**。所有路径都按这个顺序解析：

1. 环境变量（`OPENCLAW_WORKSPACE` / `TECH_WS` / `DATAHUB_WS` / `FEISHU_WEBHOOK` / `GH_TOKEN`）
2. `standalone/config.env`
3. 常见默认位置（`~/techAnly-summary`、`~/.openclaw/workspace` …）
4. 都没有 → **明确报错并告诉你该装什么**，绝不静默降级成「任务跑了但什么都没干」

---

## 3. 依赖是怎么变成「库」的

以前这些都靠本机小工具，新机器上根本不存在。现在：

| 以前依赖 | 现在 |
|---|---|
| `ocsecrets.feishu_hook()` | `_shared.feishu_hook()`：env → config.env → 常见配置 → 可选 ocsecrets |
| `bin/trade_day.py`（交易日历） | `_shared.is_trade_day()`：DataHub 日历 → akshare（缓存 30 天）→ 工作日兜底 |
| 直接跑 `/root/techAnly-summary/strategies/market_tech_daily.py` | `pip install anchorstructor-techanly-summary` → 命令 `market-tech-daily`（源码目录仍可作后备） |
| `WS/optstack` 里找 `data_hub` | `pip install anchorstructor-datahub`，或 `DATAHUB_WS` 指源码 |

技术分析库的 `pyproject.toml` 也补了 `market-tech-daily` console script 和运行依赖声明，
所以 `pip install` 一步就把「能跑起来」需要的东西全带上。

---

## 4. 装完怎么验

```bash
~/.standalone-venv/bin/python standalone/cron_guard/guard.py --dry     # 任务表 + 当前状态
~/.standalone-venv/bin/python standalone/cron_guard/guard.py --list    # 受监控任务清单
~/.standalone-venv/bin/python standalone/market_tech/run.py --no-push --no-chart   # 跑一次日报（不推送）
~/.standalone-venv/bin/market-tech-daily --no-push --no-chart          # 直接调 console script
```

期望：`guard.py --dry` 打出 11 行任务状态且不报错；`run.py` 最后一行是
`[market_tech] 用时 Ns rc=0 新报告=1 推送标记=...`。

---

## 5. crontab 怎么管的

`install.sh` 只管理这两行标记之间的内容：

```cron
# >>> standalone tasks (managed by install.sh) >>>
...
# <<< standalone tasks <<<
```

- 第一次：追加到 crontab 末尾，**其它行一条不动**；
- 再执行：只替换块内内容，块外原样保留；
- 想彻底移除：删掉这两行标记之间的内容即可。

---

## 6. 排错

| 现象 | 原因 / 处理 |
|---|---|
| `找不到「大盘技术拆解」实现` | 技术分析库没装上：`pip install git+https://github.com/baizhiwei9/techAnly-summary`，或在 config.env 设 `TECH_WS` |
| `data_hub 不可用` | 私有库要 token：设 `GH_TOKEN` 后重跑 install.sh，或 `DATAHUB_WS=/path/to/datahub-multi-tier` |
| 看门狗不推送 | `FEISHU_WEBHOOK` 没配：`python standalone/cron_guard/guard.py --force` 看返回码与 message |
| 日报 rc=3 | 跑完了但既没推送标记也没新报告 → 查 techAnly 自己的日志输出 |
| 日报 rc=4 | 有报告但推送失败 → 飞书/QQ 通道问题（token、群 id、长度超限） |
| 任务整点没跑 | 先看 `crontab -l` 有没有标记块；再看 `guard.py --dry` 里该任务最后写入时间 |
