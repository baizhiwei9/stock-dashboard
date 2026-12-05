# 美债 ETF 期权监控模块（每周变化报告）

在既有美债监控系统（treasury_data_fetch → 各 monitor → send_treasury_card 飞书卡片）上新增的期权持仓量监控子模块，脚本：

```
options_backfill.py      历史成交量回填（OCC Volume Query 月度接口，近12月，真实回溯）
options_data_fetch.py    期权数据抓取（NASDAQ 期权链 + 新浪日K + Treasury.gov 收益率 + BSM IV）
options_monitor.py       期权监控分析（报警规则 + 四类标签 + 当前 OI 分布分析）
send_treasury_card.py    周报推送（原脚本已扩展，自动读取 options_output.json 追加 ⓹ 板块）
```

## 运行方式（按序执行）

```bash
python3 options_backfill.py  --history options_oi_history.json   # ① 历史成交量回填（OCC，近12月，一次性/可定期补跑）
python3 options_data_fetch.py --json options_data_output.json     # ② 抓取当期数据 + 追加含 OI 的当日快照
python3 options_monitor.py   --json options_output.json           # ③ 分析报警 + OI 分布
python3 send_treasury_card.py --send                              # ④ 飞书周报推送（含期权板块）
```

## 监控对象与数据字段

- TLT（主，20Y+ 长债）、TLH/IEF（10Y 档辅助）、XLU（利率敏感股验证）
- call_vol / put_vol / call_oi / put_oi / pcr（vol 与 OI 双口径）/ 标的 30 日均量 /
  主力行权价（call/put）/ 隐波 IV（BSM 反推：ATM 与全链中位）/ 10Y&30Y 收益率（Treasury.gov）

## 报警规则

| 规则 | 内容 |
|------|------|
| R1 | TLT 单日 call vol ≥ 期权30日均量 ×1.5 且 call/put vol ≥ 2.5 |
| R2 | 单合约 call OI 日增 ≥ 30% 且位于该合约 20 日 95 分位（需历史） |
| R3 | 前 10 成交合约中 call 占比 ≥ 70% |
| R4 | 同步校验：10Y/30Y 高位回落、XLU 卖 put、TLT IV 百分位 > 90（IV 百分位需历史） |
| R5 | OI 变化超出近一年（不足回退近一月）均值±2σ 或达 80 分位 → 邮件提醒 |
| R6 | OI 变化未超 1.5σ → 标红标星（弱异动标记） |

**R5/R6 降级策略（用户确认「无历史就用当天做标准」）**：当含 OI 快照不足 2 日
（历史 OI 无免费源，见下）时，不再报「待积累」等待，改为**当天标准**判定：
以当天 OI 结构为证据——call OI 占比 ≥72%（PCR_oi≤0.39，call 单边堆积）或 ≤28%
（PCR_oi≥2.57，put 单边堆积）或 call_vol 达成交量历史 95 分位 → R5 触发邮件；
未见极端但有方向性偏置（call 占比 ≥60% 或 ≤40%）→ R6 标红标星（弱异动）。
判定全程明确标注 `history=none / 当天标准`，不编造历史 μ/σ/分位数值；历史快照
积累满 2 日后自动切回原 2σ/80 分位口径。R5 输出增加 `r5_mode` 字段标明当前口径。

## 当前持仓量分布分析（每周报告 ⓹ 板块）

- 主力行权价与 PCR_oi（四标的一览表）
- TLT 按到期月 OI 分布（前 4 月，call/put/合计）
- 全链行权价 TOP（落盘 options_output.json → oi_distribution）

## 数据源与口径说明

- **NASDAQ 期权链**：一次请求取全到期日 call/put 双侧 vol/OI/bid/ask（免费源无 IV 字段）
- **新浪美股日K**：标的 30 日均量（仅展示，R1 用期权成交量历史）
- **Treasury.gov**：2Y/10Y/30Y 收益率（10-08 实测 2Y=4.75 / 10Y=5.22 / 30Y=5.60）
- **IV**：BSM 反推（期权中间价、标的价格、2Y 无风险利率、标的股息率），仅对有效 bid/ask 合约
- **邮件提醒**：R5 触发时通过 SMTP 发送（见下方配置）；本期 OI 历史仅 1 日，R5 按「当天标准」判定（极端单边堆积或成交量 95 分位才触发邮件），不编造历史 2σ/80 分位结论
- **期权 30 日均量**：已由 OCC 回填近 12 月成交量支撑，R1 立即可算（10-09 实测 ratio=1.08）

## 历史快照机制（OCC 回填 + OI 逐日积累）

`options_oi_history.json` 含两类快照，按日期去重合并：

- **OCC 回填快照**（`source=OCC_backfill`，仅 call_vol/put_vol/pcr_vol）：`options_backfill.py`
  用 OCC Volume Query 月度接口（`https://marketdata.theocc.com//volume-query?reportType=M`）
  回溯近 12 个月逐日成交量，天然只含交易日（周末/节假日无记录），覆盖 TLT/TLH/IEF/XLU。
  因 OCC 上报值含买卖两侧（sides），按 NASDAQ 快照日期当日两源比值校准为单边估算值，
  供 R1（期权30日均量）同口径比较——校准系数见 `options_oi_history.json → _meta.calibration`，
  属估算口径，已注明。
- **当日快照**（含 OI 全字段）：`options_data_fetch.py` 每个运行日追加，供 R5/R6 的 OI 2σ/80 分位。

**历史 OI 无免费源**（已核实）：OCC Open Interest 报表仅全市场汇总（Equity/Index/Futures），
Series Search 无历史日期维度；NASDAQ chain 的 fromdate/todate 是到期日筛选而非数据日期；
Yahoo/CBOE/FINRA/optionslam/stockanalysis/optionistics 均无法提供按 underlying 的历史 OI。
因此 R4 IV 百分位需自含 OI 的当日快照起逐日积累；R5/R6 在历史不足时**按当天标准降级判定**
（不等待积累、不编造历史，见「报警规则」节）；积累满 2 个含 OI 快照后自动切回 2σ/80 分位。

## SMTP 邮件提醒配置（可选）

在运行环境设置以下变量后，R5 命中即自动发邮件；未设置则仅日志提示、不阻塞飞书推送：

```bash
export OPTIONS_SMTP_HOST=smtp.example.com
export OPTIONS_SMTP_PORT=465
export OPTIONS_SMTP_USER=xxx@example.com
export OPTIONS_SMTP_PASS=********        # 凭据仅存环境变量，不写入任何文件
export OPTIONS_SMTP_TO=receiver@example.com
```