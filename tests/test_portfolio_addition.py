from datetime import datetime
import math
import unittest

import pandas as pd

from entry_structure import INVALID_BREAK_PCT
from portfolio_addition import (
    LOSS_QUARTER_SENTINEL,
    AdditionRecommendation,
    Bar,
    FundamentalSnapshot,
    HoldingAssessmentInput,
    assess_holding,
    calculate_ma250,
    fundamental_blockers,
    resample_ohlcv,
    rank_addition_candidates,
    score_period,
    score_technical,
    score_fundamental,
    select_addition_candidate,
    snapshot_from_result,
    suggest_add_quantity,
    trusted_stop_price,
    weekly_stop_from_bars,
)


def daily_frame():
    rows = []
    for day in range(30):
        date = pd.Timestamp("2026-01-05") + pd.Timedelta(days=day)
        rows.append({
            "date": date.strftime("%Y-%m-%d"),
            "open": 10 + day * 0.1,
            "high": 11 + day * 0.1,
            "low": 9 + day * 0.1,
            "close": 10.5 + day * 0.1,
            "volume": 1000 + day,
        })
    return pd.DataFrame(rows)


class PeriodResamplingTests(unittest.TestCase):
    def test_weekly_resampling_marks_current_week_incomplete(self):
        result = resample_ohlcv(daily_frame(), "W", datetime(2026, 1, 20, 15))
        self.assertEqual(result.frequency, "W")
        self.assertLess(result.completed[-1].date, "2026-01-20")
        self.assertIsNotNone(result.current)
        self.assertFalse(result.current.completed)

    def test_ma250_requires_enough_valid_closes(self):
        self.assertIsNone(calculate_ma250(daily_frame()))


def uptrend_bars(count=80):
    rows = []
    for index in range(count):
        date = pd.Timestamp("2020-01-01") + pd.Timedelta(days=index)
        close = 10 + index * 0.2
        rows.append(Bar(
            str(date.date()), close - 0.2, close + 0.4, close - 0.5,
            close, 1000 + index * 10,
        ))
    return tuple(rows)


class TimeframeScoringTests(unittest.TestCase):
    def test_three_completed_year_bars_can_be_scored(self):
        self.assertGreaterEqual(
            score_period(uptrend_bars(3), 10.4, 9.0),
            0,
        )

    def test_strong_period_scores_high(self):
        bars = uptrend_bars()
        self.assertGreaterEqual(
            score_period(bars, bars[-1].close, bars[-1].close - 5),
            80,
        )

    def test_technical_score_uses_approved_period_weights(self):
        technical = {"score": 5, "entry_can_buy": True, "trend_weak": False}
        self.assertEqual(
            score_technical(technical, 100.0, 100.0, 100.0),
            100.0,
        )

    def test_ma250_participates_in_period_score(self):
        bars = uptrend_bars()
        self.assertGreater(
            score_period(bars, bars[-1].close, bars[-1].close - 5),
            score_period(bars, bars[-1].close, bars[-1].close + 5),
        )


class FundamentalScoringTests(unittest.TestCase):
    def test_alert_fundamental_blocks_addition(self):
        snapshot = FundamentalSnapshot(
            analyzed_at="2026-10-15", score=90, health_level="ALERT",
            revenue_yoy=10, profit_yoy=12, deduct_ratio=0.9, gross_margin=30,
            net_margin=15, ocf_to_profit=1.0, roe=12, current_pe=15,
            current_pb=2, pe_percentile=30, pb_percentile=30,
            fair_low=8, fair_high=12, risks=("立案调查",),
        )
        self.assertTrue(fundamental_blockers(snapshot, 10.0))

    def test_sound_fundamental_scores_high(self):
        snapshot = FundamentalSnapshot(
            analyzed_at="2026-10-15", score=90, health_level="SOUND",
            revenue_yoy=15, profit_yoy=20, deduct_ratio=0.95, gross_margin=35,
            net_margin=18, ocf_to_profit=1.1, roe=15, current_pe=15,
            current_pb=2, pe_percentile=25, pb_percentile=25,
            fair_low=8, fair_high=12,
        )
        self.assertGreaterEqual(score_fundamental(snapshot, 10.0), 85)
        self.assertEqual(fundamental_blockers(snapshot, 10.0), ())

    def test_two_quarter_double_decline_blocks_addition(self):
        snapshot = FundamentalSnapshot(
            analyzed_at="2026-10-15", score=70, health_level="NEUTRAL",
            revenue_yoy=-22, profit_yoy=-25, deduct_ratio=0.8,
            gross_margin=25, net_margin=10, ocf_to_profit=0.8, roe=8,
            current_pe=15, current_pb=2, pe_percentile=40, pb_percentile=40,
            fair_low=8, fair_high=12,
            quarter_trends=((-25, -30), (-22, -25)),
        )
        self.assertTrue(any(
            "最近两季" in reason
            for reason in fundamental_blockers(snapshot, 10.0)
        ))


class SizingAndRankingTests(unittest.TestCase):
    def test_quantity_is_limited_by_risk_budget_and_rounded_down(self):
        shares = suggest_add_quantity(
            price=10.0, stop_price=9.5, total_capital=100000,
            available_capital=50000, current_value=10000,
            max_position_pct=20,
        )
        self.assertEqual(shares, 1000)

    def test_available_capital_zero_blocks_quantity_none_keeps_uncapped(self):
        """可用资金双义修复（2026-10）：None=未填（未知不封顶）；0=真实无现金。"""
        common = dict(
            price=10.0, stop_price=9.5, total_capital=100000,
            current_value=10000, max_position_pct=20,
        )
        self.assertEqual(suggest_add_quantity(available_capital=None, **common), 1000)
        self.assertEqual(suggest_add_quantity(available_capital=0, **common), 0)

    def test_all_candidates_below_threshold_returns_none(self):
        candidates = (
            AdditionRecommendation(
                code="sh600001", name="甲", selected=False,
                composite_score=69, technical_score=70, fundamental_score=68,
                yearly_score=75, monthly_score=72, weekly_score=70,
                shares=0, amount=0, stop_price=9, position_pct_before=10,
                position_pct_after=10, reasons=("综合分不足",), missing=(),
            ),
        )
        self.assertIsNone(rank_addition_candidates(candidates))


class CandidateSelectionTests(unittest.TestCase):
    def _history(self):
        return pd.DataFrame([{
            "date": (datetime(2025, 1, 1) + pd.Timedelta(days=index)).strftime("%Y-%m-%d"),
            "open": 10, "high": 11, "low": 9,
            "close": 10 + index * 0.05, "volume": 1000,
        } for index in range(1250)])

    def _fundamental(self):
        return FundamentalSnapshot(
            analyzed_at="2026-10-15", score=90, health_level="SOUND",
            revenue_yoy=15, profit_yoy=20, deduct_ratio=0.95,
            gross_margin=35, net_margin=18, ocf_to_profit=1.1, roe=15,
            current_pe=15, current_pb=2, pe_percentile=25,
            pb_percentile=25, fair_low=8, fair_high=12,
        )

    def test_major_down_recommendation_has_zero_new_capital(self):
        item = HoldingAssessmentInput(
            code="sh600001", name="甲", quantity=1000, cost=10, price=15,
            total_capital=100000, available_capital=50000, max_position_pct=20,
            daily_history=self._history(),
            technical={
                "score": 6,
                "entry_can_buy": True,
                "trend_weak": False,
                "entry_stop_price": 14.0,
                "trend_assessment": {"major_trend": "大趋势向下"},
            },
            fundamental=self._fundamental(),
        )

        result = assess_holding(item, datetime(2026, 10, 15, 15))

        self.assertFalse(result.selected)
        self.assertEqual(result.shares, 0)
        self.assertEqual(result.amount, 0)
        self.assertTrue(any("大趋势向下" in reason for reason in result.reasons))

    def test_bottoming_probe_is_capped_at_quarter_initial_position(self):
        item = HoldingAssessmentInput(
            code="sh600001", name="甲", quantity=0, cost=0, price=10,
            total_capital=100000, available_capital=50000, max_position_pct=20,
            daily_history=self._history(),
            technical={
                "score": 6,
                "entry_can_buy": True,
                "trend_weak": False,
                "entry_stop_price": 9.5,
                "technical_assessment": {
                    "technical_score": 80,
                    "level": "较强待确认",
                    "allows_add_position": True,
                },
                "trend_assessment": {"major_trend": "筑底阶段"},
                "high_position": {"state": "非高位"},
                "trade_permissions": {
                    "allow_probe": True,
                    "probe_cap_amount": 1250.0,
                },
            },
            fundamental=self._fundamental(),
            initial_entry_pct=5.0,
        )

        result = assess_holding(item, datetime(2026, 10, 15, 15))

        self.assertFalse(result.selected)
        self.assertEqual(result.shares, 100)
        self.assertEqual(result.amount, 1000.0)
        self.assertLessEqual(result.amount, 100000 * 0.05 * 0.25)
        # 筑底轻仓试错（2026-10 死路径修复）：probe 字段单独透出，
        # selected 保持 False，不进正常加仓排名。
        self.assertTrue(result.probe)
        self.assertEqual(result.probe_cap_amount, 1250.0)
        self.assertIsNone(rank_addition_candidates([result]))

    def test_bottoming_probe_with_zero_available_capital_is_not_scheduled(self):
        item = HoldingAssessmentInput(
            code="sh600001", name="甲", quantity=0, cost=0, price=10,
            total_capital=100000, available_capital=0, max_position_pct=20,
            daily_history=self._history(),
            technical={
                "score": 6,
                "entry_can_buy": True,
                "trend_weak": False,
                "entry_stop_price": 9.5,
                "technical_assessment": {
                    "technical_score": 80,
                    "level": "较强待确认",
                    "allows_add_position": True,
                },
                "trend_assessment": {"major_trend": "筑底阶段"},
                "high_position": {"state": "非高位"},
                "trade_permissions": {
                    "allow_probe": True,
                    "probe_cap_amount": 1250.0,
                },
            },
            fundamental=self._fundamental(),
            initial_entry_pct=5.0,
        )

        result = assess_holding(item, datetime(2026, 10, 15, 15))

        # 可用资金显式为 0 = 真实无现金：轻仓试错也不安排。
        self.assertFalse(result.selected)
        self.assertFalse(result.probe)
        self.assertEqual(result.shares, 0)

    def test_bottoming_probe_with_missing_available_capital_is_uncapped_by_cash(self):
        item = HoldingAssessmentInput(
            code="sh600001", name="甲", quantity=0, cost=0, price=10,
            total_capital=100000, available_capital=None, max_position_pct=20,
            daily_history=self._history(),
            technical={
                "score": 6,
                "entry_can_buy": True,
                "trend_weak": False,
                "entry_stop_price": 9.5,
                "technical_assessment": {
                    "technical_score": 80,
                    "level": "较强待确认",
                    "allows_add_position": True,
                },
                "trend_assessment": {"major_trend": "筑底阶段"},
                "high_position": {"state": "非高位"},
                "trade_permissions": {
                    "allow_probe": True,
                    "probe_cap_amount": 1250.0,
                },
            },
            fundamental=self._fundamental(),
            initial_entry_pct=5.0,
        )

        result = assess_holding(item, datetime(2026, 10, 15, 15))

        # 可用资金未填（None）= 未知：试错数量只受 25% 上限约束，不被现金卡死。
        self.assertTrue(result.probe)
        self.assertEqual(result.shares, 100)

    def test_high_risk_or_second_wave_candidate_gets_no_new_capital(self):
        for high_state in ("高位派发风险", "二波候选"):
            with self.subTest(high_state=high_state):
                item = HoldingAssessmentInput(
                    code="sh600001", name="甲", quantity=1000, cost=10, price=15,
                    total_capital=100000, available_capital=50000, max_position_pct=20,
                    daily_history=self._history(),
                    technical={
                        "score": 6,
                        "entry_can_buy": True,
                        "trend_weak": False,
                        "entry_stop_price": 14.0,
                        "trend_assessment": {"major_trend": "大趋势向上"},
                        "high_position": {"state": high_state},
                        "trade_permissions": {"allow_add": False},
                    },
                    fundamental=self._fundamental(),
                )

                result = assess_holding(item, datetime(2026, 10, 15, 15))

                self.assertFalse(result.selected)
                self.assertEqual(result.shares, 0)
                self.assertEqual(result.amount, 0)
                self.assertTrue(any(
                    high_state in reason or "高位结构" in reason
                    for reason in result.reasons
                ))

    def test_no_fundamental_snapshot_is_not_recommended(self):
        source = pd.DataFrame([{
            "date": (datetime(2025, 1, 1) + pd.Timedelta(days=index)).strftime("%Y-%m-%d"),
            "open": 10, "high": 11, "low": 9,
            "close": 10 + index * 0.05, "volume": 1000,
        } for index in range(1250)])
        item = HoldingAssessmentInput(
            "sh600001", "甲", 1000, 10, 15, 100000, 50000, 20,
            source, {"score": 6, "entry_can_buy": True, "trend_weak": False},
            None,
        )
        self.assertIsNone(
            select_addition_candidate([item], datetime(2026, 10, 15, 15))
        )

    def test_selects_one_eligible_holding(self):
        rows = []
        trading_days = pd.bdate_range("2020-01-01", "2026-10-15")
        base_end = len(trading_days) - 60
        for index, date in enumerate(trading_days):
            if index < base_end:
                close = 10 + index * 0.012
            else:
                offset = index - base_end
                close = 28.2 - min(offset, 30) * 0.04 + max(0, offset - 30) * 0.02
            rows.append({
                "date": date.strftime("%Y-%m-%d"),
                "open": close - 0.05,
                "high": close + 0.20,
                "low": close - 0.20,
                "close": close,
                "volume": 1000 + index % 80,
            })
        snapshot = FundamentalSnapshot(
            analyzed_at="2026-10-15", score=90, health_level="SOUND",
            revenue_yoy=15, profit_yoy=20, deduct_ratio=0.95,
            gross_margin=35, net_margin=18, ocf_to_profit=1.1, roe=15,
            current_pe=15, current_pb=2, pe_percentile=25,
            pb_percentile=25, fair_low=20, fair_high=35,
            quarter_trends=((10, 12), (15, 20)),
        )
        item = HoldingAssessmentInput(
            code="sh600001",
            name="甲",
            quantity=1000,
            cost=20,
            price=28.0,
            total_capital=200000,
            available_capital=50000,
            max_position_pct=20,
            daily_history=pd.DataFrame(rows),
            technical={
                "score": 6,
                "entry_can_buy": True,
                "trend_weak": False,
                "entry_stop_price": 26.6,
                "weekly_stop_price": 26.4,
                "technical_assessment": {
                    "technical_score": 80,
                    "level": "较强待确认",
                    "allows_add_position": True,
                },
            },
            fundamental=snapshot,
        )
        selected = select_addition_candidate(
            [item], datetime(2026, 10, 15, 15)
        )
        self.assertIsNotNone(selected)
        self.assertEqual(selected.code, "sh600001")
        self.assertGreater(selected.shares, 0)


if __name__ == "__main__":
    unittest.main()


class LossQuarterVetoTests(unittest.TestCase):
    """任务1（2026-10-27）：亏损季进 quarter_trends（哨兵值），加仓否决不再漏。"""

    def test_latest_loss_quarter_blocks_addition(self):
        # 上季盈利（+10/+12）、本季亏损：旧逻辑 profit_yoy=None 使亏损季
        # 不进 quarter_trends，[-2:] 回退到更早季度，否决不触发。
        snapshot = FundamentalSnapshot(
            analyzed_at="2026-10-27", score=75, health_level="NEUTRAL",
            revenue_yoy=-25.0, profit_yoy=None, deduct_ratio=0.8,
            gross_margin=25, net_margin=8, ocf_to_profit=0.8, roe=8,
            current_pe=15, current_pb=2, pe_percentile=40, pb_percentile=40,
            fair_low=8, fair_high=12,
            quarter_trends=((10.0, 12.0), (-25.0, LOSS_QUARTER_SENTINEL)),
        )
        blockers = fundamental_blockers(snapshot, 10.0)
        self.assertTrue(any("由盈转亏" in blocker for blocker in blockers))

    def test_loss_quarter_participates_in_double_decline_veto(self):
        # 最近两季：前一季双降 + 本季亏损（哨兵）→「最近两季双降」否决触发，
        # 窗口不再错位回退。
        snapshot = FundamentalSnapshot(
            analyzed_at="2026-10-27", score=75, health_level="NEUTRAL",
            revenue_yoy=-22.0, profit_yoy=None, deduct_ratio=0.8,
            gross_margin=25, net_margin=8, ocf_to_profit=0.8, roe=8,
            current_pe=15, current_pb=2, pe_percentile=40, pb_percentile=40,
            fair_low=8, fair_high=12,
            quarter_trends=((-25.0, -30.0), (-22.0, LOSS_QUARTER_SENTINEL)),
        )
        blockers = fundamental_blockers(snapshot, 10.0)
        self.assertTrue(any("最近两季" in blocker for blocker in blockers))
        self.assertTrue(any("由盈转亏" in blocker for blocker in blockers))

    def test_snapshot_from_result_records_sentinel_for_loss_quarter(self):
        from types import SimpleNamespace

        result = SimpleNamespace(
            score=70, verdict="一般",
            quarters=[
                SimpleNamespace(revenue_yoy=10.0, profit_yoy=12.0, net_profit=1.2e8),
                # 当季亏损：profit_yoy=None，net_profit ≤ 0
                SimpleNamespace(revenue_yoy=-25.0, profit_yoy=None, net_profit=-2.0e8),
            ],
            risks=[], notes=[],
        )
        snapshot = snapshot_from_result(result, "2026-10-27", "ALERT")
        # 亏损季以哨兵值进趋势：窗口是真实最近两季
        self.assertEqual(
            ((10.0, 12.0), (-25.0, LOSS_QUARTER_SENTINEL)),
            snapshot.quarter_trends,
        )

    def test_snapshot_from_result_keeps_positive_quarters_unchanged(self):
        from types import SimpleNamespace

        result = SimpleNamespace(
            score=70, verdict="一般",
            quarters=[SimpleNamespace(revenue_yoy=10.0, profit_yoy=12.0, net_profit=1.0)],
            risks=[], notes=[],
        )
        snapshot = snapshot_from_result(result, "2026-10-27", "SOUND")
        self.assertEqual(((10.0, 12.0),), snapshot.quarter_trends)

    def test_analyze_result_with_loss_quarter_blocks_addition(self):
        """端到端：上季盈利、本季亏损 → 加仓否决触发（哨兵 + ALERT 双路径）。"""
        from fundamentals import FinancialPeriod, FundamentalPayload, Fundamentals

        def period(date, cum_net, cum_revenue):
            return FinancialPeriod(
                date=date, revenue=cum_revenue, operate_cost=cum_revenue * 0.8,
                net_profit=cum_net, deduct_net_profit=cum_net * 0.9,
                operating_cash_flow=cum_net, sales_cash=cum_revenue, capex=1.0,
            )

        payload = FundamentalPayload(
            code="sh600000", name="测试股", price=20.0, total_shares=100.0,
            periods=[
                period("2025-03-31", 3.0, 40.0),
                period("2025-06-30", 6.0, 80.0),
                period("2025-09-30", 9.0, 120.0),
                period("2025-12-31", 12.0, 160.0),
                period("2026-03-31", 3.0, 40.0),
                period("2026-06-30", 6.0, 80.0),
                period("2026-09-30", 4.0, 120.0),  # 26Q3 单季净利 -2 亿
            ],
            balance=None, valuations=[], peers=None,
            main_business=[], announcements=[],
        )
        result = Fundamentals.analyze(payload)
        snapshot = snapshot_from_result(result, "2026-10-27", "ALERT")

        # 亏损季以哨兵值占据「最近一季」位置（窗口不错位）
        self.assertAlmostEqual(LOSS_QUARTER_SENTINEL, snapshot.quarter_trends[-1][1])
        blockers = fundamental_blockers(snapshot, 10.0)
        self.assertTrue(any("由盈转亏" in blocker for blocker in blockers))
        self.assertIn("基本面等级为 ALERT", blockers)


class FundamentalsCaliberRegressionTests(unittest.TestCase):
    def test_snapshot_filters_good_level_risk_items(self):
        """GOOD 级是正面确认项（净现金为正等），不能进 risks——
        否则治理分反向扣分：基本面越好扣得越狠。"""
        from types import SimpleNamespace

        from fundamentals import RiskLevel
        from portfolio_addition import snapshot_from_result

        result = SimpleNamespace(
            score=80,
            risks=[
                SimpleNamespace(level=RiskLevel.GOOD, text="净现金为正，有息负债低于账面货币资金"),
                SimpleNamespace(level=RiskLevel.GOOD, text="扣非占归母 98%，利润几乎全部来自主营"),
                SimpleNamespace(level=RiskLevel.WATCH, text="经营现金流只有净利润的 0.6 倍，回款偏慢"),
            ],
        )
        snapshot = snapshot_from_result(result, "2026-10-27", "NEUTRAL")
        self.assertEqual(
            snapshot.risks,
            ("经营现金流只有净利润的 0.6 倍，回款偏慢",),
        )

    def test_roe_is_scored_as_percent(self):
        """量纲契约：snapshot.roe 为百分数（12 = 12%）。
        若传小数（0.12），质量分会低 5.94 分——足以翻转 70 分入选线。"""
        from dataclasses import replace

        from portfolio_addition import score_fundamental

        values = dict(
            analyzed_at="2026-10-27", score=80, health_level="NEUTRAL",
            revenue_yoy=5.0, profit_yoy=5.0, deduct_ratio=0.95,
            gross_margin=30.0, net_margin=15.0, ocf_to_profit=1.0,
            current_pe=15.0, current_pb=2.0,
            pe_percentile=40.0, pb_percentile=40.0,
            fair_low=8.0, fair_high=12.0,
        )
        percent = FundamentalSnapshot(roe=12.0, **values)
        decimal = replace(percent, roe=0.12)
        score_percent = score_fundamental(percent, 10.0)
        score_decimal = score_fundamental(decimal, 10.0)
        # roe 分量差异：(72 - 0.72)/3 × 0.25 = 5.94 分
        self.assertAlmostEqual(score_percent - score_decimal, 5.94, places=1)
        self.assertGreater(score_percent, score_decimal)


class WeeklyStopFromBarsTests(unittest.TestCase):
    """周线结构失效位 = 近20根完整周K收盘均值 × (1 - INVALID_BREAK_PCT)。"""

    @staticmethod
    def _bars(closes):
        return tuple(
            Bar(f"2026-01-{index + 1:02d}", 0.0, 0.0, 0.0, close, 1000.0)
            for index, close in enumerate(closes)
        )

    def test_weekly_stop_is_completed_week_ma20_times_tolerance(self):
        closes = [10.0 + index for index in range(20)]  # 10..29，均值 19.5
        expected = sum(closes) / len(closes) * (1 - INVALID_BREAK_PCT)
        self.assertAlmostEqual(weekly_stop_from_bars(self._bars(closes)), expected)

    def test_weekly_stop_requires_twenty_completed_bars(self):
        self.assertEqual(
            weekly_stop_from_bars(self._bars([10.0] * 19)),
            0.0,
        )

    def test_weekly_stop_ignores_unfinished_week(self):
        rows = []
        trading_days = pd.bdate_range("2026-01-05", periods=103)  # 20个完整周 + 当周3天
        for index, date in enumerate(trading_days):
            rows.append({
                "date": date.strftime("%Y-%m-%d"),
                "open": 10.0, "high": 10.2, "low": 9.8,
                "close": 999.0 if index >= 100 else 10.0,
                "volume": 1000.0,
            })
        now = trading_days[-1].to_pydatetime().replace(hour=15)
        resampled = resample_ohlcv(pd.DataFrame(rows), "W", now)
        # 未完成周的极端收盘价（999）只在 current 里，不进失效位计算
        self.assertIsNotNone(resampled.current)
        self.assertEqual(resampled.current.close, 999.0)
        self.assertGreaterEqual(len(resampled.completed), 20)
        self.assertAlmostEqual(
            weekly_stop_from_bars(resampled.completed),
            10.0 * (1 - INVALID_BREAK_PCT),
        )


class TrustedStopPriceTests(unittest.TestCase):
    """日线失效位与周线结构失效位取更近现价（较大）且低于现价者。"""

    def test_computed_weekly_stop_used_when_technical_key_absent(self):
        self.assertAlmostEqual(
            trusted_stop_price({"entry_stop_price": 20.0}, 25.0, computed_weekly_stop=22.0),
            22.0,
        )

    def test_explicit_technical_weekly_stop_overrides_computed(self):
        # 显式键 21.5 优先于更高的计算值 23.5
        self.assertAlmostEqual(
            trusted_stop_price(
                {"entry_stop_price": 20.0, "weekly_stop_price": 21.5},
                25.0,
                computed_weekly_stop=23.5,
            ),
            21.5,
        )

    def test_weekly_stop_at_or_above_price_is_ignored(self):
        self.assertAlmostEqual(
            trusted_stop_price({"entry_stop_price": 20.0}, 25.0, computed_weekly_stop=25.0),
            20.0,
        )
        self.assertAlmostEqual(
            trusted_stop_price({"entry_stop_price": 20.0}, 25.0, computed_weekly_stop=26.0),
            20.0,
        )

    def test_trusted_stop_zero_when_nothing_valid(self):
        self.assertEqual(trusted_stop_price({}, 25.0), 0.0)
        self.assertEqual(trusted_stop_price({}, 25.0, computed_weekly_stop=26.0), 0.0)


class WeeklyStopAssessHoldingTests(unittest.TestCase):
    """计算出的周线失效位融入 assess_holding 的可信止损位。"""

    @staticmethod
    def _flat_history(days=1250):
        return pd.DataFrame([{
            "date": date.strftime("%Y-%m-%d"),
            "open": 10.0, "high": 10.2, "low": 9.8, "close": 10.0, "volume": 1000.0,
        } for date in pd.bdate_range("2020-01-01", periods=days)])

    @staticmethod
    def _fundamental():
        return FundamentalSnapshot(
            analyzed_at="2026-10-15", score=90, health_level="SOUND",
            revenue_yoy=15, profit_yoy=20, deduct_ratio=0.95,
            gross_margin=35, net_margin=18, ocf_to_profit=1.1, roe=15,
            current_pe=15, current_pb=2, pe_percentile=25,
            pb_percentile=25, fair_low=8, fair_high=12,
        )

    def _item(self, history, technical):
        return HoldingAssessmentInput(
            code="sh600001", name="甲", quantity=1000, cost=10, price=10.5,
            total_capital=100000, available_capital=50000, max_position_pct=20,
            daily_history=history, technical=technical, fundamental=self._fundamental(),
        )

    def test_assess_holding_applies_computed_weekly_stop_when_key_absent(self):
        # 平盘 history：周线MA20 = 10.0 → 周线失效位 9.8，落在 (entry 9.0, price 10.5) 之间
        item = self._item(self._flat_history(), {
            "score": 6,
            "entry_can_buy": True,
            "trend_weak": False,
            "entry_stop_price": 9.0,
        })
        result = assess_holding(item, datetime(2026, 10, 15, 15))
        self.assertAlmostEqual(result.stop_price, 10.0 * (1 - INVALID_BREAK_PCT))

    def test_assess_holding_short_weekly_history_falls_back_to_entry_stop(self):
        # 60个日线 ≈ 12根完整周K < 20：周线侧不可用，退回日线失效位
        item = self._item(self._flat_history(days=60), {
            "score": 6,
            "entry_can_buy": True,
            "trend_weak": False,
            "entry_stop_price": 9.0,
        })
        result = assess_holding(item, datetime(2026, 10, 15, 15))
        self.assertAlmostEqual(result.stop_price, 9.0)

    def test_assess_holding_explicit_weekly_key_wins_over_bars(self):
        item = self._item(self._flat_history(), {
            "score": 6,
            "entry_can_buy": True,
            "trend_weak": False,
            "entry_stop_price": 9.0,
            "weekly_stop_price": 9.9,
        })
        result = assess_holding(item, datetime(2026, 10, 15, 15))
        self.assertAlmostEqual(result.stop_price, 9.9)
