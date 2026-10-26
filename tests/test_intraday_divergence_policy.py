#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import unittest
from datetime import datetime

from intraday_divergence_policy import (
    IntradayDivergenceState,
    assess_intraday_divergence,
)


DATE = "2026-10-20"
NOW = datetime(2026, 10, 20, 15, 0)


def bar(timestamp, open_price, close, volume, low=None, high=None):
    return {
        "timestamp": timestamp,
        "open": open_price,
        "high": high if high is not None else max(open_price, close) + 0.05,
        "low": low if low is not None else min(open_price, close) - 0.05,
        "close": close,
        "volume": volume,
    }


def rising_bars(scale):
    return [
        bar(f"{DATE} 09:30:00", 11.8, 11.9, 100),
        bar(f"{DATE} 10:00:00", 11.9, 12.1, 180),
        bar(f"{DATE} 10:30:00", 12.1, 12.3, 200),
    ]


class IntradayDivergencePolicyTests(unittest.TestCase):
    def test_high_position_holding_ma5_with_shrinking_pullback_is_normal(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 220),
            bar(f"{DATE} 10:30:00", 12.2, 12.4, 240),
            bar(f"{DATE} 11:00:00", 12.4, 12.2, 90),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.35, 110),
            bar(f"{DATE} 10:45:00", 12.35, 12.25, 80),
            bar(f"{DATE} 11:00:00", 12.25, 12.3, 70),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=12.3,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="HIGH",
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.NORMAL_DIVERGENCE)
        self.assertEqual(result.support_kind, "MA5")
        self.assertLess(result.pullback_volume_ratio, 0.8)
        self.assertEqual(result.confidence, "HIGH")

    def test_mid_low_holding_ma20_with_shrinking_pullback_is_normal(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.1, 180),
            bar(f"{DATE} 10:30:00", 12.1, 12.15, 170),
            bar(f"{DATE} 11:00:00", 12.15, 12.08, 80),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.1, 12.15, 80),
            bar(f"{DATE} 10:45:00", 12.15, 12.08, 45),
            bar(f"{DATE} 11:00:00", 12.08, 12.1, 40),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=12.1,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="MID",
            bias_pct=1.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.NORMAL_DIVERGENCE)
        self.assertEqual(result.support_kind, "MA20")

    def test_future_bar_cannot_turn_completed_normal_pullback_into_breakdown(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 220),
            bar(f"{DATE} 10:30:00", 12.2, 12.4, 240),
            bar(f"{DATE} 11:00:00", 12.4, 12.2, 90),
            bar(f"{DATE} 11:30:00", 12.2, 11.8, 500, low=11.7),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.35, 110),
            bar(f"{DATE} 10:45:00", 12.35, 12.25, 80),
            bar(f"{DATE} 11:00:00", 12.25, 12.3, 70),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=12.3,
            support=12.0,
            quote_date=DATE,
            now=datetime(2026, 10, 20, 11, 1),
            ma5=12.0,
            ma20=12.0,
            price_location="HIGH",
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.NORMAL_DIVERGENCE)

    def test_zero_volume_pullback_is_data_insufficient_not_shrinking_volume(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 220),
            bar(f"{DATE} 10:30:00", 12.2, 12.4, 240),
            bar(f"{DATE} 11:00:00", 12.4, 12.2, 0),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.35, 110),
            bar(f"{DATE} 10:45:00", 12.35, 12.25, 80),
            bar(f"{DATE} 11:00:00", 12.25, 12.3, 70),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=12.3,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="HIGH",
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.DATA_INSUFFICIENT)

    def test_price_inside_breach_tolerance_can_remain_normal_divergence(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 220),
            bar(f"{DATE} 10:30:00", 12.2, 12.4, 240),
            bar(f"{DATE} 11:00:00", 12.4, 12.2, 90),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.35, 110),
            bar(f"{DATE} 10:45:00", 12.35, 12.25, 80),
            bar(f"{DATE} 11:00:00", 12.25, 12.3, 70),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=11.95,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="HIGH",
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.NORMAL_DIVERGENCE)
        self.assertTrue(any("容忍" in reason for reason in result.reasons))

    def test_mid_low_requires_rising_intraday_trend_for_normal_divergence(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.1, 180),
            bar(f"{DATE} 10:30:00", 12.1, 12.15, 170),
            bar(f"{DATE} 11:00:00", 12.15, 12.08, 80),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.1, 12.15, 80),
            bar(f"{DATE} 10:45:00", 12.15, 12.08, 45),
            bar(f"{DATE} 11:00:00", 12.08, 12.1, 40),
        ]
        falling60 = [
            bar(f"{DATE} 10:30:00", 12.3, 12.2, 300),
            bar(f"{DATE} 11:30:00", 12.2, 12.1, 280),
            bar(f"{DATE} 14:00:00", 12.1, 12.0, 260),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            falling60,
            current_price=12.1,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="MID_LOW",
            bias_pct=1.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.BREAKDOWN_RISK)
        self.assertEqual(result.support_kind, "MA20")
        self.assertIn("60分钟趋势未保持上行", result.reasons)

    def test_completed_bars_below_support_with_heavy_selling_confirm_breakdown(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.2, 12.3, 180),
            bar(f"{DATE} 10:30:00", 12.3, 12.2, 200),
            bar(f"{DATE} 11:00:00", 12.2, 11.8, 420, low=11.7),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.15, 180),
            bar(f"{DATE} 10:45:00", 12.15, 11.95, 250),
            bar(f"{DATE} 11:00:00", 11.95, 11.8, 300, low=11.7),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=11.8,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="MID_LOW",
            bias_pct=1.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.BREAKDOWN_CONFIRMED)
        self.assertGreater(result.pullback_volume_ratio, 1.3)

    def test_tick_breach_without_completed_bar_is_breakdown_risk_only(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 180),
            bar(f"{DATE} 10:30:00", 12.2, 12.25, 170),
            bar(f"{DATE} 11:00:00", 12.25, 12.15, 120),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.25, 80),
            bar(f"{DATE} 10:45:00", 12.25, 12.15, 75),
            bar(f"{DATE} 11:00:00", 12.15, 12.12, 70),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=11.92,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="HIGH",
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.BREAKDOWN_RISK)
        self.assertTrue(any("盘中现价刺破" in reason for reason in result.reasons))

    def test_expanding_pullback_volume_is_not_normal_even_when_support_holds(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 150),
            bar(f"{DATE} 10:30:00", 12.2, 12.3, 160),
            bar(f"{DATE} 11:00:00", 12.3, 12.15, 320),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.3, 80),
            bar(f"{DATE} 10:45:00", 12.3, 12.2, 150),
            bar(f"{DATE} 11:00:00", 12.2, 12.15, 180),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=12.12,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="HIGH",
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.BREAKDOWN_RISK)
        self.assertIn("回踩量能放大", result.reasons)

    def test_missing_thirty_minute_evidence_is_not_forced_into_a_state(self):
        result = assess_intraday_divergence(
            [],
            [bar(f"{DATE} 11:00:00", 12.0, 12.1, 100)],
            rising_bars(60),
            current_price=12.1,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="HIGH",
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.DATA_INSUFFICIENT)
        self.assertEqual(result.confidence, "LOW")

    def test_mid_low_missing_sixty_minute_trend_is_data_insufficient(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.1, 180),
            bar(f"{DATE} 10:30:00", 12.1, 12.15, 170),
            bar(f"{DATE} 11:00:00", 12.15, 12.08, 80),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.1, 12.15, 80),
            bar(f"{DATE} 10:45:00", 12.15, 12.08, 45),
            bar(f"{DATE} 11:00:00", 12.08, 12.1, 40),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            [],
            current_price=12.1,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="MID_LOW",
            bias_pct=1.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.DATA_INSUFFICIENT)
        self.assertIn("60分钟趋势证据不足", result.reasons)

    def test_missing_sixty_minute_trend_does_not_block_high_position_normal_divergence(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 220),
            bar(f"{DATE} 10:30:00", 12.2, 12.4, 240),
            bar(f"{DATE} 11:00:00", 12.4, 12.2, 90),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.35, 110),
            bar(f"{DATE} 10:45:00", 12.35, 12.25, 80),
            bar(f"{DATE} 11:00:00", 12.25, 12.3, 70),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            [],
            current_price=12.3,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location="HIGH",
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.NORMAL_DIVERGENCE)
        self.assertEqual(result.confidence, "MEDIUM")

    def test_missing_price_location_with_non_high_bias_is_data_insufficient(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 220),
            bar(f"{DATE} 10:30:00", 12.2, 12.4, 240),
            bar(f"{DATE} 11:00:00", 12.4, 12.2, 90),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.35, 110),
            bar(f"{DATE} 10:45:00", 12.35, 12.25, 80),
            bar(f"{DATE} 11:00:00", 12.25, 12.3, 70),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=12.3,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location=None,
            bias_pct=1.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.DATA_INSUFFICIENT)
        self.assertEqual(result.support_kind, "UNKNOWN")

    def test_high_bias_without_price_location_uses_ma5(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 220),
            bar(f"{DATE} 10:30:00", 12.2, 12.4, 240),
            bar(f"{DATE} 11:00:00", 12.4, 12.2, 90),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.35, 110),
            bar(f"{DATE} 10:45:00", 12.35, 12.25, 80),
            bar(f"{DATE} 11:00:00", 12.25, 12.3, 70),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=12.3,
            support=12.0,
            quote_date=DATE,
            now=NOW,
            ma5=12.0,
            ma20=12.0,
            price_location=None,
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.NORMAL_DIVERGENCE)
        self.assertEqual(result.support_kind, "MA5")

    def test_explicit_ma_reference_overrides_generic_support(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 220),
            bar(f"{DATE} 10:30:00", 12.2, 12.4, 240),
            bar(f"{DATE} 11:00:00", 12.4, 12.15, 90),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.35, 110),
            bar(f"{DATE} 10:45:00", 12.35, 12.2, 80),
            bar(f"{DATE} 11:00:00", 12.2, 12.15, 70),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=12.12,
            support=11.50,
            reference_support=12.20,
            quote_date=DATE,
            now=NOW,
            ma5=12.20,
            ma20=11.50,
            price_location="HIGH",
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.BREAKDOWN_RISK)
        self.assertTrue(any("盘中现价刺破MA5" in reason for reason in result.reasons))

    def test_reference_support_must_match_selected_ma(self):
        bars30 = [
            bar(f"{DATE} 10:00:00", 12.0, 12.2, 220),
            bar(f"{DATE} 10:30:00", 12.2, 12.4, 240),
            bar(f"{DATE} 11:00:00", 12.4, 12.2, 90),
        ]
        bars15 = [
            bar(f"{DATE} 10:30:00", 12.2, 12.35, 110),
            bar(f"{DATE} 10:45:00", 12.35, 12.25, 80),
            bar(f"{DATE} 11:00:00", 12.25, 12.3, 70),
        ]

        result = assess_intraday_divergence(
            bars15,
            bars30,
            rising_bars(60),
            current_price=12.3,
            support=12.0,
            reference_support=11.8,
            ma5=12.0,
            ma20=11.8,
            quote_date=DATE,
            now=NOW,
            price_location="HIGH",
            bias_pct=9.0,
        )

        self.assertEqual(result.state, IntradayDivergenceState.DATA_INSUFFICIENT)
        self.assertTrue(any("不一致" in reason for reason in result.reasons))


if __name__ == "__main__":
    unittest.main()
