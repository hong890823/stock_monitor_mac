"""分层回踩锚点与追高劝阻的单测。

覆盖策略文档（docs/strategies/分层回踩与分批进场执行策略.md）第三节锚点分层、
第五节追高劝阻的判定核心，以及 holding_opportunities / intraday_tactics 的接入回归。
"""

import unittest

from holding_opportunities import build_price_window
from pullback_anchor_policy import (
    CHASE_3D_GAIN_PCT,
    CHASE_YANG_PCT,
    STATE_NORMAL,
    STATE_STRONG,
    STATE_WEAK,
    assess_pullback_anchor,
    chase_blocker,
    format_anchor_line,
)


def strong_anchor(**overrides):
    """S 态基线：上行 M20 12.0，前高 13.0 低于现价 15.0，强于大盘。"""
    params = dict(
        price=15.0, ma20=12.0, ma20_prev=11.5, prior_high=13.0, low20=11.04,
        stop_price=13.5, relative_strength=32.0, trend_weak=False,
        major_trend_down=False,
    )
    params.update(overrides)
    return assess_pullback_anchor(**params)


class AnchorStateTests(unittest.TestCase):
    def test_strong_state_uses_higher_of_ma20_and_prior_high(self):
        anchor = strong_anchor()
        self.assertEqual(anchor.state, STATE_STRONG)
        self.assertEqual(anchor.kind, "PRIOR_HIGH")
        self.assertEqual(anchor.price, 13.0)  # 前高高于 M20，取较高者

    def test_strong_state_falls_back_to_ma20_when_prior_high_unreachable(self):
        # 前高 15.5 已在现价 15.0 之上（突破失败回落），前高变阻力不再是回踩目标
        anchor = strong_anchor(prior_high=15.5)
        self.assertEqual(anchor.kind, "MA20")
        self.assertEqual(anchor.price, 12.0)

    def test_strong_state_band_and_invalidation(self):
        anchor = strong_anchor()
        self.assertEqual(anchor.band_pct, 2.5)  # PULLBACK_NEAR_PCT 复用
        # 深度失效线 = max(止损 13.5, 20日低 11.04) → 13.5（早失效、偏保守）
        self.assertEqual(anchor.invalidation, 13.5)
        self.assertEqual(anchor.deep_reference, 11.04)

    def test_invalidation_takes_higher_of_stop_and_low20(self):
        anchor = strong_anchor(stop_price=10.0)
        self.assertEqual(anchor.invalidation, 11.04)  # 20日低更高 → 早失效

    def test_normal_state_keeps_low20_anchor(self):
        anchor = strong_anchor(ma20_prev=12.5)  # M20 走平/下行
        self.assertEqual(anchor.state, STATE_NORMAL)
        self.assertEqual(anchor.price, 11.04)
        self.assertEqual(anchor.band_pct, 1.5)  # 现行可补区间口径

    def test_normal_state_when_below_ma20(self):
        anchor = strong_anchor(price=11.5)
        self.assertEqual(anchor.state, STATE_NORMAL)

    def test_normal_state_when_relative_strength_not_positive(self):
        anchor = strong_anchor(relative_strength=-4.5)
        self.assertEqual(anchor.state, STATE_NORMAL)
        self.assertFalse(anchor.degraded)

    def test_weak_state_suppresses_anchor_on_trend_weak(self):
        anchor = strong_anchor(trend_weak=True)
        self.assertEqual(anchor.state, STATE_WEAK)
        self.assertFalse(anchor.ready)

    def test_weak_state_suppresses_anchor_on_major_trend_down(self):
        anchor = strong_anchor(major_trend_down=True)
        self.assertEqual(anchor.state, STATE_WEAK)
        self.assertFalse(anchor.ready)

    def test_missing_relative_strength_degrades_to_low20(self):
        # 缺数据不猜：不判 S，退化 N 锚并标注
        anchor = strong_anchor(relative_strength=None)
        self.assertEqual(anchor.state, STATE_NORMAL)
        self.assertEqual(anchor.price, 11.04)
        self.assertTrue(anchor.degraded)

    def test_missing_ma20_degrades_to_low20(self):
        anchor = strong_anchor(ma20=None, ma20_prev=None)
        self.assertEqual(anchor.price, 11.04)
        self.assertTrue(anchor.degraded)

    def test_missing_low20_gives_no_anchor(self):
        anchor = strong_anchor(low20=None)
        self.assertFalse(anchor.ready)
        self.assertTrue(anchor.degraded)


class ChaseBlockerTests(unittest.TestCase):
    def test_three_day_gain_blocks(self):
        reason = chase_blocker(change_3d_pct=CHASE_3D_GAIN_PCT)
        self.assertIsNotNone(reason)
        self.assertIn("不追", reason)

    def test_bias_blocks(self):
        reason = chase_blocker(bias_pct=8.0)
        self.assertIsNotNone(reason)

    def test_big_yang_blocks_only_with_volume(self):
        self.assertIsNotNone(chase_blocker(change_pct=CHASE_YANG_PCT, volume_ratio=1.5))
        self.assertIsNone(chase_blocker(change_pct=CHASE_YANG_PCT, volume_ratio=1.0))

    def test_missing_data_skips_rather_than_guesses(self):
        self.assertIsNone(chase_blocker())
        self.assertIsNone(chase_blocker(change_3d_pct=11.9, bias_pct=7.9, change_pct=4.9))

    def test_does_not_block_selling_context(self):
        # 追高劝阻只在买入建议链路被调用；这里验证负涨幅不触发
        self.assertIsNone(chase_blocker(change_3d_pct=-5.0, bias_pct=1.0, change_pct=-3.0))


class FormatAnchorLineTests(unittest.TestCase):
    def test_strong_anchor_line_shows_price_range_not_math(self):
        line = format_anchor_line(strong_anchor().to_dict())
        # 直接给回踩买点区间（锚 13.0 ±2.5% = 12.67~13.32），不让用户算
        self.assertIn("回踩买点 12.67~13.32", line)
        self.assertIn("前高平台 13.00", line)
        self.assertNotIn("±", line)
        self.assertIn("失效 13.50", line)
        self.assertIn("20日低 11.04（不是买点）", line)

    def test_empty_or_invalid_anchor_returns_empty(self):
        self.assertEqual(format_anchor_line(None), "")
        self.assertEqual(format_anchor_line({"price": 0}), "")


class BuildPriceWindowAnchorTests(unittest.TestCase):
    """holding_opportunities 接入回归：S 态锚上移，N 态维持旧口径。"""

    def setUp(self):
        from types import SimpleNamespace
        self.SimpleNamespace = SimpleNamespace
        self.position = dict(code='sh600001', name='甲', quantity=1000, cost=12)
        self.portfolio = dict(total_capital=100000, available_capital=10000, max_position_pct=20)
        self.rec = SimpleNamespace(selected=True, probe=False, shares=300, stop_price=9.5,
                                   missing=(), assessment_error=False)

    def test_strong_anchor_moves_window_up(self):
        technical = dict(
            support=10, resistance=18,
            pullback_anchor=dict(state='S', kind='PRIOR_HIGH', label='前高平台',
                                 price=13.0, band_pct=2.5, invalidation=12.0,
                                 deep_reference=10, degraded=False),
        )
        window = build_price_window(self.position, self.portfolio, self.rec, technical)
        self.assertTrue(window['ready'], window.get('reason'))
        self.assertGreater(window['lower'], 12.0)  # 窗口在锚点带内，不再是 20 日低
        self.assertLessEqual(window['upper'], 13.0 * 1.025 + 0.005)
        self.assertEqual(window['anchor_price'], 13.0)

    def test_strong_anchor_promotes_stop_to_deep_invalidation(self):
        technical = dict(
            support=10, resistance=18,
            pullback_anchor=dict(state='S', kind='MA20', label='上行M20',
                                 price=13.0, band_pct=2.5, invalidation=12.0,
                                 deep_reference=10, degraded=False),
        )
        window = build_price_window(self.position, self.portfolio, self.rec, technical)
        self.assertTrue(window['ready'], window.get('reason'))
        # 深度失效线 12.0 高于止损 9.5 → 提升为窗口失效线（早失效）
        self.assertEqual(window['stop'], 12.0)

    def test_normal_state_keeps_legacy_window(self):
        legacy = build_price_window(self.position, self.portfolio, self.rec,
                                    dict(support=10, resistance=12))
        with_anchor = build_price_window(
            self.position, self.portfolio, self.rec,
            dict(support=10, resistance=12,
                 pullback_anchor=dict(state='N', kind='LOW20', label='20日低',
                                      price=10, band_pct=1.5, invalidation=10,
                                      deep_reference=10, degraded=False)),
        )
        self.assertTrue(legacy['ready'])
        self.assertEqual(legacy['lower'], with_anchor['lower'])
        self.assertEqual(legacy['upper'], with_anchor['upper'])

    def test_weak_state_rejects_window(self):
        technical = dict(
            support=10, resistance=12,
            pullback_anchor=dict(state='W', kind='NONE', label='无锚',
                                 price=0, band_pct=0, invalidation=11,
                                 deep_reference=10, degraded=False),
        )
        window = build_price_window(self.position, self.portfolio, self.rec, technical)
        self.assertFalse(window['ready'])
        self.assertIn('趋势转弱', window['reason'])

    def test_strong_anchor_without_stop_below_anchor_is_rejected(self):
        rec = self.SimpleNamespace(**vars(self.rec))
        rec.stop_price = 14.0  # 止损高于锚点 13.0，结构不可信
        technical = dict(
            support=10, resistance=15,
            pullback_anchor=dict(state='S', kind='MA20', label='上行M20',
                                 price=13.0, band_pct=2.5, invalidation=14.0,
                                 deep_reference=10, degraded=False),
        )
        window = build_price_window(self.position, self.portfolio, rec, technical)
        self.assertFalse(window['ready'])


class IntradayPullbackZoneTests(unittest.TestCase):
    """intraday_tactics 接入回归：S 态触发带上移，W 态不给回踩信号。"""

    def setUp(self):
        from intraday_tactics import IntradayTactics
        self.tactics = IntradayTactics()

    def evaluate(self, **overrides):
        kwargs = dict(
            code="sh600519", name="贵州茅台", price=12.9,
            change_pct=-1.0, volume_ratio=0.8, limit_pct=10.0,
            support=10.0, resistance=15.0, score=3, quantity=0,
        )
        kwargs.update(overrides)
        return self.tactics.evaluate(**kwargs)

    def test_strong_anchor_triggers_at_anchor_not_low20(self):
        # 现价 12.9 距 20 日低 10.0 有 29%，旧口径永不触发；
        # S 态锚 13.0±max(2.5%, ATR带) 内 → 触发回踩观察
        signal = self.evaluate(
            pullback_anchor=dict(state='S', kind='PRIOR_HIGH', label='前高平台',
                                 price=13.0, band_pct=2.5, invalidation=12.0,
                                 deep_reference=10, degraded=False),
        )
        self.assertIsNotNone(signal)
        self.assertIn("前高平台13.00", signal.body)

    def test_legacy_call_without_anchor_keeps_old_band(self):
        signal = self.evaluate(price=10.05)
        self.assertIsNotNone(signal)  # 旧支撑带 10.0~10.2 内
        signal_far = self.evaluate(price=12.9)
        self.assertIsNone(signal_far)  # 无锚点时 12.9 不触发

    def test_weak_state_suppresses_pullback_signal(self):
        signal = self.evaluate(
            pullback_anchor=dict(state='W', kind='NONE', label='无锚',
                                 price=0, band_pct=0, invalidation=11,
                                 deep_reference=10, degraded=False),
        )
        self.assertIsNone(signal)


if __name__ == "__main__":
    unittest.main()
