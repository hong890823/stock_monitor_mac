#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""seal_quality_score 筹码维度并入总分（五维归一化）的单元测试。"""

import unittest

from limit_up_policy import _chip_points, rank_limit_up, seal_quality_score


def stock(**overrides):
    row = {
        "code": "x",
        "source": "EASTMONEY_LIMIT_POOL",
        "limit_streak": 1,
        "open_count": 1,
        "seal_to_float_pct": 2.0,
        "seal_to_turnover_pct": 30.0,
        "change_pct": 10.0,
    }
    row.update(overrides)
    return row


def chip(**overrides):
    row = {
        "profit_ratio_pct": 30.0,
        "trapped_above_5_pct": 6.0,
        "pressure_distance_pct": 12.0,
    }
    row.update(overrides)
    return row


class ChipPointsTest(unittest.TestCase):
    def test_full_and_zero_boundaries(self):
        self.assertEqual(_chip_points(chip(profit_ratio_pct=60.0,
                                           trapped_above_5_pct=0.0,
                                           pressure_distance_pct=12.0)), 20)
        self.assertEqual(_chip_points(chip(profit_ratio_pct=0.0,
                                           trapped_above_5_pct=25.0,
                                           pressure_distance_pct=0.0)), 0)
        # 超界值封顶；负值视为数据异常
        self.assertEqual(_chip_points(chip(profit_ratio_pct=120.0,
                                           trapped_above_5_pct=0.0,
                                           pressure_distance_pct=99.0)), 20)
        self.assertIsNone(_chip_points(chip(trapped_above_5_pct=-1.0)))

    def test_no_pressure_price_scores_full_distance(self):
        # 现价上方无筹码：压力距离满分，不算缺失
        # 获利盘30→4 + 套牢6→6 + 距离满分4 = 14
        self.assertEqual(
            _chip_points(chip(pressure_distance_pct=None, pressure_price=None)), 14)

    def test_missing_sub_metric_drops_dimension(self):
        self.assertIsNone(_chip_points(chip(profit_ratio_pct=None)))
        self.assertIsNone(_chip_points(chip(trapped_above_5_pct=None)))
        # 有压力位却缺距离 → 数据异常，整维度缺失
        self.assertIsNone(_chip_points(chip(pressure_distance_pct=None, pressure_price=9.9)))
        self.assertIsNone(_chip_points(None))
        self.assertIsNone(_chip_points({}))


class SealQualityChipTest(unittest.TestCase):
    def test_without_chip_normalized_matches_legacy_scale(self):
        # 旧口径 raw 46/100（封流20+封成15+炸板7+连板4）→ 新口径归一化仍为 46
        row = stock(seal_to_float_pct=0.25, seal_to_turnover_pct=25.0, open_count=1, limit_streak=1)
        result = seal_quality_score(row)
        self.assertEqual(result.coverage_pct, 80)
        self.assertEqual(result.score, 46)

    def test_with_chip_five_dimensions(self):
        # 封流32 + 封成14 + 炸板6 + 连板3 + 筹码14(4+6+4) = 69/100
        result = seal_quality_score(stock(), chip=chip())
        self.assertEqual(result.coverage_pct, 100)
        self.assertEqual(result.components["chip"], 14)
        self.assertEqual(result.score, 69)

    def test_partial_chip_metrics_do_not_get_partial_credit(self):
        result = seal_quality_score(stock(), chip=chip(profit_ratio_pct=None))
        self.assertEqual(result.coverage_pct, 80)
        self.assertNotIn("chip", result.components)

    def test_rank_orders_by_score_times_coverage(self):
        # 无筹码高分（100×80=8000）应排在有筹码普通分（60×100=6000）之前
        no_chip_strong = stock(code="no_chip", open_count=0, seal_to_float_pct=2.0,
                               seal_to_turnover_pct=50.0, limit_streak=4)
        chip_medium = stock(code="chip_medium", seal_to_float_pct=0.5,
                            seal_to_turnover_pct=10.0, open_count=1, limit_streak=1,
                            chip_metrics=chip())
        rows = rank_limit_up([chip_medium, no_chip_strong])
        self.assertEqual(rows[0]["code"], "no_chip")
        self.assertEqual(rows[1]["code"], "chip_medium")


if __name__ == "__main__":
    unittest.main()
