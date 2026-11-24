#!/usr/bin/env python3
"""大盘资金 × 个股资金四象限建议与切换通知状态测试。"""

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from intraday_fund_flow import FundFlowContext
from market_flow_advice import (
    FlowAdviceTracker,
    MarketFlowTone,
    combine_flow_advice,
    market_tone,
    stock_tone,
)


def market_context(day_ratio=2.0, recent15=5.0):
    day_net = None if day_ratio is None else (100.0 if day_ratio > 0 else -100.0)
    return FundFlowContext(
        day_main_net_yi=day_net,
        day_main_net_ratio_pct=day_ratio,
        recent5_main_net_yi=10.0 if recent15 > 0 else -10.0,
        recent5_main_net_ratio_pct=0.5 if recent15 > 0 else -0.5,
        recent15_main_net_yi=recent15,
        recent15_main_net_ratio_pct=0.3 if recent15 > 0 else -0.3,
    )


def stock_context(day_ratio=4.0, recent5_ratio=4.0, recent15=5.0):
    return FundFlowContext(
        day_main_net_yi=2.0 if day_ratio > 0 else -2.0,
        day_main_net_ratio_pct=day_ratio,
        recent5_main_net_yi=0.5 if recent5_ratio > 0 else -0.5,
        recent5_main_net_ratio_pct=recent5_ratio,
        recent15_main_net_yi=recent15,
        recent15_main_net_ratio_pct=0.3 if recent15 > 0 else -0.3,
    )


class MarketFlowToneTests(unittest.TestCase):
    def test_market_tone_requires_day_and_recent15_alignment(self):
        cases = (
            (2.0, 5.0, MarketFlowTone.INFLOW),
            (-2.0, -5.0, MarketFlowTone.OUTFLOW),
            (2.0, -5.0, MarketFlowTone.WEAKENING),
            (-2.0, 5.0, MarketFlowTone.TURNING),
            (0.5, 5.0, MarketFlowTone.NEUTRAL),
            (None, 5.0, MarketFlowTone.UNAVAILABLE),
        )
        for day_ratio, recent15, expected in cases:
            with self.subTest(day_ratio=day_ratio, recent15=recent15):
                context = market_context(day_ratio=day_ratio, recent15=recent15)
                self.assertEqual(expected, market_tone(context))

    def test_stock_tone_maps_supportive_and_divergent(self):
        self.assertEqual(MarketFlowTone.INFLOW, stock_tone(stock_context()))
        self.assertEqual(
            MarketFlowTone.OUTFLOW,
            stock_tone(stock_context(day_ratio=4.0, recent5_ratio=-4.0, recent15=-1.0)),
        )
        # 当日仍净流出、近 5/15 分钟转强：只算中性，不据此暂缓做T。
        self.assertEqual(
            MarketFlowTone.NEUTRAL,
            stock_tone(stock_context(day_ratio=-4.0, recent5_ratio=4.0, recent15=5.0)),
        )
        self.assertEqual(
            MarketFlowTone.UNAVAILABLE,
            stock_tone(FundFlowContext(None, None, None, None, None, None)),
        )


class CombinedFlowAdviceTests(unittest.TestCase):
    def test_four_quadrants(self):
        cases = (
            (market_context(2, 5), stock_context(4, 4, 5), "both_inflow"),
            (market_context(2, 5), stock_context(4, -4, -1), "market_inflow_stock_outflow"),
            (market_context(-2, -5), stock_context(4, 4, 5), "market_outflow_stock_inflow"),
            (market_context(-2, -5), stock_context(4, -4, -1), "both_outflow"),
        )
        for market, stock, expected in cases:
            with self.subTest(expected=expected):
                advice = combine_flow_advice(market, stock, None, "回踩支撑", True)
                self.assertEqual(expected, advice.quadrant)

    def test_missing_either_side_is_unavailable(self):
        for market, stock in (
            (None, stock_context()),
            (market_context(), None),
            (market_context(), FundFlowContext(None, None, None, None, None, None)),
        ):
            with self.subTest():
                advice = combine_flow_advice(market, stock, None, "冲高做T", True)
                self.assertEqual("unavailable", advice.quadrant)
                self.assertFalse(advice.suppress_buy)
                self.assertFalse(advice.defer_t_sell)

    def test_both_outflow_suppresses_executable_buy_but_not_breakout(self):
        market = market_context(-2, -5)
        stock = stock_context(4, -4, -1)
        for signal in ("回踩支撑", "回踩接回"):
            with self.subTest(signal=signal):
                self.assertTrue(
                    combine_flow_advice(market, stock, None, signal, True).suppress_buy
                )
        self.assertFalse(
            combine_flow_advice(market, stock, None, "放量突破", True).suppress_buy
        )

    def test_both_outflow_risk_is_not_suppressed_and_is_strengthened(self):
        advice = combine_flow_advice(
            market_context(-2, -5), stock_context(4, -4, -1), None, "跌破支撑", True
        )
        self.assertFalse(advice.suppress_buy)
        self.assertTrue(advice.strengthen_risk)
        self.assertIn("风险复核优先", advice.note)

    def test_both_inflow_defers_t_sell_only_with_position_and_no_sector_outflow(self):
        market = market_context(2, 5)
        stock = stock_context(4, 4, 5)
        self.assertTrue(
            combine_flow_advice(market, stock, "inflow", "冲高做T", True).defer_t_sell
        )
        self.assertFalse(
            combine_flow_advice(market, stock, "inflow", "冲高做T", False).defer_t_sell
        )
        self.assertFalse(
            combine_flow_advice(market, stock, "outflow", "冲高做T", True).defer_t_sell
        )

    def test_sector_missing_does_not_break_quadrant(self):
        advice = combine_flow_advice(
            market_context(2, 5), stock_context(4, 4, 5), None, "放量突破", True
        )
        self.assertEqual("both_inflow", advice.quadrant)
        self.assertNotIn("板块", advice.note)


class FlowAdviceTrackerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "flow_advice.json"
        self.tracker = FlowAdviceTracker(self.path)
        self.day = "2026-11-23"
        self.now = datetime(2026, 11, 23, 10, 0)

    def observe(self, code, quadrant, now=None):
        return self.tracker.observe_many(
            [(code, quadrant)], self.day, now or self.now
        )

    def test_same_quadrant_is_not_repeated(self):
        self.assertIn("sh600519", self.observe("sh600519", "both_outflow"))
        self.assertNotIn("sh600519", self.observe("sh600519", "both_outflow"))

    def test_quadrant_change_respects_cooldown_then_sends_again(self):
        self.assertIn("sh600519", self.observe("sh600519", "both_outflow"))
        self.assertNotIn(
            "sh600519", self.observe("sh600519", "market_outflow_stock_inflow")
        )
        later = datetime(2026, 11, 23, 10, 31)
        self.assertIn(
            "sh600519", self.observe("sh600519", "market_inflow_stock_outflow", later)
        )

    def test_daily_per_code_limit(self):
        self.assertIn("sh600519", self.observe("sh600519", "both_outflow"))
        self.assertIn(
            "sh600519",
            self.observe(
                "sh600519", "market_outflow_stock_inflow",
                datetime(2026, 11, 23, 11, 0),
            ),
        )
        self.assertNotIn(
            "sh600519",
            self.observe(
                "sh600519", "market_inflow_stock_outflow",
                datetime(2026, 11, 23, 13, 30),
            ),
        )

    def test_global_limit_and_cross_day_reset(self):
        tracker = FlowAdviceTracker(self.path)
        for index in range(6):
            code = f"sh60000{index}"
            self.assertIn(
                code,
                tracker.observe_many(
                    [(code, "both_outflow")], self.day,
                    datetime(2026, 11, 23, 10, index),
                ),
            )
        self.assertNotIn(
            "sh600099",
            tracker.observe_many(
                [("sh600099", "both_outflow")], self.day,
                datetime(2026, 11, 23, 10, 10),
            ),
        )
        self.assertIn(
            "sh600099",
            tracker.observe_many(
                [("sh600099", "both_outflow")], "2026-11-24",
                datetime(2026, 11, 24, 9, 45),
            ),
        )

    def test_supportive_quadrant_updates_state_without_notification(self):
        self.assertNotIn("sh600519", self.observe("sh600519", "both_inflow"))
        self.assertIn("sh600519", self.observe("sh600519", "both_outflow"))

    def test_corrupt_state_raises(self):
        self.path.write_text("{not-json", encoding="utf-8")
        with self.assertRaises(ValueError):
            FlowAdviceTracker(self.path)

    def test_state_persists_across_restart(self):
        self.assertIn("sh600519", self.observe("sh600519", "both_outflow"))
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual("both_outflow", payload["codes"]["sh600519"]["quadrant"])
        restarted = FlowAdviceTracker(self.path)
        self.assertNotIn(
            "sh600519",
            restarted.observe_many(
                [("sh600519", "both_outflow")], self.day,
                datetime(2026, 11, 23, 10, 5),
            ),
        )


if __name__ == "__main__":
    unittest.main()