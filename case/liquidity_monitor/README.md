# liquidity_monitor · 货币流动性日报

2026-12-01 从 `workspace/scripts/ops/liquidity_monitor.py` 收进框架（原为手工脚本，无 cron）。

## 数据与口径

| 来源 | 取什么 |
|---|---|
| 央行官网 PBC.gov.cn | 公开市场操作 OMO（近 5 交易日逆回购）、MLF |
| tushare pro | SHIBOR（O/N·1W·2W·1M·3M·1Y）、质押式回购 FR001/FR007、LPR 1Y/5Y |

判断规则（`liq_core.judge_money_market`，阈值写死在代码里，可复核）：

- DR007 相对政策利率 1.50% 的偏离：<10bp 宽松 / <30bp 中性 / ≥30bp 收紧
- SHIBOR 隔夜：<1.5% 宽松 / >2.5% 紧张
- FR007：<1.8% 宽松 / >2.5% 偏紧
- 三项里「宽松」≥3 → 宽松延续；「紧」≥2 → 边际收紧；其余待观察

## 指标（写 DataHub 指标仓，sec = CN.LIQ）

| key | 含义 |
|---|---|
| `liq.cash.omo_5d_net` | 近 5 交易日逆回购净投放（亿元） |
| `liq.cash.dr007` | 7 天回购（%） |
| `liq.cash.fr007` | 质押式回购 7 天（%） |
| `liq.cash.shibor_on` | SHIBOR 隔夜（%） |
| `liq.cash.deviation_bp` | 7 天回购相对政策利率偏离（bp） |
| `liq.cash.judgment` | 综合判断（宽松延续 / 待观察 / 边际收紧） |

算不出来的写 `quality=missing`，**不补零、不填旧值**（契约要求）。

## 阶段

```
fetch     liq_core.build_report() → data/stage_fetch.json
check     产物校验（builtin）
render    → out/report.md
emit      → out/latest.json（6 条）
dispatch  转紧才报警；推送默认关（LIQ_PUSH=1 才发，走 data_hub.notify）
```

## 手工跑

```bash
# 只跑流水线，不落库
python3 -u case/_lib/runner.py --task liquidity_monitor --no-publish

# 连指标仓一起写
python3 -u case/_lib/runner.py --task liquidity_monitor
```

## 注意

- 定时 **12:10**（周一~周五）：OMO 公告约 9:20、SHIBOR 11:00 后数据才齐。
- 需要调度器在跑：`python3 scheduler.py start`。
- `liq_core.py` 内不含任何密钥（webhook 已移除，推送统一走 `data_hub.notify`）。
