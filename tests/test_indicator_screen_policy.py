#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import unittest

import pandas as pd

from indicator_screen_policy import recent_golden_cross, relaxed_signal, strict_signal


def series(values):
    return pd.Series(values, dtype="float64")


def strict_inputs(*, rsi_last=40.0, k_last=43.0, close_last=10.2, ma5_last=10.0):
    return {
        "dif": series([-3, -2.8, -2.5, -2.2, -1.8, -1.5, -1.0, 0.1, 0.5, 0.9]),
        "dea": series([-2.9, -2.7, -2.4, -2.1, -1.7, -1.4, -1.1, -0.9, -0.5, 0.2]),
        "rsi": series([50, 49, 48, 47, 46, 45, 44, 43, 42, rsi_last]),
        "k": series([40, 30, 20, 10, 15, 20, 30, 40, 42, k_last]),
        "d": series([30, 28, 26, 24, 23, 25, 28, 32, 36, 41]),
        "close": series([9.8, 9.9, 10.0, 10.0, 10.1, 10.1, 10.1, 10.2, 10.2, close_last]),
        "ma5": series([9.9, 9.9, 9.9, 10.0, 10.0, 10.0, 10.0, 10.0, 10.0, ma5_last]),
    }


class IndicatorScreenPolicyTests(unittest.TestCase):
    def test_recent_cross_does_not_need_to_happen_on_latest_day(self):
        fast = series([1, 1, 3, 3, 3, 3])
        slow = series([2, 2, 2, 2, 2, 2])
        self.assertTrue(recent_golden_cross(fast, slow, lookback=5))
        self.assertFalse(recent_golden_cross(fast, slow, lookback=1))

    def test_strict_accepts_macd_and_kdj_crosses_on_different_days(self):
        signal = strict_signal(**strict_inputs())
        self.assertTrue(signal.hit)
        self.assertEqual(signal.score, 4)

    def test_strict_macd_cross_below_zero_axis_is_supported(self):
        inputs = strict_inputs()
        inputs["dif"] = series([-3, -2.8, -2.5, -2.2, -2.0, -1.8, -1.7, -1.2, -1.0, -0.8])
        inputs["dea"] = series([-2.9, -2.7, -2.4, -2.1, -1.9, -1.7, -1.6, -1.5, -1.4, -1.3])
        signal = strict_signal(**inputs)
        self.assertTrue(signal.macd_ok)
        self.assertTrue(signal.hit)

    def test_strict_requires_rsi_kdj_and_ma5_confirmation(self):
        self.assertFalse(strict_signal(**strict_inputs(rsi_last=46)).hit)
        self.assertFalse(strict_signal(**strict_inputs(k_last=46)).hit)
        self.assertFalse(strict_signal(**strict_inputs(close_last=9.9)).hit)

    def test_relaxed_requires_low_position_and_ma5(self):
        common = {
            "dif": series([-2, -1.8, -1.4, -1.0, -0.6, -0.2, 0.1]),
            "dea": series([-1.9, -1.7, -1.3, -0.9, -0.5, -0.3, -0.2]),
            "rsi": series([50, 49, 48, 47, 46, 45, 40]),
            "k": series([40, 35, 30, 25, 20, 25, 30]),
            "d": series([35, 32, 29, 26, 23, 24, 26]),
            "close": series([9.8, 9.8, 9.9, 9.9, 10.0, 10.0, 10.1]),
            "ma5": series([9.9, 9.9, 9.9, 9.9, 10.0, 10.0, 10.0]),
        }
        low = relaxed_signal(
            **common, gain60_pct=8.0, range_position=0.35,
        )
        high = relaxed_signal(
            **common, gain60_pct=45.0, range_position=0.92,
        )
        self.assertTrue(low.hit)
        self.assertGreaterEqual(low.score, 2)
        self.assertFalse(high.hit)


if __name__ == "__main__":
    unittest.main()

