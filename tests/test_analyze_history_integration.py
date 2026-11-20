#!/usr/bin/env python3
"""analyze_history 主链路回归：date 列传递、当日K剔除、60分钟K解析、量比分钟折算。

覆盖 2026-10 审查发现的四类链路级故障：
1. assess_trend 拿到无 date 列的 frame → 日线趋势恒“数据不足”；
2. bars_for_position 的 date 用行号 → 剔除当日未完成K永不生效；
3. 60分钟K收盘标签为 10:30/11:30/14:00/15:00，整点对齐校验必抛异常；
4. trading_minutes_elapsed 午休只扣 30 分钟 → 午后量比系统性偏低。
"""

from datetime import date, datetime, timedelta
import unittest
from unittest.mock import patch

import pandas as pd

from stock_analysis import analyze_history
from intraday_bars import parse_intraday_rows
from volume_ratio import trading_minutes_elapsed


def history(end_date=None, last_high=None):
    """约三年的缓慢上行序列；最后一根可指定为当日并抬高 high 用于验证剔除逻辑。"""
    end = end_date or date(2026, 10, 15)
    rows = []
    index = 0
    current = date(2023, 1, 2)
    while current <= end:
        if current.weekday() < 5:
            close = 10.0 + index * 0.01
            high = close + 0.1
            if last_high is not None and current == end:
                high = last_high
            rows.append({
                "date": current.isoformat(),
                "open": close - 0.02,
                "high": high,
                "low": close - 0.1,
                "close": close,
                "volume": 1000.0,
            })
            index += 1
        current += timedelta(days=1)
    return pd.DataFrame(rows)


class AnalyzeHistoryTrendIntegrationTests(unittest.TestCase):
    def test_daily_trend_assessment_not_missing(self):
        """带 date 的 history 经 analyze_history 后，日线趋势不能再是“数据不足”。"""
        result = analyze_history(history(), "sh600000", "示例")
        trend = result["entry_structure"]["trend_assessment"]
        self.assertNotEqual(trend["short_trend"], "数据不足")
        self.assertNotEqual(trend["major_trend"], "大趋势数据不足")
        # 缓慢上行序列应判为“近期向上/大趋势向上”，至少不是 MISSING
        self.assertEqual(trend["short_trend"], "近期向上")

    def test_today_incomplete_bar_excluded_from_price_position(self):
        """当日未完成K的 high 不应混入60日区间（range_high 不被盘中冲高拉高）。"""
        today = datetime.now().date()
        result = analyze_history(
            history(end_date=today, last_high=99.0),
            "sh600000", "示例",
        )
        position = result["price_position"]
        self.assertIsNotNone(position)
        self.assertLess(position["range_high"], 99.0)

    def test_atr_is_exposed_at_top_level(self):
        """持仓/加仓/下探回升链路直接读 result["atr"]，不能只放在 volatility。"""
        result = analyze_history(history(), "sh600000", "示例")
        self.assertIn("atr", result)
        self.assertIsNotNone(result["atr"])
        self.assertAlmostEqual(
            result["atr"], result["volatility"]["atr"], places=9
        )

    def test_weekend_snapshot_does_not_scale_full_day_volume(self):
        """周六查看周五收盘快照时，全天成交量不能再按自然时钟放大。"""
        class Saturday(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 21, 10, 30)

        hist = history(end_date=date(2026, 11, 20))
        last = hist.iloc[-1]
        live = {
            "price": float(last["close"]),
            "prev_close": float(hist.iloc[-2]["close"]),
            "open": float(last["open"]),
            "volume": float(last["volume"]),
            "date": "2026-11-20",
            "time": "15:00:00",
        }
        with patch("stock_analysis.datetime", Saturday):
            result = analyze_history(hist, "sh600000", "示例", live_data=live)
        self.assertAlmostEqual(
            result["unified_volume_ratio"], result["volume_ratio"], places=9
        )

    def test_intraday_score_uses_converted_volume_ratio(self):
        """盘中评分按折算量比判断放量，不能按上午累计量直接比全天均量。"""
        class Morning(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2026, 11, 19, 10, 30)

        hist = history(end_date=date(2026, 11, 19))
        last = hist.iloc[-1]
        live = {
            "price": float(last["close"]),
            "prev_close": float(hist.iloc[-2]["close"]),
            "open": float(last["open"]),
            "volume": float(last["volume"]),
            "date": "2026-11-19",
            "time": "10:30:00",
        }
        with patch("stock_analysis.datetime", Morning):
            result = analyze_history(hist, "sh600000", "示例", live_data=live)
        self.assertGreater(result["unified_volume_ratio"], result["volume_ratio"])
        self.assertIn("上涨伴随放量，资金参与度提高", result["signals"])


class ParseIntradayRowsSlotAlignmentTests(unittest.TestCase):
    @staticmethod
    def _row(day, close=12.0):
        return {
            "day": day,
            "open": str(close - 0.1),
            "high": str(close + 0.1),
            "low": str(close - 0.2),
            "close": str(close),
            "volume": "100",
        }

    def test_60min_real_sina_labels_are_accepted(self):
        """新浪60分钟K收盘标签（10:30/11:30/14:00/15:00）必须能通过对齐校验。"""
        now = datetime(2026, 10, 26, 15, 0)
        bars = parse_intraday_rows([
            self._row("2026-10-26 10:30:00"),
            self._row("2026-10-26 11:30:00"),
            self._row("2026-10-26 14:00:00"),
            self._row("2026-10-26 15:00:00"),
        ], scale=60, now=now)
        self.assertEqual(len(bars), 4)

    def test_off_session_timestamp_still_rejected(self):
        now = datetime(2026, 10, 26, 15, 0)
        with self.assertRaises(ValueError):
            parse_intraday_rows([self._row("2026-10-26 10:00:00")], scale=60, now=now)
        with self.assertRaises(ValueError):
            parse_intraday_rows([self._row("2026-10-26 11:40:00")], scale=15, now=now)

    def test_15_and_30_minute_labels_still_accepted(self):
        now = datetime(2026, 10, 26, 11, 30)
        bars15 = parse_intraday_rows([
            self._row("2026-10-26 09:45:00"),
            self._row("2026-10-26 10:00:00"),
            self._row("2026-10-26 10:15:00"),
        ], scale=15, now=now)
        self.assertEqual(len(bars15), 3)
        bars30 = parse_intraday_rows([
            self._row("2026-10-26 10:00:00"),
            self._row("2026-10-26 10:30:00"),
            self._row("2026-10-26 11:00:00"),
        ], scale=30, now=now)
        self.assertEqual(len(bars30), 3)


class TradingMinutesElapsedTests(unittest.TestCase):
    def test_lunch_and_afternoon_boundaries(self):
        # 上午
        self.assertEqual(trading_minutes_elapsed(9, 30), 0)
        self.assertEqual(trading_minutes_elapsed(10, 0), 30)
        self.assertEqual(trading_minutes_elapsed(11, 30), 120)
        # 午休（11:31–12:59）
        self.assertEqual(trading_minutes_elapsed(11, 45), 120)
        self.assertEqual(trading_minutes_elapsed(12, 30), 120)
        # 午后：扣除90分钟午休
        self.assertEqual(trading_minutes_elapsed(13, 0), 120)
        self.assertEqual(trading_minutes_elapsed(13, 30), 150)
        self.assertEqual(trading_minutes_elapsed(14, 0), 180)
        self.assertEqual(trading_minutes_elapsed(14, 59), 239)
        # 收盘后
        self.assertEqual(trading_minutes_elapsed(15, 0), 240)
        self.assertEqual(trading_minutes_elapsed(16, 0), 240)
        # 盘前
        self.assertEqual(trading_minutes_elapsed(9, 0), 0)


if __name__ == "__main__":
    unittest.main()


class UnifiedVolumeRatioWiringTests(unittest.TestCase):
    def test_unified_ratio_uses_prior20_average_excluding_today(self):
        """bars_for_position 必须带 volume 键，否则统一量比恒走 fallback。"""
        from datetime import datetime
        from unittest.mock import patch

        today = datetime.now().date()
        hist = history(end_date=today)
        hist.loc[hist.index[-1], "volume"] = 500.0  # 当日半量，与前 20 日区分

        live_volume = 3000.0
        with patch("stock_analysis.trading_minutes_elapsed", return_value=120):
            result = analyze_history(
                hist, "sh600000", "示例", live_data={"volume": live_volume}
            )
        prior = [float(v) for v in hist["volume"].iloc[-21:-1]]
        prior_avg = sum(prior) / len(prior)
        # elapsed=120（盘中折算）：expected = 3000 × 240/120 ÷ 前20日均量
        expected = live_volume * (240.0 / 120.0) / prior_avg
        # fallback 口径（分母含当日、不折算）——两者应可区分
        legacy = live_volume / ((sum(prior) + 500.0) / 20)
        self.assertAlmostEqual(result["unified_volume_ratio"], expected, places=6)
        self.assertGreater(abs(result["unified_volume_ratio"] - legacy), 1.0)


class BreakoutReferenceWindowTests(unittest.TestCase):
    def test_strong_continuation_uses_unified_80bar_close_reference(self):
        """个股报告的强势延续参考位必须与观察池同窗口（80 根收盘），
        不能用 20 日最高价——否则同一只股两条链路结论相反。"""
        from datetime import date, timedelta
        import pandas as pd

        end = date(2026, 10, 15)
        rows = []
        current = date(2026, 6, 1)
        index = 0
        while current <= end:
            if current.weekday() < 5:
                rows.append({
                    "date": current.isoformat(),
                    "open": 9.98, "high": 10.1, "low": 9.9,
                    "close": 10.0, "volume": 1000.0,
                })
                index += 1
            current += timedelta(days=1)
        # 近 20 日内（不含最近 5 根）插入长上影：20 日最高价 11.0
        for row in rows[-21:-5]:
            row["high"] = 11.0

        result = analyze_history(
            pd.DataFrame(rows), "sh600000", "示例", live_data={"price": 10.5}
        )
        strong = result["entry_structure"]["strong_continuation"]
        # 10.5 < 20日最高 11.0（旧口径会判 REJECTED），但 > 80 根收盘参考 10.0
        self.assertNotEqual(strong["state"], "REJECTED_BREAKOUT")


class SupportCaliberTests(unittest.TestCase):
    def test_intraday_support_excludes_today_partial_bar(self):
        """盘中支撑不含当日未完成K：否则 现价≥当日low≥支撑 恒成立，
        「跌破支撑」永不可达。固定时钟使其时间无关。"""
        from datetime import date as date_cls
        from unittest.mock import patch

        class FixedDatetime(datetime):
            @classmethod
            def now(cls):
                return cls(2026, 10, 27, 10, 30)

        hist = history(end_date=date_cls(2026, 10, 27))
        # 当日盘中砸出深坑：当日 low 8.0，现价 9.0（高于当日 low，但低于
        # 前一日的 20 日低点 ≈ 11.0）——旧口径 support=8.0 不会判破位
        hist.loc[hist.index[-1], "low"] = 8.0
        with patch("stock_analysis.datetime", FixedDatetime):
            result = analyze_history(
                hist, "sh600000", "示例", live_data={"price": 9.0}
            )
        self.assertGreater(float(result["support"]), 9.0)


class FlatPriceReportTests(unittest.TestCase):
    def test_flat_price_history_renders_without_crash(self):
        """长期停牌/恒价数据（high<=low）不应让 format_report KeyError。"""
        from datetime import date, timedelta

        rows = []
        current = date(2026, 1, 5)
        while len(rows) < 120:
            if current.weekday() < 5:
                rows.append({
                    "date": current.isoformat(),
                    "open": 10.0, "high": 10.0, "low": 10.0,
                    "close": 10.0, "volume": 1000.0,
                })
            current += timedelta(days=1)
        result = analyze_history(
            __import__("pandas").DataFrame(rows), "sh600000", "平价股"
        )
        from stock_analysis import format_report
        text = format_report(result)
        self.assertIn("暂缺", text)
