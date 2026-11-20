import unittest

from intraday_tactics import IntradaySignalType
from signal_confidence import (
    SignalConfidence,
    TickSnapshot,
    signal_success_direction,
)


def _history_of_prices(prices):
    """按给定价格序列构造 tick 历史（价格逐项变化）。"""
    return [
        TickSnapshot(
            timestamp=float(index),
            price=price,
            change_pct=0.0,
            volume_ratio=1.0,
        )
        for index, price in enumerate(prices)
    ]


class TestSignalConfidence(unittest.TestCase):
    def test_high_turnover_caution_uses_upward_momentum(self):
        evaluator = SignalConfidence()
        history = [
            TickSnapshot(
                timestamp=float(index),
                price=10.0 + index * 0.1,
                change_pct=1.0,
                volume_ratio=1.5,
            )
            for index in range(4)
        ]

        momentum = evaluator._calculate_momentum(
            history,
            IntradaySignalType.T_HOLD_CAUTION,
            current_price=10.3,
        )

        self.assertEqual(momentum, 1.0)


class TestTwoCalibers(unittest.TestCase):
    """锁定「条件持续口径」与「触发后结果口径」是两个并存的维度。

    这是设计行为（不是矛盾）：动量看信号条件是否在延续，成功率看触发后
    价格是否朝盈利方向走。见 signal_confidence 模块 docstring 的口径说明。
    """

    def test_t_buy_momentum_follows_condition_persistence_direction(self):
        # T_BUY「回踩接回」：价格持续回落 → 回踩条件在延续 → 动量满分（条件持续口径）
        evaluator = SignalConfidence()
        history = _history_of_prices([10.0, 9.9, 9.8, 9.7, 9.6, 9.5])

        momentum = evaluator._calculate_momentum(
            history,
            IntradaySignalType.T_BUY,
            current_price=9.5,
        )

        self.assertEqual(momentum, 1.0)

    def test_t_buy_momentum_and_success_direction_disagree_on_downmove(self):
        # 同一走势两个口径给出相反评价：价格阴跌时
        # - 动量（条件持续口径）：T_BUY 条件延续 → 1.0
        # - 成功方向（触发后结果口径）：T_BUY 成功 = 触发后上涨 → +1
        evaluator = SignalConfidence()
        history = _history_of_prices([10.0, 9.9, 9.8, 9.7, 9.6, 9.5])

        momentum = evaluator._calculate_momentum(
            history,
            IntradaySignalType.T_BUY,
            current_price=9.5,
        )
        direction = signal_success_direction(IntradaySignalType.T_BUY)

        self.assertEqual(momentum, 1.0)
        self.assertEqual(direction, 1)
        # 阴跌走势：动量口径成功（条件延续），触发后结果口径失败（没涨）

    def test_t_sell_momentum_follows_condition_persistence_direction(self):
        # T_SELL「冲高做T」：价格持续上涨 → 冲高条件在延续 → 动量满分
        evaluator = SignalConfidence()
        history = _history_of_prices([10.0, 10.1, 10.2, 10.3, 10.4, 10.5])

        momentum = evaluator._calculate_momentum(
            history,
            IntradaySignalType.T_SELL,
            current_price=10.5,
        )

        self.assertEqual(momentum, 1.0)

    def test_signal_success_direction_mapping(self):
        # 触发后结果口径的方向映射
        for signal_type, expected in [
            (IntradaySignalType.BREAKOUT, 1),
            (IntradaySignalType.RECLAIM_SUPPORT, 1),
            (IntradaySignalType.T_BUY, 1),
            (IntradaySignalType.PULLBACK, 1),
            (IntradaySignalType.BREAK_SUPPORT, -1),
            (IntradaySignalType.EXIT_RISK, -1),
            (IntradaySignalType.EXIT_WINDOW, -1),
            (IntradaySignalType.T_SELL, -1),
            (IntradaySignalType.TREND_WEAK, -1),
        ]:
            with self.subTest(signal_type=signal_type):
                self.assertEqual(signal_success_direction(signal_type), expected)

        # 无明确方向的信号返回 None
        self.assertIsNone(signal_success_direction(IntradaySignalType.T_HOLD))
        self.assertIsNone(signal_success_direction(IntradaySignalType.T_HOLD_LEADER))
        self.assertIsNone(signal_success_direction(IntradaySignalType.T_HOLD_CAUTION))


class TestVolumeConsistency(unittest.TestCase):
    """量能一致性按信号方向取口径（无量假突破不再拿满一致性分）。"""

    @staticmethod
    def _history_of_volumes(volumes):
        return [
            TickSnapshot(
                timestamp=float(index),
                price=10.0,
                change_pct=0.0,
                volume_ratio=volume,
            )
            for index, volume in enumerate(volumes)
        ]

    def test_expand_signal_scores_stable_low_volume_as_low(self):
        # 量比稳定地低：旧口径（变异系数）会给满分、虚高无量假突破的置信度；
        # 新口径按「放量占比」打分 → 0 分，确认轮数不被砍
        evaluator = SignalConfidence()
        history = self._history_of_volumes([0.4, 0.41, 0.4, 0.42, 0.4])
        score = evaluator._calculate_volume_consistency(
            history, IntradaySignalType.BREAKOUT
        )
        self.assertEqual(score, 0.0)

    def test_expand_signal_scores_sustained_expansion_as_high(self):
        evaluator = SignalConfidence()
        history = self._history_of_volumes([1.5, 1.6, 1.5, 1.55, 1.6])
        score = evaluator._calculate_volume_consistency(
            history, IntradaySignalType.BREAKOUT
        )
        self.assertEqual(score, 1.0)

    def test_shrink_signal_scores_quiet_pullback_as_high(self):
        # 缩量回踩（T_BUY/PULLBACK）：量比回落到 ≤1.0 的占比即「一致」
        evaluator = SignalConfidence()
        history = self._history_of_volumes([0.7, 0.65, 0.7, 0.68])
        score = evaluator._calculate_volume_consistency(
            history, IntradaySignalType.T_BUY
        )
        self.assertEqual(score, 1.0)

    def test_volume_neutral_signal_keeps_stability_measure(self):
        # 无量能要求的信号（如趋势转弱）沿用波动一致性：量比稳定即高分
        evaluator = SignalConfidence()
        history = self._history_of_volumes([1.0, 1.01, 1.0, 1.0])
        score = evaluator._calculate_volume_consistency(
            history, IntradaySignalType.TREND_WEAK
        )
        self.assertGreater(score, 0.9)

    def test_low_volume_expansion_lowers_breakout_confidence(self):
        # 端到端口径：同样的价格走势，无量历史下 BREAKOUT 置信度更低
        # （确认轮数只会更多或持平，不会被虚高砍掉）
        evaluator = SignalConfidence()
        snapshots = [
            (10.0 + index * 0.1, volume)
            for index, volume in enumerate([0.45] * 12)
        ]
        self._inject_history(
            evaluator, "sh600000",
            [
                TickSnapshot(
                    timestamp=float(index), price=price,
                    change_pct=1.0, volume_ratio=volume,
                )
                for index, (price, volume) in enumerate(snapshots)
            ],
        )
        quiet_confidence = evaluator.calculate_confidence(
            "sh600000", IntradaySignalType.BREAKOUT, 11.1, {}
        )

        self._inject_history(
            evaluator, "sh600000",
            [
                TickSnapshot(
                    timestamp=float(index), price=10.0 + index * 0.1,
                    change_pct=1.0, volume_ratio=1.6,
                )
                for index in range(12)
            ],
        )
        loud_confidence = evaluator.calculate_confidence(
            "sh600000", IntradaySignalType.BREAKOUT, 11.1, {}
        )
        self.assertLess(quiet_confidence, loud_confidence)

    def test_daily_reset_clears_tick_history_but_keeps_signal_records(self):
        evaluator = SignalConfidence()
        evaluator._history["sh600000"] = _history_of_prices([10.0, 10.1])
        evaluator._last_record_time["sh600000"] = 123.0
        evaluator._signal_records["sh600000"] = ["kept"]
        evaluator.reset_daily()
        self.assertNotIn("sh600000", evaluator._history)
        self.assertNotIn("sh600000", evaluator._last_record_time)
        self.assertEqual(evaluator._signal_records["sh600000"], ["kept"])

    @staticmethod
    def _inject_history(evaluator, code, snapshots):
        evaluator._history[code] = snapshots


if __name__ == "__main__":
    unittest.main()
