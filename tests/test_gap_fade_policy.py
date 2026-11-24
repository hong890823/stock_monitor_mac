import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from gap_fade_policy import evaluate_gap_fade, holding_message, index_message
from intraday_tactics import IntradaySignalType, IntradayTactics
from market_alert import AlertLevel, IndexSnapshot, MarketAlertEngine


class GapFadePolicyTests(unittest.TestCase):
    def test_index_gap_up_and_break_open_is_warning(self):
        finding = evaluate_gap_fade(
            open_price=3050, prev_close=3030, high_price=3055, price=3035,
            session_minutes=30,
        )
        self.assertIsNotNone(finding)
        self.assertEqual(finding.kind, "index")
        self.assertTrue(finding.broke_open)
        self.assertEqual(finding.pattern, "高开低走")
        title, body, note = index_message("上证指数", finding)
        self.assertIn("高开低走", title)
        self.assertIn("跌破开盘价", body)
        self.assertIn("较日高回落", note)

    def test_index_above_open_is_not_gap_fade(self):
        # 高开后仍在开盘价上方整理，只是冲高回落，不构成“高开低走”。
        self.assertIsNone(evaluate_gap_fade(
            open_price=3050, prev_close=3030, high_price=3055, price=3052,
            session_minutes=30,
        ))

    def test_index_requires_meaningful_gap(self):
        self.assertIsNone(evaluate_gap_fade(
            open_price=3033, prev_close=3030, high_price=3040, price=3031,
            session_minutes=30,
        ))

    def test_opening_ten_minutes_are_ignored(self):
        self.assertIsNone(evaluate_gap_fade(
            open_price=3050, prev_close=3030, high_price=3055, price=3035,
            session_minutes=5,
        ))

    def test_missing_quote_fields_return_none(self):
        self.assertIsNone(evaluate_gap_fade(
            open_price=None, prev_close=3030, high_price=3055, price=3035,
            session_minutes=30,
        ))

    def test_holding_gap_fade_turns_negative_is_danger(self):
        finding = evaluate_gap_fade(
            open_price=10.10, prev_close=10.00, high_price=10.30, price=9.98,
            session_minutes=30, holding=True,
        )
        self.assertIsNotNone(finding)
        self.assertEqual(finding.severity, "danger")
        title, body, note = holding_message("华天科技", finding)
        self.assertIn("做T或减仓", body)
        self.assertIn("T+1", note)

    def test_holding_high_fade_without_gap_is_detected(self):
        # 低开但日内冲高 +2%，随后跌破开盘价：属于冲高回落。
        finding = evaluate_gap_fade(
            open_price=10.00, prev_close=10.10, high_price=10.30, price=9.95,
            session_minutes=60, holding=True,
        )
        self.assertIsNotNone(finding)
        self.assertEqual(finding.pattern, "冲高回落")

    def test_holding_shallow_pullback_is_ignored(self):
        self.assertIsNone(evaluate_gap_fade(
            open_price=10.10, prev_close=10.00, high_price=10.15, price=10.11,
            session_minutes=30, holding=True,
        ))


class GapFadeIntegrationTests(unittest.TestCase):
    def test_market_alert_emits_gap_fade_once_per_index_per_day(self):
        engine = MarketAlertEngine()
        first = engine.update(IndexSnapshot(
            code="sh000001", name="上证指数", price=3035.0, change_pct=0.17,
            volume=100.0, timestamp=datetime(2026, 11, 24, 10, 0),
            open_price=3050.0, prev_close=3030.0, high_price=3055.0,
        ))
        self.assertTrue(any(alert.alert_type == "gap_fade" for alert in first))
        self.assertTrue(any(alert.level == AlertLevel.WARNING for alert in first))
        second = engine.update(IndexSnapshot(
            code="sh000001", name="上证指数", price=3030.0, change_pct=0.0,
            volume=101.0, timestamp=datetime(2026, 11, 24, 10, 0, 15),
            open_price=3050.0, prev_close=3030.0, high_price=3055.0,
        ))
        self.assertFalse(any(alert.alert_type == "gap_fade" for alert in second))

    def test_intraday_signal_accepts_market_index_low_price_and_triggers_gap_fade(self):
        tactics = IntradayTactics()
        kwargs = dict(
            code="sz002185", name="华天科技", price=10.0, change_pct=0.0,
            volume_ratio=1.0, limit_pct=10.0, support=9.4, resistance=10.6,
            score=1, quantity=1000, cost=9.0,
            open_price=10.1, prev_close=10.0, daily_high_price=10.3,
            session_minutes=30, market_index_low_price=3000.0,
            market_index_price=3010.0, market_index_high_price=3020.0,
            market_change_pct=-0.3,
        )
        # 回归：11-23 起 evaluate() 因缺 market_index_low_price 参数整轮抛异常。
        self.assertIsNone(tactics.check_signal(**kwargs))
        signal = tactics.check_signal(**kwargs)
        self.assertIsNotNone(signal)
        self.assertEqual(signal.signal_type, IntradaySignalType.GAP_FADE)
        self.assertIn("做T或减仓", signal.body)


if __name__ == "__main__":
    unittest.main()
