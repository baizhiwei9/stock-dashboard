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

## 数据源与缓存

- 行情：腾讯 `qt.gtimg.cn` 一次请求拿全部代码（现价、成交额、外盘、内盘、份额）
- 20 日均额：DataHub `etf_daily`（`amount` 单位千元 /1e5），按交易日缓存到 `data/cache/avg20.json`
- 份额：tushare `fund_share(trade_date)` 全市场一次取（`fd_share` 单位万份 ×1e4），按日缓存到 `data/cache/share_YYYYMMDD.json`

首轮预热约 30 秒，之后每轮 ~0.6 秒（全部命中缓存）。

## 运行

```bash
cd case/etf_fund_watch
python3 etf_fund_watch.py            # 抓一轮 → 落库 → 命中发邮件
python3 etf_fund_watch.py --no-email # 只落库不发信
python3 etf_fund_watch.py --probe    # 只看抓到的字段，不落库
python3 etf_fund_watch.py --publish  # 额外重发站点（默认不做，任务只负责落库+报警）
```

调度：`modules.json` 的 `etf_fund_watch` 模块，交易时段 6 个时点（09:50 / 10:50 / 11:30 / 13:50 / 14:50 / 15:05）。

## 页面

`build.py` 的 `render_etf_fund_card()` 只读 `data/etf_fund_watch.db` 渲染「宽基ETF资金跟踪」卡（股票栏整宽卡），
带快照时间戳；页面 JS 每 60 秒拉同目录 `etf_fund_watch.json` 原地刷新，拉不到就保留构建时快照。

## 已知边界

- 交易所份额 T+1 披露，盘中没有公开的实时申赎源；表格里的「净申赎」是上一交易日口径。
- 主动净买入是逐笔方向推算，一二级套利与做市会稀释信号；所有结论均为量价推测，不构成投资建议。