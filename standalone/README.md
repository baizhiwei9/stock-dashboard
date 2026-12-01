# standalone/ · 独立定时任务（不进 dashboard 调度）

> **一键部署看 [DEPLOY.md](DEPLOY.md)**（三条命令，任意机器可执行）

大佬 2026-12-01 / 12-02 定义的分工：

| 频率 | 放哪 | 谁驱动 |
|---|---|---|
| 每天 1 次 / 每周 1 次 | `case/<key>/` | dashboard `scheduler.py` |
| 每天好几次、盘中多点采样 | **`standalone/<key>/`** | 系统 `crontab` 直接调 |

原因：`scheduler` 面向「日更/周更 + 落库 + 上板」；高频任务塞进去会把并发队列占满，
而且中间态数据（盘中快照）不需要每次上图。

**共同点**：仍然落 DataHub 指标仓，看板照常显示最新值；仍然统一走 `data_hub.notify` 推送。

**可迁移性（2026-12-02 大佬要求）**：这一层里不允许出现开发机路径，也不允许「薄壳转发到
另一个仓库的脚本」。共享小工具收在 `_shared.py`（纯标准库）。

**目录布局 = AnchorStructor 大一统环境**：成员库都是同一个根下的兄弟目录，共用一个 `.venv`，
跨库一律 `import`：

```
AnchorStructor/
├── techAnly-summary/        ← pip install -e
├── commodities_strategies/  ← pip install -e
├── datahub-multi-tier/      ← pip install -e（私有）
├── stock-dashboard/         ← 本仓库（standalone 在它里面）
└── .venv/                   ← 所有成员共用的解释器
```

路径解析一律：`环境变量(AS_ROOT/TECH_WS/…) → config.env → AnchorStructor 兄弟目录 → 常见默认`。

| 任务 | 入口 | 排程 |
|---|---|---|
| 大盘技术拆解日报 | `market_tech/run.py` | 工作日 20:25 |
| 定时任务停摆看门狗 | `cron_guard/guard.py` | 每 30 分钟 |
| 货币流动性监控 | `liquidity_monitor/run.py` | 工作日 11:10 / 17:10 |

## liquidity_monitor · 货币流动性监控

```bash
python3 standalone/liquidity_monitor/run.py            # 算 + 落库（资金面转紧才自动推）
python3 standalone/liquidity_monitor/run.py --push     # 强制推送
python3 standalone/liquidity_monitor/run.py --no-write # 只算不落库（调试）
```

### 为什么是高频

| 时间 | 数据到齐情况 |
|---|---|
| 09:20 前后 | 央行 OMO 公告 |
| 11:00 前后 | SHIBOR 当日定盘 |
| 16:30 之后 | DR007 / FR007 收盘定型 |

所以按 **11:10 / 17:10** 各跑一次：中午看当日资金面，收盘后看定型值。

### crontab

```cron
10 11 * * 1-5 cd /root/ghwork/stock-dashboard && python3 standalone/liquidity_monitor/run.py >> .cache/liquidity_monitor.log 2>&1
10 17 * * 1-5 cd /root/ghwork/stock-dashboard && python3 standalone/liquidity_monitor/run.py >> .cache/liquidity_monitor.log 2>&1
```

### 指标（DataHub 指标仓，sec = CN.LIQ）

| key | 含义 |
|---|---|
| `liq.cash.omo_5d_net` | 近 5 交易日逆回购净投放（亿元） |
| `liq.cash.dr007` | 7 天回购（%） |
| `liq.cash.fr007` | 质押式回购 7 天（%） |
| `liq.cash.shibor_on` | SHIBOR 隔夜（%） |
| `liq.cash.deviation_bp` | 7 天回购相对政策利率偏离（bp） |
| `liq.cash.judgment` | 综合判断（宽松延续 / 待观察 / 边际收紧） |

算不出来写 `quality=missing`，**不补零、不填旧值**。

### 推送

- 默认只在 **资金面转紧**（判断=边际收紧，或 DR007 偏离 > 30bp）时推
- 要每次都推：`--push` 或 `LIQ_PUSH=1`
- 走 `data_hub.notify`，标题自动带【机器名·任务名】

---

## cron_guard · 定时任务停摆看门狗（每 30 分钟）

2026-12-02 大佬定：「如果是产生监控和报告，那你就放到 Standalone 里边」

```bash
python3 standalone/cron_guard/guard.py             # 检查 + 告警（crontab 用这个）
python3 standalone/cron_guard/guard.py --dry       # 只看状态，不推送
python3 standalone/cron_guard/guard.py --list      # 列出受监控任务与阈值
python3 standalone/cron_guard/guard.py --json      # 机器可读
python3 standalone/cron_guard/guard.py --force     # 忽略去重/静默，强推
python3 standalone/cron_guard/guard.py --ack "任务名" --until 2026-12-07   # 已知已修，静默到指定日
python3 standalone/cron_guard/guard.py --no-ack    # 忽略静默名单
```

### 判据（2026-12-01 升级，不再只看「日志 mtime」）

| 判据 | 抓什么 | 例子 |
|---|---|---|
| **排程时段**（主） | 该跑的时段（`slots=[('weekday','20:25')]`）之后日志没写过，且已过 `tol_h` | 20:25 该跑，22:00 还没有新日志 |
| **跑了但没推送**（`err_scan`） | 日志尾部「最后一次成功标记」之后还有 `Traceback`/`RuntimeError` | 2026-11-30/12-01 大盘技术拆解跑完 69 分钟、异常退出、一条没发 |
| 固定 `max_age_h` | 连日志都不写的极端情况 | 任务被删/路径写错 |

- 跨周末、节假日按 **交易日历** 跳过（`trade_days=True`），不会周一早上一堆假警；
- 同一任务同一自然日只报一次（`.cache/cron_guard_state.json`）；
- **01:00–07:00 静默**（`CRON_GUARD_QUIET_START/END` 可调），08:00 后补报；
- 自己也在一张表里（`本看门狗`）—— 看门狗死了也要能被看见。

### 为什么放 standalone

每 30 分钟跑一次（`*/30 8-23 * * *`），属于「高频任务」，按本目录口径归 `standalone/`，由系统 crontab 直接驱动。

### crontab

```cron
*/30 8-23 * * * cd /root/.openclaw/workspace && OPENCLAW_WORKSPACE=/root/.openclaw/workspace \
  timeout 300 python3 /root/ghwork/stock-dashboard/standalone/cron_guard/guard.py \
  >> .cache/cron_guard_cron.log 2>&1
```

部署副本 `~/.openclaw/workspace/scripts/ops/cron_freshness_guard.py` 保留为**薄壳转发**（老脚本/文档引用不破）。

### 2026-11-29 事故（这个看门狗第一次抓到的东西）

两台周报（中美信用压力、流动性信用风险）在 11-29 周日完全没跑。真因不是它们自己的问题：

1. 2026-11-27 `workspace/bin/` 被删除重建，`bin/restart_watchdog.sh` 这个 shim 没重建；
2. 网关 cron「重启自愈看门狗」调的就是 `bin/restart_watchdog.sh` → **文件不存在、静默失败**
   （agent 照常回 NO_REPLY，状态记 ok，所以没人发现）；
3. 11-29 03:00 容器停摆 → 09:00 重启，cron 没有自启（本机 PID1 不是 init）；
4. 唯一的破局手段就是上面那个坏掉的网关任务 → **cron 死了 28 小时**，直到 11-30 13:29 才恢复。

已修：网关任务改为 `scripts/ops/restart_watchdog.sh`，并要求失败时**必须把错误回出来**，不许回 NO_REPLY。

---

## market_tech · 大盘技术拆解日报（工作日 20:25）

2026-12-02 大佬：「大盘技术拆解，它的应该是一个定时任务，你把这个定时任务得放在那个
Standalone，因为我要把这东西要挪到别的机器上，整体。」

→ 入口统一收敛到 `standalone/`：**迁机器时只搬这一层 + crontab，任务清单＝目录清单**。

```bash
python3 standalone/market_tech/run.py                    # 正常跑 + 推送
python3 standalone/market_tech/run.py --no-push          # 只生成不推送（调试）
python3 standalone/market_tech/run.py --no-chart --force # 最速验证
TECH_WS=/opt/techAnly-summary python3 standalone/market_tech/run.py   # 迁机后指路
```

**本文件不含任何分析逻辑**，只做三件事：

1. 定位 techAnly-summary：`TECH_WS` → `TECHANLY_WS` → `~/techAnly-summary` →
   workspace 同级 → `/root/techAnly-summary`；
2. 起子进程跑 `strategies/market_tech_daily.py`，参数原样透传（`--no-push` / `--no-chart` / `--force` …）；
3. **校验这次是不是真的推出去了** —— 2026-11-30 / 12-01 事故里，脚本跑满 69 分钟、最后
   `RuntimeError` 退出、一条没发，而 cron 日志没人看。所以现在：

| 情况 | 退出码 |
|---|---|
| 成功且有推送标记（`feishu push: 0 success` / `[card] sent` / `[qq-md-card] True`） | 0 |
| 子脚本非零退出（含 `skip-topo-deadline`） | 原样透传 |
| 超时被 kill | 124 |
| 跑完却既无推送标记也无新报告文件 | 3 |
| 有新报告但没推送成功标记 | 4 |

非 0 退出时都会打一行明确错误，交给 `standalone/cron_guard/` 的 `err_scan` 抓取报警。

### crontab

```cron
25 20 * * 1-5 cd /root/ghwork/stock-dashboard && \
  OPENCLAW_WORKSPACE=/root/.openclaw/workspace timeout 4200 \
  python3 standalone/market_tech/run.py \
  >> /root/.openclaw/workspace/.cache/market_tech_cron.log 2>&1
```

日志仍写 `workspace/.cache/market_tech_cron.log`（cron_guard 监控的就是这个路径）。

### 迁机器清单

| 要搬 | 说明 |
|---|---|
| `stock-dashboard/standalone/` | 全部任务入口（market_tech / cron_guard / liquidity_monitor） |
| 对应 crontab 行 | 见各节 `### crontab` |
| `TECH_WS` / `OPENCLAW_WORKSPACE` | 路径不同就用环境变量指路，脚本里没有写死路径 |
