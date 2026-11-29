from datetime import datetime, timedelta
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pandas as pd

from observation_alerts import ObservationEntryTracker
from stock_menubar import StockMenuBar
from tests.test_observation_alerts import _review_bars, flow, observed_pool, quote
from tests.test_observation_pool import _bars
from tests.test_intraday_divergence_policy import bar, rising_bars


class ObservationAlertIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.now = datetime(2026, 10, 14, 10)
        self.app = StockMenuBar.__new__(StockMenuBar)
        self.app.log_dir = self.directory.name
        self.app.observation_pool = observed_pool(Path(self.directory.name) / "pool.json")
        self.app._observation_refresh_lock = threading.Lock()
        self.app._observation_entry_lock = threading.Lock()
        self.app._observation_entry_tracker = ObservationEntryTracker()
        self.app._observation_entry_popup_retry = set()
        self.app._observation_entry_context_date = "2026-10-14"
        self.app._observation_entry_histories = {"sh600001": _bars("2026-10-13")}
        self.app._observation_entry_benchmark = _bars("2026-10-13")
        self.app._observation_entry_next_at = None
        self.app._observation_entry_last_error = None
        self.app.log = lambda *args: None
        self.app._dispatch_to_main = lambda callback: callback()
        self.app._observation_popup_timeout = 0.05
        self.notifications = []
        self.banners = []
        # 屏幕打断统一走告警对话框（旧置顶横幅 alert_popup 已废弃）
        def show_dialog(*args, **kwargs):
            self.banners.append(args)
            on_shown = kwargs.get("on_shown")
            if on_shown:
                on_shown()
            on_finished = kwargs.get("on_finished")
            if on_finished:
                on_finished()

        self.app._show_alert_dialog = show_dialog
        self.app._popup_should_show = lambda *args, **kwargs: True

    def run_round(self, minute, sent=True, stock_price=None):
        now = self.now + timedelta(minutes=minute)

        def get_quote(code):
            price = stock_price if stock_price is not None else 11.15 + minute * 0.005
            return quote(now, 11.3 if code == "sh000001" else price)

        def notify(*args, **kwargs):
            self.notifications.append((args, kwargs))
            return sent

        with patch.object(self.app, "get_stock_data", side_effect=get_quote), \
             patch("stock_menubar.fetch_stock_flow_snapshot", return_value=flow(now)), \
             patch.object(self.app, "_build_observation_divergence_evidence", create=True, return_value=SimpleNamespace(
                 complete=True,
                 divergence_state="NORMAL_DIVERGENCE",
                 divergence_confidence="HIGH",
                 divergence_support_kind="MA20",
                 divergence_support_price=11.0,
                 divergence_reasons=("价格守住MA20",),
             )), \
             patch.object(self.app, "_notify", side_effect=notify):
            self.app._check_observation_entry_alerts(now)

    def test_divergence_evidence_fetches_15_30_60_and_uses_daily_position(self):
        app = StockMenuBar.__new__(StockMenuBar)
        calls = []
        rows = {
            15: [
                bar("2026-10-20 10:30:00", 12.2, 12.35, 110),
                bar("2026-10-20 10:45:00", 12.35, 12.25, 80),
                bar("2026-10-20 11:00:00", 12.25, 12.3, 70),
            ],
            30: [
                bar("2026-10-20 10:00:00", 12.0, 12.2, 220),
                bar("2026-10-20 10:30:00", 12.2, 12.4, 240),
                bar("2026-10-20 11:00:00", 12.4, 12.2, 90),
            ],
            60: rising_bars(60),
        }

        def fetch(_code, scale, _datalen, _now):
            calls.append(scale)
            return rows[scale]

        app._intraday_bar_fetcher = fetch
        with patch("stock_menubar.build_timeframe_evidence") as build:
            build.return_value = SimpleNamespace(
                complete=True,
                divergence_state="NORMAL_DIVERGENCE",
                divergence_support_kind="MA20",
                divergence_support_price=11.0,
            )
            app._build_observation_divergence_evidence(
                "sh600001", 12.3, _bars("2026-10-19"),
                datetime(2026, 10, 20, 11, 1),
            )
        self.assertEqual(set(calls), {15, 30, 60})
        self.assertIn(
            build.call_args.kwargs["reference_support"],
            {build.call_args.kwargs["ma5"], build.call_args.kwargs["ma20"]},
        )

    def test_bias_uses_ma20_and_selects_ma5_for_extended_mid_position(self):
        app = StockMenuBar.__new__(StockMenuBar)
        history = []
        for index in range(30):
            date = (datetime(2026, 9, 1) + timedelta(days=index)).strftime("%Y-%m-%d")
            history.append({
                "date": date, "open": 9.5, "high": 12.0, "low": 8.0,
                "close": 9.5, "volume": 100,
            })
        app._intraday_bar_fetcher = lambda _code, _scale, _length, _now: []
        with patch("stock_menubar.build_timeframe_evidence") as build:
            build.return_value = SimpleNamespace(complete=True)
            app._build_observation_divergence_evidence(
                "sh600001", 10.5, history, datetime(2026, 10, 20, 11)
            )
        kwargs = build.call_args.kwargs
        self.assertGreaterEqual(kwargs["bias_pct"], 8)
        self.assertEqual(kwargs["price_location"], "MID")
        self.assertEqual(kwargs["reference_support"], kwargs["ma5"])

    def test_limit_stock_stays_observed_and_notifies_only_after_new_confirmation(self):
        with patch('observation_alerts.evaluate', return_value=SimpleNamespace(
                can_buy=True, trend_weak=False, stop_price=10)):
            for minute in (0, 1, 2):
                self.run_round(minute, stock_price=12.41)
        self.assertEqual(self.notifications, [])
        self.assertEqual(self.banners, [])
        record = self.app.observation_pool.records['sh600001']
        self.assertFalse(record.get('last_entry_alert'))
        self.assertIn(record['status'], {'observing', 'ready'})
        for minute in (3, 4):
            self.run_round(minute)
            self.assertEqual(self.notifications, [])
        self.run_round(5)
        self.assertEqual(len(self.notifications), 1)
        self.assertEqual(len(self.banners), 1)
        record = self.app.observation_pool.records['sh600001']
        self.assertEqual(record['last_entry_alert']['at'], '2026-10-14T10:05:00')

    def test_non_portfolio_stock_gets_system_notification_banner_and_saved_receipt(self):
        for minute in (0, 1, 2, 3):
            self.run_round(minute)
        self.assertEqual(len(self.notifications), 1)
        self.assertEqual(len(self.banners), 1)
        record = self.app.observation_pool.records["sh600001"]
        self.assertEqual(record["last_entry_alert"]["date"], "2026-10-14")
        self.assertIn("资金", self.notifications[0][0][2])
        self.assertIn("最近买点提醒", (Path(self.directory.name) / "_screen_observation.txt").read_text())

    def test_popup_is_delivered_even_when_system_notification_fails(self):
        self.run_round(0)
        self.run_round(1)
        self.run_round(2, sent=False)
        self.assertIn("last_entry_alert", self.app.observation_pool.records["sh600001"])
        self.assertEqual(len(self.banners), 1)
        self.assertEqual(len(self.notifications), 1)

    def test_popup_dispatch_failure_is_retried_before_system_notification(self):
        self.run_round(0)
        self.run_round(1)
        with patch.object(self.app, "_dispatch_to_main", side_effect=RuntimeError("main unavailable")):
            self.run_round(2)
        receipt = self.app.observation_pool.records["sh600001"]["last_entry_alert"]
        self.assertEqual(receipt["delivery_status"], "pending")
        self.assertEqual(self.notifications, [])
        self.run_round(3)
        receipt = self.app.observation_pool.records["sh600001"]["last_entry_alert"]
        self.assertEqual(receipt["delivery_status"], "sent")
        self.assertEqual(len(self.banners), 1)
        self.assertEqual(len(self.notifications), 1)

    def test_async_popup_creation_failure_does_not_notify_or_mark_sent(self):
        self.run_round(0)
        self.run_round(1)
        with patch.object(
            self.app, "_show_alert_dialog",
            side_effect=RuntimeError("NSAlert creation failed"),
        ):
            self.run_round(2)
        receipt = self.app.observation_pool.records["sh600001"]["last_entry_alert"]
        self.assertEqual(receipt["delivery_status"], "pending")
        self.assertEqual(self.notifications, [])
        self.assertEqual(self.banners, [])

    def test_popup_confirmation_waits_for_modal_execution(self):
        events = []

        class FakeAlert:
            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

            def setMessageText_(self, _value):
                pass

            def setInformativeText_(self, _value):
                pass

            def setAlertStyle_(self, _value):
                pass

            def addButtonWithTitle_(self, _value):
                pass

            def runModal(self):
                events.append("modal")

        appkit = ModuleType("AppKit")
        appkit.NSAlert = FakeAlert
        appkit.NSAlertStyleCritical = 1
        appkit.NSAlertStyleInformational = 2
        appkit.NSAlertStyleWarning = 3
        self.app._run_on_main_once = lambda fn, tag=None: fn()
        with patch.dict(sys.modules, {"AppKit": appkit}):
            StockMenuBar._show_alert_dialog(
                self.app,
                "买点确认", "测试", "正文", "info",
                on_shown=lambda: events.append("shown"),
                on_finished=lambda: events.append("finished"),
            )
        self.assertEqual(events, ["shown", "modal", "finished"])

    def test_modal_block_longer_than_schedule_timeout_still_counts_as_delivered(self):
        self.app._observation_popup_timeout = 0.01

        def blocking_popup(_alert, on_shown=None, on_finished=None, on_failed=None):
            on_shown()
            time.sleep(0.05)
            on_finished()

        with patch.object(self.app, "_show_observation_entry_popup", side_effect=blocking_popup):
            self.assertTrue(self.app._deliver_observation_entry_popup({
                "title": "买点确认", "subtitle": "测试", "body": "正文",
            }))

    def test_modal_failure_after_ready_does_not_block_retry(self):
        self.app._observation_popup_timeout = 0.01

        def failing_popup(_alert, on_shown=None, on_finished=None, on_failed=None):
            on_shown()
            on_failed(RuntimeError("modal failed"))

        with patch.object(self.app, "_show_observation_entry_popup", side_effect=failing_popup):
            self.assertFalse(self.app._deliver_observation_entry_popup({
                "title": "买点确认", "subtitle": "测试", "body": "正文",
            }))

    def test_persisted_pending_without_in_process_retry_is_not_replayed(self):
        self.run_round(0)
        self.run_round(1)
        with patch.object(self.app, "_deliver_observation_entry_popup", return_value=False):
            self.run_round(2)
        self.app._observation_entry_popup_retry.clear()
        self.run_round(3)
        self.assertEqual(self.banners, [])
        self.assertEqual(self.notifications, [])

    def test_candidate_alert_requires_normal_divergence(self):
        for minute in (0, 1, 2):
            now = self.now + timedelta(minutes=minute)

            def get_quote(code):
                return quote(now, 11.3 if code == "sh000001" else 11.15)

            with patch.object(self.app, "get_stock_data", side_effect=get_quote), \
                 patch("stock_menubar.fetch_stock_flow_snapshot", return_value=flow(now)), \
                 patch.object(self.app, "_build_observation_divergence_evidence", return_value=SimpleNamespace(
                     complete=True,
                     divergence_state="BREAKDOWN_RISK",
                     divergence_confidence="MEDIUM",
                     divergence_support_kind="MA20",
                     divergence_support_price=11.0,
                     divergence_reasons=("跌破MA20",),
                 )), \
                 patch.object(self.app, "_notify") as notify:
                self.app._check_observation_entry_alerts(now)
        notify.assert_not_called()
        self.assertEqual(self.notifications, [])
        self.assertEqual(self.banners, [])

    def test_closed_session_does_not_fetch_or_send_and_resets_streak(self):
        with patch.object(self.app, "get_stock_data", side_effect=AssertionError("must not fetch after close")):
            self.app._check_observation_entry_alerts(datetime(2026, 10, 14, 16))
        self.assertEqual(self.notifications, [])

    def test_persisted_daily_receipt_survives_background_review(self):
        for minute in (0, 1, 2):
            self.run_round(minute)
        pool = self.app.observation_pool
        pool.review([], datetime(2026, 10, 14, 18),
                    histories={"sh600001": _bars()}, benchmark=_bars())
        self.assertEqual(pool.records["sh600001"]["last_entry_alert"]["date"], "2026-10-14")

    def test_startup_refreshes_daily_background_before_intraday_confirmation(self):
        self.app._observation_entry_context_date = None
        with patch.object(self.app, "get_stock_analysis_history", return_value=pd.DataFrame(_bars("2026-10-13"))):
            for minute in (0, 1, 2):
                self.run_round(minute)
        self.assertEqual(self.app._observation_entry_context_date, "2026-10-14")
        self.assertEqual(len(self.notifications), 1)
        self.assertEqual(self.app.observation_pool.records["sh600001"]["observation_days"], 2)

    def test_transient_missing_daily_data_recovers_without_waiting_until_close(self):
        self.app.observation_pool.records["sh600001"]["data_status"] = "待复核：日线请求失败"
        with patch.object(self.app, "get_stock_analysis_history", return_value=pd.DataFrame(_bars("2026-10-13"))):
            for minute in (0, 1, 2):
                self.run_round(minute)
        self.assertEqual(len(self.notifications), 1)

    def test_buy_alert_popup_is_required_and_ignores_general_cooldown(self):
        # 刚弹过风险对话框也要展示买点确认，保证非持仓候选的确认弹框必达。
        self.app._popup_should_show = lambda *args, **kwargs: False
        for minute in (0, 1, 2):
            self.run_round(minute)
        self.assertEqual(len(self.notifications), 1)
        self.assertEqual(len(self.banners), 1)

    def test_scheduler_throttles_checks_and_does_not_run_during_lunch(self):
        class InlineThread:
            def __init__(self, target, **kwargs):
                self.target = target

            def start(self):
                self.target()

        checks = []
        with patch("stock_menubar.threading", SimpleNamespace(Thread=InlineThread)), \
             patch.object(self.app, "_check_observation_entry_alerts", side_effect=lambda: checks.append(True)):
            self.app._maybe_check_observation_entries(self.now)
            self.app._maybe_check_observation_entries(self.now + timedelta(seconds=15))
            self.app._maybe_check_observation_entries(self.now + timedelta(seconds=60))
            self.app._maybe_check_observation_entries(self.now.replace(hour=12))
        self.assertEqual(len(checks), 2)

    def test_receipt_write_failure_defers_delivery_until_storage_recovers(self):
        self.run_round(0)
        self.run_round(1)
        with patch.object(self.app.observation_pool, "_save", side_effect=OSError("disk full")):
            self.run_round(2)
        self.assertIn("disk full", self.app._observation_entry_last_error)
        self.assertEqual(self.notifications, [])
        self.run_round(3)
        self.assertEqual(len(self.notifications), 1)


class TailEntryReviewTests(unittest.TestCase):
    """C（2026-11-30）：尾盘失效复核的通知、幂等与盘后放行。"""

    def setUp(self):
        # 借用主装配（只取 setUp 的手工装配，不重跑父类用例）
        self.base = ObservationAlertIntegrationTests(
            methodName="test_divergence_evidence_fetches_15_30_60_and_uses_daily_position")
        self.base.setUp()
        self.addCleanup(self.base.directory.cleanup)
        self.app = self.base.app
        self.at = datetime(2026, 10, 14, 15, 10)

    def _fire_alert(self):
        self.base.run_round(0)
        self.base.run_round(1)
        self.base.run_round(2)
        receipt = self.app.observation_pool.records["sh600001"].get("last_entry_alert") or {}
        self.assertEqual(receipt.get("delivery_status"), "sent")

    def _run_review(self, bars):
        notifications = []

        def notify(*args, **kwargs):
            notifications.append((args, kwargs))
            return True

        with patch.object(self.app, "_notify", side_effect=notify):
            pending = self.app._run_entry_alert_close_review(self.at, {"sh600001": bars})
        return pending, notifications

    def test_tail_review_after_close_marks_receipt_and_notifies_invalidation(self):
        self._fire_alert()
        pending, notifications = self._run_review(_review_bars(close=10.4))
        self.assertEqual(pending, 0)
        receipt = self.app.observation_pool.records["sh600001"]["last_entry_alert"]
        self.assertEqual(receipt["review_status"], "invalidated")
        self.assertEqual(len(notifications), 1)
        args, kwargs = notifications[0]
        self.assertIn("买点失效复核", args[0])
        self.assertEqual(kwargs["history"]["kind"], "OBSERVATION_ENTRY_REVIEW")
        self.assertEqual(kwargs["level"], "info")

    def test_tail_review_valid_marks_receipt_without_notification(self):
        self._fire_alert()
        pending, notifications = self._run_review(_review_bars())
        self.assertEqual(pending, 0)
        receipt = self.app.observation_pool.records["sh600001"]["last_entry_alert"]
        self.assertEqual(receipt["review_status"], "valid")
        self.assertEqual(notifications, [])

    def test_tail_review_rerun_is_idempotent_no_duplicate_notification(self):
        self._fire_alert()
        calls = []
        with patch.object(self.app, "_notify", side_effect=lambda *a, **k: calls.append(1) or True):
            self.app._run_entry_alert_close_review(self.at, {"sh600001": _review_bars(close=10.4)})
            first = dict(self.app.observation_pool.records["sh600001"]["last_entry_alert"])
            pending = self.app._run_entry_alert_close_review(
                self.at, {"sh600001": _review_bars(close=10.4)})
        self.assertEqual(len(calls), 1)  # 两次复核只通知一次
        self.assertEqual(pending, 0)
        self.assertEqual(
            self.app.observation_pool.records["sh600001"]["last_entry_alert"], first)

    def test_review_notification_bypasses_after_hours_gate(self):
        delivered = []
        with patch.object(self.app, "_is_market_open", return_value=False), \
             patch.object(self.app, "_deliver_notification",
                          side_effect=lambda **kwargs: delivered.append(kwargs) or True):
            result = self.app._notify(
                "⚠️ 观察池·测试股份买点失效复核", "测试股份 收盘10.40", "尾盘复核：已失效",
                history={"kind": "OBSERVATION_ENTRY_REVIEW", "code": "sh600001",
                         "name": "测试股份", "price": 10.4, "category": "买点失效复核"},
                at=self.at,
            )
        self.assertTrue(result)
        self.assertEqual(len(delivered), 1)
        self.assertTrue(delivered[0]["allow_after_hours"])
        # 对照：普通 kind 盘后被市场门拒绝
        with patch.object(self.app, "_is_market_open", return_value=False):
            self.assertFalse(self.app._notify(
                "普通提醒", "s", "b",
                history={"kind": "INTRADAY_SIGNAL", "code": "sh600001"},
                at=self.at,
            ))

    def test_missing_close_bar_defers_review_and_keeps_short_retry_timer(self):
        self._fire_alert()
        stale = _bars("2026-10-13")  # 当日K线未出
        pending, notifications = self._run_review(stale)
        self.assertEqual(pending, 1)
        receipt = self.app.observation_pool.records["sh600001"]["last_entry_alert"]
        self.assertNotIn("review_status", receipt)
        self.assertEqual(notifications, [])
        # 调度分支：pending_reviews>0 → 下次刷新 = at+15min（跑真实刷新流验证）
        frame = pd.DataFrame(stale)
        with patch.object(self.app, "get_stock_analysis_history", return_value=frame), \
             patch.object(self.app, "get_stock_data", return_value=quote(self.at)), \
             patch("stock_menubar.fetch_stock_flow_snapshot", return_value=None), \
             patch.object(self.app, "_enhance_hits_with_chips", create=True), \
             patch.object(self.app, "_candidate_evidence_payloads",
                          create=True, return_value={}), \
             patch.object(self.app, "_notify", return_value=True):
            self.app._refresh_observation_pool((), self.at)
        self.assertEqual(
            self.app._observation_next_refresh_at, self.at + timedelta(minutes=15))
