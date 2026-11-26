#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""点火分级双段：四维诱多评级 + 确认窗状态机。"""

import unittest

from intraday_ignition import (
    QUALITY_RATING_CAUTION,
    QUALITY_RATING_GOOD,
    QUALITY_RATING_TRAP,
    CONFIRM_WINDOW_SEC,
    FundFlowContext,
    IgnitionAlert,
    IgnitionOutcome,
    IgnitionSample,
    IgnitionTracker,
    assess_ignition_quality,
)

T0 = 1_000_000.0
STEP = 30.0
BASE_STEP_VOL = 3000
SURGE_STEP_VOL = 12000


def sample(ts, price, cum_volume, code="sz002185", name="华天科技"):
    return IgnitionSample(
        code=code, name=name, price=price,
        cumulative_volume=cum_volume,
        cumulative_turnover=cum_volume * price,
        session_high=price,
        timestamp=ts,
    )


def supportive_flow():
    return FundFlowContext(
        day_main_net_yi=0.20,
        day_main_net_ratio_pct=6.0,
        recent5_main_net_yi=0.08,
        recent5_main_net_ratio_pct=8.0,
        recent15_main_net_yi=0.12,
        recent15_main_net_ratio_pct=5.0,
    )


class IgnitionQualityTests(unittest.TestCase):
    def test_missing_data_is_neutral_good(self):
        quality = assess_ignition_quality()
        self.assertEqual(quality.rating, QUALITY_RATING_GOOD)
        self.assertEqual(quality.risk_count, 0)
        self.assertEqual(quality.reasons, ())

    def test_single_dimension_still_good(self):
        quality = assess_ignition_quality(market_change_pct=-0.8)
        self.assertEqual(quality.rating, QUALITY_RATING_GOOD)
        self.assertEqual(quality.risk_count, 1)
        self.assertTrue(quality.reasons)

    def test_two_dimensions_caution(self):
        quality = assess_ignition_quality(
            market_change_pct=-0.8, fund_flow_tone="divergent",
        )
        self.assertEqual(quality.rating, QUALITY_RATING_CAUTION)
        self.assertEqual(quality.risk_count, 2)

    def test_three_dimensions_trap(self):
        quality = assess_ignition_quality(
            market_change_pct=-1.0,
            price=10.0, resistance=10.05,
            fund_flow_tone="mixed",
        )
        self.assertEqual(quality.rating, QUALITY_RATING_TRAP)
        self.assertEqual(quality.risk_count, 3)

    def test_environment_counts_once_for_market_or_sector(self):
        quality = assess_ignition_quality(market_change_pct=-1.0, sector_change_pct=-2.0)
        self.assertEqual(quality.risk_count, 1)

    def test_position_extension_without_resistance(self):
        quality = assess_ignition_quality(recent_change_5d_pct=20.0)
        self.assertEqual(quality.risk_count, 1)
        self.assertIn("位置", quality.reasons[0])

    def test_pulse_concentration_and_fade_share_one_dimension(self):
        quality = assess_ignition_quality(burst_concentration=0.8, fade_from_high_pct=1.2)
        self.assertEqual(quality.risk_count, 1)

    def test_unavailable_fund_flow_is_neutral(self):
        quality = assess_ignition_quality(fund_flow_tone="unavailable")
        self.assertEqual(quality.risk_count, 0)


class IgnitionConfirmWindowTests(unittest.TestCase):
    def _tracker(self):
        return IgnitionTracker(
            short_window=300,
            baseline_window=1200,
            volume_ratio=3.0,
            min_short_turnover=0.0,
            strong_min_short_turnover=0.0,
        )

    def _feed_quiet_baseline(self, tracker, day, platform_top=None):
        cum = 0.0
        ts = T0
        for i in range(60):
            price = platform_top if (platform_top is not None and i == 50) else 14.10
            tracker.update(sample(ts, price, cum), day)
            cum += BASE_STEP_VOL
            ts += STEP
        return ts, cum

    def _ignite(self, tracker, day, ts, cum, price, quality_context=None):
        for _ in range(20):
            cum += 50000
            alert = tracker.update(
                sample(ts, price, cum), day,
                fund_flow=supportive_flow(),
                quality_context=quality_context,
            )
            ts += STEP
            if alert is not None:
                return alert, ts, cum
        return None, ts, cum

    def test_confirm_window_emits_confirmed_outcome(self):
        tracker = self._tracker()
        day = "2026-11-26"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        alert, ts, cum = self._ignite(tracker, day, ts, cum, price=14.40)
        self.assertIsInstance(alert, IgnitionAlert)
        outcome = None
        for _ in range(6):  # 6 × 30s 覆盖 150s 确认窗
            cum += SURGE_STEP_VOL
            outcome = tracker.update(sample(ts, 14.45, cum), day) or outcome
            ts += STEP
        self.assertIsInstance(outcome, IgnitionOutcome)
        self.assertEqual(outcome.result, "confirmed")
        self.assertIn("量能延续", outcome.reason)

    def test_fade_below_platform_emits_faded_outcome(self):
        tracker = self._tracker()
        day = "2026-11-26"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        alert, ts, cum = self._ignite(tracker, day, ts, cum, price=14.40)
        self.assertIsNotNone(alert)
        cum += SURGE_STEP_VOL
        outcome = tracker.update(sample(ts, 14.10, cum), day)  # 跌回平台上沿之下
        self.assertIsInstance(outcome, IgnitionOutcome)
        self.assertEqual(outcome.result, "faded")
        self.assertIn("平台", outcome.reason)

    def test_volume_decay_emits_faded_outcome(self):
        tracker = self._tracker()
        day = "2026-11-26"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        alert, ts, cum = self._ignite(tracker, day, ts, cum, price=14.40)
        self.assertIsNotNone(alert)
        outcome = None
        for _ in range(6):  # 价守住平台但量能衰竭
            cum += 50
            outcome = tracker.update(sample(ts, 14.45, cum), day) or outcome
            ts += STEP
        self.assertIsInstance(outcome, IgnitionOutcome)
        self.assertEqual(outcome.result, "faded")
        self.assertIn("衰竭", outcome.reason)

    def test_outcome_emitted_only_once(self):
        tracker = self._tracker()
        day = "2026-11-26"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        _, ts, cum = self._ignite(tracker, day, ts, cum, price=14.40)
        outcomes = []
        for _ in range(8):
            cum += 50
            result = tracker.update(sample(ts, 14.45, cum), day)
            if isinstance(result, IgnitionOutcome):
                outcomes.append(result)
            ts += STEP
        self.assertEqual(len(outcomes), 1)

    def test_alert_carries_quality_fields(self):
        tracker = self._tracker()
        day = "2026-11-26"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        alert, _, _ = self._ignite(tracker, day, ts, cum, price=14.40)
        self.assertTrue(alert.quality_rating)
        self.assertIsInstance(alert.quality_reasons, tuple)
        self.assertGreater(alert.burst_concentration, 0.0)
        self.assertGreaterEqual(alert.fade_from_high_pct, 0.0)

    def test_quality_context_escalates_rating(self):
        tracker = self._tracker()
        day = "2026-11-26"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        # 单笔巨量脉冲触发（爆量集中度高 → 脉冲维度命中），叠加环境/位置证据
        cum += 200_000
        alert = tracker.update(
            sample(ts, 14.40, cum), day,
            fund_flow=supportive_flow(),
            quality_context={
                "market_change_pct": -1.2,
                "resistance": 14.42,
                "recent_change_5d_pct": 18.0,
            },
        )
        self.assertIsInstance(alert, IgnitionAlert)
        self.assertEqual(alert.quality_rating, QUALITY_RATING_TRAP)
        self.assertGreaterEqual(len(alert.quality_reasons), 3)

    def test_confirm_window_duration_constant(self):
        self.assertGreaterEqual(CONFIRM_WINDOW_SEC, 120.0)
        self.assertLessEqual(CONFIRM_WINDOW_SEC, 300.0)


if __name__ == "__main__":
    unittest.main()
