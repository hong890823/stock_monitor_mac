#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""放量加速末端：判定、豁免与文案口径。"""

import unittest
from unittest.mock import patch

from acceleration_policy import (
    AccelerationState,
    assess_from_bars,
    assess_from_result,
    assess_intraday,
    assess_metrics,
    breakout_note,
    entry_blocker,
    t_sell_note,
    watch_label,
)


def _bars(closes, volumes=None):
    volumes = volumes or [1000.0] * len(closes)
    return [
        {"date": f"2026-01-{index + 1:02d}", "open": close, "high": close + 0.05,
         "low": close - 0.05, "close": close, "volume": volume}
        for index, (close, volume) in enumerate(zip(closes, volumes))
    ]


class AssessTests(unittest.TestCase):
    def test_accelerating_when_all_conditions_hold(self):
        result = assess_metrics(price=100.0, run5_pct=15.0, volume_ratio=2.0,
                                high_60=101.0, today_pct=2.5)
        self.assertIs(result.state, AccelerationState.ACCELERATING)

    def test_diverging_when_today_does_not_continue(self):
        result = assess_metrics(price=100.0, run5_pct=15.0, volume_ratio=2.0,
                                high_60=101.0, today_pct=0.2)
        self.assertIs(result.state, AccelerationState.DIVERGING)

    def test_clear_when_far_from_high_or_run5_short(self):
        self.assertIs(assess_metrics(price=90.0, run5_pct=15.0, volume_ratio=2.0,
                                     high_60=101.0, today_pct=2.5).state,
                      AccelerationState.CLEAR)
        self.assertIs(assess_metrics(price=100.0, run5_pct=6.0, volume_ratio=2.0,
                                     high_60=101.0, today_pct=2.5).state,
                      AccelerationState.CLEAR)

    def test_insufficient_when_any_field_missing(self):
        result = assess_metrics(price=100.0, run5_pct=None, volume_ratio=2.0,
                                high_60=101.0, today_pct=2.5)
        self.assertIs(result.state, AccelerationState.INSUFFICIENT)
        self.assertIsNone(watch_label(result))

    def test_from_bars_uses_last_six_closes_and_60d_high(self):
        bars = _bars([10.0] * 60 + [10.6, 11.2, 11.8, 12.4, 13.0],
                     [1000.0] * 60 + [2000.0] * 4 + [4000.0])
        result = assess_from_bars(bars, price=13.0)
        self.assertIs(result.state, AccelerationState.ACCELERATING)
        self.assertAlmostEqual(result.run5_pct, 30.0)
        self.assertAlmostEqual(result.high_60, 13.05)

    def test_from_bars_short_series_is_insufficient(self):
        self.assertIs(assess_from_bars(_bars([10.0] * 5)).state,
                      AccelerationState.INSUFFICIENT)

    def test_from_result_falls_back_to_volume_ratio(self):
        result = {
            "price": 100.0, "price_change": 2.0,
            "volume_ratio": 2.0,
            "price_position": {"range_high": 101.0},
            "entry_structure": {"trend_assessment": {"change_5d_pct": 12.0}},
        }
        self.assertIs(assess_from_result(result).state, AccelerationState.ACCELERATING)

    def test_intraday_uses_high_state_instead_of_range(self):
        accelerating = assess_intraday(today_pct=2.0, run5_pct=12.0,
                                       volume_ratio=2.0,
                                       high_position={"state": "高位派发风险"})
        clear = assess_intraday(today_pct=2.0, run5_pct=12.0,
                                volume_ratio=2.0,
                                high_position={"state": "非高位"})
        missing = assess_intraday(today_pct=2.0, run5_pct=12.0,
                                  volume_ratio=2.0, high_position=None)
        self.assertIs(accelerating.state, AccelerationState.ACCELERATING)
        self.assertIs(clear.state, AccelerationState.CLEAR)
        self.assertIs(missing.state, AccelerationState.INSUFFICIENT)


class GateTests(unittest.TestCase):
    def _accelerating(self):
        return assess_metrics(price=100.0, run5_pct=15.0, volume_ratio=2.0,
                              high_60=101.0, today_pct=2.5)

    def test_only_accelerating_blocks(self):
        diverging = assess_metrics(price=100.0, run5_pct=15.0, volume_ratio=2.0,
                                   high_60=101.0, today_pct=0.2)
        self.assertIsNotNone(entry_blocker(self._accelerating()))
        self.assertIsNone(entry_blocker(diverging))

    def test_leader_and_confirmed_pullback_are_exempt(self):
        self.assertIsNone(entry_blocker(self._accelerating(), leader=True))
        self.assertIsNone(entry_blocker(self._accelerating(), strategy="LIMIT_UP_CONTINUATION"))
        self.assertIsNone(entry_blocker(self._accelerating(), confirmed_pullback=True))

    def test_switch_can_disable_gate(self):
        with patch("acceleration_policy.ENTRY_BLOCK_ENABLED", False):
            self.assertIsNone(entry_blocker(self._accelerating()))


class CopyTests(unittest.TestCase):
    def test_labels_and_notes_are_distinct(self):
        accelerating = assess_metrics(price=100.0, run5_pct=15.0, volume_ratio=2.0,
                                      high_60=101.0, today_pct=2.5)
        diverging = assess_metrics(price=100.0, run5_pct=15.0, volume_ratio=2.0,
                                   high_60=101.0, today_pct=0.2)
        self.assertIn("不追高", watch_label(accelerating))
        self.assertIn("分歧", watch_label(diverging))
        self.assertIn("仅观察不追", breakout_note(accelerating))
        self.assertIn("优先了结", t_sell_note(accelerating))
        self.assertIsNone(breakout_note(diverging))
        self.assertIsNone(t_sell_note(diverging))


if __name__ == "__main__":
    unittest.main()
