#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""菜单标题格式化的健壮性测试。

背景：`指数菜单更新失败` 曾一天报 8454 次，日志里只留了 `{e}` 没有堆栈，
无法反推根因。这里锁住「格式化函数遇到 None / 缺字段 / 非数值时不得抛异常」，
把整类故障挡在源头。
"""

import unittest
from unittest import mock

import stock_menubar
from selection_menu import SelectionPage
from stock_menubar import StockMenuBar


class SafeFloatTests(unittest.TestCase):
    def test_none_falls_back_to_default(self):
        self.assertEqual(StockMenuBar._safe_float(None), 0.0)
        self.assertEqual(StockMenuBar._safe_float(None, 1.5), 1.5)

    def test_numeric_strings_are_coerced(self):
        self.assertEqual(StockMenuBar._safe_float("12.5"), 12.5)

    def test_garbage_falls_back(self):
        self.assertEqual(StockMenuBar._safe_float("abc"), 0.0)
        self.assertEqual(StockMenuBar._safe_float(object()), 0.0)

    def test_nan_falls_back(self):
        self.assertEqual(StockMenuBar._safe_float(float("nan")), 0.0)

    def test_zero_is_preserved(self):
        self.assertEqual(StockMenuBar._safe_float(0), 0.0)


class FormatPriceTests(unittest.TestCase):
    def test_rounds_at_or_above_one_hundred(self):
        self.assertEqual(StockMenuBar._format_price(3842.6), "3843")

    def test_keeps_two_decimals_below_one_hundred(self):
        self.assertEqual(StockMenuBar._format_price(18.21), "18.21")

    def test_none_becomes_zero_not_an_exception(self):
        self.assertEqual(StockMenuBar._format_price(None), "0.00")


class FormatBarQuoteTests(unittest.TestCase):
    def test_normal_quote(self):
        self.assertEqual(
            StockMenuBar._format_bar_quote("中天", 18.2, -1.1),
            "中天18.20 -1.1%",
        )

    def test_missing_values_do_not_raise(self):
        # 曾经这里只要 price 或 pct 是 None 就 TypeError，打断整次菜单刷新
        self.assertEqual(StockMenuBar._format_bar_quote("中天", None, None), "中天0.00 +0.0%")


class ClipAlertMessageTests(unittest.TestCase):
    """弹窗正文截断：正文过长会把 NSAlert 撑到屏幕外，OK 按钮点不到就关不掉。"""

    def test_short_string_unchanged(self):
        self.assertEqual("出错了", StockMenuBar._clip_alert_message("出错了"))

    def test_long_string_is_truncated(self):
        text = StockMenuBar._clip_alert_message("x" * 500)
        self.assertEqual(301, len(text))  # 300 + 省略号
        self.assertTrue(text.endswith("…"))

    def test_non_string_is_stringified(self):
        # 2026-09-28 基本面分析把 (result, report) 元组当字符串传给弹窗
        clipped = StockMenuBar._clip_alert_message(("a", "b"))
        self.assertIsInstance(clipped, str)
        self.assertIn("a", clipped)

    def test_tuple_report_is_clipped(self):
        report = (object(), "长" * 8000)
        clipped = StockMenuBar._clip_alert_message(report)
        self.assertLessEqual(len(clipped), 301)


class FormatMarketOverviewTitleTests(unittest.TestCase):
    """直接覆盖曾经一天失败 8454 次的那条路径。"""

    def _app(self, turnover):
        app = StockMenuBar.__new__(StockMenuBar)  # 不跑 __init__，避免拉起 AppKit
        app.market_turnover = turnover
        app._turnover_snapshot = None
        app._trading_minutes_elapsed = mock.Mock(return_value=240)
        return app

    def test_normal_indexes(self):
        app = self._app({"today": 2.1e12, "previous": 2.0e12, "date": "2026-09-24"})
        title = app._format_market_overview_title(
            [
                {"name": "上证", "price": 3842.6, "pct": 0.79},
                {"name": "创业", "price": 2200.0, "pct": 1.2},
                {"name": "科创", "price": 1000.0, "pct": -0.3},
            ]
        )
        self.assertIn("创业2200+1.2%", title)
        self.assertIn("科创1000-0.3%", title)
        self.assertIn("成交21,000亿", title)
        self.assertIn("差量+1,000亿(+5.0%)", title)
        self.assertIn("预估21,000亿", title)
        self.assertNotIn("上证", title)

    def test_detail_lines_keep_full_index_and_turnover_context(self):
        app = self._app({"today": 2.1e12, "previous": 2.0e12, "date": "2026-09-24"})
        lines = app._market_overview_detail_lines(
            [
                {"code": "sh000001", "name": "上证", "price": 3842.6, "pct": 0.79},
                {"code": "sz399006", "name": "创业", "price": 2200.0, "pct": 1.2},
            ]
        )
        self.assertNotIn("上证  3843  +0.79%", lines)
        self.assertIn("创业  2200  +1.20%", lines)
        self.assertIn(None, lines)
        self.assertIn("市场总成交  21,000亿", lines)
        self.assertIn("较上一交易日全天 +1,000亿 (+5.0%)", lines)

    def test_snapshot_same_time_comparison(self):
        from turnover_tracker import Snapshot, Source

        app = self._app({"today": 8.0e11, "previous": 2.0e12, "date": "2026-09-28"})
        app._turnover_snapshot = Snapshot(
            slot="10:00",
            slot_minute=30,
            today=8000.0,
            previous_same_time=7600.0,
            previous_full_day=17000.0,
            predicted_full_day=16800.0,
            source=Source.LOCAL,
        )
        title = app._format_market_overview_title(
            [
                {"name": "上证", "price": 3823.6, "pct": -1.67},
                {"name": "创业", "price": 2200.0, "pct": 1.2},
                {"name": "科创", "price": 1000.0, "pct": -0.3},
            ]
        )
        self.assertIn("创业2200+1.2%", title)
        self.assertIn("成交8,000亿", title)
        self.assertIn("差量+400亿(+5.3%)", title)
        self.assertIn("预估16,800亿", title)
        lines = app._market_overview_detail_lines(
            [{"name": "上证", "price": 3823.6, "pct": -1.67}]
        )
        self.assertIn("两市总成交 8000.0亿", lines)
        self.assertIn("较昨日同期（10:00） +400.0亿 (+5.3%)", lines)
        self.assertIn("全天约 16800.0亿", lines)

    def test_none_price_and_pct_do_not_raise(self):
        app = self._app({"today": 0, "previous": None, "date": None})
        title = app._format_market_overview_title(
            [{"name": "创业", "price": None, "pct": None}]
        )
        self.assertIn("创业0.00+0.0%", title)

    def test_missing_name_falls_back_to_code(self):
        app = self._app({"today": 0, "previous": None, "date": None})
        title = app._format_market_overview_title(
            [{"code": "sh000001", "price": 10, "pct": 0.0}]
        )
        self.assertIn("sh000001", title)

    def test_none_turnover_values_do_not_raise(self):
        # market_turnover 里 today/previous 为 None 时，比较运算曾经直接 TypeError
        app = self._app({"today": None, "previous": None, "date": None})
        title = app._format_market_overview_title([])
        self.assertEqual(title, "📊 双创指数")

    def test_non_dict_items_are_skipped(self):
        app = self._app({"today": 0, "previous": None, "date": None})
        title = app._format_market_overview_title([None, "junk", 42])
        self.assertEqual(title, "📊 双创指数")

    def test_empty_index_falls_back_to_default_title(self):
        app = self._app({"today": 0, "previous": None, "date": None})
        self.assertEqual(app._format_market_overview_title([]), "📊 双创指数")


class MarketTurnoverLinesTests(unittest.TestCase):
    def test_none_today_does_not_raise(self):
        app = StockMenuBar.__new__(StockMenuBar)
        app.market_turnover = {"today": None, "previous": None, "date": None}
        self.assertEqual(app._market_turnover_lines(), ["暂无市场成交数据"])


class MarketOverviewSubmenuTests(unittest.TestCase):
    def test_refresh_market_overview_builds_detail_rows(self):
        app = StockMenuBar.__new__(StockMenuBar)
        app.market_turnover = {"today": 2.1e12, "previous": 2.0e12, "date": "2026-09-24"}
        app._turnover_snapshot = None
        app._trading_minutes_elapsed = mock.Mock(return_value=240)
        parent = _FakeMenuItem("📊 市场概览")
        app._market_overview_menu_item = parent

        with mock.patch.object(stock_menubar, "rumps", _FakeRumps):
            app._refresh_market_overview_menu(
                [{"code": "sz399006", "name": "创业", "price": 2200.0, "pct": 1.2}]
            )

        titles = [child.title for child in parent.children if isinstance(child, _FakeMenuItem)]
        self.assertEqual(titles[0], "创业  2200  +1.20%")
        self.assertIn("市场总成交  21,000亿", titles)
        self.assertTrue(any(not isinstance(child, _FakeMenuItem) for child in parent.children))


class MarketSummaryVolumeTests(unittest.TestCase):
    def test_heavy_selloff_requires_turnover_expansion(self):
        from turnover_tracker import Snapshot, Source

        app = StockMenuBar.__new__(StockMenuBar)
        app.market_turnover = {"today": 0, "previous": None, "date": None}
        app._turnover_snapshot = Snapshot(
            slot="10:00",
            slot_minute=30,
            today=8000.0,
            previous_same_time=7000.0,
            previous_full_day=17000.0,
            predicted_full_day=19000.0,
            source=Source.LOCAL,
        )

        self.assertTrue(app._market_turnover_expanded())

        app._turnover_snapshot = Snapshot(
            slot="10:00",
            slot_minute=30,
            today=7000.0,
            previous_same_time=8000.0,
            previous_full_day=17000.0,
            predicted_full_day=15000.0,
            source=Source.LOCAL,
        )
        self.assertFalse(app._market_turnover_expanded())


class _FakeMenuItem:
    """不碰 AppKit 的菜单项替身；故意没有 `separator()`（真实 rumps 也没有）。"""

    def __init__(self, title=None, callback=None):
        self.title = title
        self.callback = callback
        self.children = []

    def add(self, item):
        self.children.append(item)

    def clear(self):
        self.children = []


class _FakeRumps:
    MenuItem = _FakeMenuItem
    separator = object()


class IndicatorMenuSeparatorTests(unittest.TestCase):
    """选股二级页买点优先，操作入口由分隔线隔开。

    这里曾经抛 AttributeError，指标结果一行都进不了子菜单，
    且异常被 update_display 吞掉，只在日志里堆「指标策略更新失败」
    （2026-10-12 排查今日盈亏时发现，日志里已堆 4690 条）。
    """

    def _app(self):
        app = StockMenuBar.__new__(StockMenuBar)  # 不跑 __init__，避免拉起 AppKit
        # `menu` 是 rumps 的 property，赋值会走真实 NSMenu；直接写 `_menu`。
        app._menu = {"📈 选股": _FakeMenuItem("📈 选股")}
        app.selection_page = lambda: SelectionPage(
            rows=["• 甲｜可择机", "• 乙｜优先复评"],
            actionable_rows=["• 甲｜可择机", "• 乙｜优先复评"],
            pool_count=2,
            actionable_count=2,
            deferred_count=0,
            risk_count=0,
            market_gate_count=0,
        )
        app.indicator_menu_titles = lambda: ["不应显示的原始档位"]
        return app

    def test_near_buy_rows_are_added_before_the_separator(self):
        app = self._app()
        with mock.patch.object(stock_menubar, "rumps", _FakeRumps):
            app.update_selection_menu()
        children = app._menu["📈 选股"].children
        titles = [c.title for c in children if isinstance(c, _FakeMenuItem)]
        self.assertEqual(titles[:2], ["• 甲｜可择机", "• 乙｜优先复评"])
        self.assertNotIn("不应显示的原始档位", titles)
        self.assertEqual(app._menu["📈 选股"].title, "📈 选股 · 2只")
        # 分隔线必须真的被加进去（且不是 API 不存在的假分隔线）
        self.assertTrue(any(not isinstance(c, _FakeMenuItem) for c in children))

    def test_action_buttons_come_after_the_near_buy_rows(self):
        app = self._app()
        with mock.patch.object(stock_menubar, "rumps", _FakeRumps):
            app.update_selection_menu()
        titles = [c.title for c in app._menu["📈 选股"].children
                  if isinstance(c, _FakeMenuItem)]
        self.assertLess(
            titles.index("• 甲｜可择机"),
            titles.index("🔄 重扫选股"),
        )


if __name__ == "__main__":
    unittest.main()
