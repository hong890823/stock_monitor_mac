# 持仓加仓评估可见性 Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 在持仓复盘中逐股说明通过条件、策略阻碍、数据与资金问题，即使组合暂停也保留评估。

**Architecture:** 在现有 AdditionRecommendation 增加兼容的诊断字段；报告消费结构化诊断，编排层保留空候选和异常时的持仓快照。组合暂停只屏蔽可执行买入/试错数量，不屏蔽诊断。

**Tech Stack:** Python 3.9、dataclasses、pandas、unittest。

**Spec:** 本轮用户确认的可见性优化；导航见 docs/runtime-flows.md。

## 约束
- 不变更加仓、试错、排名或数量计算规则；不新增通知或自动交易。
- 不修改真实持仓和资金配置；未知现金不是零现金，配置值不是券商账户事实。
- 保留工作区既有改动，不提交，不重启应用；测试使用模拟数据。

## 步骤
- [x] 在 tests/test_addition_diagnostics.py 与既有报告/集成测试中覆盖分类、组合暂停、空候选、缺失评估，先运行确认失败。
- [x] 在 portfolio_addition.py 按实际检查生成结构化诊断，保留原交易输出。
- [x] 在 portfolio_daily_report.py 始终渲染逐股评估，暂停时不展示参考买入和试错数量。
- [x] 在 stock_menubar.py 修复 None 候选处理，传递暂停状态和完整持仓列表。
- [x] 运行针对性与回归测试，更新 docs/README.md、docs/runtime-flows.md、使用说明并检查差异。

## 验证记录

- 针对性回归208项通过；根目录盘中策略66项通过。新增用例均先确认失败再修复。
- 全量回归存在已知的 `test_screen_results_restore_limit_up_snapshot` 固定日期样例错误；单独将测试时钟固定在2026-10-26后通过，不修改生产数据保质期或该历史用例。
- 独立审查发现的“缺数据造成的低分误列为策略不通过”已按诊断层修复，原资格门槛保持不变。
- 静态语法、文档链接和差异空白检查通过；未重启应用，未验证真实菜单渲染或发送通知。
