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

- `data/historical_factors.json` —— 因子历史运行态；首次运行从 `state/` 的 seed 播种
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

## 冒烟与核对

```bash
# 只算指定交易日（会写 data/ 和 out/；--no-push 避免发飞书）
python3 -u scripts/cfc_calculator_v2.py 20261127 --no-push

# 与迁移快照逐池核对（应完全一致或差异可解释）
python3 - <<'EOF'
import json
a = json.load(open('data/historical_factors.json'))
b = json.load(open('state/historical_factors.seed.json'))
for pool in b:
    for d, v in b[pool].items():
        assert a.get(pool, {}).get(d) == v, (pool, d)
print('OK')
EOF
```

依赖：`pandas numpy scipy scikit-learn matplotlib`（与 data_hub 采集层一致）。

## 回补工具

`backfill_cfc_history.py` 是原样迁入的一次性脚本，默认区间写在文件头
（`START_DATE`/`END_DATE`），强制跳过 Tushare。日常不需要跑。
