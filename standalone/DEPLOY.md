# standalone 部署 · 一键执行

> **AnchorStructor 大一统环境**：所有成员库是同一个根目录下的兄弟目录，装进同一个
> Python 环境，跨库一律 `import` —— 不写路径、不写薄壳、不关心脚本在哪。
>
> 三条命令装完，定时任务就能按点跑。

---

## 0. 三条命令

```bash
git clone https://github.com/baizhiwei9/stock-dashboard.git AnchorStructor/stock-dashboard
cd AnchorStructor/stock-dashboard
bash standalone/install.sh
```

`install.sh` 做的事（幂等，可重复执行）：

| 步骤 | 做什么 |
|---|---|
| 1 | 检查 Python ≥ 3.10 |
| 2 | 在 `AnchorStructor/` 下 clone 缺失的成员库（兄弟目录）：`techAnly-summary`、`commodities_strategies`、`datahub-multi-tier`（私有，需 token） |
| 3 | 建一个共用 venv：`AnchorStructor/.venv` |
| 4 | 先装 `requirements-runtime.txt`（全局第三方库），再 `pip install -e` 每个成员 |
| 5 | 生成 `standalone/config.env` |
| 6 | **从 `/tmp` 自检**（证明不依赖当前目录）：看门狗 `--dry` + 打印技术库入口 |
| 7 | 装 crontab 标记块（**只管理标记块，其它行一条不动**） |

可选参数：

```bash
bash standalone/install.sh --dry-run     # 只看会做什么
bash standalone/install.sh --no-cron     # 只装环境
bash standalone/install.sh --refresh     # 强制 pull 成员库
AS_ROOT=/opt/AnchorStructor bash standalone/install.sh
```

---

## 1. 目录长什么样

```
AnchorStructor/                 ← 大一统根目录
├── AnchorStructor/             ← 清单仓库（members.toml / bootstrap.sh），可选
├── techAnly-summary/           ← 技术分析（缠论/拓扑/SMC/大盘日报）
├── commodities_strategies/     ← 期货策略
├── datahub-multi-tier/         ← 数据层（私有）
├── stock-dashboard/            ← 本仓库，standalone 在这里
└── .venv/                      ← 一个解释器，所有成员安装在这里
```

**为什么这样最省事**：

- 跨库调用靠 `import`，不靠相对路径 → 成员库挪去哪、隔多远都不影响；
- 升级某个库 = `git pull` 那个目录，不用重装别的；
- 迁机器 = clone 同一套兄弟目录 + 跑一次 `install.sh`。

---

## 2. 需要你填的两样

编辑 `standalone/config.env`（首次运行自动生成）：

```ini
# 必填：飞书告警 webhook（看门狗推送用）
FEISHU_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/xxxx

# 私有库 token（datahub-multi-tier 需要）
GH_TOKEN=***

# 可选
# WORKSPACE=/opt/openclaw-workspace
# AS_ROOT=/opt/AnchorStructor
```

也可以全部走环境变量：

```bash
FEISHU_WEBHOOK=... GH_TOKEN=*** AS_ROOT=/opt/AnchorStructor bash standalone/install.sh
```

---

## 3. 这一层里有什么

```
standalone/
├── install.sh              # 一键部署
├── crontab.jobs            # crontab 模板（渲染 __VENV__/__ROOT__/__WS__）
├── config.env.example      # 配置模板
├── _shared.py              # 自包含共享工具（只用标准库）
├── market_tech/run.py      # 大盘技术拆解日报（工作日 20:25）
├── cron_guard/guard.py     # 定时任务停摆看门狗（每 30 分钟）
└── liquidity_monitor/       # 货币流动性监控（工作日 11:10 / 17:10）
```

**这些脚本里没有开发机路径，也没有薄壳转发。** 路径解析一律：

1. 环境变量（`AS_ROOT` / `OPENCLAW_WORKSPACE` / `TECH_WS` / `DATAHUB_WS` / `FEISHU_WEBHOOK`）
2. `standalone/config.env`
3. AnchorStructor 根下的兄弟目录
4. 常见默认位置
5. 都没有 → **报错并说清楚缺什么**，绝不静默降级

---

## 4. 依赖是怎么变成「库」的

| 以前 | 现在 |
|---|---|
| `ocsecrets.feishu_hook()`（本机私有模块） | `_shared.feishu_hook()`：env → config.env → 常见配置 → 可选 ocsecrets |
| `bin/trade_day.py`（本机脚本） | `_shared.is_trade_day()`：DataHub 日历 → akshare（缓存 30 天）→ 工作日兜底 |
| 直接跑 `/root/techAnly-summary/strategies/market_tech_daily.py` | `pip install -e techAnly-summary` → console script `market-tech-daily`，或 `python -m strategies.market_tech_daily` |
| `WS/optstack` 里找 `data_hub` | `pip install -e datahub-multi-tier`（`import data_hub` 直接可用） |

---

## 5. 装完怎么验

```bash
AS=~/AnchorStructor
$AS/.venv/bin/python $AS/stock-dashboard/standalone/cron_guard/guard.py --dry
$AS/.venv/bin/python $AS/stock-dashboard/standalone/cron_guard/guard.py --list
$AS/.venv/bin/python $AS/stock-dashboard/standalone/market_tech/run.py --no-push --no-chart
$AS/.venv/bin/market-tech-daily --no-push --no-chart      # 直接调安装出来的命令
cd /tmp && $AS/.venv/bin/python -c "import data_hub, charts, topology; print('ok')"
```

期望：`guard.py --dry` 打出全部任务状态且不报错；`run.py` 最后一行是
`[market_tech] 用时 Ns rc=0 新报告=1 推送标记=...`。

---

## 6. crontab 怎么管的

`install.sh` 只管理这两行标记之间：

```cron
# >>> standalone tasks (managed by install.sh) >>>
...
# <<< standalone tasks <<<
```

- 第一次：追加到末尾，**其它行一条不动**；
- 再执行：只替换块内内容；
- 移除：删掉标记块即可。

---

## 7. 排错

| 现象 | 处理 |
|---|---|
| `找不到「大盘技术拆解」实现` | 成员库没装：`cd $AS && .venv/bin/pip install -e techAnly-summary` |
| `data_hub 不可用` | 私有库要 token：设 `GH_TOKEN` 重跑，或把目录手工 clone 到 `$AS/datahub-multi-tier` 再跑 `install.sh` |
| 看门狗不推送 | `FEISHU_WEBHOOK` 没配：`guard.py --force` 看返回 |
| 日报 rc=3 | 跑完但既无推送标记也无新报告 → 看 techAnly 自己的输出 |
| 日报 rc=4 | 有报告但推送失败 → 飞书/QQ 通道（token、群 id、长度） |
| 整点没跑 | `crontab -l` 看标记块；`guard.py --dry` 看该任务最后写入时间 |
