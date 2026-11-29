from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from capital_flow import CapitalFlowSnapshot
from observation_alerts import (
    ObservationEntryTracker,
    format_strong_risk,
    is_entry_session,
    review_entry_close,
)
from observation_pool import ObservationPool
from tests.test_observation_pool import _bars, _hit


def observed_pool(path=None):
    pool = ObservationPool(path)
    pool.review([_hit()], datetime(2026, 10, 12, 18),
                histories={"sh600001": _bars("2026-10-12")}, benchmark=_bars("2026-10-12"))
    pool.review([], datetime(2026, 10, 13, 18),
                histories={"sh600001": _bars("2026-10-13")}, benchmark=_bars("2026-10-13"))
    permissions = pool.records["sh600001"].setdefault("trade_permissions", {})
    permissions["allow_normal_buy"] = True
    return pool


def quote(at, price=11.15):
    return {"name": "测试股份", "price": price, "open": min(11.22, price + 0.05),
            "high": max(11.3, price + 0.05), "low": min(11.08, price - 0.05),
            "prev_close": 11.28, "volume": 5,
            "date": at.strftime("%Y-%m-%d"), "time": at.strftime("%H:%M:%S")}


def flow(at, net=0.03):
    return CapitalFlowSnapshot(key="sh600001", name="测试股份", kind="stock",
                               quote_date=at.strftime("%Y-%m-%d"), as_of=at,
                               source="fixture", scope="个股", session="intraday", net_yi=net)


class ObservationEntryTests(unittest.TestCase):
    def setUp(self):
        self.pool = observed_pool()
        self.tracker = ObservationEntryTracker()
        self.now = datetime(2026, 10, 14, 10)
        self.bars = _bars("2026-10-13")

    def check(self, minute=0, **overrides):
        now = self.now + timedelta(minutes=minute)
        price = overrides.pop("price", 11.15 + minute * 0.005)
        kwargs = dict(record=self.pool.records["sh600001"], bars=self.bars,
                      quote=quote(now, price), benchmark_bars=self.bars,
                      benchmark_quote=quote(now, 11.3), flow=flow(now), now=now,
                      divergence_evidence=SimpleNamespace(
                          complete=True,
                          divergence_state="NORMAL_DIVERGENCE",
                          divergence_confidence="HIGH",
                          divergence_support_kind="MA20",
                          divergence_support_price=11.0,
                          divergence_reasons=("价格守住MA20",),
                      ))
        kwargs.update(overrides)
        return self.tracker.evaluate(**kwargs)

    def test_three_distinct_fresh_samples_with_support_trigger_alert(self):
        self.assertIsNone(self.check(0))
        self.assertIsNone(self.check(1))
        alert = self.check(2)
        self.assertIsNotNone(alert)
        self.assertIn("买点确认", alert["title"])
        self.assertEqual(alert["subtitle"], "测试股份 现价11.16")
        self.assertNotIn("sh600001", alert["subtitle"])
        self.assertIn("资金", alert["body"])
        self.assertIn("失效", alert["body"])
        self.assertEqual(alert["code"], "sh600001")
        self.assertAlmostEqual(alert["price"], 11.16)

    def test_support_tolerance_allows_normal_divergence_below_exact_line(self):
        support = SimpleNamespace(
            complete=True,
            divergence_state="NORMAL_DIVERGENCE",
            divergence_confidence="HIGH",
            divergence_support_kind="MA20",
            divergence_support_price=11.0,
            divergence_reasons=("价格守住MA20容忍带",),
        )
        with patch("observation_alerts.evaluate", return_value=SimpleNamespace(
                can_buy=True, trend_weak=False, stop_price=10)):
            self.assertIsNone(self.check(0, price=10.965, divergence_evidence=support))
            self.assertIsNone(self.check(1, price=10.965, divergence_evidence=support))
            self.assertIsNotNone(self.check(2, price=10.965, divergence_evidence=support))

    def test_price_below_support_tolerance_blocks_alert(self):
        support = SimpleNamespace(
            complete=True,
            divergence_state="NORMAL_DIVERGENCE",
            divergence_confidence="HIGH",
            divergence_support_kind="MA20",
            divergence_support_price=11.0,
            divergence_reasons=("价格守住MA20容忍带",),
        )
        with patch("observation_alerts.evaluate", return_value=SimpleNamespace(
                can_buy=True, trend_weak=False, stop_price=10)):
            for minute in (0, 1, 2):
                self.assertIsNone(self.check(
                    minute, price=10.93, divergence_evidence=support,
                ))

    def test_alert_body_starts_with_trend_then_high_position(self):
        self.check(0)
        self.check(1)
        alert = self.check(2)

        self.assertIsNotNone(alert)
        self.assertIn("短期趋势", alert["body"])
        self.assertIn("大趋势", alert["body"])
        self.assertIn("高位结构", alert["body"])
        self.assertIn("保留观察仓", alert["body"])
        self.assertLess(alert["body"].index("大趋势"), alert["body"].index("资金"))
        self.assertLess(alert["body"].index("高位结构"), alert["body"].index("资金"))

    def test_false_trade_permission_blocks_alert(self):
        record = dict(self.pool.records["sh600001"])
        record["trade_permissions"] = {"allow_normal_buy": False}

        for minute in (0, 1, 2):
            self.assertIsNone(self.check(minute, record=record))

    def test_breakdown_or_missing_divergence_blocks_alert(self):
        states = ("BREAKDOWN_RISK", "BREAKDOWN_CONFIRMED", "DATA_INSUFFICIENT", None)
        for state in states:
            with self.subTest(state=state):
                self.tracker = ObservationEntryTracker()
                evidence = SimpleNamespace(
                    complete=True,
                    divergence_state=state,
                    divergence_confidence="LOW",
                    divergence_support_kind="MA20",
                    divergence_support_price=11.0,
                    divergence_reasons=("测试",),
                )
                for minute in (0, 1, 2):
                    self.assertIsNone(self.check(minute, divergence_evidence=evidence))

    def test_high_position_uses_ma5_without_requiring_ma20(self):
        evidence = SimpleNamespace(
            complete=True,
            divergence_state="NORMAL_DIVERGENCE",
            divergence_confidence="HIGH",
            divergence_support_kind="MA5",
            divergence_support_price=11.1,
            divergence_reasons=("价格守住MA5",),
        )
        with patch("observation_alerts.compute_entry_input", return_value=SimpleNamespace(ma20=12.0)), \
             patch("observation_alerts.evaluate", return_value=SimpleNamespace(
                 can_buy=True, trend_weak=False, stop_price=10.0,
             )):
            self.assertIsNone(self.check(0, divergence_evidence=evidence))
            self.assertIsNone(self.check(1, divergence_evidence=evidence))
            self.assertIsNotNone(self.check(2, divergence_evidence=evidence))

    def test_price_below_selected_support_does_not_confirm_buy_point(self):
        evidence = SimpleNamespace(
            complete=True,
            divergence_state="NORMAL_DIVERGENCE",
            divergence_confidence="HIGH",
            divergence_support_kind="MA20",
            divergence_support_price=11.18,
            divergence_reasons=("价格守住MA20",),
        )
        with patch("observation_alerts.compute_entry_input", return_value=SimpleNamespace(ma20=11.18)), \
             patch("observation_alerts.evaluate", return_value=SimpleNamespace(
                 can_buy=True, trend_weak=False, stop_price=10.0,
             )):
            for minute in (0, 1, 2):
                self.assertIsNone(self.check(
                    minute, price=11.10, divergence_evidence=evidence,
                ))

    def test_limit_and_near_limit_prices_block_even_with_valid_structure(self):
        for code, price in (("sh600001", 12.41), ("sh600001", 12.35),
                            ("sz300001", 13.54), ("sh688001", 13.54),
                            ("bj920001", 14.66)):
            with self.subTest(code=code, price=price):
                self.tracker = ObservationEntryTracker()
                candidate = dict(self.pool.records["sh600001"], code=code)
                with patch('observation_alerts.evaluate', return_value=SimpleNamespace(
                        can_buy=True, trend_weak=False, stop_price=10)):
                    for minute in (0, 1, 2):
                        now = self.now + timedelta(minutes=minute)
                        self.assertIsNone(self.check(
                            minute, record=candidate, quote=quote(now, price),
                            flow=replace(flow(now), key=code),
                        ))

    def test_limit_price_resets_confirmation_and_pullback_can_alert_later(self):
        self.assertIsNone(self.check(0))
        self.assertIsNone(self.check(1))
        with patch('observation_alerts.evaluate', return_value=SimpleNamespace(
                can_buy=True, trend_weak=False, stop_price=10)):
            self.assertIsNone(self.check(2, quote=quote(self.now + timedelta(minutes=2), 12.41)))
        self.assertNotIn('sh600001', self.tracker._samples)
        self.assertIsNone(self.check(3))
        self.assertIsNone(self.check(4))
        self.assertIsNotNone(self.check(5))

    def test_pool_labels_daily_candidates_and_historical_prices_explicitly(self):
        text = '\n'.join(self.pool.menu_lines(at=self.now))
        self.assertNotIn('可介入候选', text)
        self.assertIn('可参与', text)
        self.assertIn('观察池摘要', text)
        self.assertIn('买点已确认', text)

    def test_saved_alert_price_is_not_presented_as_current_quote(self):
        self.check(0)
        self.check(1)
        self.pool.record_entry_alert(self.check(2))
        text = '\n'.join(self.pool.menu_lines(at=self.now + timedelta(minutes=3)))
        self.assertIn('今日提醒1', text)
        self.assertIn('非当前买点', text)
        self.assertIn('当时触发价11.16', text)
        self.assertNotIn('现价11.16', text)

    def test_reusing_one_flow_or_quote_snapshot_never_counts_as_three_samples(self):
        for minute in (0, 1, 2):
            self.assertIsNone(self.check(minute, flow=flow(self.now)))
        self.tracker = ObservationEntryTracker()
        for minute in (0, 1, 2):
            self.assertIsNone(self.check(minute, quote=quote(self.now)))

    def test_single_day_observation_and_terminal_records_do_not_alert(self):
        for patch_record in ({"observation_days": 1}, {"status": "expired"}, {"data_status": "待复核"}):
            record = dict(self.pool.records["sh600001"], **patch_record)
            for minute in (0, 1, 2):
                self.assertIsNone(self.check(minute, record=record))

    def test_missing_stale_negative_and_wrong_stock_flow_block_alerts(self):
        for minute in (0, 1, 2):
            self.assertIsNone(self.check(minute, flow=None))
        for invalid in (flow(self.now - timedelta(minutes=10)), flow(self.now, -0.1),
                        replace(flow(self.now), key="sz000001"), replace(flow(self.now), net_yi=float("nan"))):
            self.tracker = ObservationEntryTracker()
            for minute in (0, 1, 2):
                self.assertIsNone(self.check(minute, flow=invalid))

    def test_flow_outflow_resets_confirmation_streak(self):
        self.check(0)
        self.check(1)
        self.assertIsNone(self.check(2, flow=flow(self.now + timedelta(minutes=2), -0.1)))
        self.assertIsNone(self.check(3))
        self.assertIsNone(self.check(4))
        self.assertIsNotNone(self.check(5))

    def test_price_still_making_new_lows_does_not_trigger(self):
        for minute in (0, 1, 2, 3):
            self.assertIsNone(self.check(minute, quote=quote(self.now + timedelta(minutes=minute), 11.22 - minute * 0.02)))

    def test_price_far_above_ma20_or_below_stop_does_not_trigger(self):
        for price in (12.5, 9.0):
            self.tracker = ObservationEntryTracker()
            for minute in (0, 1, 2):
                self.assertIsNone(self.check(minute, quote=quote(self.now + timedelta(minutes=minute), price)))

    def test_weak_market_or_previous_day_quote_does_not_trigger(self):
        for minute in (0, 1, 2):
            now = self.now + timedelta(minutes=minute)
            self.assertIsNone(self.check(minute, benchmark_quote=quote(now, 9)))
            self.assertIsNone(self.check(minute, quote=quote(now - timedelta(days=1))))

    def test_missed_updates_reset_streak(self):
        self.check(0)
        self.check(1)
        self.assertIsNone(self.check(8))
        self.assertIsNone(self.check(9))
        self.assertIsNotNone(self.check(10))

    def test_only_trading_sessions_after_opening_minutes_are_eligible(self):
        for stamp in ("2026-10-14T09:31", "2026-10-14T11:40", "2026-10-14T12:59",
                      "2026-10-14T15:00", "2026-10-17T10:00"):
            self.assertFalse(is_entry_session(datetime.fromisoformat(stamp)))
        for stamp in ("2026-10-14T09:35", "2026-10-14T10:00", "2026-10-14T13:00"):
            self.assertTrue(is_entry_session(datetime.fromisoformat(stamp)))

    def test_successful_delivery_is_persisted_and_not_repeated_after_restart(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "pool.json"
            self.pool = observed_pool(path)
            self.check(0)
            self.check(1)
            alert = self.check(2)
            self.pool.record_entry_alert(alert)
            self.pool = ObservationPool(path)
            self.tracker = ObservationEntryTracker()
            for minute in (3, 4, 5):
                self.assertIsNone(self.check(minute))
            self.assertIn("最近买点提醒", self.pool.report())

    def test_receipt_save_failure_keeps_in_memory_success_without_replay(self):
        self.check(0)
        self.check(1)
        alert = self.check(2)
        with patch.object(self.pool, "_save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.pool.record_entry_alert(alert)
        self.assertEqual(
            self.pool.records[alert["code"]]["last_entry_alert"]["delivery_status"],
            "sent",
        )

    def test_next_day_requires_new_confirmation_and_can_notify_again(self):
        self.check(0)
        self.check(1)
        alert = self.check(2)
        self.pool.record_entry_alert(alert)
        self.tracker.acknowledge(alert)
        self.pool.review([], datetime(2026, 10, 14, 18),
                         histories={"sh600001": _bars()}, benchmark=_bars())
        self.pool.records["sh600001"]["trade_permissions"]["allow_normal_buy"] = True
        self.now = datetime(2026, 10, 15, 10)
        self.bars = _bars()
        self.assertIsNone(self.check(0))
        self.assertIsNone(self.check(1))
        self.assertIsNotNone(self.check(2))

    def test_afternoon_volume_scaling_uses_120_minutes_at_1300(self):
        self.now = datetime(2026, 10, 14, 13)
        for minute in (0, 1, 2):
            current_quote = quote(self.now + timedelta(minutes=minute))
            current_quote["volume"] = 42
            alert = self.check(minute, quote=current_quote)
        self.assertIsNone(alert)


class StrongRiskTextTests(unittest.TestCase):
    def test_report_shows_dynamic_m5_risk_line(self):
        text = format_strong_risk({
            "state": "M5_BREAK_RISK",
            "risk_line": "MA5",
            "risk_price": 11.0,
            "confirmed": True,
        })
        self.assertIn("跌破五日线风险", text)
        self.assertIn("风险参考 11.00", text)
        self.assertIn("破位确认", text)
        self.assertNotIn("自动卖出", text)

    def test_unconfirmed_m20_break_is_a_risk_warning(self):
        text = format_strong_risk({
            "state": "M20_BREAK_RISK",
            "risk_line": "MA20",
            "risk_price": 9.6,
            "confirmed": False,
        })
        self.assertIn("跌破二十日线风险", text)
        self.assertIn("风险预警", text)
        self.assertIn("风险参考 9.60", text)

    def test_false_break_recovery_reports_risk_released(self):
        text = format_strong_risk({
            "state": "STRONG_CONTINUATION",
            "risk_line": "MA5",
            "risk_price": 11.0,
            "risk_released": True,
        })
        self.assertIn("风险解除", text)
        self.assertIn("重新站回", text)


class WindowFreshnessTests(unittest.TestCase):
    """B（2026-11-30）：买点确认通知的窗口新鲜度标注。"""

    def setUp(self):
        self.pool = observed_pool()
        self.tracker = ObservationEntryTracker()
        self.now = datetime(2026, 10, 14, 10)
        self.bars = _bars("2026-10-13")

    def _alert(self, price=11.16):
        alert = None
        for minute in range(3):
            at = self.now + timedelta(minutes=minute)
            tick = price + minute * 0.005
            alert = self.tracker.evaluate(
                record=self.pool.records["sh600001"], bars=self.bars,
                quote=quote(at, tick), benchmark_bars=self.bars,
                benchmark_quote=quote(at, 11.3), flow=flow(at), now=at,
                divergence_evidence=SimpleNamespace(
                    complete=True,
                    divergence_state="NORMAL_DIVERGENCE",
                    divergence_confidence="HIGH",
                    divergence_support_kind="MA20",
                    divergence_support_price=11.0,
                    divergence_reasons=("价格守住MA20",),
                ))
        return alert

    def test_body_and_popup_show_signed_distance_to_support(self):
        alert = self._alert()
        self.assertIsNotNone(alert)
        self.assertIn("现价较回踩支撑MA20（11.00）", alert["body"])
        self.assertIn("（锚点带±2.5%）", alert["body"])
        self.assertIn("现价距回踩支撑MA20", alert["popup_body"])
        self.assertNotIn("属确认末期", alert["body"])

    def test_distance_beyond_anchor_band_appends_late_stage_no_chase(self):
        # 现价 11.31 / 支撑 11.00 ≈ +2.8% > 锚点带 2.5%
        with patch("observation_alerts.evaluate", return_value=SimpleNamespace(
                can_buy=True, trend_weak=False, stop_price=10)):
            alert = self._alert(price=11.31)
        self.assertIsNotNone(alert)
        self.assertIn("已超出锚点带外沿，属确认末期，不追", alert["body"])
        self.assertIn("已超出锚点带外沿，属确认末期，不追", alert["popup_body"])

    def test_evidence_records_support_distance_pct(self):
        alert = self._alert()
        self.assertIsNotNone(alert)
        self.assertAlmostEqual(
            alert["evidence"]["support_distance_pct"],
            (alert["price"] / 11.0 - 1) * 100,
        )
        self.assertAlmostEqual(alert["evidence"]["anchor_band_pct"], 2.5)


def _review_record(**receipt_overrides):
    receipt = {
        "date": "2026-10-14", "at": "2026-10-14T10:05:00",
        "code": "sh600001", "name": "测试股份",
        "delivery_status": "sent", "stop_price": 10.5, "price": 11.16,
        "evidence": {"divergence_support_kind": "MA20",
                     "divergence_support_price": 11.0},
    }
    receipt.update(receipt_overrides)
    return {"code": "sh600001", "name": "测试股份", "last_entry_alert": receipt}


def _review_bars(close=None, end="2026-10-14"):
    bars = [dict(bar) for bar in _bars(end)]
    if close is not None:
        bars[-1].update(close=close, open=close, high=close + 0.3, low=close - 0.3)
    return bars


class EntryCloseReviewTests(unittest.TestCase):
    """C（2026-11-30）：当日买点确认回执的尾盘失效复核。"""

    def setUp(self):
        self.now = datetime(2026, 10, 14, 15, 10)

    def test_review_returns_none_without_sent_receipt_or_before_close_bar(self):
        self.assertIsNone(review_entry_close(
            record={"code": "sh600001"}, bars=_review_bars(), now=self.now))
        self.assertIsNone(review_entry_close(
            record=_review_record(delivery_status="pending"),
            bars=_review_bars(), now=self.now))
        self.assertIsNone(review_entry_close(
            record=_review_record(review_status="valid"),
            bars=_review_bars(), now=self.now))
        # 当日K线未出（数据只到昨天）→ None，调用方稍后重试
        self.assertIsNone(review_entry_close(
            record=_review_record(), bars=_review_bars(end="2026-10-13"), now=self.now))

    def test_review_valid_when_close_holds_support_and_stop(self):
        result = review_entry_close(
            record=_review_record(), bars=_review_bars(), now=self.now)
        self.assertIsNotNone(result)
        self.assertEqual(result["review_status"], "valid")
        self.assertEqual(result["date"], "2026-10-14")
        self.assertAlmostEqual(result["review_close"], 11.28)

    def test_review_invalidates_when_close_breaks_support_beyond_tolerance(self):
        # 支撑 11.00，容差 0.5% → 失效线 10.945；10.93 跌破，10.95 守住
        broken = review_entry_close(
            record=_review_record(), bars=_review_bars(close=10.93), now=self.now)
        self.assertEqual(broken["review_status"], "invalidated")
        self.assertIn("跌回盘中关键线MA20（11.00）下方", broken["review_reason"])
        held = review_entry_close(
            record=_review_record(), bars=_review_bars(close=10.95), now=self.now)
        self.assertEqual(held["review_status"], "valid")

    def test_review_invalidates_when_close_breaks_stop_price(self):
        result = review_entry_close(
            record=_review_record(), bars=_review_bars(close=10.4), now=self.now)
        self.assertEqual(result["review_status"], "invalidated")
        self.assertIn("跌破失效参考10.50", result["review_reason"])

    def test_review_invalidates_on_trend_weak_even_if_support_held(self):
        # 收盘守住关键线与失效参考，但趋势转弱（patch evaluate 口径）
        with patch("observation_alerts.evaluate",
                   return_value=SimpleNamespace(trend_weak=True)):
            result = review_entry_close(
                record=_review_record(), bars=_review_bars(), now=self.now)
        self.assertEqual(result["review_status"], "invalidated")
        self.assertIn("趋势转弱", result["review_reason"])
        self.assertNotIn("跌回盘中关键线", result["review_reason"])

    def test_review_skips_already_reviewed_receipt(self):
        self.assertIsNone(review_entry_close(
            record=_review_record(review_status="valid", review_at="2026-10-14T15:10:00"),
            bars=_review_bars(), now=self.now))

    def test_review_reason_lists_all_hit_breaches(self):
        result = review_entry_close(
            record=_review_record(), bars=_review_bars(close=10.4), now=self.now)
        self.assertIn("跌回盘中关键线", result["review_reason"])
        self.assertIn("跌破失效参考", result["review_reason"])
        # 失效通知文本随结果携带
        self.assertIn("买点失效复核", result["title"])
        self.assertIn("不再作为买入依据", result["body"])
        self.assertIn("尾盘复核：已失效", result["popup_body"])
