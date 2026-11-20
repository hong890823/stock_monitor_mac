#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""量价信号测试。

锁住两件关键行为：
1. 价涨 + 量能中性（0.8 < 量比 < 1.3）→ 「量稳上涨」族，
   绝不能贴「放量滞涨」标签（量没放、价在涨，语义相反）；
2. 真正的「放量滞涨」（量比 ≥ 1.3 且价走平）标签保留。
"""

import unittest

from volume_price import VolumePrice, VolumePriceSignal, tag as vp_tag


class TestSteadyUpQuadrant(unittest.TestCase):
    """价涨 + 量能中性 → 量稳上涨族。"""

    def test_neutral_volume_with_rise_is_steady_up(self):
        # vr=1.0、涨幅 1% → 量稳上涨，标签里不出现「滞涨」
        signal = VolumePrice.of(1.0, 1.0)
        self.assertIs(signal, VolumePriceSignal.STEADY_UP)
        self.assertEqual(vp_tag(signal), "量稳上涨")
        self.assertNotIn("滞涨", vp_tag(signal))

    def test_neutral_volume_with_rise_by_location(self):
        cases = [
            ({"location": "LOW"}, 1.0, VolumePriceSignal.STEADY_UP_LOW),
            (
                {"location": "LOW", "rebound_from_low": 0.15},
                1.0,
                VolumePriceSignal.STEADY_UP_REBOUND,
            ),
            ({"location": "HIGH"}, 1.0, VolumePriceSignal.STEADY_UP_HIGH),
            ({}, 1.0, VolumePriceSignal.STEADY_UP),
        ]
        for context, change_pct, expected in cases:
            with self.subTest(context=context):
                signal = VolumePrice.of(1.0, change_pct, context)
                self.assertIs(signal, expected)
                self.assertNotIn("滞涨", vp_tag(signal))

    def test_neutral_volume_band_boundaries(self):
        # 0.8 < vr < 1.3 都算量能中性；边界值 0.8/1.3 归缩量/放量
        for vr in (0.9, 1.0, 1.1, 1.29):
            with self.subTest(vr=vr):
                signal = VolumePrice.of(vr, 1.0)
                self.assertIs(signal, VolumePriceSignal.STEADY_UP)
        self.assertIs(VolumePrice.of(1.3, 1.0), VolumePriceSignal.EXPAND_UP)
        self.assertIs(VolumePrice.of(0.8, 1.0), VolumePriceSignal.SHRINK_UP)


class TestFlatExpandKept(unittest.TestCase):
    """真正的「放量滞涨」（vr ≥ 1.3 且价走平）标签保留。"""

    def test_flat_price_with_expand_volume_is_still_stalled(self):
        # 涨跌幅在 ±0.5% 以内 + 量比 1.5 → 放量滞涨族
        self.assertIs(VolumePrice.of(1.5, 0.2), VolumePriceSignal.EXPAND_FLAT)
        self.assertEqual(vp_tag(VolumePrice.of(1.5, 0.2)), "放量滞涨")
        self.assertIs(
            VolumePrice.of(1.5, 0.2, {"location": "LOW"}),
            VolumePriceSignal.EXPAND_FLAT_LOW,
        )
        self.assertIs(
            VolumePrice.of(1.5, 0.2, {"location": "HIGH"}),
            VolumePriceSignal.EXPAND_FLAT_HIGH,
        )

    def test_flat_price_with_expand_volume_after_rebound(self):
        signal = VolumePrice.of(
            1.5, 0.2, {"location": "LOW", "rebound_from_low": 0.15}
        )
        self.assertIs(signal, VolumePriceSignal.EXPAND_FLAT_REBOUND)

    def test_flat_price_with_neutral_or_shrink_volume_is_neutral(self):
        # 价走平 + 量能中性/缩量 → 无信号（原行为保持）
        self.assertIs(VolumePrice.of(1.0, 0.2), VolumePriceSignal.NEUTRAL)
        self.assertIs(VolumePrice.of(0.5, 0.2), VolumePriceSignal.NEUTRAL)
        self.assertEqual(vp_tag(VolumePrice.of(1.0, 0.2)), "")


class TestOtherQuadrantsUnchanged(unittest.TestCase):
    """放量上涨 / 缩量 / 下跌分支行为不变。"""

    def test_expand_up_and_shrink_up(self):
        self.assertIs(VolumePrice.of(1.5, 2.0), VolumePriceSignal.EXPAND_UP)
        self.assertIs(
            VolumePrice.of(1.5, 2.0, {"location": "HIGH"}),
            VolumePriceSignal.EXPAND_UP_HIGH,
        )
        self.assertIs(VolumePrice.of(0.5, 2.0), VolumePriceSignal.SHRINK_UP)
        self.assertIs(
            VolumePrice.of(0.5, 2.0, {"location": "HIGH"}),
            VolumePriceSignal.SHRINK_UP_HIGH,
        )

    def test_down_branches(self):
        self.assertIs(VolumePrice.of(1.5, -1.0), VolumePriceSignal.EXPAND_DOWN)
        self.assertIs(VolumePrice.of(1.5, -3.5), VolumePriceSignal.EXPAND_CRASH)
        self.assertIs(VolumePrice.of(0.5, -1.0), VolumePriceSignal.SHRINK_DOWN)
        self.assertIs(VolumePrice.of(0.5, -3.5), VolumePriceSignal.SHRINK_CRASH)
        # 下跌 + 量能中性 → 无信号
        self.assertIs(VolumePrice.of(1.0, -1.0), VolumePriceSignal.NEUTRAL)

    def test_missing_data_is_neutral(self):
        self.assertIs(VolumePrice.of(None, 1.0), VolumePriceSignal.NEUTRAL)
        self.assertIs(VolumePrice.of(1.0, 0.0), VolumePriceSignal.NEUTRAL)


class TestEnumConsumption(unittest.TestCase):
    """下游消费路径兼容：按成员名反查（stock_analysis 的用法）。"""

    def test_name_roundtrip_for_all_members(self):
        # VolumePriceSignal[signal.name] 是 stock_analysis 还原信号的路径，
        # 新增成员必须都能走通
        for signal in VolumePriceSignal:
            with self.subTest(signal=signal.name):
                self.assertIs(VolumePriceSignal[signal.name], signal)
                if signal is not VolumePriceSignal.NEUTRAL:
                    self.assertTrue(vp_tag(signal))  # 非空标签


if __name__ == "__main__":
    unittest.main()
