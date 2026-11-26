#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘中点火（量能突增 + 平台突破）测试。"""

import sys
import types
import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from intraday_ignition import (
    IgnitionAlert,
    IgnitionOutcome,
    IgnitionSample,
    IgnitionTracker,
    FundFlowContext,
    is_ignition_detection_time,
    session_elapsed_seconds,
)
from stock_menubar import StockMenuBar

T0 = 1_000_000.0
STEP = 30.0            # 采样间隔
BASE_STEP_VOL = 3000   # 基线速率：3000 股 / 30 秒
SURGE_STEP_VOL = 12000  # 点火速率：4 倍于基线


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


class IgnitionTrackerTests(unittest.TestCase):
    def _tracker(self):
        # 短窗 5 分钟、基线 20 分钟，量比 3 倍——与默认同比例，测试跑得快
        return IgnitionTracker(
            short_window=300,
            baseline_window=1200,
            volume_ratio=3.0,
            min_short_turnover=0.0,
            strong_min_short_turnover=0.0,
        )

    def _feed_quiet_baseline(self, tracker, day, platform_top=None):
        """喂满基线窗的安静盘面；platform_top 在窗内中段垫一个平台上沿。"""
        cum = 0.0
        ts = T0
        for i in range(60):  # 30 分钟
            price = platform_top if (platform_top is not None and i == 50) else 14.10
            tracker.update(sample(ts, price, cum), day)
            cum += BASE_STEP_VOL
            ts += STEP
        return ts, cum

    def _ignite(
        self, tracker, day, ts, cum, price, steps=20, code="sz002185",
        step_vol=SURGE_STEP_VOL, fund_flow="supportive",
    ):
        """持续点火速率喂若干笔，返回首个 alert（可能 None）。"""
        if fund_flow == "supportive":
            fund_flow = supportive_flow()
        for _ in range(steps):
            cum += step_vol
            alert = tracker.update(
                sample(ts, price, cum, code=code), day, fund_flow=fund_flow
            )
            ts += STEP
            if alert is not None:
                return alert, ts, cum
        return None, ts, cum

    def test_ignition_fires_on_volume_surge_and_platform_break(self):
        tracker = self._tracker()
        day = "2026-10-22"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        alert, _, _ = self._ignite(tracker, day, ts, cum, price=14.40, step_vol=50000)
        self.assertIsNotNone(alert)
        self.assertGreaterEqual(alert.volume_ratio, 3.0)
        self.assertAlmostEqual(alert.platform_top, 14.15)
        self.assertEqual(alert.name, "华天科技")
        self.assertEqual(alert.level, "ignition")

    def test_one_tick_platform_break_stays_silent(self):
        tracker = self._tracker()
        day = "2026-10-22"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        alert, _, _ = self._ignite(tracker, day, ts, cum, price=14.16)
        self.assertIsNone(alert)

    def test_normal_volume_price_anomaly_is_not_strong_ignition(self):
        tracker = IgnitionTracker(
            short_window=300,
            baseline_window=1200,
            volume_ratio=3.0,
            strong_volume_ratio=4.0,
            strong_breakout_pct=0.005,
            min_short_turnover=0.0,
            strong_min_short_turnover=0.0,
        )
        day = "2026-10-22"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        alert, _, _ = self._ignite(
            tracker,
            day,
            ts,
            cum,
            price=14.20,
            steps=10,
            step_vol=12000,
        )
        self.assertIsNotNone(alert)
        self.assertEqual(alert.level, "anomaly")
        self.assertLess(alert.breakout_pct, 0.005)

    def test_strong_ignition_fires_on_first_qualifying_window(self):
        tracker = IgnitionTracker(
            short_window=300,
            baseline_window=1200,
            volume_ratio=3.0,
            strong_volume_ratio=4.0,
            strong_breakout_pct=0.005,
            min_short_turnover=0.0,
            strong_min_short_turnover=0.0,
        )
        day = "2026-10-22"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        first_alert = None
        for _ in range(10):
            cum += 50000
            first_alert = tracker.update(
                sample(ts, 14.40, cum), day, fund_flow=supportive_flow()
            )
            ts += STEP
            if first_alert is not None:
                break
        self.assertIsNotNone(first_alert)
        self.assertEqual(first_alert.level, "ignition")

    def test_strong_volume_price_candidate_without_fund_confirmation_stays_anomaly(self):
        tracker = self._tracker()
        day = "2026-10-22"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        alert, _, _ = self._ignite(
            tracker,
            day,
            ts,
            cum,
            price=14.40,
            step_vol=50000,
            fund_flow=None,
        )

        self.assertIsNotNone(alert)
        self.assertEqual(alert.level, "anomaly")
        self.assertEqual(alert.fund_flow_tone, "unavailable")

    def test_stale_or_out_of_order_samples_do_not_disturb_windows(self):
        tracker = self._tracker()
        tracker.update(sample(1_000.0, 14.10, 100_000.0), "2026-10-22")
        self.assertIsNone(tracker.update(sample(990.0, 14.40, 200_000.0), "2026-10-22"))
        self.assertIsNone(tracker.update(sample(1_010.0, 14.40, 90_000.0), "2026-10-22"))

    def test_restore_drops_legacy_epoch_sample_clocks(self):
        tracker = self._tracker()
        tracker.restore_state({
            "day": "2026-10-26",
            "states": {
                "sz000625": {
                    "fired": False,
                    "samples": [[1_000_000_000.0, 100.0, 7.0, 100.0, 7.0]],
                },
            },
        })
        self.assertEqual(tracker.export_state()["states"]["sz000625"]["samples"], [])

    def test_fires_only_once_per_code_per_day(self):
        tracker = self._tracker()
        day = "2026-10-22"
        ts, cum = self._feed_quiet_baseline(tracker, day)
        fired = 0
        for _ in range(40):
            cum += SURGE_STEP_VOL
            # 分级双段后 update 还会返回确认窗结果（IgnitionOutcome），不算再次触发
            if isinstance(tracker.update(sample(ts, 14.40, cum), day), IgnitionAlert):
                fired += 1
            ts += STEP
        self.assertEqual(fired, 1)

    def test_volume_surge_without_platform_break_stays_silent(self):
        tracker = self._tracker()
        day = "2026-10-22"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.20)
        alert, _, _ = self._ignite(tracker, day, ts, cum, price=14.18)
        self.assertIsNone(alert)

    def test_platform_break_without_volume_surge_stays_silent(self):
        tracker = self._tracker()
        day = "2026-10-22"
        ts, cum = self._feed_quiet_baseline(tracker, day, platform_top=14.15)
        # 价格破平台但量能维持基线速率
        for _ in range(20):
            cum += BASE_STEP_VOL
            self.assertIsNone(tracker.update(sample(ts, 14.40, cum), day))
            ts += STEP

    def test_baseline_window_must_fill_before_judging(self):
        tracker = self._tracker()
        day = "2026-10-22"
        # 只喂 6 分钟就要点火——基线不足，不判
        ts, cum = T0, 0.0
        for _ in range(12):
            cum += SURGE_STEP_VOL
            self.assertIsNone(tracker.update(sample(ts, 14.40, cum), day))
            ts += STEP

    def test_new_day_allows_next_ignition(self):
        tracker = self._tracker()
        ts, cum = self._feed_quiet_baseline(tracker, "2026-10-22")
        alert, ts, cum = self._ignite(tracker, "2026-10-22", ts, cum, price=14.40)
        self.assertIsNotNone(alert)
        # 跨日重置：再点火可以再报（累计量也随交易日清零）
        ts2, cum2 = self._feed_quiet_baseline(tracker, "2026-10-23")
        alert2, _, _ = self._ignite(tracker, "2026-10-23", ts2, cum2, price=15.00)
        self.assertIsNotNone(alert2)

    def test_codes_are_tracked_independently(self):
        tracker = self._tracker()
        day = "2026-10-22"
        ts, cum = self._feed_quiet_baseline(tracker, day)
        alert1, ts, cum = self._ignite(tracker, day, ts, cum, price=14.40, code="sz002185")
        alert2, _, _ = self._ignite(tracker, day, ts, cum, price=20.00, code="sz000100")
        # 另一只票没有基线，不报——说明状态确实按 code 隔离
        self.assertIsNotNone(alert1)
        self.assertIsNone(alert2)


class IgnitionClockTests(unittest.TestCase):
    def test_ignition_detection_excludes_closing_auction_and_after_hours(self):
        self.assertTrue(is_ignition_detection_time(datetime(2026, 10, 26, 14, 49, 59)))
        self.assertTrue(is_ignition_detection_time(datetime(2026, 10, 26, 14, 56, 59)))
        self.assertFalse(is_ignition_detection_time(datetime(2026, 10, 26, 14, 57, 0)))
        self.assertFalse(is_ignition_detection_time(datetime(2026, 10, 26, 15, 34, 59)))

    def test_session_elapsed_clock_does_not_count_lunch_gap(self):
        morning_end = session_elapsed_seconds(datetime(2026, 10, 26, 11, 30))
        afternoon_start = session_elapsed_seconds(datetime(2026, 10, 26, 13, 0))
        self.assertEqual(afternoon_start - morning_end, 0)


class IgnitionNotificationTests(unittest.TestCase):
    def _app_and_dialogs(self):
        app = object.__new__(StockMenuBar)
        app.log = Mock()
        app._notify = Mock(return_value=True)
        dialogs = []

        class FakeAlert:
            def __init__(self):
                self.message_text = None
                self.informative_text = None

            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

            def setMessageText_(self, text):
                self.message_text = text

            def setInformativeText_(self, text):
                self.informative_text = text

            def setAlertStyle_(self, _style):
                pass

            def addButtonWithTitle_(_self, _title):
                pass

            def runModal(self):
                dialogs.append(self)

        fake_appkit = types.SimpleNamespace(
            NSAlert=FakeAlert,
            NSAlertStyleCritical=2,
            NSAlertStyleWarning=1,
            NSAlertStyleInformational=0,
        )
        return app, dialogs, fake_appkit

    def test_confirm_outcome_popup_labels_market_event_not_risk(self):
        """分级双段：弹窗只在「点火确认」出现，且标注盘面事件而非风险。"""
        app, dialogs, fake_appkit = self._app_and_dialogs()
        outcome = IgnitionOutcome(
            code="sz002185",
            name="华天科技",
            result="confirmed",
            reason="守住平台且量能延续",
            price=14.45,
            platform_top=14.15,
        )

        with patch.dict(sys.modules, {"AppKit": fake_appkit}):
            app._notify_ignition_outcome(outcome)

        self.assertEqual(len(dialogs), 1)
        self.assertEqual(
            dialogs[0].message_text,
            "【盘中异动】🔥 华天科技 点火确认",
        )
        self.assertNotIn("风险", dialogs[0].informative_text)
        self.assertIn("非买入指令", dialogs[0].informative_text)

    def test_observation_phase_never_pops_modal(self):
        """点火瞬间只推「点火观察」，不弹窗。"""
        app, dialogs, fake_appkit = self._app_and_dialogs()
        alert = IgnitionAlert(
            code="sz002185",
            name="华天科技",
            price=14.40,
            volume_ratio=4.2,
            platform_top=14.15,
            breakout_pct=0.0176,
            short_turnover=12_000_000.0,
            level="ignition",
        )

        with patch.dict(sys.modules, {"AppKit": fake_appkit}):
            app._notify_ignition(alert)

        self.assertEqual(len(dialogs), 0)
        app._notify.assert_called_once()
        history = app._notify.call_args.kwargs.get("history") or {}
        self.assertEqual("IGNITION", history.get("kind"))
        self.assertEqual("observe", history.get("phase"))

    def test_normal_anomaly_uses_notification_without_modal(self):
        app, dialogs, fake_appkit = self._app_and_dialogs()
        alert = IgnitionAlert(
            code="sh600999",
            name="招商证券",
            price=16.31,
            volume_ratio=3.3,
            platform_top=16.30,
            breakout_pct=0.0006,
            short_turnover=6_000_000.0,
            level="anomaly",
            tail=True,
            quality_rating="点火质量高",
        )

        with patch.dict(sys.modules, {"AppKit": fake_appkit}):
            app._notify_ignition(alert)

        self.assertEqual(len(dialogs), 0)
        app._notify.assert_called_once()
        title = app._notify.call_args.args[0]
        body = app._notify.call_args.args[2]
        self.assertIn("尾盘", title)
        self.assertIn("点火观察", title)
        self.assertIn("诱多风险评级：点火质量高", body)
        self.assertIn("不代表趋势启动", body)


if __name__ == "__main__":
    unittest.main()
