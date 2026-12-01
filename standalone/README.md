# standalone/ · 高频任务（一天跑多次）

大佬 2026-12-01 定义的分工：

| 频率 | 放哪 | 谁驱动 |
|---|---|---|
| 每天 1 次 / 每周 1 次 | `case/<key>/` | dashboard `scheduler.py` |
| 每天好几次、盘中多点采样 | **`standalone/<key>/`** | 系统 `crontab` 直接调 |

原因：`scheduler` 面向「日更/周更 + 落库 + 上板」；高频任务塞进去会把并发队列占满，
而且中间态数据（盘中快照）不需要每次上图。

**共同点**：仍然落 DataHub 指标仓，看板照常显示最新值；仍然统一走 `data_hub.notify` 推送。

---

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
