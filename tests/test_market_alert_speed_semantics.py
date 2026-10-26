import os
import sys
import unittest
from datetime import datetime, timedelta


sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from market_alert import AlertLevel, IndexSnapshot, MarketAlertEngine


def snapshot(code, name, price, timestamp, volume=10.0, change_pct=0.0):
    return IndexSnapshot(
        code=code,
        name=name,
        price=price,
        change_pct=change_pct,
        volume=volume,
        timestamp=timestamp,
    )


class MarketAlertSpeedSemanticsTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 10, 23, 13, 26)

    def test_single_short_window_observation_requires_two_slots(self):
        engine = MarketAlertEngine()
        engine.update(snapshot("sz399006", "创业板指", 100.0, self.start))
        first = engine.update(
            snapshot("sz399006", "创业板指", 99.7, self.start + timedelta(minutes=5))
        )
        second = engine.update(
            snapshot("sz399006", "创业板指", 99.4, self.start + timedelta(minutes=10))
        )

        self.assertEqual(first, [])
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0].level, AlertLevel.INFO)
        self.assertEqual(second[0].title, "🔎 创业板指 5分钟转弱观察")
        self.assertIn("仅作观察", second[0].body)
        self.assertNotIn("市场持续走弱", second[0].body)

    def test_chinext_drop_alone_is_not_market_risk(self):
        engine = MarketAlertEngine()
        engine.update(snapshot("sz399006", "创业板指", 100.0, self.start))
        alerts = engine.update(
            snapshot("sz399006", "创业板指", 99.35, self.start + timedelta(minutes=5))
        )

        self.assertFalse(any(alert.level == AlertLevel.DANGER for alert in alerts))
        self.assertFalse(any("大盘" in alert.title for alert in alerts))

    def test_same_speed_drop_in_two_indices_requires_market_context(self):
        engine = MarketAlertEngine()
        first = [
            snapshot("sh000001", "上证指数", 100.0, self.start, change_pct=-0.1),
            snapshot("sz399001", "深证成指", 100.0, self.start, change_pct=0.1),
        ]
        for item in first:
            engine.update(item)

        current = [
            snapshot(
                "sh000001", "上证指数", 99.45,
                self.start + timedelta(minutes=5), change_pct=-0.55,
            ),
            snapshot(
                "sz399001", "深证成指", 99.45,
                self.start + timedelta(minutes=5), change_pct=-0.55,
            ),
        ]
        for item in current:
            self.assertEqual(engine.update(item), [])

        alert = engine.check_speed_correlation(current)

        self.assertIsNotNone(alert)
        self.assertEqual(alert.level, AlertLevel.DANGER)
        self.assertIn("大盘风险", alert.title)
        self.assertIn("多指数", alert.body)

    def test_single_index_volume_drop_requires_follow_through(self):
        engine = MarketAlertEngine()
        code = "sz399006"
        baseline_time = self.start - timedelta(minutes=5)
        first_time = self.start
        risk_time = first_time + timedelta(minutes=5)
        follow_time = risk_time + timedelta(minutes=5)

        engine.update(
            snapshot(code, "创业板指", 100.0, baseline_time, volume=10.0)
        )
        engine.update(snapshot(code, "创业板指", 100.0, first_time, volume=20.0))
        first = engine.update(
            snapshot(code, "创业板指", 99.4, risk_time, volume=35.0)
        )
        follow = engine.update(
            snapshot(code, "创业板指", 99.3, follow_time, volume=36.0)
        )

        self.assertEqual(first, [])
        self.assertEqual(len(follow), 1)
        self.assertEqual(follow[0].level, AlertLevel.WARNING)
        self.assertEqual(follow[0].title, "⚠️ 创业板指 急跌风险")
        self.assertIn("放量", follow[0].body)
        self.assertIn("尚非大盘风险", follow[0].body)

    def test_two_indices_daily_drop_upgrades_to_market_risk(self):
        engine = MarketAlertEngine()
        snapshots = [
            snapshot("sh000001", "上证指数", 99.2, self.start, change_pct=-0.8),
            snapshot("sz399001", "深证成指", 99.1, self.start, change_pct=-0.9),
            snapshot("sz399006", "创业板指", 100.1, self.start, change_pct=0.1),
        ]

        alert = engine.check_correlation(snapshots)

        self.assertIsNotNone(alert)
        self.assertEqual(alert.level, AlertLevel.DANGER)
        self.assertIn("大盘风险", alert.title)

    def test_positive_indices_with_chinext_short_drop_do_not_call_market_weak(self):
        engine = MarketAlertEngine()
        changes = {"sh000001": -0.39, "sz399001": 0.90, "sz399006": 1.73}
        names = {
            "sh000001": "上证指数",
            "sz399001": "深证成指",
            "sz399006": "创业板指",
        }

        for round_index in range(3):
            timestamp = self.start + timedelta(minutes=5 * round_index)
            current = []
            for code in ("sh000001", "sz399001", "sz399006"):
                price = 100.0
                if code == "sz399006" and round_index > 0:
                    price = 100.0 - 0.3 * round_index
                current.append(
                    snapshot(
                        code, names[code], price, timestamp, change_pct=changes[code]
                    )
                )
            for item in current:
                engine.update(item)
            speed_alert = engine.check_speed_correlation(current)
            if speed_alert:
                engine._pending_alerts.append(speed_alert)
            daily_alert = engine.check_correlation(current)
            if daily_alert:
                engine._pending_alerts.append(daily_alert)

        merged = engine.flush_alerts()

        self.assertIsNotNone(merged)
        self.assertEqual(merged.title, "🔎 创业板指 5分钟转弱观察")
        self.assertEqual(merged.index_name, "创业板指")
        self.assertAlmostEqual(merged.change_pct, -0.3, places=2)
        self.assertNotIn("市场持续走弱", merged.body)
        self.assertNotIn("市场出现持续走弱迹象", merged.body)

    def test_speed_observation_does_not_repeat_on_every_slot(self):
        engine = MarketAlertEngine()
        alerts = []
        for round_index, price in enumerate((100.0, 99.7, 99.4, 99.1, 98.8)):
            alerts.extend(
                engine.update(
                    snapshot(
                        "sz399006",
                        "创业板指",
                        price,
                        self.start + timedelta(minutes=5 * round_index),
                        change_pct=1.0,
                    )
                )
            )

        self.assertEqual(len(alerts), 1)


if __name__ == "__main__":
    unittest.main()
