# etf_fund_watch · 宽基 ETF 资金跟踪（准实时）

盘中每轮抓宽基 ETF 的成交额 / 外盘内盘 / 份额 → 落库 → 判定「国家队今天上没上班」，命中就发邮件。
与页面无关：任务在后台自己跑，开不开页面都照常落库、照常报警。

## 口径（唯一权威定义，改口径先改这里）

```
成交额 amount_yi  = 腾讯实时成交额(万元) / 1e4                     亿元
主动净买入 active = (外盘 − 内盘) / (外盘 + 内盘) × amount_yi        亿元
                     二级市场逐笔方向推算，不是资金净流入/申赎
放量倍数 ratio    = amount_yi / (20 日均额 × 已走交易分钟比例)        收盘后比例 = 1
份额 share_yi     = 腾讯行情份额字段（交易所官方披露，T+1）
净申赎 flow_yi    = (份额(t) − 份额(t−1)) × 现价 / 1e8
```

判定（核心池 12 只合计，`core` 为人工配置的主力宽基 ETF，**不是**汇金当前持仓名单）：

| 条件 | 结论 |
|---|---|
| ratio ≥ 1.8 且 active > 0 | 大概率上班（发邮件，当天最多一封） |
| ratio ≥ 1.3 且 active > 0 | 有护盘迹象 |
| ratio ≥ 1.8 且 active ≤ 0 | 放量方向不对 |
| ratio ≥ 1.3 | 成交活跃，证据不够 |
| 其余 | 没看出 |

## 落库

`data/etf_fund_watch.db`（运行时生成，不入库）

- `snapshot`：每轮每只 ETF 一行，主键 `(ts, code)`，含成交额/主动净买入/份额/份额变化/净申赎/规模/20 日均额/倍数/进度
- `judge`：每轮一行，主键 `ts`，含判定、核心池成交额、主动净买入、倍数、只数

查最新一轮：

```sql
select ts, verdict, core_amount_yi, core_ratio, core_active_yi
from judge order by ts desc limit 5;
```

## 数据源与多源降级

每一类指标都走 DataHub，**一档拿不到就换下一档**，落库时把这一轮用了哪一档记在 `source` 里：

| 指标 | 链路 |
|---|---|
| 行情（价格/涨跌/成交额/外盘/内盘/份额/规模） | `data_hub.get_etf_quote`：AKShare（东财快照）→ 腾讯 → 新浪 → TuShare 日线兜底（stale） |
| 外盘/内盘 | 缺失时走专链：腾讯 → 东财 push2 → 仍缺就留空，**不伪造成 0** |
| 份额与净申赎 | `get_etf_net_flow`：AKShare 两所日频 → tushare `fund_share` 全市场 → DataHub `etf_share` → 逐只回补 |
| 20 日均额 | `get_etf_daily`（内部 AKShare → TuShare → web 降级）→ 按交易日缓存 `data/cache/avg20.json` |

闸门：覆盖率 ≥ 80%、实时档行情时间必须是当日，不过闸门就降级；核心池有 ≥20% 的只缺外盘/内盘 → 判定记「数据不足」，不猜方向。

首轮预热约 30–60 秒（行情 + 份额 + 12 只 20 日均额），之后每轮 1–3 秒。

## 运行

```bash
cd case/etf_fund_watch
python3 etf_fund_watch.py            # 抓一轮 → 落库 → 判定（默认不发邮件）
python3 etf_fund_watch.py --email    # 需要任务自己发邮件时才打开
python3 etf_fund_watch.py --probe    # 只看抓到的字段，不落库
python3 etf_fund_watch.py --publish  # 额外重发站点（默认不做，任务只负责落库+报警）
```

调度：默认由 precious-task 的 standalone 入口按 crontab 直调（`standalone/etf_fund_watch/run.sh`），
`modules.json` 里的同名模块已置 `enabled: false` 避免双跑；告警统一走 standalone 的 `notify` 出口
（`--lock-key etf_fund_watch_alert`，同一交易日只推一次）。历史上的 modules.json 写法：`etf_fund_watch` 模块，交易时段 6 个时点（09:50 / 10:50 / 11:30 / 13:50 / 14:50 / 15:05）。

## 页面

`build.py` 的 `render_etf_fund_card()` 只读 `data/etf_fund_watch.db` 渲染「宽基ETF资金跟踪」卡（股票栏整宽卡），
带快照时间戳；页面 JS 每 60 秒拉同目录 `etf_fund_watch.json` 原地刷新，拉不到就保留构建时快照。

## 已知边界

- 交易所份额 T+1 披露，盘中没有公开的实时申赎源；表格里的「净申赎」是上一交易日口径。
- 主动净买入是逐笔方向推算，一二级套利与做市会稀释信号；所有结论均为量价推测，不构成投资建议。