#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""散户行为代理事件研究：只用合成数据，验证口径而不是验证收益。"""

import json
import os
import tempfile
import unittest
from datetime import date, timedelta

from backtest_retail_reversal import (
    EUPHORIA,
    EUPHORIA_NO_STALL,
    HORIZONS,
    MAX_HORIZON,
    PANIC,
    PANIC_NO_SHRINK,
    DayRecord,
    build_records,
    excess_return,
    format_report,
    mark_events,
    run,
    summarize,
)


def _bars(closes, volumes=None, start=date(2024, 1, 1)):
    volumes = volumes or [1000.0] * len(closes)
    rows = []
    for i, (close, volume) in enumerate(zip(closes, volumes)):
        day = start + timedelta(days=i)
        rows.append({
            "date": day.isoformat(),
            "open": close,
            "high": close * 1.005,
            "low": close * 0.995,
            "close": close,
            "volume": volume,
        })
    return rows


def _index_for(bars):
    return [
        {
            "date": bar["date"],
            "open": 3000.0,
            "high": 3001.0,
            "low": 2999.0,
            "close": 3000.0,
            "volume": 1e9,
        }
        for bar in bars
    ]


def _panic_bars(last_volume=700.0):
    closes = [10.0] * 70 + [9.0, 8.98] + [8.98] * 18
    volumes = [1000.0] * 70 + [2000.0, last_volume] + [1000.0] * 18
    return _bars(closes, volumes)


def _euphoria_bars(last_close=11.26):
    closes = [10.0] * 70 + [10.4, 10.8, 11.2, last_close] + [last_close] * 19
    volumes = [1000.0] * 70 + [1200.0, 1200.0, 1200.0, 2000.0] + [1000.0] * 19
    return _bars(closes, volumes)


def _records_for(bars):
    return build_records("sh600000", bars, {b["date"]: b for b in _index_for(bars)})


class FlagTests(unittest.TestCase):
    def test_panic_needs_shrink_after_heavy_drop(self):
        records = _records_for(_panic_bars(last_volume=700.0))
        shrink_day = next(r for r in records if r.t == 71)
        self.assertIn(PANIC, shrink_day.flags)
        self.assertNotIn(PANIC_NO_SHRINK, shrink_day.flags)

    def test_same_drop_without_shrink_is_control_group(self):
        records = _records_for(_panic_bars(last_volume=1200.0))
        self.assertFalse(any(PANIC in r.flags for r in records))
        no_shrink_day = next(r for r in records if r.t == 71)
        self.assertIn(PANIC_NO_SHRINK, no_shrink_day.flags)

    def test_euphoria_stall_and_acceleration_are_mutually_exclusive(self):
        stalled = _records_for(_euphoria_bars(last_close=11.26))
        accelerating = _records_for(_euphoria_bars(last_close=11.50))
        self.assertEqual(sum(1 for r in stalled if EUPHORIA in r.flags), 1)
        self.assertFalse(any(EUPHORIA in r.flags for r in accelerating))
        self.assertEqual(sum(1 for r in accelerating if EUPHORIA_NO_STALL in r.flags), 1)


class ReturnTests(unittest.TestCase):
    def test_entry_is_next_open_and_no_lookahead(self):
        bars = _panic_bars()
        records = _records_for(bars)
        self.assertTrue(records)
        self.assertLessEqual(max(r.t for r in records), len(bars) - MAX_HORIZON - 1)

        target = next(r for r in records if PANIC in r.flags)
        entry = bars[target.t + 1]["open"]
        self.assertAlmostEqual(target.entry_open, entry)
        for horizon in HORIZONS:
            expected = bars[target.t + horizon]["close"] / entry - 1
            self.assertAlmostEqual(target.fwd[horizon], expected)

    def test_excess_return_geometric(self):
        self.assertAlmostEqual(excess_return(0.10, 0.04), 1.10 / 1.04 - 1)
        self.assertAlmostEqual(excess_return(-0.02, -0.02), 0.0)


class EpisodeTests(unittest.TestCase):
    def _record(self, t):
        return DayRecord(
            code="sh600000", date=f"2024-01-{t:02d}", t=t,
            flags=frozenset({PANIC}), entry_open=1.0,
            fwd={h: 0.0 for h in HORIZONS},
            idx_fwd={h: 0.0 for h in HORIZONS},
            excess={h: 0.0 for h in HORIZONS},
        )

    def test_consecutive_days_collapse_and_independent_spacing(self):
        records = [self._record(t) for t in (10, 11, 15, 25)]
        mark_events(records)
        self.assertEqual([r.t for r in records if r.head.get(PANIC)], [10, 15, 25])
        self.assertEqual([r.t for r in records if r.independent.get(PANIC)], [10, 25])

    def test_summary_of_empty_group_is_zero_not_crash(self):
        block = summarize([], PANIC)
        self.assertEqual(block["n_independent"], 0)
        self.assertIsNone(block["horizons"]["5"]["excess"])


class RunTests(unittest.TestCase):
    def test_small_sample_warns_and_report_says_no_conclusion(self):
        bars = _panic_bars()
        cache = {"sh000001": _index_for(bars), "sh600000": bars}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(cache, handle)
            payload = run(path, min_events=20)
        self.assertLess(payload["groups"][PANIC]["n_independent"], 20)
        self.assertTrue(any("结论仅为描述" in w for w in payload["meta"]["warnings"]))
        self.assertIn("不下结论", format_report(payload))

    def test_missing_index_fails_loudly(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"sh600000": _panic_bars()}, handle)
            with self.assertRaises(ValueError):
                run(path)


if __name__ == "__main__":
    unittest.main()
