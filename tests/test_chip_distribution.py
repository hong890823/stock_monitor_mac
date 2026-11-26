#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""chip_distribution 成交量加权筹码分布估算的单元测试。"""

import unittest
from datetime import datetime, timedelta

from chip_distribution import (
    compute_chip_distribution,
    format_chip_line,
    format_chip_pressure_line,
)

EOD = datetime(2026, 12, 31, 15, 30)  # 固定评估时刻，避免依赖真实时钟


def bars(closes, volumes=None, start=datetime(2026, 1, 5), flat=False):
    """由收盘价序列造K线行；flat=True 时 OHLC 恒等。"""
    rows = []
    day = start
    for index, close in enumerate(closes):
        while day.weekday() >= 5:
            day += timedelta(days=1)
        volume = 1000.0 if volumes is None else float(volumes[index])
        if flat:
            high = low = open_ = close
        else:
            open_ = round(close * 0.995, 4)
            high = round(close * 1.01, 4)
            low = round(close * 0.99, 4)
        rows.append({
            "date": day.strftime("%Y-%m-%d"),
            "open": open_, "high": high, "low": low,
            "close": close, "volume": volume,
        })
        day += timedelta(days=1)
    return rows


class ChipDistributionTest(unittest.TestCase):
    def test_uptrend_has_high_profit_ratio(self):
        closes = [5 + i * 0.1 for i in range(60)]
        result = compute_chip_distribution(bars(closes), price=closes[-1], now=EOD)
        self.assertGreater(result["profit_ratio_pct"], 70)
        self.assertLess(result["trapped_above_3_pct"], 10)

    def test_downtrend_has_thin_profit_and_high_chip70(self):
        closes = [10 - i * 0.1 for i in range(60)]
        result = compute_chip_distribution(bars(closes), price=closes[-1], now=EOD)
        # 获利盘稀薄，70%筹码区间整体压在现价上方（典型套牢形态）
        self.assertLess(result["profit_ratio_pct"], 30)
        self.assertGreater(result["chip70_lower"], closes[-1])
        self.assertIsNotNone(result["pressure_price"])

    def test_pressure_price_is_density_peak_above_price(self):
        # 30根巨量横盘在10，30根小量在5；现价5 → 压力位应贴近10
        closes = [10.0] * 30 + [5.0] * 30
        volumes = [100000.0] * 30 + [1000.0] * 30
        result = compute_chip_distribution(bars(closes, volumes, flat=True), price=5.0, now=EOD)
        self.assertAlmostEqual(result["pressure_price"], 10.0, delta=0.5)
        self.assertAlmostEqual(result["pressure_distance_pct"], 100.0, delta=10)
        # 巨量全在现价下方 → 现价上方无压力位
        reverse = compute_chip_distribution(
            bars(closes, [1000.0] * 30 + [100000.0] * 30, flat=True),
            price=10.0, now=EOD,
        )
        self.assertIsNone(reverse["pressure_price"])

    def test_recent_cost_and_float_pct(self):
        closes = [10.0] * 19 + [20.0]
        result = compute_chip_distribution(bars(closes, flat=True), price=20.0, now=EOD)
        # 近5日 = 4×10 + 1×20 → 成本12；近20日 = 19×10 + 1×20 → 成本10.5
        self.assertAlmostEqual(result["recent_5d_cost"], 12.0, delta=1e-6)
        self.assertAlmostEqual(result["recent_5d_float_pct"], (20 / 12 - 1) * 100, delta=1e-6)
        self.assertAlmostEqual(result["recent_20d_cost"], 10.5, delta=1e-6)

    def test_decay_gives_recent_volume_more_weight(self):
        closes = [8.0] * 30 + [6.0] * 30
        volumes_early = [100000.0] + [1000.0] * 59   # 巨量在最旧一天（高价8）
        volumes_late = [1000.0] * 59 + [100000.0]    # 巨量在最近一天（低价6）
        price = 7.0
        early = compute_chip_distribution(bars(closes, volumes_early, flat=True), price=price, now=EOD)
        late = compute_chip_distribution(bars(closes, volumes_late, flat=True), price=price, now=EOD)
        # 巨量在最近的低价日 → 衰减后低价筹码权重更高 → 获利盘更大
        self.assertGreater(late["profit_ratio_pct"], early["profit_ratio_pct"])

    def test_lookback_truncates_old_bars(self):
        closes = [20.0] * 30 + [5.0 + (i % 5) * 0.02 for i in range(60)]
        volumes = [100000.0] * 30 + [1000.0] * 60
        rows = bars(closes, volumes)
        narrow = compute_chip_distribution(rows, price=5.1, lookback=60, now=EOD)
        wide = compute_chip_distribution(rows, price=5.1, lookback=120, now=EOD)
        # 窄窗口只看近端5元区；宽窗口才把20元巨量区计入压力位
        self.assertLess(narrow["pressure_price"], 6)
        self.assertAlmostEqual(wide["pressure_price"], 20.0, delta=0.5)

    def test_intraday_bar_excluded_from_distribution_but_in_recent_window(self):
        rows = bars([10.0, 10.04, 9.96, 10.02, 9.98])
        rows.append({"date": "2026-10-05", "open": 5.0, "high": 5.1,
                     "low": 4.9, "close": 5.0, "volume": 500000.0})
        noon = datetime(2026, 10, 5, 12, 0)
        close_time = datetime(2026, 10, 5, 15, 30)
        intraday = compute_chip_distribution(rows, price=5.2, now=noon)
        eod_result = compute_chip_distribution(rows, price=5.2, now=close_time)
        # 午间：当日巨量不入分布（筹码仍集中在10，获利盘≈0）；收盘后：当日巨量入分布
        self.assertLess(intraday["profit_ratio_pct"], 5)
        self.assertAlmostEqual(intraday["pressure_price"], 10.0, delta=0.5)
        self.assertGreater(eod_result["profit_ratio_pct"], 80)
        # 近5日成本两种口径都含当日成交
        self.assertLess(intraday["recent_5d_cost"], 10.0)

    def test_flat_price_returns_degenerate_peaks(self):
        result = compute_chip_distribution(bars([7.0] * 30, flat=True), price=7.0, now=EOD)
        self.assertEqual(result["method"], "价格无波动，无法形成峰值区间")
        self.assertEqual(result["peaks"], [(7.0, 100.0)])
        self.assertIsNone(result["chip70_lower"])
        self.assertIsNone(result["profit_ratio_pct"])

    def test_zero_volume_and_empty_input_are_insufficient(self):
        zero = compute_chip_distribution(bars([7.0] * 30, [0.0] * 30), now=EOD)
        self.assertEqual(zero["concentration"], "数据不足")
        self.assertIsNone(zero["profit_ratio_pct"])
        empty = compute_chip_distribution([], now=EOD)
        self.assertEqual(empty["concentration"], "数据不足")
        self.assertEqual(empty["peaks"], [])

    def test_compat_keys_and_concentration(self):
        closes = [10 + (i % 10) * 0.05 for i in range(60)]
        result = compute_chip_distribution(bars(closes), price=closes[-1], now=EOD)
        for key in ("avg_cost", "peaks", "chip70_lower", "chip70_upper",
                    "chip70_width_pct", "concentration", "method"):
            self.assertIn(key, result)
        self.assertIn(result["concentration"], ("较集中", "中等", "较分散"))
        self.assertLessEqual(result["chip70_lower"], result["chip70_upper"])
        self.assertTrue(result["method"].startswith("近60根"))

    def test_accepts_parallel_dates_without_row_date(self):
        rows = bars([5.0] * 30 + [6.0] * 30, flat=True)
        stripped = [{k: v for k, v in row.items() if k != "date"} for row in rows]
        dates = [row["date"] for row in rows]
        result = compute_chip_distribution(stripped, price=6.0, dates=dates, now=EOD)
        self.assertIsNotNone(result["profit_ratio_pct"])


class ChipFormatTest(unittest.TestCase):
    def _chip(self):
        return {
            "profit_ratio_pct": 29.5,
            "pressure_price": 14.45,
            "pressure_distance_pct": 13.5,
            "recent_20d_float_pct": 10.1,
            "trapped_above_3_pct": 4.2,
            "trapped_above_5_pct": 6.4,
            "trapped_above_8_pct": 10.3,
        }

    def test_format_chip_line(self):
        line = format_chip_line(self._chip())
        self.assertEqual(line, "筹码：获利盘30%｜压力位14.45（距+13.5%）｜近20日浮盈+10.1%")

    def test_format_chip_line_omits_missing_segments(self):
        line = format_chip_line({"profit_ratio_pct": 30.0})
        self.assertEqual(line, "筹码：获利盘30%")

    def test_format_chip_line_none_branches(self):
        self.assertIsNone(format_chip_line(None))
        self.assertIsNone(format_chip_line({}))
        self.assertIsNone(format_chip_line({"profit_ratio_pct": None}))

    def test_format_chip_pressure_line(self):
        line = format_chip_pressure_line(self._chip())
        self.assertEqual(line, "上方套牢：+3%内4.2%｜+5%内6.4%｜+8%内10.3%（成交量加权估算）")
        self.assertIsNone(format_chip_pressure_line({"trapped_above_3_pct": 1.0}))


if __name__ == "__main__":
    unittest.main()
