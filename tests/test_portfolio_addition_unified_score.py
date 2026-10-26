#!/usr/bin/env python3

from datetime import datetime, timedelta
import unittest
from unittest.mock import patch

import pandas as pd

from portfolio_addition import (
    Bar,
    FundamentalSnapshot,
    HoldingAssessmentInput,
    ResampledHistory,
    assess_holding,
)


NOW = datetime(2026, 10, 26, 18)


def daily_history():
    rows = []
    current = NOW.date() - timedelta(days=400)
    for index in range(250):
        close = 10 + index * 0.01
        rows.append({
            "date": current + timedelta(days=index),
            "open": close - 0.01,
            "high": close + 0.05,
            "low": close - 0.05,
            "close": close,
            "volume": 1000,
        })
    return pd.DataFrame(rows)


def fundamental():
    return FundamentalSnapshot(
        analyzed_at=NOW.isoformat(), score=85, health_level="GOOD",
        revenue_yoy=20, profit_yoy=25, deduct_ratio=10, gross_margin=30,
        net_margin=15, ocf_to_profit=1.0, roe=15, current_pe=15,
        current_pb=2, pe_percentile=30, pb_percentile=30,
        fair_low=8, fair_high=15,
    )


def technical(assessment):
    value = {
        "score": 3,
        "entry_can_buy": True,
        "trend_assessment": {"major_trend": "UP"},
        "high_position": {"state": "NOT_HIGH"},
        "trade_permissions": {"allow_add": True, "allow_probe": True},
        "entry_stop_price": 11.5,
    }
    if assessment is not None:
        value["technical_assessment"] = assessment
    return value


def input_with_assessment(score=82, level="较强待确认"):
    return HoldingAssessmentInput(
        code="sh600000", name="示例", quantity=100, cost=10, price=12,
        total_capital=100000, available_capital=50000, max_position_pct=20,
        daily_history=daily_history(), technical=technical({
            "technical_score": score, "level": level,
            "trend_weak": level == "风险优先", "allows_add_position": level != "风险优先",
        }), fundamental=fundamental(),
    )


def input_without_assessment():
    return HoldingAssessmentInput(
        code="sh600000", name="示例", quantity=100, cost=10, price=12,
        total_capital=100000, available_capital=50000, max_position_pct=20,
        daily_history=daily_history(), technical=technical(None), fundamental=fundamental(),
    )


def fake_resample(*args, **kwargs):
    bars = tuple(Bar("2026-10-25", 10, 11, 9, 10, 100) for _ in range(60))
    return ResampledHistory("W", bars, None)


class PortfolioAdditionUnifiedScoreTests(unittest.TestCase):
    def run_assessment(self, item):
        with patch("portfolio_addition.resample_ohlcv", side_effect=fake_resample), \
             patch("portfolio_addition.score_period", return_value=80.0):
            return assess_holding(item, NOW)

    def test_recommendation_uses_technical_assessment_score(self):
        recommendation = self.run_assessment(input_with_assessment(82))
        self.assertEqual(recommendation.technical_score, 82)
        self.assertAlmostEqual(recommendation.legacy_technical_score, 81.35)

    def test_missing_assessment_cannot_recommend(self):
        recommendation = self.run_assessment(input_without_assessment())
        self.assertFalse(recommendation.selected)
        self.assertTrue(any("统一技术评估待重算" in item for item in recommendation.reasons))

    def test_risk_priority_has_no_shares_even_if_mainline_is_strong(self):
        recommendation = self.run_assessment(input_with_assessment(45, level="风险优先"))
        self.assertEqual(recommendation.shares, 0)


if __name__ == "__main__":
    unittest.main()
