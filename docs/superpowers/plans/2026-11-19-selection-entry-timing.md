# 选股入场时机优化实施计划

**Goal:** 移植已确认的 MA5 防追高、首板分歧转强观察与独立涨跌停池刷新。

**Architecture:** 纯策略负责时机门控和快照状态跟踪；ObservationPool 保存候选日期及提醒回执；StockMenuBar 负责调度和既有通知出口。保留 macOS 原有更严格的回踩、趋势及风险门控，不新增强势直买路径。

**Tech Stack:** Python / unittest / 现有 pandas、rumps；不新增依赖。

**Spec:** 用户提供的 Android 项目 `docs/2026-11-19-stock-selection-entry-timing-optimization.md`，2026-11-19 已确认移植方案。

## 约束

- 保留工作区已有改动；不创建分支、不提交、不启动应用、不发真实通知、不调用外部行情或 AI。
- MA5 乖离使用百分数，严格大于 8% 才新增阻断；缺失保持未知。
- 首板后第 1–3 个交易日、下探前收盘的 0.5%、低点连续采样稳定 5 分钟、收复开盘价；仅观察，不写可买状态或交易计划。
- 新低、失效行情、午休/断更或进程重启后重新计时。成功回执按交易日和候选标识去重。
- 当前 macOS 没有候选通知共享预算：为常规买点与首板观察共用可配置的开关及每分钟预算，不影响风险通知。

## 实施步骤

- [x] 添加 `tests/test_selection_entry_timing.py`：MA5 8.0/8.1/缺失、延伸与独立回踩、日线和盘中最终门控；先验证失败。
- [x] 实现 `selection_entry_policy.py`，接入 `observation_pool.py`、`observation_alerts.py`；运行定向测试。
- [x] 添加 `tests/test_first_board_reclaim.py`：交易日窗口、阈值、连续性、新低、封板、重复报价、成功回执与重启；先验证失败。
- [x] 实现 `first_board_reclaim.py`，复用观察池交易日与行情校验，独立观察事件；运行纯策略测试。
- [x] 添加 `tests/test_selection_timing_integration.py`：模拟通知、开关/共享预算、回执持久化、独立五分钟调度、失败缓存和陈旧池过滤；先验证失败。
- [x] 接入 `stock_menubar.py`，在 `observation_pool.py` 保存首板日期/回执，保留原有买点回执及模拟复盘语义。
- [x] 更新 `docs/README.md`、`docs/runtime-flows.md`、`docs/development.md` 和选股持续观察池策略说明；运行相关回归及 `git diff --check`。

## 审查修补

锁等待后的时钟更新、交易日缺口保守暂停、回执落盘失败独立重试均补充复现测试，先看到预期失败再修复。高开/低开样例固定 `low <= open - previousClose × 0.005` 口径。未接入官方休市日历，跨未核实的工作日缺口暂停首板窗口评估。

## 验证命令

`/usr/bin/python3 -B -m unittest tests.test_selection_entry_timing tests.test_first_board_reclaim tests.test_selection_timing_integration -q`

扩大到观察池、候选状态、通知、涨跌停客户端及菜单相关测试；所有数据写入临时目录，外部接口使用模拟。记录实际结果，不把未运行部分视为通过。

## 实际验证记录

- 新增三个测试模块共29项通过；初次新增时因缺少实现失败，审查边界用例曾复现4项断言失败，修复后通过。
- 相关回归实际运行以下命令：247项，246通过、1项平台相关跳过。

```bash
/usr/bin/python3 -B -m unittest tests.test_selection_entry_timing tests.test_first_board_reclaim tests.test_selection_timing_integration tests.test_observation_pool tests.test_observation_pool_v3 tests.test_observation_alerts tests.test_observation_alert_integration tests.test_observation_trend_gate tests.test_candidate_state_policy tests.test_candidate_ranking_policy tests.test_core_migration_service tests.test_strong_continuation_policy tests.test_limit_pool_client tests.test_limit_up_policy tests.test_selection_menu tests.test_selection_menu_ui tests.test_observation_ui tests.test_observation_ui_integration tests.test_notify_urgency tests.test_entry_review_integration tests.test_menu_bar_integration tests.test_menu_bar_fallback -q
```

- `tests.test_observation_integration` 另外运行21项通过。其中既有 `test_screen_results_restore_limit_up_snapshot` 使用2026-10-26缓存，在当前日期下原样运行会过期失败；仅在该用例的临时测试运行器中将 `stock_menubar.datetime.now()` 固定到2026-10-26 18:00后通过，其余20项仍使用原时钟。未修改该旧用例或生产保质期。
- 9个相关Python文件经 `ast.parse` 检查，导航新增路径核对通过；`git diff --check` 通过。
- 环境仍有既有 urllib3 / LibreSSL 警告；未更改依赖。未跑全仓测试，未启动/重启应用、未发真实通知、未联网扫描，真实通知送达与实盘效果未验证。
