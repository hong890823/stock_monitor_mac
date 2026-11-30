#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import unittest
import inspect
from types import SimpleNamespace
from unittest.mock import Mock

import stock_menubar
from menu_bar_window import (
    build_summary,
    build_watchlist_quotes,
    native_menu_root,
    order_main_menu,
    safe_show,
)
from stock_menubar import SETTINGS_TITLE, PORTFOLIO_SETTINGS_TITLE


class MenuBarIntegrationTests(unittest.TestCase):
    def test_settings_icons_are_distinct(self):
        self.assertEqual(PORTFOLIO_SETTINGS_TITLE, "⚙️ 持仓设置")
        self.assertEqual(SETTINGS_TITLE, "🔧 设置")

    def test_watchlist_menu_rows_are_clickable(self):
        from stock_menubar import StockMenuBar

        source = inspect.getsource(StockMenuBar._refresh_menu_display)
        self.assertIn("callback=lambda sender", source)
        self.assertIn("self.show_watchlist_stock", source)

    def test_watchlist_submenu_combines_self_selected_and_holding_quotes(self):
        rows = build_watchlist_quotes(
            watchlist=[{"code": "sh600001", "name": "自选"}],
            positions=[
                {"code": "sh600001", "name": "自选"},
                {"code": "sh600002", "name": "持仓"},
            ],
            stock_data={
                "sh600001": {"price": 10.0, "change_pct": 1.2},
                "sh600002": {"price": 20.0, "change_pct": -0.5},
            },
        )
        self.assertEqual([row["groups"] for row in rows], [["自选股", "持仓股"], ["持仓股"]])

    def test_watchlist_submenu_includes_stocks_waiting_for_quotes(self):
        rows = build_watchlist_quotes(
            watchlist=[{"code": "sh600001", "name": "自选"}],
            positions=[{"code": "sz000002", "name": "持仓"}],
            stock_data={},
            include_missing=True,
        )
        self.assertEqual(
            [(row["code"], row["available"]) for row in rows],
            [("sh600001", False), ("sz000002", False)],
        )

    def test_watchlist_parent_keeps_submenu_and_summary_action(self):
        from stock_menubar import StockMenuBar

        source = inspect.getsource(StockMenuBar.__init__)
        self.assertIn('"👀 监控.龙空龙", callback=None', source)
        self.assertNotIn('📋 查看全部行情', source)
        refresh_source = inspect.getsource(StockMenuBar._refresh_menu_display)
        self.assertNotIn('📋 查看全部行情', refresh_source)
        self.assertIn('include_missing=True', inspect.getsource(StockMenuBar._build_menu_data))
        self.assertIn('等待行情', refresh_source)
        self.assertIn('setSubmenu_', refresh_source)
        self.assertIn('setEnabled_(True)', refresh_source)

    def test_main_menu_keeps_live_summaries_first_and_groups_secondary_entries(self):
        labels = {
            "market": "市场概况",
            "watchlist": "监控",
            "selection": "📈 选股",
            "analysis_group": "分析",
            "portfolio_info": "持仓",
            "sector_group": "行情",
            "report_group": "报告",
            "settings": "设置",
            "add": "添加股票",
            "remove": "删除股票",
            "refresh": "刷新",
            "quit": "退出",
        }
        ordered = order_main_menu(labels)
        self.assertEqual(
            ordered[:5],
            ["市场概况", "监控", "📈 选股", "分析", "持仓"],
        )
        self.assertIsNone(ordered[5])
        self.assertEqual(
            ordered[6:9],
            ["行情", "报告", "设置"],
        )
        self.assertEqual(ordered[-3:], ["刷新", None, "退出"])

    def test_watchlist_submenu_owns_add_remove_and_index_stays_in_menu_bar(self):
        from stock_menubar import StockMenuBar

        refresh_source = inspect.getsource(StockMenuBar._refresh_menu_display)
        self.assertIn('"➕ 添加股票"', refresh_source)
        self.assertIn('"➖ 删除股票"', refresh_source)
        self.assertIn('self.stock_data.get("sh000001")', refresh_source)
        self.assertIn('self.title = "".join(display_parts)', refresh_source)

    def test_no_clicked_decorators_append_duplicate_root_items(self):
        # rumps.clicked 找不到一级项时会把同名项自动补到根菜单；嵌套项必须显式绑定
        source = inspect.getsource(stock_menubar)
        self.assertNotIn("@rumps.clicked", source)

    def test_secondary_entries_are_attached_to_their_groups(self):
        from stock_menubar import StockMenuBar

        init_source = inspect.getsource(StockMenuBar.__init__)
        for line in (
            "self._sector_group_menu.add(self.top_sector_menu)",
            "self._sector_group_menu.add(self.bottom_sector_menu)",
            "self._sector_group_menu.add(self.concept_menu)",
            "self._sector_group_menu.add(self.limit_menu)",
            "self._report_group_menu.add(self._summary_menu_item)",
            "self._report_group_menu.add(self._today_headlines_menu_item)",
        ):
            self.assertIn(line, init_source)

        for line in (
            "self._analysis_group_menu.add(self._technical_analysis_menu_item)",
            "self._analysis_group_menu.add(self._fundamentals_menu_item)",
            "self._analysis_group_menu.add(self._global_menu_item)",
            "self._analysis_group_menu.add(self._ai_menu_item)",
        ):
            self.assertIn(line, init_source)

        portfolio_source = inspect.getsource(StockMenuBar._update_daily_report_menu)
        for item in (
            "_portfolio_settings_menu_item",
            "_sector_leader_menu_item",
            "_trade_calculator_menu_item",
            "_target_cost_menu_item",
        ):
            self.assertIn(item, portfolio_source)

    def test_display_refresh_routes_through_menu_tracking_coordinator(self):
        from stock_menubar import StockMenuBar

        app = StockMenuBar.__new__(StockMenuBar)
        app._menu_update_coordinator = Mock()
        app._refresh_menu_display = Mock()
        app.update_display()
        app._menu_update_coordinator.request_update.assert_called_once_with()
        app._refresh_menu_display.assert_not_called()

    def test_build_summary_keeps_near_buy_count_and_quote_rows(self):
        text = build_summary({
            "indicator": {"near_buy_count": 1},
            "index": {"items": [{"name": "上证", "price": 3000.0, "pct": 1.2}]},
            "stock": {"items": [{"name": "样本", "price": 10.0, "pct": -0.5}]},
        }, ["两市成交 1.8万亿"])
        self.assertIn("📈 重点候选1", text)
        self.assertNotIn("今日曾提醒", text)
        self.assertNotIn("候选池", text)
        self.assertIn("上证 3000.00 ▲1.20%", text)
        self.assertIn("样本 10.00 ▼0.50%", text)
        self.assertIn("两市成交 1.8万亿", text)
        self.assertLessEqual(len(text.splitlines()), 4)

    def test_trade_calculator_can_reuse_portfolio_holding(self):
        from stock_menubar import StockMenuBar

        app = StockMenuBar.__new__(StockMenuBar)
        app.portfolio = {
            "positions": [{
                "code": "sh600089",
                "name": "特变电工",
                "quantity": 1000,
                "cost": 18.2,
            }],
        }

        holding = app._trade_holding_from_portfolio("sh600089", "特变电工")

        self.assertEqual(holding["holding_shares"], 1000)
        self.assertEqual(holding["average_cost"], 18.2)

    def test_trade_calculator_skips_holding_prompt_for_configured_position(self):
        from stock_menubar import StockMenuBar

        class FakeResponse:
            def __init__(self, clicked, text):
                self.clicked = clicked
                self.text = text

            def run(self):
                return self

        app = StockMenuBar.__new__(StockMenuBar)
        app.portfolio = {
            "positions": [{
                "code": "sh600089",
                "name": "特变电工",
                "quantity": 1000,
                "cost": 18.2,
            }],
        }
        app._safe_float = lambda value, default=0.0: (
            float(value) if value not in (None, "") else default
        )
        app._window = Mock(side_effect=[
            FakeResponse(True, "sh600089"),
            FakeResponse(True, "买入,500,17.80"),
            FakeResponse(True, "5"),
        ])
        app.get_stock_data = Mock(return_value={"price": 18.0})
        app._show_trade_calculation_in_textedit = Mock()

        app.show_trade_calculator(None)

        self.assertEqual(app._window.call_count, 3)
        report = app._show_trade_calculation_in_textedit.call_args.args[0]
        self.assertIn("操作前持仓：1000股｜平均成本：18.2000元", report)
        self.assertIn("本次输入价格：17.80元", report)

    @staticmethod
    def _calculator_app():
        from stock_menubar import StockMenuBar

        class FakeResponse:
            def __init__(self, clicked, text):
                self.clicked = clicked
                self.text = text

            def run(self):
                return self

        app = StockMenuBar.__new__(StockMenuBar)
        app.portfolio = {"positions": []}
        app._safe_float = lambda value, default=0.0: (
            float(value) if value not in (None, "") else default
        )
        app._show_trade_calculation_in_textedit = Mock()
        app._alert = Mock()
        app.log = Mock()
        app.FakeResponse = FakeResponse
        return app

    def test_trade_calculator_estimate_falls_back_to_cache_with_note(self):
        app = self._calculator_app()
        FakeResponse = app.FakeResponse
        app.stock_data = {
            "sh600089": {
                "name": "特变电工", "price": 18.0,
                "prev_close": 18.64, "date": "2020-01-02",
            },
        }
        app._window = Mock(side_effect=[
            FakeResponse(True, "sh600089"),
            FakeResponse(True, "1000,18.20"),
            FakeResponse(True, "买入,500,17.80"),
            FakeResponse(True, "0"),
        ])
        app.get_stock_data = Mock(return_value=None)
        app._fetch_sina_quote = Mock(
            side_effect=AssertionError("已有缓存价时不应再拉报文")
        )

        app.show_trade_calculator(None)

        report = app._show_trade_calculation_in_textedit.call_args.args[0]
        self.assertIn("当前价格：18.00元（缓存价，行情日期2020-01-02）", report)
        self.assertIn("现价为估算口径，非今日实时报价", report)
        self.assertIn("剩余持仓浮盈/浮亏", report)

    def test_trade_calculator_estimate_falls_back_to_prev_close(self):
        app = self._calculator_app()
        FakeResponse = app.FakeResponse
        app.stock_data = {}
        app._window = Mock(side_effect=[
            FakeResponse(True, "sh600089"),
            FakeResponse(True, "1000,18.20"),
            FakeResponse(True, "买入,500,17.80"),
            FakeResponse(True, "0"),
        ])
        app.get_stock_data = Mock(return_value=None)
        app._fetch_sina_quote = Mock(return_value={
            "name": "特变电工", "price": 0.0, "prev_close": 18.64,
            "change_pct": 0.0, "open": 0.0, "high": 0.0, "low": 0.0,
            "volume": 0.0, "turnover": 0.0, "date": "2020-01-02", "time": "09:10:00",
        })

        app.show_trade_calculator(None)

        report = app._show_trade_calculation_in_textedit.call_args.args[0]
        self.assertIn("当前价格：18.64元（昨收18.64）", report)
        self.assertIn("现价为估算口径，非今日实时报价", report)

    def test_trade_calculator_without_any_quote_still_reports_cost(self):
        app = self._calculator_app()
        FakeResponse = app.FakeResponse
        app.stock_data = {}
        app._window = Mock(side_effect=[
            FakeResponse(True, "sh600089"),
            FakeResponse(True, "1000,18.20"),
            FakeResponse(True, "买入,500,17.80"),
            FakeResponse(True, "0"),
        ])
        app.get_stock_data = Mock(return_value=None)
        app._fetch_sina_quote = Mock(return_value=None)

        app.show_trade_calculator(None)

        report = app._show_trade_calculation_in_textedit.call_args.args[0]
        self.assertIn("操作后平均成本", report)
        self.assertIn("未计算浮盈/浮亏", report)
        self.assertIn("含缓存/昨收估算均不可用", report)

    def _run_target_cost(self, app, technical):
        from unittest.mock import patch

        FakeResponse = app.FakeResponse
        app._window = Mock(side_effect=[
            FakeResponse(True, "sh600089"),
            FakeResponse(True, "1000,18.20"),
            FakeResponse(True, "17.00"),
            FakeResponse(True, "0"),
        ])
        app.get_stock_analysis_history = Mock(side_effect=[
            object(),
            Exception("基准获取失败"),
        ])
        with patch("stock_menubar.analyze_history", return_value=technical):
            app.show_target_cost_strategy(None)
        return app._show_trade_calculation_in_textedit.call_args.args[0]

    def test_target_cost_strategy_estimate_price_still_generates_report(self):
        app = self._calculator_app()
        app.stock_data = {
            "sh600089": {
                "name": "特变电工", "price": 18.0,
                "prev_close": 18.64, "date": "2020-01-02",
            },
        }
        app.get_stock_data = Mock(return_value=None)
        app._trade_ledger_available = False
        technical = {
            "score": 0, "support": 17.5, "resistance": 0,
            "unified_volume_ratio": 1.2,
            "entry_structure": {
                "can_buy": True, "trend_weak": False,
                "state_label": "测试结构", "stop_price": 16.0,
            },
        }

        report = self._run_target_cost(app, technical)

        app._alert.assert_not_called()
        self.assertIn("现价口径：缓存价，行情日期2020-01-02", report)
        self.assertIn("本报告仅供估算", report)
        self.assertIn("结论：", report)

    def test_target_cost_strategy_skips_ledger_sellable_on_stale_quote_date(self):
        app = self._calculator_app()
        app.stock_data = {
            "sh600089": {
                "name": "特变电工", "price": 18.0,
                "prev_close": 18.64, "date": "2020-01-02",
            },
        }
        app.get_stock_data = Mock(return_value=None)
        app._trade_ledger_available = True
        app._trade_ledger = Mock()
        app._trade_ledger.position_summary = Mock(
            return_value={"consistent": True, "actionable_sellable_quantity": 999}
        )
        technical = {
            "score": 0, "support": 17.5, "resistance": 0,
            "unified_volume_ratio": 1.2,
            "entry_structure": {
                "can_buy": True, "trend_weak": False,
                "state_label": "测试结构", "stop_price": 16.0,
            },
        }

        report = self._run_target_cost(app, technical)

        app._trade_ledger.position_summary.assert_not_called()
        self.assertIn("当日可卖：未核验", report)

    def test_target_cost_strategy_reads_ledger_sellable_for_today_quote(self):
        from datetime import datetime

        app = self._calculator_app()
        today = datetime.now().strftime("%Y-%m-%d")
        app.stock_data = {
            "sh600089": {
                "name": "特变电工", "price": 18.0,
                "prev_close": 18.64, "date": today,
            },
        }
        app.get_stock_data = Mock(return_value=None)
        app._trade_ledger_available = True
        app._trade_ledger = Mock()
        app._trade_ledger.position_summary = Mock(
            return_value={"consistent": True, "actionable_sellable_quantity": 500}
        )
        technical = {
            "score": 0, "support": 17.5, "resistance": 0,
            "unified_volume_ratio": 1.2,
            "entry_structure": {
                "can_buy": True, "trend_weak": False,
                "state_label": "测试结构", "stop_price": 16.0,
            },
        }

        report = self._run_target_cost(app, technical)

        app._trade_ledger.position_summary.assert_called_once_with("sh600089", today)
        self.assertIn("当日可卖：500股", report)

    def test_build_summary_puts_quote_rows_side_by_side_and_deduplicates(self):
        text = build_summary({
            "indicator": {"near_buy_count": 0},
            "index": {"items": [
                {"name": "上证", "price": 3000.0, "pct": 1.2},
                {"name": "深证", "price": 10000.0, "pct": -0.2},
            ]},
            "stock": {"items": [
                {"name": "上证", "price": 3000.0, "pct": 1.2},
                {"name": "样本", "price": 10.0, "pct": -0.5},
            ]},
        }, ["两市成交 1.8万亿"])
        self.assertEqual(text.count("上证"), 1)
        self.assertIn("上证 3000.00 ▲1.20%  |  深证 10000.00 ▼0.20%", text)
        self.assertIn("样本 10.00 ▼0.50%", text)

    def test_build_summary_shows_six_quotes_before_using_menu_hint(self):
        rows = [
            {"name": f"股票{index}", "price": 10.0 + index, "pct": index / 10}
            for index in range(1, 7)
        ]
        text = build_summary({
            "indicator": {"near_buy_count": 0},
            "index": {"items": rows[:3]},
            "stock": {"items": rows[3:]},
        }, ["两市成交 1.8万亿"])
        self.assertNotIn("其余", text)
        for index in range(1, 7):
            self.assertIn(f"股票{index}", text)

    def test_native_menu_root_reuses_current_rumps_menu(self):
        native = object()
        app = SimpleNamespace(_menu=SimpleNamespace(_menu=native))
        self.assertIs(native_menu_root(app), native)

    def test_menu_error_keeps_window_disabled_without_raising(self):
        errors = []
        window = Mock()
        window.show.side_effect = RuntimeError("AppKit unavailable")
        self.assertFalse(safe_show(window, errors.append))
        self.assertEqual(len(errors), 1)


if __name__ == "__main__":
    unittest.main()
