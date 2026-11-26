#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import unittest

from support_validity import (
    VIA_ANCHOR_S,
    VIA_NONE,
    VIA_TOUCH_RULE,
    assess_support_validity,
)


def bars(*rows):
    """rows: (low, close) 序列。"""
    return [{"low": low, "close": close} for low, close in rows]


class SupportValidityTests(unittest.TestCase):
    def test_two_touches_without_close_below_is_valid(self):
        result = assess_support_validity(
            support=10.0,
            bars=bars((10.0, 10.5), (10.2, 10.6), (11.0, 11.2), (10.02, 10.8)),
        )
        self.assertTrue(result.valid)
        self.assertEqual(result.via, VIA_TOUCH_RULE)
        self.assertEqual(result.touches, 2)
        self.assertFalse(result.closed_below)

    def test_single_touch_is_invalid(self):
        result = assess_support_validity(
            support=10.0,
            bars=bars((10.0, 10.5), (11.0, 11.2), (11.5, 11.6)),
        )
        self.assertFalse(result.valid)
        self.assertEqual(result.touches, 1)

    def test_close_below_breaks_validity_even_with_touches(self):
        result = assess_support_validity(
            support=10.0,
            bars=bars((10.0, 10.5), (10.1, 10.4), (11.0, 9.8)),
        )
        self.assertFalse(result.valid)
        self.assertTrue(result.closed_below)

    def test_anchor_state_s_is_valid_without_touches(self):
        result = assess_support_validity(
            support=10.0, bars=bars((11.0, 11.2), (11.5, 11.6)), anchor_state="S",
        )
        self.assertTrue(result.valid)
        self.assertEqual(result.via, VIA_ANCHOR_S)

    def test_touch_rule_applies_even_with_other_anchor_states(self):
        result = assess_support_validity(
            support=10.0,
            bars=bars((10.0, 10.5), (9.98, 10.4), (11.0, 11.1)),
            anchor_state="N",
        )
        self.assertTrue(result.valid)
        self.assertEqual(result.via, VIA_TOUCH_RULE)

    def test_insufficient_data_is_invalid(self):
        for support, sample_bars in (
            (0, bars((10.0, 10.5), (10.0, 10.5))),
            (-1, bars((10.0, 10.5), (10.0, 10.5))),
            (None, bars((10.0, 10.5), (10.0, 10.5))),
            (10.0, [({}, {})]),
            (10.0, bars((10.0, 10.5))),
        ):
            with self.subTest(support=support, bars=sample_bars):
                result = assess_support_validity(support=support, bars=sample_bars)
                self.assertFalse(result.valid)
                self.assertEqual(result.via, VIA_NONE)
                self.assertIn("数据不足", result.reason)

    def test_boundary_values_count_touch_and_strict_break(self):
        # low == support*1.005 算触及（含等于）；close == support*0.995 不算收破（严格小于）
        result = assess_support_validity(
            support=10.0,
            bars=bars((10.05, 10.5), (10.1, 9.95), (10.05, 10.4)),
        )
        self.assertTrue(result.valid)
        self.assertEqual(result.touches, 2)
        self.assertFalse(result.closed_below)

    def test_window_limits_scan_to_last_n_bars(self):
        # 早于窗口的收破不计
        early_break = bars(*([(11.0, 9.0)] * 20 + [(10.0, 10.5), (10.0, 10.6)]))
        result = assess_support_validity(support=10.0, bars=early_break, window=2)
        self.assertTrue(result.valid)

    def test_to_dict_shape(self):
        result = assess_support_validity(
            support=10.0, bars=bars((10.0, 10.5), (10.1, 10.4)),
        ).to_dict()
        self.assertEqual(
            set(result), {"valid", "via", "touches", "closed_below", "reason"}
        )


if __name__ == "__main__":
    unittest.main()
