# case/CONTRACT.md —— 任务接口契约 v1

这份文件是**框架对任务的唯一约定**。写任务的人（包括私有仓库的作者）只需要看这一份，
不需要读 `runner.py` / `case_registry.py` 的实现，也能让自己的任务被 TaskManager 管起来。

契约只约束四件事：**任务怎么声明、代码放在哪、每个阶段产出什么、写进指标仓的数据长什么样**。
语言不限（Python / shell 都行），只要按这里说的命令行和文件路径工作。

---

## 一、三层结构与可见性

```
框架（本仓库）        TaskManager、runner、registry、publish、schema、看板渲染
   ├── 公开任务        visibility=public  → 定时跑 + 写指标仓 + 上**公开页** index.html
   └── 私有任务        visibility=private → 定时跑 + 写指标仓 + 上**私有页** private.html
```

- **两套页面**：`build.py` 只渲染 public 任务，`build_private.py` 只渲染 private 任务，两页互不混排；
  样式、卡片渲染、取数口径共用，不复制框架、不另算一份数据。
- **框架是公开的**，任务可以是私有的。私有任务不是"不运行"，而是"照常运行、照常落库、上私有页"。
- 公开/私有由 `task.json` 的 `visibility` 决定，**不是靠两个仓库的目录结构决定**。
- 私有任务放在**独立私有仓库**，通过 `CASE_EXTRA_DIRS` 挂进来；私有任务的代码不进公开仓库。
- 依赖是单向的：私有任务可以读公开任务的产物，公开任务不知道私有任务存在。

---

## 二、目录与挂载

一个任务 = 一个目录：

```
<task-dir>/                 # 目录名必须等于 task.json 的 key
├── task.json               # 唯一必需文件，见第三节
├── pipeline.py             # 可选：阶段钩子（与 stages.cmd 二选一）
├── data/                   # 取数产物（运行时生成，不入库）
├── out/                    # 报告、latest.json、check.json、status.json、alerts.json（不入库）
└── logs/                   # 运行日志（不入库）
```

框架默认扫描 `case/*/task.json`。额外目录用环境变量挂载（冒号分隔，可多个）：

```bash
export CASE_EXTRA_DIRS=/srv/private-tasks/case:/srv/another/case
```

扫描规则：跳过以 `_` 或 `.` 开头的目录；目录名与 `key` 不一致视为配置错误。
**同一个 key 在多个目录里出现时，先扫描到的生效**（`case/` 优先），并记一条冲突告警。

---

## 三、task.json 字段

### 必填

| 字段 | 类型 | 说明 |
|---|---|---|
| `key` | string | `^[a-z0-9_]{2,40}$`，必须等于目录名 |
| `title` | string | 牌面标题 |
| `sched` | object | `{"mode":"daily\|weekly\|monthly","at":"HH:MM","weekdays":[1..7],"days":[1..31]}`；`at` 也可写数组表示一天多个时间点：`"at":["07:50","19:55"]`（早报+晚报，1-6 个） |
| `not_before` | string | `"HH:MM"`。**只在「提前拉取」时生效**：`pull_forward` 默认 16:00 起，会把未来 `pull_ahead_min`（默认 240）分钟内的任务提前拉起；配了 `not_before` 且当前时刻早于它就跳过。**到点正常跑不检查此字段**。所以要「绝不被提前拉起」（快照、build 这类等全部 producer 的任务），把它设成与 `sched.at` 相同值；只在数据晚到时用，填真实就绪时刻。 |
| `metrics` | array | 要展示的指标声明，可为空数组；首跑后由 publish 回填 |

### 必填（二选一）

| 字段 | 说明 |
|---|---|
| `pipeline` | 推荐。声明阶段（`push` 可选），由 `runner.py` 驱动 |
| `cmd` | 兼容旧任务。没有 pipeline 时直接跑这条命令，框架不介入阶段与检查 |

### 展示与依赖

| 字段 | 默认 | 说明 |
|---|---|---|
| `visibility` | `public` | `public`：上公开页 `index.html`；`private`：上私有页 `private.html`（旧值 `internal` 是别名，过渡期内照常认，新任务不要再写） |
| `section` | 空 | 决定落在**哪一页的哪个板块**；私有任务留空时退到 `section_domain` |
| `depends_on` | `[]` | 上游任务 key 列表；`fetch` 前检查上游产物是否够新，不满足则报警退出 |

`section` 取值：`stock` / `watch` / `pick` / `futures` / `realestate` / `macro` / `liquidity` /
`factor` / `bond` / `option` / `risk` / `modules` / `misc`。未登记的 section 只提示、不拦停任务，
看板上归到「其他」。

### 运行参数

| 字段 | 默认 | 说明 |
|---|---|---|
| `enabled` | `true` | 是否参与调度 |
| `timeout` | `1800` | 单次运行超时秒数 |
| `requires` | `[]` | 外部依赖名，当前仅 `pylibs`（靠 `PYLIBS_DIR` 找；没设则走系统 site-packages，不报错） |
| `deliver` | — | `{"report":bool,"email":bool}`，仅声明与牌面标注，框架不代发 |
| `desc` | `""` | 一句话说明 |

### 常驻服务（`web.serve`，可选）

任务需要**一直占着端口、持有登录态**时（扫码登录页、持仓看板这类），用 `web.serve`
声明一条常驻通道，别塞进 `sched`：

```json
"web": {
  "login_url": "http://{HOST}:10110/",
  "embed": true,
  "tab_title": "雪球实盘 · 扫码登录 / 持仓",
  "serve": {"cmd": "{PYTHON} -u web/app.py", "port": 10110}
}
```

| 字段 | 默认 | 说明 |
|---|---|---|
| `cmd` | — | 必填，`bash -c` 跑起来的命令；`{PYTHON}` 展开为调度器自己的解释器 |
| `cwd` | 任务目录 | 相对路径按任务目录解析 |
| `port` | — | 只用于「端口已被占用就不重复启动」的判断和状态表展示 |
| `enabled` | `true` | 写 `false` 可临时不启这条服务 |

与 `sched` 的边界（三条都是刻意的，不是漏做）：

1. **不看 `sched`，也不看任务的 `enabled`**：常驻服务是「页面要用」，与「到点跑报告」是两件事。
   私有任务为了防误发消息常年 `enabled=false`，服务照跑。要停服务用
   `scheduler.py off <key>`，它会停掉进程并记住「人工停用」，重启调度器也不会自己又起来。
2. **不进并发队列、不受 `timeout`**：跑多久都算正常，不与到点任务抢名额。
3. **退出即重启**：按 5 / 15 / 60 / 180 秒退避；跑满 10 分钟再退的算健康退出，不计失败、不等待。
   调度器 `stop` / `restart` 时一并收掉（登录态落盘在任务自己目录，重启不必重新扫码）。
   端口已有人监听时不重复启动，只在状态里注明「已有实例在跑」。

状态看 `scheduler.py status` 的「常驻服务」段，日志在 `logs/<key>_service.log`；
`/api/state` 的 `services` 字段给管理页/私有页取用。

### pipeline 结构

```json
"pipeline": {
  "on_fail": "stop",            // stop：失败即中断；continue：失败也把后面阶段跑完
  "freshness_days": 5,          // 指标 obs_date 允许落后的天数
  "min_ok_ratio": 0.5,          // quality=ok 的最低占比
  "require_data": true,         // 是否要求 data/ 有非空产物
  "require_report": true,       // 是否要求 out/ 有本次生成的报告
  "require_metrics": true,      // 是否要求 out/latest.json 合法
  "artifacts": {
    "data":   ["data/*.json"],
    "report": ["out/report.md", "out/*.png"]
  },
  "stages": [
    {"name": "fetch",    "cmd": "python3 -u fetch.py", "timeout": 1200},
    {"name": "check",    "builtin": "artifacts"},
    {"name": "render",   "cmd": "python3 -u render.py"},
    {"name": "emit",     "builtin": "emit"},
    {"name": "dispatch", "cmd": "python3 -u dispatch.py", "optional": true}
  ]
}
```

`stages[]` 每项：

| 字段 | 说明 |
|---|---|
| `name` | 阶段之一：`fetch` / `check` / `render` / `emit` / `push` / `dispatch`，顺序即执行顺序；`push` 可选 |
| `cmd` | 该阶段的命令，工作目录是任务目录 |
| `builtin` | 用框架内置实现：`artifacts`（通用校验）、`emit`（写 latest.json 并落库） |
| `hook` | `true` 表示用任务目录 `pipeline.py` 里的同名函数 |
| `timeout` | 该阶段超时秒数 |
| `optional` | `true` 时失败只报警、不中断（分发阶段常用） |
| `as_of` | 仅 emit 用，固定 `as_of`；不填取各指标 `obs_date` 最大值 |

优先级：`pipeline.py` 的同名函数 > `stages[].cmd` > `builtin`。

---

## 四、阶段契约

| 阶段 | 必须做的事 | 产物 | 失败后果 |
|---|---|---|---|
| `fetch` | 取数（可顺带算完） | `data/` 下至少一个非空文件 | 中断，报警 |
| `check` | 校验产物 | `out/check.json` | 报警；`on_fail=stop` 时中断 |
| `render` | 出报告 | `out/report.*` | 中断，报警 |
| `emit` | 写指标模板并落库 | `out/latest.json` | 中断，报警 |
| `push` | 可选：发对外消息（飞书等），与 dispatch 分开 | 无 | 一般设 `optional`，只报警 |
| `dispatch` | 收尾：调任务自己的推送 / 写看板 | 无 | 一般设 `optional`，只报警 |

**退出码**：`0` 成功；非 0 视为该阶段失败。框架整体退出码：`0` 全通过、`1` 阶段失败、`3` 检查不通过。

**注入给任务的环境变量**：`CASE_TASK`（任务 key）、`CASE_DATA_DIR`、`CASE_OUT_DIR`。

**框架保证**：阶段按声明顺序执行；每阶段耗时与退出码写进 `out/status.json`；
失败写进 `out/alerts.json`；日志写 `logs/run-<时间>.log`。

---

## 五、out/latest.json 格式（emit 的产物）

`emit` 必须写出这个文件，它是"任务 → 指标仓"的唯一接口：

```json
{
  "as_of": "2026-11-24",
  "points": [
    {"key": "tech.consensus", "sec": "000300.SH", "obs_date": "2026-11-24",
     "value_text": "平", "quality": "ok", "name": "沪深300 技术共识"},
    {"key": "re.discount_rate", "sec": "CN.REALESTATE", "obs_date": "2026-11-24",
     "value": 3.42, "dec": 2, "quality": "ok"},
    {"key": "tda_spd.market_state", "sec": "CN.STRATEGY",
     "value_text": "防御", "obs_date": "2026-11-24", "quality": "ok",
     "risk_level": "risk", "risk_note": "脆弱性 78%，仓位降至 20%"}
  ]
}
```

`points[]` 字段：

| 字段 | 必填 | 说明 |
|---|---|---|
| `key` | ✓ | 指标键，`点分层.名称`，如 `chanlun.bull_score` |
| `sec` | ✓ | 证券/对象 id：指数用 `000300.SH`，期货主连 `AU.SHF`，非证券用 `CN.MACRO` 这类 |
| `obs_date` | ✓ | 数据观测日 `YYYY-MM-DD`（不填时用 `as_of`） |
| `value` / `value_text` | 二者其一 | 数值指标用 `value`，枚举/文本用 `value_text` |
| `quality` | 建议 | `ok` / `missing` / `stale` / `estimated`；算不出来写 `missing`，**不补零、不填旧值** |
| `name` / `unit` / `dec` | 可选 | 展示名、单位、小数位 |
| `risk_level` / `risk_note` | 可选 | 任务侧判断的标签，**原样透传，publish 不重算阈值**。`risk_level` 只允许 `none` / `opportunity` / `risk` / `alert`，兼容 `warning`→`risk`、`严重`→`alert`、`机会`→`opportunity`；其余取值直接校验失败，避免标签被静默丢掉。任务没有判断就不传 |

落库由 `case/_lib/publish.py` 完成：它把上面写法转成 DataHub 原生字段
（`metric_key` / `security_id` / `value_num` / `value_text` / `quality` /
`meta_json` / `risk_level` / `risk_note`）并调
`data_hub.tech.write_points(rows, producer="case/<key>")`。指标键未在 DataHub registry 登记时会
告警但照写，便于先跑起来再补登记。

---

## 六、任务独立性与依赖

**默认：任务之间没有任何运行时依赖。** 每个任务自己取数、自己算、自己出报告，不读别的任务的
`data/` 或 `out/`，也不要求别的任务先跑完。看板上的先后只由各自 `sched` 的时点决定，不是依赖关系。

- **共享的是代码，不是任务**：`report_stats` / `broad5_risk` / `portfolio_stats` 这类多任务复用的模块
  放 `case/_shared/`，框架启动时统一注入 `sys.path`，子进程也能拿到 `CASE_SHARED_DIR`。
- **共享的是数据源，不是产物**：需要同一份外部数据时，各自从数据源取，或由 `CASE_DATA_SRC` 注入，
  不通过"上游任务写、下游任务读"来传递。
- **禁止**：`../<别的任务>/out/` 这类跨任务读取。发现即视为契约违规。

确实存在必须读上游产物的例外，才写 `depends_on`，并在 issue 里说明理由。写法：`depends_on: ["option_skew"]`，
`fetch` 之前框架检查：

1. 上游任务目录存在；
2. 上游 `out/latest.json` 存在且 `points` 非空；
3. 上游 `as_of` 距今不超过本任务的 `freshness_days`；
4. 上游 `quality=ok` 的占比不低于 `min_ok_ratio`。

任一条不满足：写一条 `error` 级报警（说明是哪个上游、差在哪），然后**不进入 fetch**。
这样下游不会拿过期或缺失的数据硬算，报告也不会发出去。

跨仓库依赖同样适用——检查的是文件路径，不是代码位置。

---

## 七、可见性规则

| visibility | 定时跑 | 写指标仓 | 上哪一页 | 发报告/邮件 |
|---|---|---|---|---|
| `public` + 有 `section` | ✓ | ✓ | 公开页 `index.html`（按 section 归板块） | 由 `dispatch` 决定 |
| `private` | ✓ | ✓ | 私有页 `private.html`（同板块分组，卡片标「私有」） | 由 `dispatch` 决定 |

- 两页互不混排：公开页只渲染 public、模块管理也只列 public；私有页只渲染 private。
- 私有任务还没有指标时先出任务卡，`publish` 回填后自动出数值。
- 指标只在 `task.json` 声明或 `out/latest.json` 里出现时才展示，不插值、不用旧值顶替。
- **未知 visibility 不会被当成 public**：`validate_task` 记一条错误，调度器把该任务以「停用 + 配置错误」留在清单里、在调度台标出来，并在**首次发现时**发一封告警邮件（同一个错误只告一次，改好后自动清零）—— 任务可以跑失败，但不能从调度里悄悄消失。
- `internal` 是 `private` 的**旧别名**（过渡期兼容），不产生错误；等 `precious-task` 的 17 个 `task.json` 全部改成 `private` 后删掉别名。
- 想让私有任务的**部分数据**公开：把那个指标单独拆成一个小 `public` 任务，或在私有任务里再挂一个只 `emit` 该指标的 `public` 任务。不要整包公开。

---

## 八、最小示例

`case/_template/` 是一份可直接复制改名的最小任务：`task.json` + 五个几行的脚本，
跑 `python3 case/_lib/runner.py --task demo_task --dry-run` 就能看到阶段链路。

---

## 九、版本与兼容

- 本契约 v1，对应 `case/_schema/task.schema.json`。
- 新增字段一律可选、有默认值；**删改字段会升版本**并在 `CHANGELOG` 记一条。
- 私有仓库按本契约写的任务，框架侧字段不变就不用跟着改。
