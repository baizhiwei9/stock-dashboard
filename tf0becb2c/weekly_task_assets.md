# MAD 均线指选股 · 任务资产与输入产出清单

生成时间：2026-11-02　任务工作区：`/home/work/dumate/5eaa88f7d2d5403f9ae855f5fcfd7f34/workspace/ses_gffe5e6ceeb364ffeNZ3DY2SCHDLO20`

## 一、可复用脚本（本工作区，均已跑通）

| 文件 | 作用 | 备注 |
|---|---|---|
| `fetch_week.py` | 取个股周涨幅 + 同花顺行业/概念指数周涨幅 | 用 tushare 代理通道 `ths_daily`；个股周涨幅两路复算已核验 |
| `fetch_valuation_growth.py` | 取 iFind PE(TTM) 与一致预期（FY1/FY2 预测 PE、FY1 增速） | 8 次调用、553 格子、回执完整 |
| `fetch_consensus_peg.py` | 取 TuShare `report_rc` 机构盈利预测，聚合一致预期并算 PEG | 同一年度每机构取最近一份后取中位数 |
| `chan_pool_run.py` / `chan_pool_enrich.py` | 补前复权 OHLC 并跑缠论分型版，输出买卖点与笔底/向上笔状态 | 依赖技能 `skills/user/chan-fenxing-ban` |
| `smc_pool_run.py` | 修正版 SMC 区间识别（BOS+OB/FVG、新鲜度、一次性使用） | 沿用本会话已确立口径 |
| `pool_buypoint_summary.py` | 股票级买点汇总 + 实体级滚动统计 | 已核验零差异 |
| `concept_relation_data.py` / `concept_relation_edges.py` | 概念-个股关系数据与概念间共享成分 | 供拓扑与关系图 |
| `draw_tag_rank.py` / `draw_concept_network.py` / `draw_attribution.py` / `plot_buypoints_v5.py` | 各类出图（含白底扁平风格、中文字体路径） | 字体：`workspace/.fonts/NotoSansSC-Regular.ttf` |
| `weekly_run.py` | 周度一键入口：`weekly_screen.py → weekly_chart.py → weekly_list_image.py → weekly_push.py --mode both` | 加 `--no-fetch` 走离线缓存复跑 |
| `weekly_list_image.py` | 合格名单 6 列三线表图（名称/买点/PEG/2027增速/PE(TTM)/行业概念） | 推送前由 `weekly_push.py` 自动重生成，保证与最新名单同步 |

## 二、可复用数据资产

- 全 A 前复权日线缓存：`cache_ma/D_YYYYMMDD.npz`（含 close/adj/vol/amount/pct，逐日一文件；周度执行需向前滚动刷新）
- 股票基础与均线：`universe_all.csv`（含 ma20/ma40/ma200、行业、状态）
- 概念成分：`concept_members.csv`（390 个同花顺概念）；指数清单：`ths_index_all.csv`
- 估值：`daily_basic_20261030.csv`（pe/pe_ttm/pb/total_mv 等，供交叉核对）
- 一致预期原始响应：`raw/estimates_b*.json`、`raw/pe_b*.json`、`consensus_report_rc.csv`

## 三、外部依赖与凭据（只记位置，不记录明文）

- TuShare 代理通道：`workspace/ses_gffe5e9bb55354ffe9Rg1AoYf1k3lwu/ts_http.py`（token 在 `workspace/ses_gffe5febb5eaeeffe0mTIpBeu5w0Nq0/ts_config.py`）
- iFind 网关：`plugins/official/financial-investment-plugin/skills/commons/ifind-data-service/finance_api.py`
- 飞书凭据：`workspace/skills/user/momentum-risk-control/feishu_config.py`（含 APP_ID / APP_SECRET / WEBHOOK_URL）
- 飞书推送模块（可复用）：`workspace/ses_gffe5f28eb4508ffeXvGpuDQNknTjQn/tech_consensus_daily/feishu_push.py`（`_config` / `_tenant_token` / `upload_image` / `push_image_card` / `push_text_card` / `send_report`）
- 飞书原生表格卡片样例：`workspace/ses_gffe5ea15f83eaffeAR7hcztFuhPeX4/push_card_feishu.py`（column_set + lark_md + msg_type=interactive）
- 调度：宿主 `scheduler_create_job`（已有同类周日任务：`0 16 * * 0`、`0 17 * * 0`，时区 Asia/Shanghai）

## 四、MAD 均线指选股输入 → 产出链

1. 刷新数据 → 2. 三个条件过滤（MAD=MA20/MA200−1>0；MA40 五日斜率>0；MAD20=MA20/MA40−1>0）→ 3. 行业按合格股 MAD20 中位数取前 50、概念不设上限 → 4. 按实体本周等权涨幅>0 二次过滤 → 5. 分子≥3 且拓扑判定为资金聚集 → 6. 缠论与 SMC 买点过滤 → 7. 剔除 7 类宽基实体（指数样本/资金持股/风格红利/泛政策）→ 8. 一致预期口径 PEG≤1.5 → 9. 出图（weekly_chart.py）+ 名单图（weekly_list_image.py）→ 10. 投递飞书（网格报告 + 交互卡片：图表 + 名单图 + 只留名称的纯文本名单块，带「小宇头」）

## 五、口径基线（以本会话 2026-10-30 数据为准，可供周度自检）

327 只（全市场三条件合格股）→ 216 只（行业前 50）→ 75 个实体（本周等权>0）→ 34 个实体 / 114 只（分子≥3 且资金聚集）→ 61 只（有买点）→ 27 个实体 / 79 只（剔除宽基）→ 18 只（PEG≤1.5）。任一层数量级明显偏离即需人工核查。

## 六、离线复跑与推送护栏（2026-11-02 更新）

- **估值缓存**：`weekly_screen.py` 把 iFind PE(TTM) 与一致预期聚合结果写入 `weekly_out/cache_pe.json`、`weekly_out/cache_consensus.json`，带 `as_of` 守卫；`weekly_run.py --no-fetch` 仅在缓存时点与当次数据时点一致时使用，不一致直接以退出码 3 报错（不使用跨期估值）。
- **空名单护栏**：合格名单为空时 `weekly_screen.py` 以退出码 4 中止且不覆盖上一期产物；`weekly_push.py` 再校验一次，名单为空不发报告。
- **名单呈现**：报告同时给「6 列三线表图」（含 PEG、增速、买点、行业/概念，看细节）与「纯文本名单块」（只留名称、每行 4 个、全角空格对齐，便于直接读取抓取）。
- **数据时点**：`weekly_chart.py` 的「数据截至」取自 `weekly_out/report_data.json`，不再留空。
- **口径漂移基线**：脚本化重跑与手工基线允许 1–2 只差异（如 PEG≤1.5 基线 18 只，脚本口径常出 19 只）。
