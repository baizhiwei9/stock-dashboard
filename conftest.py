# -*- coding: utf-8 -*-
"""pytest 收集配置（仓库根）。

下面这 5 个文件是**手工验证脚本**，不是 pytest 用例：
- 在模块顶层就 import 业务模块（`risk_forecast_daily` / `feishu_push` / `feishu_card_utils`），
  依赖运行期才有的环境（如 `FEISHU_PUSH_CANON` 指向 DataHub 的推送实现）；
- 用打印式 check，不返回 assert，且部分在顶层调 `sys.exit(0)`。

后果：pytest 一 collect 它们就 ImportError / SystemExit，整个仓库的测试无法整跑
（2026-11-29 实测：`5 errors during collection`，导致 229 个真实用例也被中断）。

这里只把它们排除出 pytest 收集，**不改变脚本行为、不改变被测业务代码**；
需要跑这些人工脚本时仍然 `python3 <file>` 直接执行。
"""
collect_ignore = [
    "case/risk_forecast_daily/scripts/test_card_fix.py",
    "case/risk_forecast_daily/scripts/test_option_fix.py",
    "case/style_drift_monitor/scripts/test_card_fix.py",
    "case/style_drift_monitor/scripts/test_option_fix.py",
    "case/sector_screening_v4/test_feishu_card.py",
]