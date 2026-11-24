#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""加速末端接入观察池的口径测试：暂缓晋级，但不对龙头生效。"""

import unittest

from observation_pool import ObservationPool
from tests.test_observation_pool import _bars


def accelerating_bars(end="2026-10-14"):
    bars = _bars(end, "neutral")
    for offset, close in enumerate([10.6, 11.2, 11.8, 12.4, 13.0]):
        bar = bars[-5 + offset]
        bar.update(open=close, high=close + 0.05, low=close - 0.05,
                   close=close, volume=2000)
    bars[-1]["volume"] = 4000
    return bars


class PoolAccelerationTests(unittest.TestCase):
    def test_accelerating_candidate_blocks_promotion_with_reason(self):
        bars = accelerating_bars()
        assessment = ObservationPool._assess(bars, bars)
        self.assertEqual(assessment["acceleration"], "ACCELERATING")
        self.assertTrue(assessment["acceleration_blocker"])
        self.assertFalse(assessment["entry_can_buy"])
        self.assertFalse(assessment["can_enter"])
        self.assertIn("ACCELERATION_EXTENDED",
                      {fact["kind"] for fact in assessment["risk_facts"]})

    def test_leader_candidate_exempt_from_acceleration_blocker(self):
        bars = accelerating_bars()
        assessment = ObservationPool._assess(bars, bars, leader_candidate=True)
        self.assertIsNone(assessment["acceleration_blocker"])


if __name__ == "__main__":
    unittest.main()
