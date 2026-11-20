import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from position_allocation import PositionAllocationStore
from stock_menubar import StockMenuBar
from tests.test_portfolio_update_menu import _StrictFakeMenuItem
from trade_ledger import TradeLedger


class PositionAllocationUiTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = object.__new__(StockMenuBar)
        self.app.log_dir = self.directory.name
        self.app.portfolio_file = str(Path(self.directory.name) / "portfolio.json")
        self.app._daily_report_state = {}
        self.app.log = Mock()
        self.app._position_allocation_store = PositionAllocationStore(
            Path(self.directory.name) / "position_allocations.json"
        )
        self.app._position_allocation_store.set_policy(
            "sh600875", {"mode": "core_rolling", "core_target": 600}
        )
        self.app._position_allocation_store.set_policy(
            "sh600759", {"mode": "risk", "core_target": 0}
        )
        self.app.portfolio = {"positions": [
            {"code": "sh600875", "name": "东方电气", "quantity": 800, "cost": 35.366},
            {"code": "sh600759", "name": "ST洲际", "quantity": 20000, "cost": 5.421},
        ]}
        self.app.stock_data = {"sh600875": {"date": "2026-11-16", "price": 21.24}}
        self.app._trade_ledger = TradeLedger()
        self.app._trade_ledger.sync_legacy_positions(self.app.portfolio["positions"])
        self.app._portfolio_update_menu_item = _StrictFakeMenuItem("修改数量/成本")
        self.app._portfolio_allocation_menu_item = _StrictFakeMenuItem("底仓/滚动仓设置")
        self.app._maybe_refresh_portfolio_analysis = Mock()
        self.app._alert = Mock()
        self.app._window = Mock(return_value=SimpleNamespace(
            run=lambda: SimpleNamespace(clicked=False, text="")
        ))
        menu_patch = patch("stock_menubar.rumps.MenuItem", _StrictFakeMenuItem)
        menu_patch.start()
        self.addCleanup(menu_patch.stop)

    def titles(self):
        return [item.title for item in self.app._portfolio_allocation_menu_item.children]

    def respond(self, text, clicked=True):
        self.app._window.return_value.run = lambda: SimpleNamespace(clicked=clicked, text=text)

    def test_menus_show_per_stock_allocation_and_edit_opens_correct_stock(self):
        self.app._refresh_portfolio_update_menu()
        self.assertTrue(self.titles(), "持仓设置缺少分仓子菜单")
        self.assertIn("底仓600股", self.titles()[0])
        self.assertIn("滚动仓200股", self.titles()[0])
        self.assertIn("风险观察仓20,000股", self.titles()[1])
        self.assertIn("滚动仓200股", self.app._portfolio_update_menu_item.children[0].title)
        self.app._portfolio_allocation_menu_item.children[0].callback(None)
        self.assertIn("东方电气", self.app._window.call_args.kwargs["title"])

    def test_single_edit_recomputes_allocation_and_cost_only_preserves_target(self):
        self.app._refresh_portfolio_update_menu()
        self.app._apply_portfolio_quantity_change("sh600875", 600, 35.366, "2026-11-16", "manual_edit")
        self.assertIn("底仓600股", self.titles()[0])
        self.assertIn("滚动仓0股", self.titles()[0])
        self.app._apply_portfolio_quantity_change("sh600875", 600, 34, "2026-11-16", "manual_edit")
        self.assertIn("滚动仓0股", self.titles()[0])
        self.assertEqual(self.app._position_allocation_store.get_policy("sh600875")["core_target"], 600)

    def test_buy_updates_display_but_does_not_make_locked_shares_sellable(self):
        self.app._apply_portfolio_quantity_change("sh600875", 1000, 35, "2026-11-16", "manual_edit")
        self.assertTrue(self.titles(), "加仓后没有更新分仓菜单")
        self.assertIn("滚动仓400股", self.titles()[0])
        summary = self.app._trade_ledger.position_summary("sh600875", "2026-11-16")
        self.assertEqual(summary["today_locked_quantity"], 200)
        self.assertEqual(summary["sellable_quantity"], 800)

    def test_batch_edit_and_clear_keep_sum_equal_to_new_holdings(self):
        self.app._resolve_portfolio_stock = lambda keyword: (keyword, keyword)
        self.respond("sh600875,500,35.366,2026-11-16;sh600759,0,5.421,2026-11-16")
        self.app.show_portfolio_update(None)
        self.assertTrue(self.titles(), "批量修改后没有更新分仓菜单")
        self.assertIn("底仓500股 · 滚动仓0股 · 风险观察仓0股", self.titles()[0])
        self.assertIn("底仓0股 · 滚动仓0股 · 风险观察仓0股", self.titles()[1])

    def test_ledger_sync_refreshes_menu_without_resetting_policy(self):
        self.app._refresh_portfolio_update_menu()
        self.app._trade_ledger.record_trade("sell", "sh600875", "东方电气", "2026-11-16", 200, 21.24)
        self.app._sync_portfolio_from_trade_ledger()
        self.assertTrue(self.titles(), "账本同步后没有更新分仓菜单")
        self.assertIn("滚动仓0股", self.titles()[0])
        self.assertEqual(self.app.portfolio["positions"][0]["quantity"], 600)

    def test_editor_saves_custom_target_without_altering_holdings_or_trades(self):
        self.assertTrue(callable(getattr(self.app, "show_portfolio_allocation_update", None)))
        before = json.dumps(self.app.portfolio)
        trades = list(self.app._trade_ledger.trades)
        self.respond("400")
        self.app.show_portfolio_allocation_update(None, "sh600875")
        self.assertEqual(json.dumps(self.app.portfolio), before)
        self.assertEqual(self.app._trade_ledger.trades, trades)
        self.assertEqual(self.app._position_allocation_store.get_policy("sh600875")["core_target"], 400)
        self.assertIn("滚动仓400股", self.titles()[0])
        loaded = PositionAllocationStore(self.app._position_allocation_store.path)
        self.assertEqual(loaded.get_policy("sh600875")["core_target"], 400)

    def test_editor_supports_risk_mode_and_rejects_bad_or_cancelled_input(self):
        self.assertTrue(callable(getattr(self.app, "show_portfolio_allocation_update", None)))
        for text, clicked in [("150", True), ("-100", True), ("nan", True), ("", True), ("观察", False)]:
            self.respond(text, clicked)
            self.app.show_portfolio_allocation_update(None, "sh600875")
            self.assertEqual(self.app._position_allocation_store.get_policy("sh600875")["core_target"], 600)
        self.respond("观察")
        self.app.show_portfolio_allocation_update(None, "sh600875")
        self.assertIn("风险观察仓800股", self.titles()[0])

    def test_editor_can_apply_program_recommendation_without_overwriting_by_default(self):
        self.app._last_portfolio_results = [{
            "code": "sh600875", "name": "东方电气", "quantity": 800,
            "continuation_state": "BREAK_DEFENSE", "trend_weak": True,
            "relative_strength": -3.0, "fundamental_level": "NEUTRAL",
            "priority_evidence": {"risk_confirmed": False, "exit_triggered": False},
        }]
        self.app._refresh_portfolio_update_menu()
        self.assertIn("建议底仓", self.titles()[0])
        self.respond("采用建议")
        self.app.show_portfolio_allocation_update(None, "sh600875")
        self.assertEqual(self.app._position_allocation_store.get_policy("sh600875")["core_target"], 200)

    def test_allocation_menu_exposes_preset_buttons_and_auto_rolling_remainder(self):
        self.app._refresh_portfolio_update_menu()
        allocation_item = self.app._portfolio_allocation_menu_item.children[0]
        option_titles = [child.title for child in allocation_item.children]
        self.assertIn("底仓50%（400股）", option_titles)
        self.assertIn("风险观察（底仓0股）", option_titles)
        next(child for child in allocation_item.children if child.title == "底仓50%（400股）").callback(None)
        self.assertEqual(self.app._position_allocation_store.get_policy("sh600875")["core_target"], 400)
        self.assertIn("滚动仓400股", self.titles()[0])

    def test_quantity_dialog_shows_allocation_and_separates_it_from_sellability(self):
        self.app.show_portfolio_position_update(None, "sh600875")
        message = self.app._window.call_args.kwargs["message"]
        self.assertIn("底仓600股", message)
        self.assertIn("滚动仓200股", message)
        self.assertIn("不等于当日可卖", message)

    def test_empty_and_repeated_refreshes_do_not_clear_uninitialized_menu(self):
        self.app.portfolio["positions"] = []
        self.app._refresh_portfolio_update_menu()
        self.assertTrue(self.titles(), "空持仓分仓菜单缺少说明")
        self.app._refresh_portfolio_update_menu()
        self.assertIn("暂无", self.titles()[0])

    def test_failed_config_save_keeps_display_target_and_holdings(self):
        self.app._refresh_portfolio_update_menu()
        titles = self.titles()
        holdings = json.dumps(self.app.portfolio)
        self.respond("400")
        with patch("position_allocation.os.replace", side_effect=OSError("磁盘已满")):
            self.app.show_portfolio_allocation_update(None, "sh600875")
        self.assertEqual(self.titles(), titles)
        self.assertEqual(json.dumps(self.app.portfolio), holdings)
        self.assertEqual(self.app._alert.call_args.kwargs["title"], "分仓保存失败")
        self.assertEqual(self.app._position_allocation_store.get_policy("sh600875")["core_target"], 600)

    def test_broken_config_is_visible_and_cannot_be_edited_over(self):
        path = self.app._position_allocation_store.path
        path.write_text("broken", encoding="utf-8")
        self.app._position_allocation_store = PositionAllocationStore(path)
        self.app._refresh_portfolio_update_menu()
        self.assertIn("分仓配置读取失败", self.titles()[0])
        self.app.show_portfolio_allocation_update(None, "sh600875")
        self.assertEqual(self.app._alert.call_args.kwargs["title"], "分仓设置不可用")
        self.app._window.assert_not_called()
        self.assertEqual(path.read_text(encoding="utf-8"), "broken")

    def test_unknown_stock_stays_unconfigured_until_user_sets_target(self):
        self.app.portfolio["positions"].append(
            {"code": "sz000001", "name": "平安银行", "quantity": 700, "cost": 10}
        )
        self.app._refresh_portfolio_update_menu()
        self.assertIn("分仓未设置", self.titles()[-1])
        self.assertIn("滚动仓0股", self.titles()[-1])
        self.respond("500")
        self.app.show_portfolio_allocation_update(None, "sz000001")
        self.assertIn("底仓500股 · 滚动仓200股", self.titles()[-1])

    def test_clear_keeps_target_visible_in_editor_and_reentry_uses_it(self):
        self.app._apply_portfolio_quantity_change("sh600875", 0, 35, "2026-11-16", "manual_edit")
        self.assertIn("底仓0股 · 滚动仓0股 · 风险观察仓0股", self.titles()[0])
        self.app.show_portfolio_allocation_update(None, "sh600875")
        self.assertEqual(self.app._window.call_args.kwargs["default_text"], "600")
        self.app._apply_portfolio_quantity_change("sh600875", 1000, 21, "2026-11-17", "manual_edit")
        self.assertIn("底仓600股 · 滚动仓400股", self.titles()[0])

    def test_failed_batch_save_does_not_change_targets_or_visible_allocation(self):
        self.app._refresh_portfolio_update_menu()
        titles = self.titles()
        holdings = json.dumps(self.app.portfolio)
        self.app._resolve_portfolio_stock = lambda keyword: (keyword, keyword)
        self.respond("sh600875,500,35.366,2026-11-16;sh600759,0,5.421,2026-11-16")
        with patch.object(self.app, "_save_portfolio", return_value=False):
            self.app.show_portfolio_update(None)
        self.assertEqual(self.titles(), titles)
        self.assertEqual(json.dumps(self.app.portfolio), holdings)
        self.assertEqual(self.app._position_allocation_store.get_policy("sh600875")["core_target"], 600)


if __name__ == "__main__":
    unittest.main()
