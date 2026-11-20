# 基本面财务质量指标 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将现金流质量、杠杆、营运资本和合同负债证据纳入个股基本面分析报告。

**Architecture:** 在现有 `fundamentals.py` 的数据模型中保留多期资产负债表，使用年末财报和对应年度利润表计算跨期指标。风险规则继续汇总为 `RiskItem`，正向合同证据作为独立报告信号，避免把公告描述直接当成已实现利润。

**Tech Stack:** Python dataclasses、East Money F10 JSON、标准库 `unittest`。

**Spec:** 用户于 2026-11-16 确认的基本面财务指标设计。

## Global Constraints

- 保留工作区已有未提交改动，不重置、不清理、不提交。
- 未经用户请求不启动主程序、不触发真实通知、不做全市场联网扫描。
- 数据不足时返回缺失值，不用零值伪造风险或正向信号。
- 既有评分、行情有效性和交易约束保持兼容；新规则只扩展基本面风险与报告信息。
- 合同负债/预收款“较大”默认阈值为最近年度营收的 `20%`，集中为可调常量。

### Task 1: 财务数据模型与纯计算规则

**Files:**
- Modify: `fundamentals.py`
- Test: `tests/test_fundamentals.py`

**Interfaces:**
- `BalanceSheetSnapshot` 增加合同负债/预收款字段。
- `FundamentalPayload` 增加多期资产负债表输入，同时保留 `balance` 作为最新快照兼容入口。
- 新增纯函数计算年度现金净现比、营运资本增速/周转天数和合同负债信号。

- [x] **Step 1: Write failing tests**：覆盖连续两年净现比、负债率与负现金流组合、存货/营收增速、应收周转天数、合同负债阈值和缺失数据。
- [x] **Step 2: Run targeted tests**：使用 `python3 -m unittest tests.test_fundamentals.FinancialQualitySignalTests -v` 确认新测试先因接口或规则缺失失败。
- [x] **Step 3: Implement minimal data/model changes**：扩展 F10 字段、解析器和年度指标计算。
- [x] **Step 4: Run targeted tests**：确认新规则和既有基本面测试通过。

### Task 2: 风险扫描与报告接入

**Files:**
- Modify: `fundamentals.py`
- Test: `tests/test_fundamentals.py`

**Interfaces:**
- `FundamentalResult` 暴露新指标，供报告、健康分级和后续调用方使用。
- `_risk_scan` 生成中文风险/正向条目并保留数值口径。
- `FundamentalsReport.format` 展示营运资本风险、杠杆条件和收入可见性信号。

- [x] **Step 1: Write failing integration tests**：构造多年度 payload，断言风险级别、文案和报告章节。
- [x] **Step 2: Run targeted tests**：确认报告尚未包含新信号。
- [x] **Step 3: Implement minimal integration**：把新计算结果接入分析、风险清单和综合结论。
- [x] **Step 4: Run targeted tests**：确认端到端分析通过并检查旧断言兼容性。

### Task 3: 文档与验证

**Files:**
- Modify: `docs/README.md`
- Modify: `docs/strategies/入场结构与择时策略.md`（如该策略入口描述需要补充）
- Modify: `CHANGELOG.md`

- [x] **Step 1: 更新导航和规则说明**：登记 `fundamentals.py` 与测试入口，写清数据口径和缺失边界。
- [x] **Step 2: 运行相关测试**：使用 `python3 -m unittest tests.test_fundamentals tests.test_fundamental_health -v`。
- [x] **Step 3: 检查差异**：核对文档链接、代码差异和工作区状态；保留会话已有未提交改动。
