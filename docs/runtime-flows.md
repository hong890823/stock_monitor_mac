# 关键流程与状态文件

从 [项目总索引](README.md) 按功能进入；这里只解释跨模块关系，不重复策略阈值。源码路径相对仓库根目录，`文件.py::类.方法` 是入口定位符号。核对日期：2026-11-16。

## 行情到分析、提醒与报告

```text
stock / start_menubar.sh
  → stock_menubar.py::StockMenuBar（界面、调度、外部接口编排）
  → get_stock_data / get_stock_analysis_history（报价、历史行情）
  → stock_analysis.py::analyze_history（技术分析）
       ├─ _run_portfolio_analysis → portfolio_analysis / portfolio_priority
       │    → _update_daily_report → portfolio_daily_report（分析、报告、菜单）
       └─ _check_intraday_signals → intraday_tactics（潜在信号与确认）
            → _apply_intraday_trade_policy
            → intraday_bars + trade_ledger + intraday_trade_policy + trade_action_guard
            → _notify（适用的持仓操作通知统一当日计划）
            → _deliver_notification（系统通知交付）
```

这是职责关系，不表示全部步骤在同一个同步调用栈中执行；候选买点、大盘预警等还有独立入口。背景取数和UI更新分别处理，界面线程分派入口为 `stock_menubar.py::StockMenuBar._dispatch_to_main`。

- 报价时间、日线时间、完成的5/15分钟K线和本地当前时间是不同概念。日期/窗口不满足时，不绕过门控让旧数据产生新动作；先看 `quote_clock.py`、`intraday_bars.py` 及调用方。
- `intraday_tactics.py` 产生信号不等于最终可执行；可卖批次、趋势/风险、证据完整性和费用条件还会影响结果。动作判定看 `intraday_trade_policy.py::evaluate_trade_action`，文案约束看 `trade_action_guard.py`。
- 报告有缓存、盘中刷新和收盘定稿口径。读 `_portfolio_daily_report.txt` 时先看生成时间及行情日期；当前持仓的价格变化归因不一定等于真实账户当日成交盈亏。
- 日报计算入口包括 `portfolio_daily_report.py::compute_pnl`、`compute_account_pnl`、`decide_report_mode`。缓存指纹看 `portfolio_fingerprint`；不要改文本报告来代替修正数据或计算。
- 2026-11-19 补充：缺行情或账本不完整时 `decide_report_mode` 只能出盘中版，不得锁定收盘定稿；账户“组合涨跌幅”的分子含当日买入盈亏时分母必须计入买入成本；观察股（数量 0）不进入持仓风险/技术面统计；定稿指纹还包含当日成交、费用与资金配置。
- 2026-11-20 补充：市场总成交额只汇总行情日期为今天的指数；个股资金流快照需带 `turnover_yi` 才参与 3 日窗口可靠性判定；菜单标题优先原地 `setTitle_`，不再每轮替换原生菜单项。
- 2026-11-23 补充：盘中新增「大盘资金 × 个股资金」四象限建议。大盘聚合快照写入 `_capital_flow_cache.json::market`（只此一条，不存全市场逐股）；近 5/15 分钟窗口必须用 `FundFlowWindowTracker.observe` 的返回值（`context()` 不保留当日净占比）；四象限只对既有信号做降级/暂缓/文案，风险信号优先。低频切换通知状态在 `_flow_advice_state.json`，`history.kind="FLOW_ADVICE_OBSERVATION"` 走 `_notify` 早返回，不写同日计划。
- 2026-11-24 补充：指数与持仓的高开低走统一走 `gap_fade_policy.py`（打开盘价/昨收/日高/现价，不用“当前涨幅阈值”代替回落事实）。指数由 `market_alert.py::MarketAlertEngine` 每只每日一次；持仓由 `intraday_tactics.py::IntradayTactics.evaluate` 产生 `高开低走` 风险提醒，文案包含“评估做T或减仓”，但 `_intraday_policy_intent` 固定返回 `hold`，不生成股数、不进入净收益门控。`evaluate/check_signal` 必须接受调用方 `market_context` 的全部键（含 `market_index_low_price`）；11-23 09:36 起该签名缺失导致整轮盘中信号被跳过，新增参数时需同步两端签名。
- 2026-11-24 补充：回踩/补仓参考位分层（`pullback_anchor_policy.py`）。`stock_analysis.py` 结果带 `pullback_anchor`（S 强势锚上行 M20/前高平台、N 震荡锚 20 日低、W 弱势无锚）；**`support` 仍是 20 日最低，风险/破位口径不变**。S 态补仓窗口（`holding_opportunities.py::build_price_window`）与盘中回踩触发带（`intraday_tactics.py` PULLBACK/T_BUY）改锚，W 态不给回踩买入/接回；深度失效线 max(止损价, 20日低) 在窗口/盘中判定/通知三处共用同一线。规则详见 [分层回踩与分批进场执行策略](strategies/分层回踩与分批进场执行策略.md)。
- 2026-11-26 补充：持仓分析、持仓日报、观察池报告与自选股报告新增筹码文案行（获利盘、压力位、近20日浮盈；个股分析第八节另附上方套牢密度）。数据来自 `chip_distribution.py` 的成交量加权估算（按高低区间分摊 + 线性换手衰减；当日 15:00 前不把当日 K 线计入分布，与完成K线口径一致），文案保留估算免责，不推断主力控盘；自选股行由 `StockMenuBar._chip_line_cache` 随观察池复核预热，miss 时省略不阻塞。
- 2026-11-30 补充：盘前/集合竞价期（约 09:00–09:25）新浪报文价格清零，`get_stock_data` 按无效报价拒绝是刻意护栏；买卖成本计算、目标成本策略改走 `stock_menubar.py::StockMenuBar.get_stock_data_for_estimate` 估算降级（有效实时价→缓存价→报文昨收），返回值带 `estimate_note`，报告必须标注"现价为估算口径、非今日实时价"，不得把旧价当今日行情。告警/动作链路仍走 `get_stock_data` 严格校验，不受降级影响。目标成本策略的做T可卖量只在行情日期=今天时才查 `trade_ledger.position_summary`，旧日期视为未核验（不冒充当日已核验）。

## 持仓设置、账本和分仓

### 手工修改数量或参考成本

```text
show_portfolio_position_update / show_portfolio_update
  → _apply_portfolio_quantity_change
       → TradeLedger.record_adjustment（手工净数量调整/成本修正）
       → 更新 portfolio 并保存（批量入口分阶段提交）
       → _record_advice_position_change → DailyAdviceStore.reconcile_position
       → _refresh_portfolio_update_menu → allocate_position
       → 按既有调度刷新持仓分析
```

核心入口在 `stock_menubar.py::StockMenuBar`；账本在 `trade_ledger.py::TradeLedger`。历史持仓的初始化/对齐由 `sync_legacy_positions` 处理。查看保存失败行为时，要分别检查持仓文件、账本和各入口的回滚逻辑，不能假定多个文件是同一数据库事务。

2026-11-19 补充：持仓保存失败时，账本 `restore_state(..., persist=True)` 必须把恢复后的账本重新原子写盘；`trade_ledger.json` 损坏时暂停交易记录与持仓同步（fail closed），不能用空账本把持仓数量写成 0。“移出监控”会把代码写入 `portfolio.json::removed_codes`，后续交易同步不得自动把它加回持仓。

2026-12-01 补充：删除监控股票/移出监控保存成功后立即将 `_last_portfolio_analysis_slot` 置空并重算持仓分析；盘中信号只遍历当前持仓（`stock_menubar.py::signal_results_for_positions`），旧分析缓存里的已删股票不得继续产生信号或置信度记录。“监控.龙空龙”菜单合并显示自选股+持仓股，但“删除股票”对话框只管理自选股，命中持仓股时提示走 📦 持仓信息 → ➖ 删除监控股票。

### 逐笔成交与持仓反馈

`StockMenuBar.show_trade_ledger` → `TradeLedger.record_many` → `StockMenuBar._sync_portfolio_from_trade_ledger` → 保存持仓、反馈当日计划、刷新分仓菜单。

- 逐笔记录有实际填写的方向、日期、数量、价格和费用；手工数量调整不应伪装成实际成交。
- 净持仓变化不能还原中间相互抵销的买卖，也不能推导实际成交价。不要用提醒报价或参考成本差额补造交易。
- 当日可卖量从 `TradeLedger.position_summary` 获取，不是简单等于总持仓；新增数量受现有T+1约束。
- “移出监控”和“减少/清空持仓”不是一回事；保留账本的移出操作不能作为卖出反馈。

### 底仓目标与实际分仓

`position_allocation.py::PositionAllocationStore` 只存每股的模式与底仓目标；`allocate_position` 按最新持仓派生显示：

- 普通模式：底仓 = `min(持仓数量, 底仓目标)`；滚动仓 = 持仓数量 − 底仓；风险观察仓 = 0。
- 风险观察模式：底仓/滚动仓 = 0；全部持仓归风险观察仓，不预设接回。
- 清仓显示全0但保留目标；重新持仓时继续适用。仅改成本不变更分仓。余股如实显示，不擅自补成整手。
- 未配置的股票标记“分仓未设置（暂列观察）”，不等于已经核实财务风险；不会自动赋予可滚动数量。

程序同时根据最新持仓分析生成“建议底仓/建议滚动仓”，但与用户当前配置分离：缺少完整分析时默认建议风险观察；存在退出级、高风险或基本面警示叠加结构转弱时建议风险观察；结构转弱但仍相对大盘有韧性时建议约35%底仓；普通趋势偏弱但未达到风险观察条件时约40%；趋势尚可时约50%；趋势未明显转弱且相对大盘较强时约65%。建议数量按100股向下取整，不超过当前持仓，余量为滚动仓。建议理由和“采用建议”入口在分仓设置UI中展示，程序不会自动覆盖既有目标。
- 配置损坏时显示错误并阻止覆盖；保存采用临时文件原子替换，成功后才更新内存配置。

UI入口为 `StockMenuBar.show_portfolio_allocation_update`。目标保存在独立本机文件，不硬编码个人方案。`_rolling_quantity` 将用户配置接入盘中策略与通知发送入口；缺失、损坏或风险观察模式的滚动容量均为0。普通卖出按可卖数量的三分之一与滚动容量取较小值，再向下取整到100股；不侵入底仓，也不为达到盈利门槛凑股数。风险处置保持原风险确认与可卖资格门控，不受底仓保护或做T净收益门槛阻挡。

做T先以 ATR 回踩目标与支撑带上沿中较高价作为预计接回锚点；最终数量经过分仓、可卖量和同日计划剩余量收紧后，重新调用 `estimate_t_round_trip` 计算双边费用、滑点和净收益。估算明确不是实际盈利；没有真实成交价格、费用及未接回配对数量时，接回信号仅观察。

2026-11-26 补充：`trend_assessment.build_trade_permissions` 的 `allow_*` 是证据能力快照，不再按构建期 intent 过滤机会权限（intent 仅保留 risk_exit 等风险快捷通道）。此前各构建点 intent 恒为 "buy"，`allow_t/allow_reentry/allow_probe` 恒为 False，「冲高做T」「回踩接回」候选在持仓扫描中永不触达、冲高只发「做T条件待确认」。动作意图改在请求时判定（`intraday_tactics._opportunity_blocker`、`intraday_trade_policy.evaluate_trade_action`）。拦截文案经 `trend_assessment.action_blockers` 按动作过滤：入场结构只挡普通买入/加仓，做T/接回只列趋势共振、高位安全、市场板块与15/30分钟条件（旧缓存无 `gate_blockers` 时退回完整 `blockers`）；「做T条件待确认」「站回支撑待确认」「回踩接回待确认」「回踩条件待确认」四个等待站点的推送正文统一自带结论句（`intraday_tactics._push_with_verdict`，与 body 同款结论；「大趋势向下/高位结构」等完整句不重复追加），不再只发条件列表。

## 同日建议与通知反馈

入口：`stock_menubar.py::StockMenuBar._notify`；状态：`daily_advice.py::DailyAdviceStore`。非适用通知会走原交付路径，并非所有通知都生成股票操作计划。

1. 按股票、持仓、行情日期与结构化建议判断能否形成/更新计划。
2. `prepare` 计算本次提示内容；重复建议、不确定执行、条件暂缓、反向操作等不能简单变成一笔新订单。
3. `reserve` 保存待发送状态，再调用 `_deliver_notification`；根据结果 `commit` 或 `rollback`。中断或送达未知不能当成成功成交。
4. 用户更新持仓后，`reconcile_position` 反馈净变化，防止已减少的部分再次机械提醒；不能替代真实成交回单。

2026-11-17 同步：同一路径的 Store 共享锁；proposal 保存准备时的快照，reserve/commit/rollback 不覆盖已经变化的计划。发送前所有卖出重新核对账本与当前持仓，普通卖出另外复核分仓。通知历史中的数量和 confirmed 与最终正文一致，降级观察不保留旧可执行股数。普通方向/类型冲突保持复核；已确认风险升级说明替代关系及旧数量反馈，低优先级反向信号不撤销已确认风险。原有同源暂停、新完成K线恢复及剩余量提示机制保留。

本轮没有统一两端全部参数：Mac 的 NORMAL 风险仍需3根完成15分钟K线；做T继续采用现有佣金0.025%、单边滑点0.1%、最低净收益20元及净收益率0.15%，没有为追求一致而降低门槛。风险策略授权的剩余零股退出也保持原行为。两端尚未共享运行时计划或真实成交配对，不能据此宣称所有同一时点输出必然相同；不修改实际持仓、分仓目标或交易记录。

预计卖出盈亏入口 `daily_advice.py::sale_estimate` 使用参考成本和提醒报价，和 `t_round_trip.py::estimate_t_round_trip` 的往返价差收益不是同一个概念。通知历史 `alert_history.json` 用于追溯提示，不是交易账本。

2026-11-19 补充：`_notify` 返回 False 时不得把盘中信号当作已提醒——调用方通过 `IntradayTactics.release_signal` 退还 `triggered/daily_count` 后重试；`IntradayTactics.reset_daily` 与 `_portfolio_signals` 在跨交易日时清理，避免第一天的每日上限永久压制后续交易日。

2026-11-26 补充（投递口径）：`_notify` 与 `_deliver_notification` 之间插入 `alert_push_policy.classify_alert`，观察/评估类只写 `alert_history`（`channel="record"`、`delivery_status="record_only"`）并返回真值哨兵 `"record_only"`（不触发退款重试链）；仅记录类经 `IntradayTactics.release_signal_attempt` 退还推送预算（TRADE_WAIT 保持去重前退还口径）。选股「今日信号」由 `selection_menu.build_today_signal_rows` 聚合当日 alert_history 成员记录（首板观察/放量突破/回踩买点/点火，每 code 取最新）置顶展示。`_send_portfolio_notification` 转发 `intraday_signal` 一律仅记录（盘中管线是唯一推送源），组合状态只推 EXIT/REDUCE 且与盘中处置推送按日去重（`StockMenuBar._daily_disposal_pushed`）。首板回执 `last_first_board_alert.delivery_status` 新增 `record_only` 取值，去重谓词按 `{"sent","record_only"}` 抑制重复。点火分级双段见 `docs/strategies/个股盘中预警策略.md`「二点五」。

定位建议：同时检查当日计划、提醒历史、持仓及行情日期，而不是只搜索一条旧通知；测试从 `tests/test_daily_advice_integration.py` 开始。

## 持仓加仓评估的可见性

`StockMenuBar._run_portfolio_analysis` → `PortfolioAdditionService.prepare_inputs` → `assess_holding` / 候选排序 → `_last_addition_assessment` → `_update_daily_report` → `format_addition_section`。

- 复盘报告“四、加仓机会”始终保留逐股评估，按实际持仓列表列出；观察股不参与。已通过、未通过、数据问题、资金/仓位分别展示；未取得结果标记“未评估”，不当作策略否决。
- 组合存在未解决风险或持仓分析缺失时，显示“组合暂停”，不展示参考买入和试错数量；仍可看到每只股票的评估依据。个股满足条件不等于组合允许新增，不等于排名胜出。
- 无候选是正常结果，不应因访问空对象而丢失全体评估。整体服务异常显示安全占位并保留已取得的诊断，原风险结论不被覆盖。
- 总资金、可用资金与仓位上限来自配置，不是券商余额验证。基础诊断保留既有未知现金说明；独立盘中通知要求明确可用资金，不允许未知现金产生操作数量。诊断展示本身不发通知，新增通知链见下一节。
- 诊断字段与原 `reasons` 分离；旧结果缺少结构化诊断时显示“原评估说明”，不能把其中的支持证据当作否决理由。入口测试见 `tests/test_addition_diagnostics.py`、`tests/test_portfolio_addition_report.py` 和 `tests/test_portfolio_addition_integration.py`。

## 重点持仓、盘中补仓与ETF观察

`_run_portfolio_analysis` 保存输入、时间及 `portfolio_opportunity_fingerprint` → `build_focus_plan` → `_fetch_data` 中 `_maybe_check_holding_opportunities`（独立后台、60秒节流）→ 实时组合风险复核 → `build_price_window` / `HoldingOpportunityTracker` → 原 `_apply_intraday_trade_policy` → 送达前重查 → `_notify` / `DailyAdviceStore`。

- 基础报告推荐不等于实时买点；启用新链路时报告只显示基础条件，通知才携带已确认价格区间。只缩小主动补仓/做T范围，不缩减全部持仓风险监控。
- 指纹覆盖正持仓数量、成本与资金配置。改变后旧评估即失效，不从净变化推断成交价格。逐笔盈亏仍由账本提供。
- `holding_opportunity_state.json` 只持久化当日窗口上限/失效状态，不能替代建议账本；`etf_support_state.json` 保存有限历史采样和成功通知回执。文件损坏时暂停相关信号，不静默清空。
- ETF链路读取有限宽基名单和对应指数，使用独立60秒调度与互斥锁，不被慢速持仓复评阻断采样；失败独立容错。它只能生成观察通知、提前触发下一轮持仓复核，不能写入个股买入批准字段。
- UI调用 `show_opportunity_report` 读取当前带时间状态；完整日报按既有周期包含快照，不为了盘中状态反复重写收盘定稿。策略参数及冷启动限制见 [重点持仓与盘中机会](strategies/重点持仓与盘中机会.md)。

## 候选、买点与复盘

```text
maybe_refresh_indicators（指标 / 513 / 趋势筛选）
  → _refresh_observation_pool（证据、市场门控、状态与排序）
  → selection_menu / observation_ui（可见候选）
  → _check_observation_entry_alerts（通知判定与交付）
  → EntryReviewService（事件队列、模拟复盘，独立于真实成交账本）
```

状态和排序主要在 `candidate_state_policy.py`、`candidate_ranking_policy.py`、`observation_pool.py`。市场门控、个股结构状态、UI展示和可执行资格要分别核实，不能因为进入“优先复评”就视为允许买入。历史截图或缓存恢复还受保质期限制。详细规则见 [选股持续观察池](strategies/选股持续观察池.md) 和 [买点事件账本与模拟复盘](strategies/买点事件账本与模拟复盘.md)。

2026-11-19 补充：`MARKET_BLOCKED` 与资金流持续流出只暂停执行，不得降档或清空确认轮次；日线支撑基准必须剔除当前 K 线，否则派发/跌破支撑事实恒不可达；封板标记随每根 K 线写入 history，跨日重放不能按“当前是否仍在涨停池”重算；补做历史复核时，当前市场/环境/资金/板块证据只对最新 K 线生效。

选股时机优化链路（2026-11-19）：

- `on_timer_tick` → `SelectionTimingMixin._maybe_refresh_limit_pool`：独立调度涨跌停池，不依赖 `show_sector` 或概念板块刷新；成功池携带交易日期进入原 `_schedule_limit_observation_review`。陈旧缓存可保留展示，但不得作为当日新命中重新入池。
- 日线 `_assess` 与盘中 `ObservationEntryTracker.evaluate` 共同调用 `selection_entry_policy.entry_timing_blocker`，分别核对日线及实时 MA5；MA20 原有口径不变。旧买入权限不能绕过实时门控。
- `SelectionTimingMixin._check_first_board_reclaim_alerts` → `FirstBoardReclaimTracker` → `_notify`：只生成首板观察事件；`kind=FIRST_BOARD_RECLAIM_OBSERVATION` 明确绕过持仓当日计划解析，不进入 `EntryReviewService` 的买点模拟复盘。
- 首板日期来自有日期的涨停池快照，不以日线复核日替代；观察天数使用指数完整日线日期加当日新鲜报价，不借用会扣除市场门控日期的候选观察天数。旧候选缺少可信首板日期时不猜测；窗口内缺失工作日日线时暂停，不把缺口默认为节假日。当前未接入官方休市日历，因此跨未核实休市缺口的窗口也保守暂停。
- `ObservationPool.candidate_alerts_allowed` 在同一观察池锁下为两类候选提醒共享开关及预算；已交付回执保存到 `screen_observation_state.json`。首板低点计时仅在内存，不跨重启、午休、行情断更续算。拿到观察池锁后重新读取时钟检查报价与提醒时段。发送后保存失败时保留内存去重并记录错误，后续检测通过 `flush_first_board_receipts` 独立重试落盘而不重发；重试成功前崩溃的去重无法保证，不能声称跨系统事务投递。

2026-11-24 补充：日线 `ObservationPool._assess` 与盘中 `ObservationEntryTracker.evaluate` 在原有入场/时机门控之后调用 `acceleration_policy.entry_blocker`，加速末端只暂缓晋级与买点确认（不淘汰候选）；`LEADER`、`LIMIT_UP_CONTINUATION` 与 `PULLBACK_M20` 回踩确认豁免。`ENTRY_BLOCK_ENABLED=False` 只关闭这一层，不影响日报 `watch_label` 与 `intraday_tactics` 的文案证据。

2026-11-26 补充：封板质量分 `limit_up_policy.seal_quality_score` 并入筹码维度，五维归一化到 0-100（各维权重见函数内 maximums）；无筹码数据时 `coverage_pct=80`，归一化分数与旧四维口径同值，`candidate_ranking_policy` 的 `reliable_seal`（70/80）阈值与 `LimitCandidatePolicy.eligible` 准入均不变。`parse_pools` 抓取时刻没有K线，按无筹码计分；`StockMenuBar._refresh_observation_pool` 拿到日线后在 `_candidate_evidence_payloads` 之前调 `_enhance_hits_with_chips` 重打分并覆写命中 `seal_quality_score/coverage`（需 `_observation_hits` 随 hit 携带封流/封成原始分量），重打分值经候选证据进排名并随命中落入观察记录 `chip_metrics/chip_line`。`rank_limit_up` 按 归一化分×coverage 排序（等价原始总分）；`rank_limit_down` 与涨跌停池行字段不受影响。

## 文件职责与读取顺序

下列均为仓库根目录下的本地运行时路径，可能尚不存在；不要为补齐导航而创建、重置或提交。这里列文件职责，不记录个人持仓数值。`.gitignore` 不覆盖已跟踪文件，也不保证每种个人文件均已忽略，操作前核对实际状态。

| 文件 | 职责 / 主要读写方 | 注意 |
|---|---|---|
| `watchlist.json` | 监控配置；`StockMenuBar` | 不等于持仓数量来源 |
| `portfolio.json` | 持仓数量、参考成本、资金设置；持仓UI/账本同步 | 未授权不改，报告不替代它 |
| `trade_ledger.json` | 交易批次、调整、可卖量；`TradeLedger` | 不用通知记录补造成交 |
| `position_allocations.json` | 分仓模式与固定底仓目标；`PositionAllocationStore` | 不是持仓数量快照 |
| `daily_advice_state.json` | 股票当日建议、发送和净持仓反馈；`DailyAdviceStore` | 删除会丢失连续性和去重依据 |
| `alert_history.json`、`_alert_history.txt` | 提醒历史及可读报告；`AlertHistoryStore`/菜单入口 | 历史提示可能已经失效 |
| `_portfolio_analysis.txt`、`portfolio_analysis_state.json` | 持仓技术分析缓存与调度状态 | 核对数据日，不用文件修改时间替代 |
| `_portfolio_daily_report.txt`、`daily_report_state.json` | 日报与定稿状态；`portfolio_daily_report`/主程序 | 当前持仓归因与账户成交盈亏不同 |
| `screen_observation_state.json`、`screen_results_state.json` | 候选观察池与筛选结果快照 | 不是实时买入指令 |
| `indicator_refresh_state.json`、`five_one_three_state.json`、`intraday_trackers_state.json` | 扫描/事件追踪及重启连续性 | 不随意删除以解除抑制 |
| `entry_review.sqlite3`、`entry_review_config.json`、`_entry_review.txt` | 买点事件与模拟复盘；`EntryReviewService` | 不是真实成交/账户收益 |
| `sector_leaders.json`、`holding_sectors.json` | 龙头及持仓板块手动配置；`sector_leaders.py` | 保护用户选择 |
| `_sector_map.json`、`_sector_tech_cache.json`、`sector_strength_history.json` | 板块映射、技术缓存与强弱历史 | 检查来源、日期和覆盖范围 |
| `_capital_flow_cache.json`、`_turnover_tracker.json`、`_market_cycle_state.json`、`_flow_advice_state.json` | 资金/成交额/阶段数据；资金建议切换状态 | 平台口径及数据缺口不能忽略；资金状态只做通知冷却，不替代建议账本 |
| `today_headlines.json`、`_today_headlines.txt` | 要闻状态与报告 | 新闻匹配不等于已确认交易信号 |
| `ai_config.json`、`ai_config.example.json` | 私有AI设置与公开示例；`ai_analysis.py` | 不输出密钥；配置格式优先看示例 |
| `_market_summary.txt`、`_technical_analysis.txt`、`_ai_analysis.txt`、`_trade_log.txt` | 各功能生成报告 | 可能过期，勿全文无差别加载 |
| `stock_monitor.log`、`debug.log`、`crash.log`、`.stock_pid`、`.stock_menubar.lock` | 启动、诊断、进程及单实例管理 | 按问题截取日志，不直接删除锁或杀进程 |

## 程序内AI问答

`StockMenuBar.show_ai_analysis` → `_run_ai_analysis` → `ai_analysis.py::ask` → 工具分派 `dispatch` / `_dispatch` → 报告 `_ai_analysis.txt`。

程序规则问题可走 `search_project_docs`，个股/市场问题按工具读取资料；报告缓存和网络资料需区分日期与来源。项目文档进入检索候选，不等于每轮都被阅读。本导航没有新增检索优先级、索引缓存或向量数据库；是否要优化检索应另外测量并修改 `ai_analysis.py`。
