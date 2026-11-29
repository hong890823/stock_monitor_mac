# 开发验证指南

先读 [项目总索引](README.md) 选择模块，跨模块约束看 [关键流程与状态](runtime-flows.md)。本页只记录定位与验证方式，不替代策略规格。命令从仓库根目录执行。

## 环境与程序入口

- 菜单栏程序依赖 macOS 原生界面（`rumps`、PyObjC 等）及 Python 数据/网络依赖；纯计算模块与UI集成测试的环境要求不同。
- 本机此前使用 `/usr/bin/python3` 跑过测试，不代表任意机器上的 `python3` 依赖一致。先确认解释器，不擅自全局安装、升级包或创建虚假的依赖清单。
- 当前根目录没有统一的 `requirements.txt` 或 `pyproject.toml`；遇到缺包先定位导入及已有运行环境，安装另行确认。
- `stock` 是菜单栏启动/监督脚本，`start_menubar.sh` 调用它；`com.user.stock.menubar.plist` 是另一启动配置，包含本机路径，不能当通用安装文件直接套用。
- `start_astock_monitor.sh`、`start_kospi_monitor.sh`、`monitor_control.sh` 面向独立监控脚本，不是菜单栏应用的等价入口。

启动/停止/重启命令仅在用户需要运行验证时执行，不为了读文档启动应用：

```bash
./stock start
./stock stop
./stock restart
```

## 少读但读对

```bash
git status --short
rg -n 'def _apply_portfolio_quantity_change|def _sync_portfolio_from_trade_ledger' stock_menubar.py
rg -n 'allocate_position|core_target' position_allocation.py tests/test_position_allocation.py
rg -n 'reconcile_position|sale_estimate' daily_advice.py tests/test_daily_advice.py
```

按匹配位置读取局部实现，再查调用方；符号名比文档固定行号稳定。不要先输出全部 `stock_menubar.py`、所有报告或完整变更日志。仅查看说明时，不导入主程序启动 `StockMenuBar()`；检查语法或符号可以用静态解析，避免网络/UI副作用。

## 相关测试先行

盘中分仓与同日计划同步专项：`/usr/bin/python3 -B -m unittest tests.test_intraday_allocation_continuity tests.test_intraday_trade_policy tests.test_daily_advice tests.test_daily_advice_integration tests.test_intraday_trade_integration tests.test_all_intraday_action_surfaces test_intraday_tactics -q`。测试使用临时计划目录及模拟行情/通知，不启动应用；检查最终数量、净收益、风险升级、过期快照提交与分仓缺失的保守降级。

项目主要使用 `unittest`。以下是常见起点，不代表覆盖某功能的所有测试：

| 改动范围 | 验证命令 |
|---|---|
| 分仓计算、设置与数量同步 | `python3 -m unittest tests.test_position_allocation tests.test_position_allocation_ui tests.test_portfolio_update_menu tests.test_portfolio_mutation_sync -q` |
| 同日计划、提示盈亏、执行反馈 | `python3 -m unittest tests.test_daily_advice tests.test_daily_advice_integration tests.test_all_intraday_action_surfaces -q` |
| 成交记录与T+1 | `python3 -m unittest tests.test_trade_ledger tests.test_trade_ledger_menu tests.test_intraday_trade_policy tests.test_intraday_trade_integration -q` |
| 持仓报告与菜单 | `python3 -m unittest tests.test_portfolio_analysis tests.test_portfolio_priority_policy tests.test_portfolio_daily_report tests.test_daily_report_menu -q` |
| 加仓评估、逐股原因与组合暂停 | `python3 -m unittest tests.test_addition_diagnostics tests.test_portfolio_addition tests.test_portfolio_addition_report tests.test_portfolio_addition_integration -q` |
| 重点持仓、盘中补仓与ETF承接 | `python3 -m unittest tests.test_portfolio_focus tests.test_holding_permission_context tests.test_holding_opportunities tests.test_portfolio_opportunity_service tests.test_etf_support_monitor tests.test_daily_advice -q` |
| 分层回踩锚点与追高劝阻 | `python3 -m unittest tests.test_pullback_anchor_policy tests.test_holding_opportunities tests.test_technical_assessment_policy tests.test_analyze_history_integration -q` |
| 盘中大盘资金 × 个股资金建议 | `python3 -m unittest tests.test_market_flow_advice tests.test_flow_advice_gate tests.test_holding_flow_advice tests.test_capital_flow tests.test_capital_flow_integration -q` |
| 候选状态与可见列表 | `python3 -m unittest tests.test_candidate_state_policy tests.test_candidate_ranking_policy tests.test_observation_pool_v3 tests.test_selection_menu tests.test_observation_ui_integration -q` |
| 筹码分布与封板质量筹码维度 | `python3 -m unittest tests.test_chip_distribution tests.test_seal_quality_chip tests.test_limit_up_policy tests.test_candidate_ranking_policy tests.test_observation_pool_v3 -q` |
| 选股防追高、首板观察与独立刷新 | `/usr/bin/python3 -B -m unittest tests.test_selection_entry_timing tests.test_first_board_reclaim tests.test_selection_timing_integration -q` |
| 投递分类（推送/仅记录）、支撑有效性、今日信号、点火分级 | `/usr/bin/python3 -B -m unittest tests.test_alert_push_policy tests.test_support_validity tests.test_record_only_delivery tests.test_today_signal_rows tests.test_ignition_quality tests.test_intraday_notification tests.test_intraday_ignition -q` |
| 观察池买点提醒、尾盘失效复核与今日信号标注 | `python3 -m unittest tests.test_observation_alerts tests.test_observation_alert_integration tests.test_observation_pool tests.test_today_signal_rows tests.test_alert_push_policy tests.test_selection_menu -q` |
| 程序AI问答与文档检索 | `python3 -m unittest tests.test_ai_analysis -q` |
| 菜单层级、替代窗口和更新协调 | `python3 -m unittest tests.test_menu_bar_integration tests.test_menu_bar_fallback tests.test_menu_update_coordinator -q` |

扩大回归范围时分别运行：

```bash
python3 -m unittest discover -s tests -q
python3 -m unittest test_intraday_tactics -q
git diff --check
```

`discover -s tests` **不包含**根目录的 `test_intraday_tactics.py`。根目录 `test_notification.py` 是可发真实系统通知的手工脚本，不应不加区分地运行所有 `test*.py`。回测脚本可能联网、耗时或写报告，不代替单测。

其中 `backtest_retail_reversal.py` 与 `backtest_retail_reversal_sensitivity.py` 只读 `_backtest_bars_cache.json`，不联网、不改业务 gate；建议用 `--out /tmp/...` 避免往仓库写运行时结果。

## 已知诊断线索，而不是免检清单

- 2026-11-16 的一次完整回归中，`tests/test_observation_integration.py::ObservationIntegrationTests.test_screen_results_restore_limit_up_snapshot` 使用固定的2026-10-26快照，触发了当前时钟下的过期过滤；把测试时钟固定到快照当日后，该用例通过。遇到相同现象应重新验证原因，不跳过所有缓存测试，也不放宽生产保质期来迁就旧样例。
- 本机系统Python可能打印 `urllib3` / LibreSSL 兼容警告。警告与断言失败需分别记录，不因此宣称网络调用一定正常，也不顺手升级运行环境。
- 菜单模拟测试通过不代表真实界面布局、系统通知送达或应用重启已验证。交付时分别说明自动测试与实际运行的验证范围。
- 遇到持仓保存失败，检查相应入口的回滚与持久化结果；不要用真实持仓文件测试异常路径。

## 文档变更怎样验证

1. 检查 Markdown 相对链接是否存在，确认源码/测试路径和类/方法名仍可定位；运行时数据文件可能不存在，不为测试创建它们。
2. 核对主程序调用关系，而不只是确认关键词出现；举例应为合成数据，不写入个人账户资料或API密钥。
3. 区分入口地图、现行业务说明、历史归档；索引保留最少定位信息，详细规则不重复维护。
4. 执行 `git diff --check` 并审阅本次文档差异。只改导航通常不需要业务全量回归，不启动应用、不外调AI。
5. 如果改了程序内检索实现而非仅写文档，再运行 `tests.test_ai_analysis` 并补对应检索用例；不能把导航文档更新描述成检索算法已优化。

## 日常维护

新增功能时，在 `docs/README.md` 添加一行入口/模块/测试；持仓、通知、数据来源或存储职责改变时，更新 `docs/runtime-flows.md`；验证命令或环境变化更新本页。根目录 `AGENTS.md` 保持简短，只在通用工作约定变化时修改。历史证据按需链接，不复制到每个文档。
