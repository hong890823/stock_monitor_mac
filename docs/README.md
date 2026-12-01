# 项目总索引

> 面向开发维护与程序规则查询的唯一总导航。按问题选一行，再看对应实现与测试，不必通读整个项目。
> 本页中的源码、测试及运行时文件路径均相对仓库根目录；`文件.py::类.方法` 表示定位符号，不是固定行号。

## 先选阅读路径

2026-11-17 Android 盘中约束同步：`intraday_trade_policy.py::ordinary_sell_quantity`、`t_round_trip.py::approved_t_estimate`、`daily_advice.py::DailyAdviceStore` 与 `StockMenuBar._notify`；专项回归见 `tests/test_intraday_allocation_continuity.py`，实施边界见 [关键流程与状态](runtime-flows.md)。

| 你的问题 | 从哪里开始 |
|---|---|
| 修改某个菜单、规则或功能 | 本页“功能到代码”，再看对应测试；工作约定见 [AGENTS.md](../AGENTS.md) |
| 持仓改动为何影响通知、报表或分仓 | [关键流程与状态](runtime-flows.md) |
| 如何运行验证、启动哪个程序 | [开发验证指南](development.md) |
| 如何使用现有功能 | [A股使用说明](../A股监控使用说明.md)、[KOSPI使用说明](../KOSPI监控使用说明.md) |
| 某条策略为什么这样判 | 本页“策略库”对应文档，核实实现后再解释 |
| 为什么以前改过这段逻辑 | [CHANGELOG](../CHANGELOG.md) → 对应日期记录、审查或规划；不要先读全量历史 |

当前工作区源码和可复现测试用于核实行为；业务文档用于理解意图，若两者冲突需显式指出。规划、评审和变更日志只作为历史背景，不自动覆盖现行规则。导航核对日期：2026-11-16；以后按实际改动维护，不据此假定行情或策略仍有效。

## 功能到代码

以下是首次定位所需的最小集合，测试列不是穷尽清单。共用入口 `stock_menubar.py::StockMenuBar` 仅是编排层，不应整文件通读。

| 功能 / 用户常用说法 | 入口与核心模块 | 先看这些测试 |
|---|---|---|
| 菜单栏启动、崩溃重启、重复实例 | `stock` → `stock_menubar.py::main`；`start_menubar.sh`、`com.user.stock.menubar.plist` | 启停属人工验证，见开发指南，勿自动启动 |
| 菜单层级、刘海屏替代窗口、弹窗 | `stock_menubar.py::StockMenuBar.update_display`；`menu_bar_window.py`、`menu_update_coordinator.py`、`menu_item_utils.py` | `tests/test_menu_bar_integration.py`、`tests/test_menu_bar_fallback.py`、`tests/test_menu_update_coordinator.py`、`tests/test_alert_dialog.py`、`tests/test_delete_stock_dialog.py` |
| 实时行情、K线、日期和缓存是否新鲜 | `stock_menubar.py::StockMenuBar.get_stock_data`、`StockMenuBar.get_stock_analysis_history`；`quote_clock.py`、`intraday_bars.py`、`volume_ratio.py` | `tests/test_intraday_strategy_optimizations.py`、`tests/test_intraday_bars.py`、`tests/test_intraday_bar_freshness.py`、`tests/test_analyze_history_integration.py` |
| 个股评分、趋势、支撑压力、入场结构 | `stock_analysis.py::analyze_history`；`technical_assessment.py`、`trend_assessment.py`、`technical_summary.py`、`entry_structure.py`、`high_position_policy.py` | `tests/test_technical_assessment_policy.py`、`tests/test_analyze_history_integration.py`、`tests/test_trend_assessment.py`、`tests/test_entry_structure.py` |
| 成交量加权筹码分布（获利盘、上方套牢、压力位、近N日浮盈） | `chip_distribution.py::compute_chip_distribution`、`format_chip_line`；`stock_analysis.py::_estimate_chip_peaks`（委托同一实现）、`stock_menubar.py::StockMenuBar._enhance_hits_with_chips`、`observation_pool.py::report`、`portfolio_analysis.py::format_portfolio_report`、`portfolio_daily_report.py::_format_one_position` | `tests/test_chip_distribution.py`、`tests/test_seal_quality_chip.py` |
| 513、严格/宽松指标、趋势延续筛选 | `stock_menubar.py::StockMenuBar.maybe_refresh_indicators`；`five_one_three.py`、`indicator_screen_policy.py`、`indicator_refresh.py`、`strong_continuation_policy.py` | `tests/test_five_one_three.py`、`tests/test_indicator_screen_policy.py`、`tests/test_indicator_refresh.py` |
| 候选为何入池、晋级、暂缓或掉档 | `stock_menubar.py::StockMenuBar._refresh_observation_pool`；`observation_pool.py`、`candidate_state_policy.py`、`candidate_ranking_policy.py`、`candidate_risk_evidence.py`、`promotion_environment_policy.py`、`acceleration_policy.py::entry_blocker`（加速末端暂缓晋级）；封板质量打分 `limit_up_policy.py::seal_quality_score`（含筹码维度，五维归一化） | `tests/test_observation_pool_v3.py`、`tests/test_candidate_state_policy.py`、`tests/test_candidate_ranking_policy.py`、`tests/test_promotion_environment_policy.py`、`tests/test_acceleration_policy.py`、`tests/test_seal_quality_chip.py` |
| 选股列表、优先复评、买点通知 | `selection_menu.py`（含 `build_today_signal_rows`「今日信号」分组）、`observation_ui.py`、`observation_alerts.py`（含 `review_entry_close` 尾盘失效复核）、`acceleration_policy.py::entry_blocker`；`stock_menubar.py::StockMenuBar._check_observation_entry_alerts`、`StockMenuBar._run_entry_alert_close_review` | `tests/test_selection_menu.py`、`tests/test_today_signal_rows.py`、`tests/test_observation_ui_integration.py`、`tests/test_observation_alerts.py`、`tests/test_observation_alert_integration.py`、`tests/test_acceleration_integration.py` |
| 选股防追高、首板分歧转强观察、独立涨跌停刷新 | `selection_entry_policy.py`、`first_board_reclaim.py`、`selection_timing_service.py::SelectionTimingMixin`；[规则](strategies/选股持续观察池.md#选股入场时机优化2026-11-19) | `tests/test_selection_entry_timing.py`、`tests/test_first_board_reclaim.py`、`tests/test_selection_timing_integration.py` |
| 买点事件、模拟复盘，不是真实交易 | `entry_review_service.py::EntryReviewService`、`entry_review.py`、`entry_review_store.py` | `tests/test_entry_review_service.py`、`tests/test_entry_review_store.py`、`tests/test_entry_review_integration.py` |
| 持仓设置、单股/批量修改数量成本、删除/移出监控 | `stock_menubar.py::StockMenuBar.show_portfolio_position_update`、`StockMenuBar.show_portfolio_update`、`StockMenuBar._apply_portfolio_quantity_change`、`StockMenuBar.show_portfolio_delete`、`StockMenuBar.show_portfolio_unmonitor`；`trade_ledger.py` | `tests/test_portfolio_update_menu.py`、`tests/test_portfolio_mutation_sync.py` |
| 底仓、滚动仓、风险观察仓及程序建议 | `position_allocation.py::allocate_position`、`recommend_position_allocation`、`PositionAllocationStore`；`stock_menubar.py::StockMenuBar.show_portfolio_allocation_update`、`StockMenuBar._refresh_portfolio_update_menu` | `tests/test_position_allocation.py`、`tests/test_position_allocation_ui.py` |
| 实际买卖记录、可卖数量、T+1 | `trade_ledger.py::TradeLedger`；`stock_menubar.py::StockMenuBar.show_trade_ledger`、`StockMenuBar._sync_portfolio_from_trade_ledger` | `tests/test_trade_ledger.py`、`tests/test_trade_ledger_menu.py`、`tests/test_portfolio_mutation_sync.py` |
| 持仓分析、风险排序、收盘日报、盈亏 | `stock_menubar.py::StockMenuBar._run_portfolio_analysis`、`StockMenuBar._update_daily_report`；`portfolio_analysis.py`、`portfolio_priority.py`、`portfolio_daily_report.py`；研究观察标签 `portfolio_daily_report.py::acceleration_watch_tag` → `acceleration_policy.py::watch_label`（仅展示） | `tests/test_portfolio_analysis.py`、`tests/test_portfolio_priority_policy.py`、`tests/test_portfolio_daily_report.py`、`tests/test_daily_report_menu.py` |
| 持仓加仓评估、为何不补仓、多周期排序 | `portfolio_addition_service.py::PortfolioAdditionService`、`portfolio_addition.py::assess_holding`、`portfolio_daily_report.py::format_addition_section`、`portfolio_addition_store.py`、`multi_timeframe_trend.py` | `tests/test_addition_diagnostics.py`、`tests/test_portfolio_addition.py`、`tests/test_portfolio_addition_report.py`、`tests/test_portfolio_addition_integration.py`、`tests/test_multi_timeframe_trend.py` |
| 重点持仓、补仓价格区间、盘中通知 | `portfolio_focus.py::build_focus_plan`、`holding_permission_context.py::enrich_holding_permissions`、`holding_opportunities.py::HoldingOpportunityTracker`、`portfolio_opportunity_service.py::PortfolioOpportunityMixin`；[规则](strategies/重点持仓与盘中机会.md) | `tests/test_portfolio_focus.py`、`tests/test_holding_permission_context.py`、`tests/test_holding_opportunities.py`、`tests/test_portfolio_opportunity_service.py`、`tests/test_daily_advice.py` |
| ETF放量、疑似承接、历史同时间段基准 | `etf_support_monitor.py::EtfSupportMonitor`、`portfolio_opportunity_service.py::_refresh_etf_support`；不是国家队身份识别 | `tests/test_etf_support_monitor.py` |
| 盘中减仓、接回、做T为何触发或被挡；高开低走/冲高回落 | `stock_menubar.py::StockMenuBar._check_intraday_signals`（信号只覆盖当前持仓 `stock_menubar.py::signal_results_for_positions`）、`StockMenuBar._apply_intraday_trade_policy`；`intraday_tactics.py`、`intraday_trade_policy.py`、`trade_action_guard.py`、`daily_risk_context.py`、`t_round_trip.py`、`acceleration_policy.py::t_sell_note/breakout_note`（仅文案证据）、`gap_fade_policy.py`（指数/持仓同口径） | `test_intraday_tactics.py`、`tests/test_intraday_trade_policy.py`、`tests/test_intraday_trade_integration.py`、`tests/test_all_intraday_action_surfaces.py`、`tests/test_gap_fade_policy.py`、`tests/test_intraday_notification.py` |
| 同日建议矛盾、重复减仓、是否已操作、预计卖出盈亏 | `daily_advice.py::DailyAdviceStore`、`sale_estimate`；`stock_menubar.py::StockMenuBar._notify`、`StockMenuBar._record_advice_position_change` | `tests/test_daily_advice.py`、`tests/test_daily_advice_integration.py` |
| 通知送达、声音、历史记录、重复过滤 | `stock_menubar.py::StockMenuBar._deliver_notification`、`StockMenuBar._record_alert_history`；`alert_history.py`、`alert_repeat_guard.py`、`signal_confidence.py` | `tests/test_notify_urgency.py`、`tests/test_intraday_notification.py`、`tests/test_signal_confidence.py` |
| 推送/仅记录投递分类、支撑有效性 | `alert_push_policy.py`（classify_alert 决定推送或 record_only 留痕）、`support_validity.py`（支撑真实有效判定） | `tests/test_alert_push_policy.py`、`tests/test_support_validity.py`、`tests/test_record_only_delivery.py` |
| 大盘预警、成交额、盘面总结、市场阶段、指数高开低走 | `market_alert.py`、`market_environment.py`、`market_timing.py`、`market_cycle_policy.py`、`turnover_tracker.py`、`gap_fade_policy.py`；`stock_menubar.py::StockMenuBar._run_summary_task` | `tests/test_market_alert_realert.py`、`tests/test_market_environment.py`、`tests/test_market_summary_environment.py`、`tests/test_market_cycle_policy.py`、`tests/test_gap_fade_policy.py` |
| 板块强弱、龙头封板、炸板、异动点火 | `sector_leaders.py`、`sector_technicals.py`、`sector_strength_history.py`、`limit_pool_client.py`、`limit_seal_events.py`、`intraday_ignition.py`（含分级双段与诱多评级） | `tests/test_sector_leaders.py`、`tests/test_holding_sectors.py`、`tests/test_limit_seal_events.py`、`tests/test_intraday_ignition.py`、`tests/test_ignition_quality.py` |
| 资金流、量价承接、资金意图 | `capital_flow.py`、`capital_flow_policy.py`、`intraday_fund_flow.py`、`capital_intent.py`、`volume_price.py`、`obv_divergence.py` | `tests/test_capital_flow_integration.py`、`tests/test_intraday_fund_flow.py`、`tests/test_capital_intent.py`、`tests/test_volume_price.py` |
| 盘中大盘资金 × 个股资金 → 持仓建议 | `market_flow_advice.py::combine_flow_advice`、`FlowAdviceTracker`；`capital_flow.py::fetch_market_flow_snapshot`；`stock_menubar.py::StockMenuBar._flow_advice_for`、`_check_holding_flow_advice`；[规则](strategies/盘中资金环境与持仓建议.md) | `tests/test_market_flow_advice.py`、`tests/test_flow_advice_gate.py`、`tests/test_holding_flow_advice.py` |
| 财报、基本面风险、ST/立案等重大风险警示、营运资本与合同负债证据、港美股资料 | `fundamentals.py`、`fundamental_health.py`、`risk_warning_policy.py`、`global_fundamentals.py`；[基本面财务质量规则](strategies/基本面财务质量.md) | `tests/test_fundamentals.py`、`tests/test_fundamental_health.py`、`tests/test_risk_warning.py`、`tests/test_global_fundamentals.py` |
| 今日要闻、新闻风险、公告提示 | `today_headlines.py`、`market_news_client.py`、`news_digest_policy.py`、`news_impact.py` | `tests/test_today_headlines.py`、`tests/test_news_impact.py` |
| 买卖成本、目标成本、往返费用 | `trade_calculator.py::calculate_trade`、`trade_calculator.py::plan_target_cost`、`t_round_trip.py`；盘前估算取价 `stock_menubar.py::StockMenuBar.get_stock_data_for_estimate` | `tests/test_target_cost_strategy.py`、`tests/test_portfolio_daily_report.py`、`tests/test_intraday_trade_policy.py` |
| 程序内AI问答、知识检索、报告引用 | `stock_menubar.py::StockMenuBar._run_ai_analysis` → `ai_analysis.py::ask`、`dispatch`、`search_project_docs` | `tests/test_ai_analysis.py` |
| 回测与敏感性比较 | `backtest_entry_structure.py`、`backtest_compare.py`、`backtest_sensitivity.py`、`backtest_retail_reversal.py`、`backtest_retail_reversal_sensitivity.py` | `tests/test_backtest_promotion_metrics.py`、`tests/test_backtest_retail_reversal.py`、`tests/test_backtest_retail_reversal_sensitivity.py`；两个 `backtest_retail_reversal*` 只读本地缓存，其余回测可能联网且耗时，不当作普通单测 |

### 按问题缩小数据读取

- 查**持仓/成本**：`portfolio.json`；查**成交与T+1**：`trade_ledger.json`；查**分仓目标**：`position_allocations.json`。不要互相替代。
- 查**今天为何提示或没再提示**：`daily_advice_state.json`、`alert_history.json`，再定位通知链路；提醒记录不是成交记录。
- 查**当前报告**：先看 `_portfolio_daily_report.txt`、`_portfolio_analysis.txt` 中的日期及数据口径，再决定是否取新行情。
- 查**候选状态/缓存**：`screen_observation_state.json`、`screen_results_state.json`；不要删除文件来“修复”状态。
- 完整职责与危险边界见 [关键流程与状态文件](runtime-flows.md)；只读任务相关字段，不把个人数据复制进文档。

## 📂 目录结构

```
docs/
├── README.md                    ← 本文件（唯一总索引）
├── runtime-flows.md             ← 关键数据流、状态文件与业务边界
├── development.md               ← 环境、验证命令与常见定位方法
├── strategies/                  ← 【策略库】每个策略一份详细文档，可增长
│   ├── 513低位选股策略.md
│   ├── 统一趋势与高位结构决策.md
│   ├── 入场结构与择时策略.md
│   ├── 大盘预警策略.md
│   ├── 个股盘中预警策略.md
│   └── 主力跟随与散户反向分层.md
├── market-summary-template.md   ← 盘面总结模板（收盘版）
├── market-summary-midday-template.md ← 盘面总结模板（午间版）
├── optimization-log-2026-09-24.md    ← 专项优化日志
├── reviews/                     ← 历史审查记录
└── superpowers/                 ← 历史规划/规格存档，不保证已实现
```

项目根目录另有：`A股监控使用说明.md`（用户手册）、`CHANGELOG.md`（变更摘要）、
`CHANGES_YYYY-MM-DD.md`（按日归档，含根因/验证/经验记录）。

最终审查归档：`reviews/2026-10-14-entry-review-final-review.md`（买点账本与模拟复盘一期）、
`reviews/2026-10-15-final-review.md`（持仓加仓评估与近几日做T过滤，含边界修复、验证与适用限制）。
历史归档的统一逻辑审查与当前口径优先级见 `2026-10-23-归档文档逻辑审查与修复.md`。

## 🧭 策略库（strategies/）的定位

**每个选股/分析策略**在库里占一份文档，与代码、测试一一对应：

| 策略 | 文档 | 代码模块 | 测试 | 菜单位置 |
|---|---|---|---|---|
| 513 低位形态 | `strategies/513低位选股策略.md` | `five_one_three.py` | `tests/test_five_one_three.py` | 选股 → 513形态 |
| 选股持续观察池与买点提醒 | `strategies/选股持续观察池.md` | `observation_pool.py`、`observation_alerts.py`、`observation_ui.py`、`selection_menu.py`、`acceleration_policy.py`、`stock_menubar.py` | `tests/test_observation_pool.py`、`tests/test_observation_integration.py`、`tests/test_observation_alerts.py`、`tests/test_observation_alert_integration.py`、`tests/test_observation_ui.py`、`tests/test_observation_ui_integration.py`、`tests/test_selection_menu.py`、`tests/test_selection_menu_ui.py`、`tests/test_acceleration_policy.py`、`tests/test_acceleration_integration.py` | 选股平铺状态与历史提醒 / 右上方替代窗口 / 系统通知；加速末端只暂缓一轮；买点确认含窗口新鲜度标注与尾盘失效复核（今日信号标注） |
| 买点事件账本与模拟复盘 | `strategies/买点事件账本与模拟复盘.md` | `entry_review.py`、`entry_review_store.py`、`entry_review_service.py` | `tests/test_entry_review.py`、`tests/test_entry_review_store.py`、`tests/test_entry_review_service.py`、`tests/test_entry_review_integration.py` | 选股 → 📒 查看买点复盘报告 |
| 入场结构与择时 | `strategies/入场结构与择时策略.md` | `entry_structure.py` | `tests/test_entry_structure.py` | 持仓分析报告 |
| 持仓多周期加仓评估 | `strategies/持仓多周期加仓评估.md` | `portfolio_addition.py`、`portfolio_addition_service.py`、`multi_timeframe_trend.py` | `tests/test_portfolio_addition.py`、`tests/test_portfolio_addition_integration.py` | 持仓分析中的加仓评估 |
| 统一趋势与高位结构决策 | `strategies/统一趋势与高位结构决策.md` | `trend_assessment.py`、`high_position_policy.py`、`portfolio_analysis.py`、`intraday_tactics.py`、`observation_pool.py`、`portfolio_addition.py` | `tests/test_trend_assessment.py`、`tests/test_trade_gate_policy.py`、`tests/test_high_position_policy.py`、`tests/test_intraday_trend_gate_integration.py`、`tests/test_observation_trend_gate.py`、`tests/test_trend_policy_boundaries.py` | 个股分析、持仓报告、盘中提醒、观察池、加仓评估 |
| 大盘预警 | `strategies/大盘预警策略.md` | `market_alert.py` | `tests/test_market_alert_realert.py`、`tests/test_notify_urgency.py` | 自动检测（无需手动开启） |
| 个股盘中预警 | `strategies/个股盘中预警策略.md` | `intraday_tactics.py`、`signal_confidence.py`、`acceleration_policy.py`（仅文案证据） | `test_intraday_tactics.py`、`tests/test_acceleration_policy.py` | 自动检测 + 📊 测试盘中信号 |
| 成交额环境质量与冲高做T | `strategies/成交额环境质量与冲高做T策略.md` | `market_environment.py`、`intraday_tactics.py`、`portfolio_daily_report.py` | `test_intraday_tactics.py`、`tests/test_signal_confidence.py` | 盘中提醒 + 持仓日报 |
| 盘中资金环境与持仓建议 | `strategies/盘中资金环境与持仓建议.md` | `market_flow_advice.py`、`capital_flow.py`、`stock_menubar.py`、`portfolio_daily_report.py` | `tests/test_market_flow_advice.py`、`tests/test_flow_advice_gate.py`、`tests/test_holding_flow_advice.py` | 盘中提醒 + 持仓日报 |
| 主力跟随与散户反向分层 | `strategies/主力跟随与散户反向分层.md` | `market_flow_advice.py`、`capital_intent.py`、`volume_price.py`、`limit_seal_events.py`、`acceleration_policy.py`、`backtest_retail_reversal.py`、`backtest_retail_reversal_sensitivity.py` | `tests/test_backtest_retail_reversal.py`、`tests/test_backtest_retail_reversal_sensitivity.py`、`tests/test_acceleration_policy.py`、`tests/test_acceleration_integration.py`（事件研究口径，非业务 gate） | 日报只读标签 / 观察池暂缓晋级 / 盘中文案证据 |
| 证据复核与做T过滤跟踪 | `strategies/evidence-review-and-t-filter-tracking.md` | `portfolio_daily_report.py`、`intraday_tactics.py`、`stock_menubar.py` | `tests/test_portfolio_daily_report.py`、`test_intraday_tactics.py` | 持仓日报中的证据与观察记录 |
| 分层回踩与分批进场 | `strategies/分层回踩与分批进场执行策略.md` | `pullback_anchor_policy.py`、`stock_analysis.py`、`holding_opportunities.py`、`intraday_tactics.py`、`technical_assessment.py`、`portfolio_analysis.py`、`portfolio_daily_report.py` | `tests/test_pullback_anchor_policy.py` | 逐股明细锚点行 + 盘中回踩信号 + 补仓价格窗口 |
| 板块龙头封板与做T | `strategies/板块龙头封板与做T.md` | `sector_leaders.py`、`intraday_tactics.py`、`portfolio_analysis.py`、`stock_menubar.py` | `tests/test_sector_leaders.py`、`test_intraday_tactics.py`、`tests/test_intraday_notification.py` | 📊 板块龙头 + 盘中提醒 |

## ➕ 新增一个策略的落位约定

1. **代码**：独立模块（如 `xxx_strategy.py`），判定核心与取数分离，纯函数可测
2. **测试**：`tests/test_xxx.py`，含边界/回归用例（关键坑要写进用例名或 docstring）
3. **文档**：`docs/strategies/xxx策略.md`，至少覆盖：
   - 策略思想（为什么这样设计）
   - 判定流程与**全部参数**（阈值 + 每条规则的「为什么」）
   - 阶段/显示语义、排序规则
   - 边界行为（已知会怎么判的特殊情况）
   - 与其他版本/平台的差异表（如对齐 Android 版）
   - 使用与限制（数据源口径、免责声明）
4. **接入**：菜单区段（如 选股 / 新增菜单）+ 漏斗统计（如有）
5. **登记**：`CHANGELOG.md` 一条 + 当日 `CHANGES_YYYY-MM-DD.md` 归档（根因/验证/经验）
6. **导航维护**：同步本页的功能行与策略行；入口、状态流、测试命令改变时更新对应导航页，不复制参数到多处。
7. **检索可用**：新增 `.md`/`.py` 可被 `search_project_docs` 扫描，无需登记到工具代码；但仍须维护人工导航，且不保证每个问题都会命中新文档。

## 🔍 AI 问答的取信息原则（回顾）

**先判断问题范围**（个股、板块、市场、程序规则或通用概念）→ **只取相关证据**：
个股综合分析才组合技术面、基本面、新闻和市场/板块背景；板块问题不拉取个股报告；通用概念可直接回答。
需要事实或时效性信息时，再立足项目自身（本知识库 + 程序接口/报告）并按需叠加网络检索（行业/市场/事件）。
回答里「项目数据/规则」与「网络观点」分开表述。因此策略文档写得越完整，AI 对该策略的回答越准确——文档就是模型的依据。

### 开发助手与程序内问答不是同一条读取路径

开发助手按 `AGENTS.md` 和本索引定位文件。程序内AI由 `ai_analysis.py::ask` 调用工具；`search_project_docs` 遍历符合目录/大小过滤条件的 `.md`、`.py`，按查询匹配返回摘录，默认最多6处、上下文各2行。测试和历史文档也可能命中，不是只搜索本页。

本次导航不改变检索实现，也不保证每轮自动加载索引；扫描文件的本地工作量不等于发送给模型的文本量。减少重复检索应依靠准确定位、按需读取及后续测量，不把“建了索引”当作已经实现检索缓存或token下降证明。
