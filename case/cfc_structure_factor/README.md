# CFC 结构因子（case/cfc_structure_factor）

从旧云盘 `主对话/CFC结构因子/` 迁入仓库的 **v2.5（data_hub 版）** 计算模块，产出
`historical_factors.json`（6 个标的池的 CFC / up50 / top5z / CDI 等），供
`risk_forecast_daily` 的结构风险维度使用。

## 目录

```
case/cfc_structure_factor/
├── task.json                                  # 默认 enabled=false（见「启用」）
├── scripts/
│   ├── cfc_calculator_v2.py                   # 入口（v2.5；run.sh 的 v1 不再沿用）
│   ├── cdi_calculator.py                      # CDI 峰度
│   └── backfill_cfc_history.py                # 历史回补（一次性工具）
└── state/
    └── historical_factors.seed.json           # 迁移时快照（截至 20261127）
```

运行时会生成、**不入库**（`.gitignore` 已覆盖）：

- `data/historical_factors.json` —— 因子历史运行态；**默认不播种**，从首次真实计算起累积
  （确需拿旧快照做一次性比对时，设 `CFC_ALLOW_SEED_BOOTSTRAP=1` 才会从 `state/` 复制）
- `out/` —— 当日报告 md、飞书推送版 md、趋势图

## 路径与凭据（与线上换机兼容）

| 项 | 解析顺序 |
|---|---|
| Tushare token | `TUSHARE_TOKEN` 环境变量 → `case/_lib/hub_root.tushare_token()`（secrets.json） |
| DataHub 根 | `case/_lib/hub_root.ensure_hub_on_path()`（不再写死 `../codeact/scripts`） |
| 因子历史文件 | `CFC_FACTORS_PATH` → `<case>/data/historical_factors.json` |
| 报告输出 | `CFC_OUT_DIR` → `<case>/out` |
| 飞书推送 | 默认跳过；仅当设置 `CFC_PUSH_DIR` 且未加 `--no-push` 时才推 |

代码里不再有明文 token；`cfc_calculator_v2.py` 旧版的硬编码已移除。

## 启用（重要）

`task.json` 里 `enabled=false`。原因：云主机上仍有一个外部写入方每天约 **19:34**
把因子写回 `主对话/CFC结构因子/historical_factors.json`，本机 crontab 没有 CFC 任务。
两边同时跑就是双写。

迁移顺序建议：

1. 手动跑一次并核对数值（见下）；
2. 把线上读取方指向新文件（`CFC_FACTORS_PATH`），确认风险日报结构风险维度正常；
3. 停掉云主机的外部写入方；
4. 再把 `task.json` 的 `enabled` 改成 `true`（16:10，收盘后、20:50 风险预测前）。

## 历史数据口径说明（2026-11-29）

`state/historical_factors.seed.json` 是从旧云盘**原样搬来的快照**，跨过 v2.4 / v2.5
多个版本，所以有下面三类遗留。**seed 不做改写**（历史原值保留可追溯），由读取时的
`_normalize_history()` 统一口径。

| 遗留 | 具体 | 处理 |
|---|---|---|
| cfc 超上限 | 4 行 > 2.1：沪深300 `20260417` 2.1886 / `20260421` 2.9680；科创板 `20260416` 2.6367 / `20260417` 2.2273（早期未缩尾） | 读取时按现行区间钳到 `[-1.7, 2.1]`，与当日新算值同口径；不改 seed |
| up50 缺失 | `20260514` 中证1000 / 科创板 / 全市场前2000 为 NaN（当日行情缺列） | 保留 NaN（不编造），信号落 `N/A` |
| 中证500 起点晚 | `000905` 从 `20260821` 起（62 天），其余池从 `20260413` 起（144 天） | 已知缺口；补齐需先定数据源口径，见「回补工具」 |

对信号的影响：越界的 4 行按现行缩尾后仍 > 1.5，`get_signal_cfc` 判定的「卖出」不变；
`up50` 为 NaN 的行信号落 `N/A`。因此这些遗留只影响展示与统计口径，不改结论。

## 冒烟与核对

```bash
# 只算指定交易日（会写 out/；--no-push 避免发飞书）。
# 核对旧快照时把运行态临时指到 /tmp 并一次性允许播种，避免污染 data/：
CFC_ALLOW_SEED_BOOTSTRAP=1 CFC_FACTORS_PATH=/tmp/cfc_verify.json \
  python3 -u scripts/cfc_calculator_v2.py 20261127 --no-push

# 与迁移快照逐池核对：cfc 按读取时的钳位规则折算后再比（见上节）
python3 - <<'EOF'
import json
a = json.load(open('/tmp/cfc_verify.json'))
b = json.load(open('state/historical_factors.seed.json'))
LO, HI = -1.7, 2.1
bad = []
for pool in b:
    for d, v in b[pool].items():
        want = dict(v)
        if isinstance(want.get('cfc'), (int, float)):
            want['cfc'] = max(min(want['cfc'], HI), LO)
        if a.get(pool, {}).get(d) != want:
            bad.append((pool, d))
print('差异池日:', bad[:5], '共', len(bad))
assert not bad
print('OK')
EOF
```

依赖：`pandas numpy scipy scikit-learn matplotlib`（与 data_hub 采集层一致）。

## 回补工具

`backfill_cfc_history.py` 是原样迁入的一次性脚本，默认区间写在文件头
（`START_DATE`/`END_DATE`），强制跳过 Tushare。日常不需要跑。

要补中证500 的 `20260413~20260820` 缺口时要注意：本机取数走 data_hub 的
akshare/baostock，与云主机当年用的 Tushare 口径不完全一致，混源会让同一序列
前後不可比。补齐前先定「只用同源重算 vs 保留缺口」，再改 `START_DATE` 跑。
