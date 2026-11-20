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
            # 第三指数小幅收跌，使三指均值 ≤-0.7% 满足共振条件一的平均跌幅门槛
            snapshot("sz399006", "创业板指", 99.5, self.start, change_pct=-0.5),
        ]

        alert = engine.check_correlation(snapshots)

        self.assertIsNotNone(alert)
        # 平均跌幅 -0.73% 未到 -1.5%，按文档只报 WARNING。
        self.assertEqual(alert.level, AlertLevel.WARNING)
        self.assertIn("大盘风险", alert.title)

    def test_correlation_requires_avg_drop_even_with_two_major_fallers(self):
        """两个指数跌幅达 -0.8% 但均值不足 -0.7% 时，条件一不触发。"""
        engine = MarketAlertEngine()
        snapshots = [
            snapshot("sh000001", "上证指数", 99.2, self.start, change_pct=-0.8),
            snapshot("sz399001", "深证成指", 99.1, self.start, change_pct=-0.9),
            snapshot("sz399006", "创业板指", 100.1, self.start, change_pct=0.1),
        ]

        self.assertIsNone(engine.check_correlation(snapshots))

    def test_correlation_conditions_config_overrides_defaults(self):
        """correlation_conditions 配置键必须真正生效。"""
        config = {
            'correlation_conditions': {
                'min_falling_count': 2,
                'min_falling_pct': -0.5,
                'min_avg_pct': -0.3,
                'severe_single_pct': -0.9,
            }
        }
        snapshots = [
            snapshot("sh000001", "上证指数", 99.45, self.start, change_pct=-0.55),
            snapshot("sz399001", "深证成指", 99.4, self.start, change_pct=-0.6),
            snapshot("sz399006", "创业板指", 100.1, self.start, change_pct=0.1),
        ]

        # 默认阈值下不满足（无指数达 -0.8%），配置后满足（2 个 ≤-0.5% 且均值 ≤-0.3%）
        self.assertIsNone(MarketAlertEngine().check_correlation(snapshots))
        alert = MarketAlertEngine(config).check_correlation(snapshots)
        self.assertIsNotNone(alert)
        # 配置阈值只改变“是否共振”，级别仍按平均跌幅 -1.5% 分级。
        self.assertEqual(alert.level, AlertLevel.WARNING)
        self.assertEqual(alert.extra_info['falling_count'], 2)

        # severe_single_pct 同样走配置：全跌且其一 ≤-0.9% 即触发条件二。
        # 快照刻意只有一个指数达 min_falling_pct，条件一不成立，
        # 从而单独验证条件二的 severe_single_pct 生效。
        severe_snapshots = [
            snapshot("sh000001", "上证指数", 99.05, self.start, change_pct=-0.95),
            snapshot("sz399001", "深证成指", 99.8, self.start, change_pct=-0.2),
            snapshot("sz399006", "创业板指", 99.6, self.start, change_pct=-0.4),
        ]
        # 默认引擎下 -0.95 不到 -1.2%，条件二不成立；条件一也只有一个指数
        # 达 -0.8%，不成立
        self.assertIsNone(MarketAlertEngine().check_correlation(severe_snapshots))
        self.assertIsNotNone(
            MarketAlertEngine(config).check_correlation(severe_snapshots)
        )

    def test_speed_threshold_config_applies_to_speed_correlation(self):
        """speed_thresholds[WARNING] 配置应同步作用于多指数同窗急跌判定。"""
        config = {
            'speed_thresholds': {
                AlertLevel.WARNING: -0.3,
                AlertLevel.DANGER: -0.8,
                AlertLevel.CRASH: -1.2,
            }
        }
        first = [
            snapshot("sh000001", "上证指数", 100.0, self.start, change_pct=-0.1),
            snapshot("sz399001", "深证成指", 100.0, self.start, change_pct=0.1),
        ]
        current = [
            snapshot(
                "sh000001", "上证指数", 99.65,
                self.start + timedelta(minutes=5), change_pct=-0.35,
            ),
            snapshot(
                "sz399001", "深证成指", 99.65,
                self.start + timedelta(minutes=5), change_pct=-0.35,
            ),
        ]

        def correlation_for(engine):
            for item in first:
                engine.update(item)
            for item in current:
                engine.update(item)
            return engine.check_speed_correlation(current)

        # 默认 -0.5 阈值下 -0.35 不构成同窗急跌；配置 -0.3 后应触发
        self.assertIsNone(correlation_for(MarketAlertEngine()))
        alert = correlation_for(MarketAlertEngine(config))
        self.assertIsNotNone(alert)
        self.assertEqual(alert.level, AlertLevel.DANGER)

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

    def test_severe_single_index_speed_drop_upgrades_to_crash(self):
        """5 分钟跌幅达 speed_thresholds 的 CRASH 值（-1.2%）时用 CRASH 级。"""
        engine = MarketAlertEngine()
        engine.update(
            snapshot("sz399006", "创业板指", 100.0, self.start, change_pct=0.5)
        )
        alerts = engine.update(
            snapshot(
                "sz399006", "创业板指", 98.7,
                self.start + timedelta(minutes=5), change_pct=-0.8,
            )
        )

        self.assertEqual(len(alerts), 1)
        alert = alerts[0]
        self.assertEqual(alert.alert_type, "speed_index_risk")
        self.assertEqual(alert.level, AlertLevel.CRASH)
        self.assertIn("严重急跌", alert.title)
        self.assertEqual(alert.icon, "🛑")

    def test_speed_drop_below_crash_band_stays_warning(self):
        """5 分钟跌幅在 -0.8%~-1.2% 之间仍是 WARNING（保守不升 DANGER）。"""
        engine = MarketAlertEngine()
        engine.update(
            snapshot("sz399006", "创业板指", 100.0, self.start, change_pct=0.5)
        )
        alerts = engine.update(
            snapshot(
                "sz399006", "创业板指", 99.1,
                self.start + timedelta(minutes=5), change_pct=-0.3,
            )
        )

        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0].level, AlertLevel.WARNING)
        self.assertIn("急跌风险", alerts[0].title)

    def test_volume_pending_does_not_fire_on_negligible_next_drop(self):
        """上一窗挂起 pending 后，下一窗 -0.02% 微跌视为已企稳，不触发急跌延续。"""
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
        # 风险窗（-0.6% 且 1.5 倍放量）只挂起 pending，不发提醒
        self.assertEqual(first, [])
        self.assertIsNotNone(engine._states[code].speed_volume_pending)

        # 99.398 对 99.4 约 -0.02%：仍在跌但跌幅可忽略
        follow = engine.update(
            snapshot(code, "创业板指", 99.398, follow_time, volume=36.0)
        )
        # 微跌不算"未企稳"：不发急跌延续，且 pending 被清除
        self.assertEqual(follow, [])
        self.assertIsNone(engine._states[code].speed_volume_pending)


if __name__ == "__main__":
    unittest.main()
