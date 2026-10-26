# 统一技术评估与候选主线迁移 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在当前 Python 股票监控项目中迁移周/月五档趋势、纯技术 0–100 综合评分、风险封顶、技术快照、持仓最高优先级操作，以及候选池主线/核心角色/数据可信度综合分。

**Architecture:** 新增独立纯策略模块计算多周期趋势、技术评估、主线持续性、候选综合分和稳定 JSON 快照；现有分析、观察池、加仓候选和报告只消费结构化结果。保留旧正负信号分和候选池四项筛选分作为兼容字段，但不让它们冒充新的技术分或主线证据。

**Tech Stack:** Python 3.9、pandas、标准库 dataclasses/enum/json、unittest。测试片段展示 `unittest.TestCase` 的方法体；实现时放入对应 TestCase，并在同一测试文件定义所需 fixture。

**Spec:** `docs/superpowers/specs/2026-10-26-unified-technical-assessment-migration-design.md`

## Global Constraints

- 只修改当前工作树，不创建分支、不提交、不回滚已有改动。
- 所有文件修改使用 `apply_patch`。
- 保留当前未提交改动；不要覆盖与本计划无关的文件。
- 纯策略层不读取网络、UI、全局时间或持久化状态。
- 技术分只使用价格、趋势、量价和入场结构；PE/PB、基本面、资金流、主线、角色和情绪不进入技术 100 分。
- `technical_assessment.technical_score` 是纯技术 0–100；`candidate_composite_score` 是候选排序 0–100，权重固定为 35/35/20/10。
- 现有 `stock_analysis.result["score"]` 暂时保留为正负 `legacy_score`。
- 现有 `observation_pool.record["score"]` 继续表示 0–4 项筛选完整性。
- 风险门控优先于主线、核心角色和综合分；自动交易、通知和真实持仓行为不变。

---

### Task 1: 周 K/月 K 五档趋势

**Files:**
- Create: `multi_timeframe_trend.py`
- Test: `tests/test_multi_timeframe_trend.py`

**Interfaces:**
- Consumes: pandas DataFrame，列 `date/open/high/low/close/volume`，评估日期 `as_of`，可选 `trading_dates`。
- Produces: `PeriodTrend`、`MultiTimeframeTrendResult`、`evaluate(history, as_of, trading_dates=None)`、`classify(bars, period, lag)`。

- [ ] **Step 1: 写失败测试**

```python
from multi_timeframe_trend import PeriodTrend, classify

def bar(index, close):
    return {"date": f"2026-{index:02d}-01", "open": close, "high": close + 1,
            "low": close - 1, "close": close, "volume": 100}

def test_week_trend_returns_up():
    bars = [bar(i, 10 + i) for i in range(1, 31)]
    assert classify(bars, period=2, lag=2) == PeriodTrend.UP

def test_week_trend_returns_weak_below_average():
    bars = [bar(i, 20 - i / 2) for i in range(1, 31)]
    assert classify(bars, period=2, lag=2) == PeriodTrend.WEAK

def test_missing_sample_is_missing_not_weak():
    assert classify([bar(1, 10), bar(2, 9)], period=2, lag=2) == PeriodTrend.MISSING
```

- [ ] **Step 2: 运行测试确认按预期失败**

Run: `python3 -m unittest tests.test_multi_timeframe_trend -v`
Expected: FAIL/ImportError，原因是 `multi_timeframe_trend` 尚不存在。

- [ ] **Step 3: 实现最小策略**

`PeriodTrend` 使用 `UP/REPAIR/STABILIZING/WEAK/MISSING`。`classify` 顺序固定为：样本不足 `period + lag` 返回 `MISSING`；最近 `period` 根收盘均值为 `average`，往前 `lag` 个完整周期后的同期均值为 `prior`；最近周期收盘低于 `average` 返回 `WEAK`；`average > prior` 返回 `UP`；否则只有同时满足“此前周期曾低于同期均线、最近两个周期均收复各自历史均线、最近三个周期最低点不再后值低于前值”才返回 `STABILIZING`，否则返回 `REPAIR`。

`evaluate` 校验日期可解析、数值有限、价格大于 0、成交量非负、`high >= max(open, close)`、`low <= min(open, close)` 且日期不重复。周周期以周一为起点，月周期以每月 1 日为起点；只聚合已结束周期并过滤开头不完整周期。250 日、24 周、13 月不足时分别输出质量问题，对应趋势为 `MISSING`。

- [ ] **Step 4: 运行测试确认通过**

Run: `python3 -m unittest tests.test_multi_timeframe_trend -v`
Expected: PASS。

### Task 2: 五档边界、周期边界和数据校验

**Files:**
- Modify: `multi_timeframe_trend.py`
- Test: `tests/test_multi_timeframe_trend.py`

**Interfaces:**
- Consumes: Task 1 的 `classify/evaluate`。
- Produces: `MultiTimeframeTrendResult(week_trend, month_trend, issues, weekly_bars, monthly_bars)`。

- [ ] **Step 1: 添加失败测试**

```python
def test_stabilizing_requires_two_reclaims_and_no_new_low():
    # 构造先行弱势、连续两个周期收复均线、三个周期低点不递减的周期数据。
    assert classify(stabilizing_bars(), period=2, lag=2) == PeriodTrend.STABILIZING

def test_incomplete_current_period_does_not_change_trend():
    before = evaluate(history_through_friday(), as_of="2026-10-30")
    after = evaluate(history_with_incomplete_week(), as_of="2026-10-31")
    assert before.week_trend == after.week_trend

def test_invalid_duplicate_dates_raise_value_error():
    with self.assertRaises(ValueError):
        evaluate(history_with_duplicate_dates(), as_of="2026-10-30")
```

- [ ] **Step 2: 确认 RED**

Run: `python3 -m unittest tests.test_multi_timeframe_trend -v`
Expected: 新边界测试失败，原因是修复/企稳或校验未完整实现。

- [ ] **Step 3: 补全实现**

增加完整周期判定、开头周期裁剪、重复日期和 OHLCV 校验。`REPAIR` 不得被误算成 `STABILIZING`；`MISSING` 不得被映射为 `WEAK`。保留最近完整周期的原始 bars，供测试和快照原因使用。

- [ ] **Step 4: 确认 GREEN**

Run: `python3 -m unittest tests.test_multi_timeframe_trend -v`
Expected: PASS。

### Task 3: 纯技术 0–100 四维评分

**Files:**
- Create: `technical_assessment.py`
- Test: `tests/test_technical_assessment_policy.py`

**Interfaces:**
- Consumes: 当前结构化技术字典、`PeriodTrend`。
- Produces: `TechnicalAssessment`、`TechnicalAssessmentPolicy.evaluate(technical, weekly_trend, monthly_trend)`。

- [ ] **Step 1: 写失败测试**

```python
from multi_timeframe_trend import PeriodTrend
from technical_assessment import TechnicalAssessmentPolicy

def test_full_technical_input_scores_100():
    result = TechnicalAssessmentPolicy.evaluate(
        full_technical_input(), PeriodTrend.UP, PeriodTrend.UP
    )
    assert result.technical_score == 100
    assert result.trend_points == 35
    assert result.structure_points == 25
    assert result.momentum_points == 20
    assert result.risk_points == 20

def test_break_support_caps_score_and_returns_risk_first():
    result = TechnicalAssessmentPolicy.evaluate(
        full_technical_input(broken_support=True), PeriodTrend.UP, PeriodTrend.UP
    )
    assert result.technical_score <= 45
    assert result.level == "风险优先"

def test_overheat_caps_score_at_55():
    result = TechnicalAssessmentPolicy.evaluate(
        full_technical_input(rsi=85), PeriodTrend.UP, PeriodTrend.UP
    )
    assert result.technical_score <= 55
```

- [ ] **Step 2: 确认 RED**

Run: `python3 -m unittest tests.test_technical_assessment_policy -v`
Expected: ImportError，原因是策略模块不存在。

- [ ] **Step 3: 实现评分策略**

趋势 35 分：日 K `EXTENDED=15/UP=14/REBOUND=10/RANGE或BOX=6/其他=0`；周 K、月 K `UP=10/REPAIR=7/STABILIZING=5/WEAK或MISSING=0`。

结构 25 分：四个均线关系各 3、站上支撑 4、区间位置 3/1/0、入场结构存在/确认/量能确认各 2，原始分封顶 25。

动量 20 分：MACD `hist>0`、`DIF>DEA`、`hist>previous_hist` 各 2；RSI `45–70=3`、`35–78=1`；KDJ `K>D=2`、`20<=J<=95=2`；ADX `>=20` 且 `+DI>-DI=5`，正方向但 ADX 不足为 3；OBV 正变化 1，底背离或同步再加 1；原始分封顶 20。

风险 20 分从满分扣：趋势弱 10、破位 20、高位优先 7、高位待定/派发/不确定 4、顶背离 4、ATR% `>8` 扣 3 或 `>5` 扣 1、RSI `>78` 扣 3、MACD 负柱且 DIF<DEA 扣 3、涨幅 `>=5%` 且量比 `>=1.8` 且接近压力扣 3，限制 0–20。

先求四维和；破位/明确转弱封顶 45 并设 `风险优先`，过热/高位风险封顶 55。其余档位为 `强势可参与 >=80`、`较强待确认 >=65`、`中性观察 >=45`、`偏弱谨慎`。

- [ ] **Step 4: 确认 GREEN**

Run: `python3 -m unittest tests.test_technical_assessment_policy -v`
Expected: PASS。

### Task 4: 唯一建议、风险和允许加仓

**Files:**
- Modify: `technical_assessment.py`
- Test: `tests/test_technical_assessment_policy.py`

**Interfaces:**
- Consumes: Task 3 的评分结果。
- Produces: `primary_advice`、`advice_reason`、`trend_weak`、`allows_add_position`。

- [ ] **Step 1: 写失败测试**

```python
def test_advice_priority_prefers_break_support_over_strong_score():
    result = TechnicalAssessmentPolicy.evaluate(
        full_technical_input(broken_support=True), PeriodTrend.UP, PeriodTrend.UP
    )
    assert result.primary_advice.startswith("减仓或退出")

def test_allows_add_requires_70_and_no_trend_weak():
    allowed = TechnicalAssessmentPolicy.evaluate(
        full_technical_input(), PeriodTrend.UP, PeriodTrend.UP
    )
    blocked = TechnicalAssessmentPolicy.evaluate(
        full_technical_input(trend_weak=True), PeriodTrend.UP, PeriodTrend.UP
    )
    assert allowed.allows_add_position
    assert not blocked.allows_add_position

def test_missing_ma_values_are_reported_as_missing():
    result = TechnicalAssessmentPolicy.evaluate(
        technical_without_ma(), PeriodTrend.MISSING, PeriodTrend.MISSING
    )
    assert "暂缺" in result.primary_advice
```

- [ ] **Step 2: 确认 RED**

Run: `python3 -m unittest tests.test_technical_assessment_policy -v`
Expected: 新建议字段测试失败。

- [ ] **Step 3: 实现固定优先级**

依次判断：跌破支撑、趋势转弱、高位/过热、区间震荡、总分 `>=70` 且允许加仓、其他。参与分支再按结构全部确认、结构未确认、接近压力、接近支撑、其他生成唯一文案。MA20/MA60 缺失必须写“暂缺”。`allows_add_position` 要求总分至少 70、不是风险优先、不是趋势弱；调用方再与 `entry_setup.trend_weak` 做 AND。

- [ ] **Step 4: 确认 GREEN**

Run: `python3 -m unittest tests.test_technical_assessment_policy -v`
Expected: PASS。

### Task 5: 技术快照 JSON 与原子持久化

**Files:**
- Create: `technical_trend_snapshot.py`
- Test: `tests/test_technical_trend_snapshot.py`

**Interfaces:**
- Consumes: `TechnicalAssessment`、代码、名称、基准日。
- Produces: `TechnicalTrendSnapshot`、`TechnicalTrendSnapshotJson.encode/decode`、`TechnicalTrendSnapshotStore.save/load`。

- [ ] **Step 1: 写失败测试**

```python
def test_snapshot_json_is_sorted_and_round_trips():
    snapshots = [snapshot("sh000002"), snapshot("sh000001")]
    raw = TechnicalTrendSnapshotJson.encode(snapshots)
    assert raw.index("sh000001") < raw.index("sh000002")
    assert TechnicalTrendSnapshotJson.decode(raw) == sorted(snapshots, key=lambda x: x.code)

def test_unknown_trend_falls_back_to_missing():
    result = TechnicalTrendSnapshotJson.decode([{"code":"x","weekly_trend":"UNKNOWN"}])
    assert result[0].weekly_trend == PeriodTrend.MISSING

def test_store_uses_temp_file_and_replace(self):
    with tempfile.TemporaryDirectory() as directory:
        store = TechnicalTrendSnapshotStore(Path(directory) / "_technical_trend_snapshot.json")
        store.save([snapshot("sh000001")])
        self.assertEqual(store.load()[0].code, "sh000001")
```

- [ ] **Step 2: 确认 RED**

Run: `python3 -m unittest tests.test_technical_trend_snapshot -v`
Expected: ImportError，原因是快照模块不存在。

- [ ] **Step 3: 实现快照层**

核心 snake_case 字段固定为 `code/name/as_of/technical_score/trend_points/structure_points/momentum_points/risk_points/weekly_trend/monthly_trend/trend_weak/allows_add_position/primary_advice/advice_reason`。旧缓存缺建议/依据时使用规格中的固定文案；忽略 `addPositionGuidance`。`Store.save` 使用同目录临时文件和 `os.replace`，`load` 失败返回空列表并保留异常信息。

- [ ] **Step 4: 确认 GREEN**

Run: `python3 -m unittest tests.test_technical_trend_snapshot -v`
Expected: PASS。

### Task 6: 分析结果与摘要兼容迁移

**Files:**
- Modify: `stock_analysis.py`
- Modify: `technical_summary.py`
- Test: `tests/test_technical_assessment_integration.py`

**Interfaces:**
- Consumes: `MultiTimeframeTrend.evaluate`、`TechnicalAssessmentPolicy.evaluate`、快照模型。
- Produces: `result["legacy_score"]`、`result["score"]`、`result["technical_assessment"]`、`result["technical_trend_snapshot"]`，以及新版 `TechnicalSummary` 文本。

- [ ] **Step 1: 写集成失败测试**

```python
def test_analyze_history_keeps_legacy_score_and_adds_assessment():
    result = analyze_history(history_400(), "sh600000", "示例")
    assert result["score"] == result["legacy_score"]
    assert result["technical_assessment"]["technical_score"] in range(101)
    assert result["technical_trend_snapshot"]["weekly_trend"] in {item.value for item in PeriodTrend}

def test_summary_prefers_unified_score_and_keeps_transition_line():
    text = format_summary(TechnicalSummary.from_result(assessed_result()))
    assert "技术 82/100" in text
    assert "趋势 30/35" in text
    assert "旧信号分" in text

def test_missing_assessment_degrades_without_exception():
    text = format_summary(TechnicalSummary.from_result(legacy_only_result()))
    assert "统一技术评估待重算" in text
```

- [ ] **Step 2: 确认 RED**

Run: `python3 -m unittest tests.test_technical_assessment_integration -v`
Expected: FAIL，原因是新字段和新摘要尚不存在。

- [ ] **Step 3: 接入分析层**

在 `analyze_history` 中保留现有 `score` 计算并复制为 `legacy_score`；使用同一日线、指标、入场结构、高位结构和完整周/月趋势生成 `technical_assessment` 与 `technical_trend_snapshot`。异常不得让原技术报告失败；只新增 `technical_assessment_error` 安全字段。

`TechnicalSummary.from_result` 有新评估时把 `score_label` 改为综合档位，`format_summary` 输出 `技术 xx/100｜周K…｜月K…`、四维分数、唯一建议和旧信号分过渡行；无新评估时输出旧摘要并注明待重算。

- [ ] **Step 4: 确认 GREEN**

Run: `python3 -m unittest tests.test_technical_assessment_integration tests.test_box_trend -v`
Expected: PASS。

### Task 7: 主线持续性与板块历史

**Files:**
- Create: `mainline_strength.py`
- Create: `sector_strength_history.py`
- Test: `tests/test_mainline_strength.py`

**Interfaces:**
- Consumes: 板块类型、名称/代码、日期、涨幅、涨跌排名百分位、成交额排名百分位、主力净占比。
- Produces: `SectorStrengthPoint`、`SectorStrengthDay`、`MainlineEvidence`、`MainlineStrengthPolicy`、`SectorStrengthHistoryJson`。

- [ ] **Step 1: 写失败测试**

```python
def test_three_of_five_with_latest_strong_is_mainline():
    evidence = MainlineStrengthPolicy.assess(five_day_history(strong=[0, 2, 4]), current=strong_point())
    assert evidence.is_mainline
    assert evidence.strong_days == 3

def test_single_day_strong_is_not_mainline():
    evidence = MainlineStrengthPolicy.assess([today(strong_point())], strong_point())
    assert not evidence.is_mainline

def test_first_normal_divergence_is_retained():
    evidence = MainlineStrengthPolicy.assess(mainline_history(), mild_weak_point())
    assert evidence.is_mainline and evidence.strong_watch

def test_second_weak_day_or_severe_break_exits():
    assert not MainlineStrengthPolicy.assess(first_weak_history(), second_weak_point()).is_mainline
    assert not MainlineStrengthPolicy.assess(mainline_history(), severe_break_point()).is_mainline
```

- [ ] **Step 2: 确认 RED**

Run: `python3 -m unittest tests.test_mainline_strength -v`
Expected: ImportError，原因是主线模块不存在。

- [ ] **Step 3: 实现主线策略**

强势日要求涨幅 `>=1%`、涨跌排名 `<=25%`，且成交额排名 `<=25%` 或主力净占比 `>0`。保留最近 10 个交易日，评估最近 5 条；至少 3/5 强势且最新强势形成主线。首个非强势但非破位日只保留一次；破位条件为涨幅 `<=-2%`、排名 `>=75%` 或主力净占比 `<=-3%`。

历史按交易日覆盖同日快照并稳定排序。板块名称归一化忽略空白、括号、连接符及“概念/板块/行业/相关/产业链”等后缀，支持包含匹配。JSON 未知类型回退 `INDUSTRY`，非有限数值不写入。

- [ ] **Step 4: 确认 GREEN**

Run: `python3 -m unittest tests.test_mainline_strength -v`
Expected: PASS。

### Task 8: 候选综合分 35/35/20/10

**Files:**
- Create: `candidate_ranking_policy.py`
- Test: `tests/test_candidate_ranking_policy.py`

**Interfaces:**
- Consumes: 统一技术分、主线证据、板块/个股涨跌和排名、主力净占比、连板、封板质量/覆盖率。
- Produces: `CandidateScoreBreakdown`、`CandidateRankingPolicy.score`、`rank`。

- [ ] **Step 1: 写失败测试**

```python
def test_full_mainline_candidate_scores_100():
    result = CandidateRankingPolicy.score(
        technical_score=100, mainline=active_mainline(),
        sector_change_pct=2, sector_change_rank_pct=.1,
        sector_turnover_rank_pct=.1, sector_main_net_ratio_pct=1,
        stock_change_pct=2, stock_turnover_rank_pct=.05,
        limit_streak=2, seal_quality_score=80, seal_quality_coverage_pct=90,
    )
    assert result.breakdown == CandidateScoreBreakdown(35, 35, 20, 10, 100)

def test_single_day_strong_has_no_core_role():
    result = CandidateRankingPolicy.score(technical_score=100, mainline=single_day(), **strong_role_inputs())
    assert result.breakdown.sector_points == 18
    assert result.breakdown.role_points == 0

def test_normal_mainline_divergence_keeps_roles_but_scores_25_sector():
    result = CandidateRankingPolicy.score(technical_score=100, mainline=diverging(), **strong_role_inputs())
    assert result.breakdown.sector_points == 25
    assert result.breakdown.role_points == 20
```

- [ ] **Step 2: 确认 RED**

Run: `python3 -m unittest tests.test_candidate_ranking_policy -v`
Expected: ImportError，原因是候选评分模块不存在。

- [ ] **Step 3: 实现候选综合分**

技术点 `round(technical_score*35/100)`；持续主线板块 35、首次温和分歧 25、单日强势 18、其他 0。容量中军要求保留主线、个股涨幅不低于板块且个股成交额排名前 10%；情绪核心要求保留主线、至少 1 连板、封板质量 `>=70` 且覆盖率可靠。角色各 10。

可信度五组每组 2 分：板块涨跌/排名、板块资金/成交额、个股涨跌/成交额、连板或可靠封板质量、至少 3 日主线历史。排序按总分、角色分、板块分、输入顺序稳定降序；风险门控由调用方在排序前处理。

- [ ] **Step 4: 确认 GREEN**

Run: `python3 -m unittest tests.test_candidate_ranking_policy -v`
Expected: PASS。

### Task 9: 观察候选池接入主线和风险门控

**Files:**
- Modify: `observation_pool.py`
- Modify: `observation_ui.py`
- Test: `tests/test_observation_mainline_integration.py`

**Interfaces:**
- Consumes: `MainlineStrengthPolicy`、`CandidateRankingPolicy`、`TechnicalAssessment`。
- Produces: 记录/日快照中的 `technical_assessment`、`mainline_evidence`、`candidate_score_breakdown`、`candidate_composite_score`。

- [ ] **Step 1: 写失败测试**

```python
def test_four_of_four_cannot_override_risk_priority():
    record = review_candidate(full_screen_score=4, technical_level="风险优先")
    assert record["status"] == "observing"
    assert not record["can_enter"]
    assert "风险优先" in record["reason"]

def test_single_day_strong_does_not_promote_mainline_role():
    record = review_candidate(mainline=single_day_mainline())
    assert record["candidate_score_breakdown"]["role_points"] == 0

def test_missing_trend_stays_observing_and_score_four_stays_four():
    record = review_candidate(weekly_trend="MISSING", monthly_trend="MISSING")
    assert record["status"] == "observing"
    assert record["score"] == 4
    assert "数据不足" in record["reason"]
```

- [ ] **Step 2: 确认 RED**

Run: `python3 -m unittest tests.test_observation_mainline_integration -v`
Expected: FAIL，原因是候选记录尚无主线综合分且风险门控不足。

- [ ] **Step 3: 接入观察池**

`ObservationPool._assess` 增加结构化板块/角色证据参数，不自行联网。保存新字段到日快照和记录顶层；`score` 仍为四项筛选分。`风险优先`、`trend_weak`、周/月 `WEAK` 阻断 `ready/BUY_CANDIDATE`；`MISSING` 保持观察；`STABILIZING` 只做企稳观察；`REPAIR` 仍需原入场结构和确认轮次。

`observation_ui` 在状态/风险分组内按 `candidate_composite_score` 稳定降序，显示 `技术 xx/100`、`候选 xx/100｜技术35/主线35/角色20/可信10`、主线最近 5 日 `x/5` 和主线标签。旧记录无字段时显示“统一评估待重算”，不删除、不重置。

- [ ] **Step 4: 确认 GREEN**

Run: `python3 -m unittest tests.test_observation_mainline_integration tests.test_observation_pool tests.test_observation_trend_gate tests.test_observation_pool_v3 -v`
Expected: PASS。

### Task 10: 持仓加仓采用统一技术分

**Files:**
- Modify: `portfolio_addition.py`
- Modify: `portfolio_daily_report.py`
- Test: `tests/test_portfolio_addition_unified_score.py`

**Interfaces:**
- Consumes: `technical_assessment`、现有基本面/资金/仓位/止损输入。
- Produces: `AdditionRecommendation.technical_score`、`legacy_technical_score`。

- [ ] **Step 1: 写失败测试**

```python
def test_recommendation_uses_technical_assessment_score():
    recommendation = assess_holding(input_with_assessment(82), NOW)
    assert recommendation.technical_score == 82
    assert recommendation.legacy_technical_score == transformed_old_score()

def test_missing_assessment_cannot_recommend():
    recommendation = assess_holding(input_without_assessment(), NOW)
    assert not recommendation.selected
    assert any("统一技术评估待重算" in item for item in recommendation.reasons)

def test_risk_priority_has_no_shares_even_if_mainline_is_strong():
    recommendation = assess_holding(input_with_assessment(45, level="风险优先"), NOW)
    assert recommendation.shares == 0
```

- [ ] **Step 2: 确认 RED**

Run: `python3 -m unittest tests.test_portfolio_addition_unified_score -v`
Expected: FAIL，原因是现有 `technical_score` 仍使用旧转换分。

- [ ] **Step 3: 切换排序口径**

`technical_score` 直接使用统一技术评估；旧转换分写入 `legacy_technical_score` 仅供兼容。综合分继续为技术 60% + 基本面 40%，但技术分不得包含主线或 PE/PB。新评估缺失、风险优先、趋势弱或不允许加仓时不得产生数量。资金、仓位、止损、整手、高位和基本面门槛保持不变。

- [ ] **Step 4: 确认 GREEN**

Run: `python3 -m unittest tests.test_portfolio_addition_unified_score tests.test_portfolio_addition tests.test_portfolio_addition_report -v`
Expected: PASS。

### Task 11: 持仓最高优先级操作

**Files:**
- Modify: `portfolio_analysis.py`
- Modify: `portfolio_daily_report.py`
- Test: `tests/test_highest_priority_action.py`

**Interfaces:**
- Consumes: 持仓分析结果列表。
- Produces: `highest_priority_action(results) -> Optional[str]`、overview 字段 `highest_priority_action`。

- [ ] **Step 1: 写失败测试**

```python
def test_only_positive_finite_holding_is_selected():
    assert highest_priority_action([
        result(name="甲", quantity=0, signal="买入观察"),
        result(name="乙", quantity=100, signal="持有/止盈观察"),
    ]) == "最高优先级操作：乙｜持有/止盈观察"

def test_risk_action_wins_and_same_priority_uses_name_order():
    text = highest_priority_action([
        result(name="乙", quantity=1, signal="减仓风险"),
        result(name="甲", quantity=1, signal="减仓风险"),
    ])
    assert text == "最高优先级操作：甲｜减仓风险"
```

- [ ] **Step 2: 确认 RED**

Run: `python3 -m unittest tests.test_highest_priority_action -v`
Expected: ImportError，原因是函数不存在。

- [ ] **Step 3: 实现纯提取**

只考虑数量为有限正数的记录。优先级固定为减仓风险、退出/减仓/高位减仓阶段、趋势转弱、持有/止盈、买入确认/买入观察或 `entry_setup.can_buy`、其他；同级按股票名排序，只返回一条。写入 overview 后由报告展示在今日要点和复盘开头，展示层不重排。

- [ ] **Step 4: 确认 GREEN**

Run: `python3 -m unittest tests.test_highest_priority_action tests.test_portfolio_daily_report tests.test_daily_report_menu -v`
Expected: PASS。

### Task 12: 回归验证与差异审计

**Files:**
- Test: 全部相关测试

- [ ] **Step 1: 运行新模块选择性测试**

Run: `python3 -m unittest tests.test_multi_timeframe_trend tests.test_technical_assessment_policy tests.test_technical_trend_snapshot tests.test_technical_assessment_integration tests.test_mainline_strength tests.test_candidate_ranking_policy tests.test_observation_mainline_integration tests.test_portfolio_addition_unified_score tests.test_highest_priority_action -v`
Expected: 全部 PASS。

- [ ] **Step 2: 运行现有相关回归**

Run: `python3 -m unittest tests.test_trend_assessment tests.test_box_trend tests.test_observation_pool tests.test_observation_trend_gate tests.test_observation_pool_v3 tests.test_portfolio_addition tests.test_portfolio_analysis tests.test_portfolio_daily_report tests.test_daily_report_menu -v`
Expected: 全部 PASS。

- [ ] **Step 3: 运行完整测试**

Run: `python3 -m unittest discover -s tests -v`
Expected: 全部 PASS；若出现与本次无关的既有失败，保留原样并明确列出，不扩大修改范围。

- [ ] **Step 4: 检查差异**

Run: `git diff --check && git status --short`
Expected: 无空白错误；状态中只有本计划文件、规格文件、新模块、相关测试和相关集成文件，不覆盖用户现有未提交改动。

## Self-Review

- 规格中的周/月五档、四维技术分、风险封顶、唯一建议、快照、候选主线、候选综合分、加仓统一技术分和最高优先级操作均有独立任务。
- `technical_score` 与 `candidate_composite_score` 的类型和语义在所有任务中保持一致。
- `observation_pool.score` 和 `stock_analysis.result["score"]` 的旧语义保持不变。
- 所有新纯策略模块都有先失败后通过的测试任务。
- 用户来源计划要求“不创建分支、不提交”，本计划已覆盖通用计划模板中的提交步骤。
