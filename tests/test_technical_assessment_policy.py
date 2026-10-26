#!/usr/bin/env python3

import copy
import unittest

from multi_timeframe_trend import PeriodTrend
from technical_assessment import TechnicalAssessmentPolicy


def technical_input():
    return {
        "price": 12.0,
        "price_change": 1.8,
        "volume_ratio": 1.5,
        "ma5": 11.7,
        "ma10": 11.3,
        "ma20": 10.9,
        "ma60": 10.2,
        "support": 10.5,
        "resistance": 13.0,
        "short_trend": "EXTENDED",
        "major_trend": "UP",
        "entry_structure": {
            "state": "BREAKOUT",
            "confirmed": True,
            "volume_confirmed": True,
            "can_buy": True,
            "trend_weak": False,
        },
        "macd": {"dif": 0.35, "dea": 0.20, "hist": 0.15, "previous_hist": 0.10},
        "rsi": 62.0,
        "kdj": {"k": 72.0, "d": 63.0, "j": 88.0},
        "trend_strength": {"adx": 32.0, "plus_di": 30.0, "minus_di": 10.0},
        "obv_change": 500.0,
        "obv_divergence": {"state": "SYNC"},
        "volatility": {"atr_pct": 2.5},
        "high_position": {"state": "非高位", "risk_priority": False},
    }


class TechnicalAssessmentPolicyTests(unittest.TestCase):
    def test_full_technical_input_scores_100(self):
        result = TechnicalAssessmentPolicy.evaluate(
            technical_input(), PeriodTrend.UP, PeriodTrend.UP
        )
        self.assertEqual(result.technical_score, 100)
        self.assertEqual(result.trend_points, 35)
        self.assertEqual(result.structure_points, 25)
        self.assertEqual(result.momentum_points, 20)
        self.assertEqual(result.risk_points, 20)

    def test_break_support_caps_score_and_returns_risk_first(self):
        technical = technical_input()
        technical["price"] = 8.0
        technical["support"] = 9.0
        technical["entry_structure"]["trend_weak"] = True
        result = TechnicalAssessmentPolicy.evaluate(
            technical, PeriodTrend.UP, PeriodTrend.UP
        )
        self.assertLessEqual(result.technical_score, 45)
        self.assertEqual(result.level, "风险优先")
        self.assertTrue(result.primary_advice.startswith("减仓或退出"))

    def test_overheat_caps_score_at_55(self):
        technical = technical_input()
        technical["rsi"] = 85.0
        result = TechnicalAssessmentPolicy.evaluate(
            technical, PeriodTrend.UP, PeriodTrend.UP
        )
        self.assertLessEqual(result.technical_score, 55)

    def test_allows_add_requires_70_and_no_trend_weak(self):
        allowed = TechnicalAssessmentPolicy.evaluate(
            technical_input(), PeriodTrend.UP, PeriodTrend.UP
        )
        blocked_input = technical_input()
        blocked_input["entry_structure"]["trend_weak"] = True
        blocked = TechnicalAssessmentPolicy.evaluate(
            blocked_input, PeriodTrend.UP, PeriodTrend.UP
        )
        self.assertTrue(allowed.allows_add_position)
        self.assertFalse(blocked.allows_add_position)

    def test_weak_trend_with_stabilization_still_says_not_to_add(self):
        technical = technical_input()
        technical["entry_structure"]["trend_weak"] = True
        result = TechnicalAssessmentPolicy.evaluate(
            technical, PeriodTrend.WEAK, PeriodTrend.STABILIZING
        )
        self.assertIn("暂不补仓", result.primary_advice)
        self.assertIn("企稳", result.primary_advice)
        self.assertIn("MA20", result.primary_advice)
        self.assertIn("MA60", result.primary_advice)

    def test_missing_ma_values_are_reported_as_missing(self):
        technical = technical_input()
        technical.update({
            "ma5": None,
            "ma10": None,
            "ma20": None,
            "ma60": None,
            "entry_structure": {},
        })
        result = TechnicalAssessmentPolicy.evaluate(
            technical, PeriodTrend.MISSING, PeriodTrend.MISSING
        )
        self.assertIn("暂缺", result.primary_advice)


if __name__ == "__main__":
    unittest.main()
