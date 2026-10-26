#!/usr/bin/env python3

from datetime import date, timedelta
import unittest

import pandas as pd

from stock_analysis import analyze_history
from technical_summary import TechnicalSummary, format_summary


def history():
    current = date(2023, 1, 2)
    end = date(2026, 10, 15)
    rows = []
    index = 0
    while current < end:
        if current.weekday() < 5:
            close = 10.0 + index * 0.01
            rows.append({
                "date": current.isoformat(),
                "open": close - 0.02,
                "high": close + 0.1,
                "low": close - 0.1,
                "close": close,
                "volume": 1000.0,
            })
            index += 1
        current += timedelta(days=1)
    return pd.DataFrame(rows)


class TechnicalAssessmentIntegrationTests(unittest.TestCase):
    def test_analyze_history_keeps_legacy_score_and_adds_assessment(self):
        result = analyze_history(history(), "sh600000", "示例")
        self.assertEqual(result["score"], result["legacy_score"])
        self.assertIn("technical_score", result["technical_assessment"])
        self.assertIn("technical_trend_snapshot", result)
        self.assertIn("weekly_trend", result["technical_trend_snapshot"])

    def test_summary_prefers_unified_score_and_keeps_transition_line(self):
        result = analyze_history(history(), "sh600000", "示例")
        result["technical_assessment"] = dict(
            result["technical_assessment"],
            technical_score=82,
            trend_points=30,
            structure_points=20,
            momentum_points=17,
            risk_points=15,
            level="较强待确认",
        )
        text = format_summary(TechnicalSummary.from_result(result))
        self.assertIn("技术 82/100", text)
        self.assertIn("趋势 30/35", text)
        self.assertIn("旧信号分", text)

    def test_missing_assessment_degrades_without_exception(self):
        result = {
            "score": 3,
            "price": 12.0,
            "ma5": 11.7,
            "ma10": 11.3,
            "ma20": 10.9,
            "ma60": 10.2,
            "support": 10.5,
            "resistance": 13.0,
            "macd": {"dif": 0.3, "dea": 0.2},
            "rsi": 62.0,
            "kdj": {"k": 70.0, "d": 60.0},
            "volatility": {"atr": 0.3, "atr_pct": 2.5},
            "action": "持有观察",
        }
        text = format_summary(TechnicalSummary.from_result(result))
        self.assertIn("统一技术评估待重算", text)


if __name__ == "__main__":
    unittest.main()
