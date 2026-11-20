#!/usr/bin/env python3
"""盘中量价点火的资金流确认测试。"""

import unittest
from datetime import datetime, timedelta

from intraday_fund_flow import (
    FundFlowContext,
    FundFlowWindowTracker,
    assess_fund_flow,
)


class IntradayFundFlowPolicyTests(unittest.TestCase):
    def test_day_inflow_and_recent_inflow_are_supportive(self):
        context = FundFlowContext(
            day_main_net_yi=0.20,
            day_main_net_ratio_pct=6.0,
            recent5_main_net_yi=0.08,
            recent5_main_net_ratio_pct=8.0,
            recent15_main_net_yi=0.12,
            recent15_main_net_ratio_pct=5.0,
        )

        self.assertEqual(assess_fund_flow(context), "supportive")

    def test_recent_inflow_can_turn_strong_after_day_outflow(self):
        context = FundFlowContext(
            day_main_net_yi=-0.12,
            day_main_net_ratio_pct=-6.0,
            recent5_main_net_yi=0.09,
            recent5_main_net_ratio_pct=9.0,
            recent15_main_net_yi=0.04,
            recent15_main_net_ratio_pct=2.0,
        )

        self.assertEqual(assess_fund_flow(context), "turning_strong")

    def test_price_volume_strong_candidate_with_divergent_flow_is_not_ignition(self):
        context = FundFlowContext(
            day_main_net_yi=-0.10,
            day_main_net_ratio_pct=-5.0,
            recent5_main_net_yi=-0.06,
            recent5_main_net_ratio_pct=-7.0,
            recent15_main_net_yi=-0.09,
            recent15_main_net_ratio_pct=-4.0,
        )

        self.assertEqual(assess_fund_flow(context), "divergent")

    def test_incomplete_recent_window_is_unavailable(self):
        context = FundFlowContext(
            day_main_net_yi=0.20,
            day_main_net_ratio_pct=6.0,
            recent5_main_net_yi=None,
            recent5_main_net_ratio_pct=None,
            recent15_main_net_yi=None,
            recent15_main_net_ratio_pct=None,
        )

        self.assertEqual(assess_fund_flow(context), "unavailable")


class FundFlowWindowTrackerTests(unittest.TestCase):
    def test_tracker_builds_recent_five_and_fifteen_minute_deltas(self):
        tracker = FundFlowWindowTracker()
        start = datetime(2026, 10, 26, 10, 0)
        contexts = []
        for minute in (0, 5, 10, 15):
            contexts.append(
                tracker.observe(
                    key="sh600000",
                    day="2026-10-26",
                    at=start + timedelta(minutes=minute),
                    net_yi=minute * 0.01,
                    net_ratio_pct=5.0,
                    turnover_yi=0.20 + minute * 0.10,
                )
            )

        self.assertAlmostEqual(contexts[-1].recent5_main_net_yi, 0.05)
        self.assertAlmostEqual(contexts[-1].recent15_main_net_yi, 0.15)
        self.assertEqual(assess_fund_flow(contexts[-1]), "supportive")

    def test_first_afternoon_observe_keeps_morning_baseline_across_lunch(self):
        """午后首次 observe 不得因墙钟裁剪丢掉午前末样本（午休基线回归）。

        场景：11:25–11:30 每分钟一条午前样本，13:00:05 午后首测。
        旧逻辑按墙钟 cutoff=11:40:05 裁掉全部午前样本，基线查找落在
        午休空窗内 → recent15/recent5 为 None → assess_fund_flow 返回
        unavailable，午后开盘的点火强提醒升级恒不可用。
        """
        tracker = FundFlowWindowTracker()
        day = "2026-10-26"
        # 午前累计资金流：净额 0.10→0.20 亿元，成交额 2.0→3.0 亿元
        for offset in range(6):  # 11:25:00 – 11:30:00
            tracker.observe(
                key="sh600000",
                day=day,
                at=datetime(2026, 10, 26, 11, 25) + timedelta(minutes=offset),
                net_yi=0.10 + 0.02 * offset,
                net_ratio_pct=6.0,
                turnover_yi=2.0 + 0.2 * offset,
            )

        # 13:00:05 午后首测：净额升至 0.30，成交额 5.0
        context = tracker.observe(
            key="sh600000",
            day=day,
            at=datetime(2026, 10, 26, 13, 0, 5),
            net_yi=0.30,
            net_ratio_pct=6.0,
            turnover_yi=5.0,
        )

        self.assertNotEqual(assess_fund_flow(context), "unavailable")
        # 基线应回退到午前末样本（11:30:00）：recent5/recent15 净额均为 0.30-0.20
        self.assertAlmostEqual(context.recent5_main_net_yi, 0.10)
        self.assertAlmostEqual(context.recent15_main_net_yi, 0.10)
        # 三个 ratio 均可计算（成交额增量 5.0-3.0=2.0）
        self.assertIsNotNone(context.recent5_main_net_ratio_pct)
        self.assertIsNotNone(context.recent15_main_net_ratio_pct)
        self.assertIsNotNone(context.day_main_net_ratio_pct)
        self.assertAlmostEqual(context.recent5_main_net_ratio_pct, 5.0)
        self.assertAlmostEqual(context.recent15_main_net_ratio_pct, 5.0)
        self.assertEqual(assess_fund_flow(context), "supportive")

    def test_morning_only_window_still_trims_by_wall_clock(self):
        """纯午前场景不受午休扩展影响：窗口外的旧样本照常被裁剪。"""
        tracker = FundFlowWindowTracker()
        day = "2026-10-26"
        # 9:30 与 10:05 两条样本，10:05 回看 horizon=1200 秒 → 9:45 应被裁掉
        tracker.observe(
            key="sh600000", day=day,
            at=datetime(2026, 10, 26, 9, 30), net_yi=0.05, net_ratio_pct=1.0,
        )
        context = tracker.observe(
            key="sh600000", day=day,
            at=datetime(2026, 10, 26, 10, 5), net_yi=0.20, net_ratio_pct=2.0,
        )
        # 9:30 被裁掉后无基线样本，recent 窗口不可计算
        self.assertIsNone(context.recent5_main_net_yi)
        self.assertIsNone(context.recent15_main_net_yi)
        self.assertEqual(assess_fund_flow(context), "unavailable")


if __name__ == "__main__":
    unittest.main()
