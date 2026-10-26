#!/usr/bin/env python3

import unittest
from datetime import date, timedelta

from multi_timeframe_trend import PeriodTrend, classify, evaluate


def bar(index, close):
    return {
        "date": f"2026-{index:02d}-01",
        "open": close,
        "high": close + 1,
        "low": close - 1,
        "close": close,
        "volume": 100,
    }


def long_history():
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
    return rows


def bottoming_cycles(count):
    closes = [10.0] * 20 + [8.0, 7.0, 6.0, 9.6, 10.0]
    return [
        {
            "date": (date(2024, 1, 1) + timedelta(weeks=index)).isoformat(),
            "open": close - 0.05,
            "high": close + 0.1,
            "low": close - 0.1,
            "close": close,
            "volume": 100.0,
        }
        for index, close in enumerate(closes[:count])
    ]


class MultiTimeframeTrendTests(unittest.TestCase):
    def test_week_trend_returns_up(self):
        bars = [bar(index, 10 + index) for index in range(1, 9)]
        self.assertEqual(classify(bars, period=2, lag=2), PeriodTrend.UP)

    def test_week_trend_returns_weak_below_average(self):
        bars = [bar(index, 20 - index / 2) for index in range(1, 9)]
        self.assertEqual(classify(bars, period=2, lag=2), PeriodTrend.WEAK)

    def test_missing_sample_is_missing_not_weak(self):
        self.assertEqual(
            classify([bar(1, 10), bar(2, 9)], period=2, lag=2),
            PeriodTrend.MISSING,
        )

    def test_two_confirmed_cycles_after_weakness_are_marked_as_stabilizing(self):
        self.assertEqual(
            classify(bottoming_cycles(25), period=20, lag=4),
            PeriodTrend.STABILIZING,
        )

    def test_single_bounce_cannot_confirm_stabilizing(self):
        self.assertNotEqual(
            classify(bottoming_cycles(24), period=20, lag=4),
            PeriodTrend.STABILIZING,
        )

    def test_later_new_low_rejects_stabilizing(self):
        cycles = bottoming_cycles(25)
        cycles[24] = dict(cycles[24], low=cycles[24]["low"] - 1.0, close=cycles[24]["close"] - 1.0)
        self.assertNotEqual(
            classify(cycles, period=20, lag=4),
            PeriodTrend.STABILIZING,
        )

    def test_rising_history_supports_week_and_month_trends(self):
        result = evaluate(long_history(), "2026-10-15")
        self.assertEqual(result.week_trend, PeriodTrend.UP)
        self.assertEqual(result.month_trend, PeriodTrend.UP)
        self.assertIsNone(result.issue)
        self.assertTrue(all(row["date"] < "2026-10-12" for row in result.weekly_bars))
        self.assertTrue(all(row["date"] < "2026-10-01" for row in result.monthly_bars))

    def test_unfinished_period_cannot_change_closed_trend(self):
        original = long_history()
        changed = [
            dict(row, high=1000.0, close=999.0) if row["date"] >= "2026-10-12" else row
            for row in original
        ]
        first = evaluate(original, "2026-10-15")
        second = evaluate(changed, "2026-10-15")
        self.assertEqual(first.weekly_bars, second.weekly_bars)
        self.assertEqual(first.monthly_bars, second.monthly_bars)
        self.assertEqual(first.week_trend, second.week_trend)
        self.assertEqual(first.month_trend, second.month_trend)

    def test_invalid_duplicate_dates_raise_value_error(self):
        history = long_history()
        history.append(dict(history[-1]))
        with self.assertRaises(ValueError):
            evaluate(history, "2026-10-15")

    def test_weekly_aggregation_uses_calendar_week_across_year_boundary(self):
        dates = ["2024-12-23", "2024-12-30", "2024-12-31", "2025-01-02", "2025-01-03"]
        rows = [
            {
                "date": day,
                "open": 10.0 + index,
                "high": 15.0 + index,
                "low": 9.0,
                "close": 11.0 + index,
                "volume": 100.0,
            }
            for index, day in enumerate(dates)
        ]
        week = evaluate(rows, "2025-01-06").weekly_bars[-1]
        self.assertEqual(week["date"], "2025-01-03")
        self.assertEqual(week["open"], 11.0)
        self.assertEqual(week["high"], 19.0)
        self.assertEqual(week["low"], 9.0)
        self.assertEqual(week["close"], 15.0)
        self.assertEqual(week["volume"], 400.0)

    def test_short_invalid_or_stale_history_is_not_qualified(self):
        history = long_history()
        short = evaluate(history[-240:], "2026-10-15")
        self.assertEqual(short.week_trend, PeriodTrend.MISSING)
        self.assertIsNotNone(short.issue)

        invalid = history[:-1] + [dict(history[-1], close=float("nan"))]
        with self.assertRaises(ValueError):
            evaluate(invalid, "2026-10-15")

        stale = evaluate(history[:-30], "2026-10-15")
        self.assertIn("日线长时间未更新", stale.issue)

    def test_missing_recent_trading_sessions_pause_addition(self):
        history = long_history()
        trading_dates = [row["date"] for row in history[-30:]]
        missing = evaluate(history[:-3], "2026-10-15", trading_dates)
        self.assertIn("近期交易日日线不齐", missing.issue)
        complete = evaluate(history, "2026-10-15", trading_dates)
        self.assertIsNone(complete.issue)


if __name__ == "__main__":
    unittest.main()
