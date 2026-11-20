#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主力近日意图：只做量价行为推断，规则要能解释且不升级成交易指令。"""

import unittest

from capital_intent import format_intent, infer


def _stock(**changes):
    value = {
        "price": 10.0,
        "ma20": 9.8,
        "price_change": 0.0,
        "volume_ratio": 1.0,
        "relative_strength": 0.0,
        "obv_change": 0.0,
        "volume_price_tag": "",
        "price_position": {"location_key": "MID"},
        "entry_structure": {
            "trend_weak": False,
            "trend_assessment": {"short_trend": "横盘震荡"},
            "high_position": {"state": "非高位"},
        },
        "opening": {"structure": "平开震荡"},
    }
    value.update(changes)
    return value


class CapitalIntentTests(unittest.TestCase):
    def test_expand_up_with_obv_support_is_markup(self):
        intent = infer(_stock(
            price_change=3.1, volume_ratio=1.7, obv_change=800,
            relative_strength=4.0, volume_price_tag="放量上涨",
        ))
        self.assertEqual(intent.label, "偏拉升")
        self.assertIn("OBV20日改善", intent.basis)

    def test_high_open_fade_on_expand_volume_is_distribution(self):
        intent = infer(_stock(
            price_change=-2.4, volume_ratio=1.8, obv_change=-500,
            price_position={"location_key": "HIGH"},
            opening={"structure": "高开低走（现价较开盘-4.0%）"},
            volume_price_tag="放量下跌",
        ))
        self.assertEqual(intent.label, "偏派发")

    def test_low_level_shrink_with_obv_improvement_is_absorption(self):
        intent = infer(_stock(
            price=9.1, ma20=9.8, price_change=-1.2, volume_ratio=0.55,
            obv_change=300, relative_strength=0.5,
            price_position={"location_key": "LOW"},
            volume_price_tag="缩量阴跌",
            entry_structure={"trend_weak": True},
        ))
        self.assertEqual(intent.label, "偏承接")

    def test_strong_relative_strength_pullback_is_washout(self):
        intent = infer(_stock(
            price=9.1, ma20=9.8, price_change=-1.0, volume_ratio=0.6,
            obv_change=0, relative_strength=5.2,
            volume_price_tag="缩量回调",
            entry_structure={"trend_weak": True},
        ))
        self.assertEqual(intent.label, "偏洗盘")

    def test_obv_and_relative_strength_breakdown_is_retreat(self):
        intent = infer(_stock(
            price=9.1, ma20=9.8, price_change=-2.8, volume_ratio=1.0,
            obv_change=-800, relative_strength=-6.0,
            volume_price_tag="放量下跌",
            entry_structure={"trend_weak": True},
        ))
        self.assertEqual(intent.label, "偏撤离")

    def test_positive_obv_below_ma20_is_absorption_not_generic_weakness(self):
        intent = infer(_stock(
            price=9.1, ma20=9.8, price_change=2.1, volume_ratio=1.5,
            obv_change=600, relative_strength=2.5,
            volume_price_tag="放量上涨",
            entry_structure={"trend_weak": True},
        ))
        self.assertEqual(intent.label, "偏承接")

    def test_missing_inputs_are_explicit(self):
        intent = infer({})
        self.assertEqual(intent.label, "数据不足")
        self.assertIn("数据不足", format_intent(intent))

    def test_formatted_label_states_window_and_is_an_inference(self):
        text = format_intent(infer(_stock(
            price_change=2.0, volume_ratio=1.5, obv_change=100,
            relative_strength=3.0, volume_price_tag="放量上涨",
        )))
        self.assertIn("主力意图（近20日）：偏拉升", text)


if __name__ == "__main__":
    unittest.main()
