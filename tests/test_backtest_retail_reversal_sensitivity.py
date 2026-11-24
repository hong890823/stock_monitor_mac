#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阈值敏感性与滚动样本外：验证选择逻辑，不验证收益。"""

import unittest

from backtest_retail_reversal import (
    DEFAULT_PARAMS,
    EUPHORIA_NO_STALL,
    Indicator,
)
from backtest_retail_reversal_sensitivity import (
    CodeData,
    Point,
    _summary,
    evaluate,
    format_report,
    walk_forward,
)


def _indicator(**changes):
    base = {
        "date": "2024-01-01",
        "close": 99.0,
        "pct": 2.0,
        "vol_ratio": 2.0,
        "ma20": 90.0,
        "ma60": 50.0,
        "dd20": 0.0,
        "high60": 100.0,
        "run5": 0.20,
    }
    base.update(changes)
    return Indicator(**base)


class WalkForwardTests(unittest.TestCase):
    def test_picks_best_trailing_median_and_reports_next_year(self):
        rows = [
            {"run5": 0.10, "vol": 1.3, "events": [
                (2022, -0.02, 0.0, "MK_UP"),
                (2023, -0.03, 0.0, "MK_UP"),
                (2024, +0.01, 0.0, "MK_UP"),
            ]},
            {"run5": 0.15, "vol": 1.8, "events": [
                (2022, -0.05, 0.0, "MK_UP"),
                (2023, -0.02, 0.0, "MK_UP"),
                (2024, -0.02, 0.0, "MK_UP"),
            ]},
        ]
        results = walk_forward(rows, min_train_events=1)
        self.assertEqual([item["test_year"] for item in results], [2023, 2024])
        self.assertEqual(results[0]["run5"], 0.10)
        self.assertAlmostEqual(results[0]["median"], -0.03)
        self.assertEqual(results[1]["run5"], 0.10)
        self.assertAlmostEqual(results[1]["median"], +0.01)

    def test_skips_when_training_sample_too_small(self):
        rows = [{"run5": 0.10, "vol": 1.3, "events": [(2022, -0.02, 0.0, "MK_UP")]}]
        self.assertEqual(walk_forward(rows, min_train_events=5), [])


class EvaluateTests(unittest.TestCase):
    def test_independence_spacing_uses_max_horizon(self):
        indicators = [_indicator() for _ in range(40)]
        data = CodeData(indicators=indicators, euph_t=[10, 11, 20])
        for t in (10, 11, 20):
            data.points[t] = Point(t=t, year=2024, excess={5: 0.01, 10: 0.02}, regime="MK_UP")

        events = evaluate({"sh600000": data}, DEFAULT_PARAMS, EUPHORIA_NO_STALL)
        self.assertEqual([event[1] for event in events], [0.01, 0.01])

    def test_summary_of_empty_is_none(self):
        self.assertIsNone(_summary([]))


class ReportTests(unittest.TestCase):
    def test_all_negative_grid_reports_stability(self):
        summary = {"n": 100, "mean": -0.01, "median": -0.02, "win": 0.4,
                   "mean10": -0.01, "median10": -0.02}
        payload = {
            "meta": {"codes": 2, "days": 100, "date_range": ("2024-01-01", "2024-12-31")},
            "euphoria_grid": [{"run5": 0.10, "vol": 1.3, "summary": summary}],
            "panic_grid": [{"drop": -0.04, "shrink": 0.8, "summary": summary}],
            "walk_forward": [{"test_year": 2025, "run5": 0.10, "vol": 1.3, "n": 50,
                              "mean": -0.01, "median": -0.02, "win": 0.4}],
        }
        report = format_report(payload)
        self.assertIn("所有组合的中位数都为负", report)
        self.assertIn("方向稳定", report)
        self.assertIn("2025", report)


if __name__ == "__main__":
    unittest.main()
