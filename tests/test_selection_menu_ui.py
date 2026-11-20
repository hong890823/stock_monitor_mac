from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from observation_pool import ObservationPool
from stock_menubar import StockMenuBar
from tests.test_menu_format import _FakeMenuItem, _FakeRumps


NOW = datetime(2026, 10, 23, 15)


def record(code, name, state, **overrides):
    value = {
        "code": code,
        "name": name,
        "status": "ready" if state == "BUY_CANDIDATE" else "observing",
        "data_status": "已复核",
        "state": state,
        "price": 10.0,
        "observation_days": 2,
        "confirmation_rounds": 1,
        "last_reviewed_date": "2026-10-23",
    }
    value.update(overrides)
    return value


class SelectionMenuUiTests(unittest.TestCase):
    def setUp(self):
        self.app = StockMenuBar.__new__(StockMenuBar)
        self.app.observation_pool = ObservationPool()
        self.app.observation_pool.records = {
            "sh600003": record("sh600003", "已晋级", "BUY_CANDIDATE"),
            "sh600002": record("sh600002", "待确认", "NEAR_ENTRY"),
            "sh600001": record("sh600001", "持续观察", "OBSERVING"),
            "sh600004": record(
                "sh600004",
                "今日历史",
                "OBSERVING",
                first_observed_date="2026-10-20",
                last_entry_alert={
                    "date": "2026-10-23",
                    "at": "2026-10-23T10:32:00",
                    "price": 10.0,
                    "delivery_status": "sent",
                    "code": "sh600004",
                    "first_observed_date": "2026-10-20",
                },
            ),
        }
        self.app.indicator_data = []
        self.app.relaxed_indicator_data = []
        self.app.five_one_three_data = []
        self.app.five_one_three_stats = {}
        self.app.indicator_results_stale = False
        self.app.indicator_results_stale_at = None
        self.app._last_intraday_indicator_at = None
        self.app._observation_last_error = None
        self.app._entry_review_error = None
        self.app.indicator_refresh_status = lambda: "测试"
        self.app.indicator_refresh_scheduler = SimpleNamespace(
            last_success_at=lambda: None,
            last_error=lambda: None,
        )
        self.app._menu = {"📈 选股": _FakeMenuItem("📈 选股")}

    def test_native_menu_only_shows_top_two_sections(self):
        with patch("stock_menubar.datetime") as clock, patch("stock_menubar.rumps", _FakeRumps):
            clock.now.return_value = NOW
            self.app.update_selection_menu()

        children = self.app.menu["📈 选股"].children
        item_titles = [
            child.title for child in children if isinstance(child, _FakeMenuItem)
        ]
        self.assertEqual(item_titles[:2], [
            "• 已晋级(sh600003)｜¥10.00｜可择机",
            "🔄 重扫选股",
        ])
        self.assertFalse(any("候选概览" in title for title in item_titles))
        self.assertFalse(any("🎯" in title or "🟡" in title or "🟣" in title for title in item_titles))
        self.assertFalse(any("今日历史" in title for title in item_titles))
        self.assertFalse(any("持续观察" in title for title in item_titles))
        self.assertNotIn("🔎 持续观察池", item_titles)

    def test_review_and_report_actions_are_direct_menu_items(self):
        with patch("stock_menubar.datetime") as clock, patch("stock_menubar.rumps", _FakeRumps):
            clock.now.return_value = NOW
            self.app.update_selection_menu()

        item_titles = [
            child.title for child in self.app.menu["📈 选股"].children
            if isinstance(child, _FakeMenuItem)
        ]
        self.assertIn("🔄 复核观察池", item_titles)
        self.assertIn("📋 完整观察报告", item_titles)
        self.assertIn("🔄 重扫选股", item_titles)
        self.assertNotIn("第一档 · 严格低位反转（0只）", item_titles)
        self.assertNotIn("第二档 · 宽松预警（0只，仅预警不入池）", item_titles)

    def test_empty_top_page_shows_explicit_market_gate_message(self):
        self.app.observation_pool.records = {
            "sh600010": record(
                "sh600010", "持续观察", "OBSERVING",
                benchmark_ok=False,
                risk_facts=[{
                    "kind": "MARKET_BELOW_MA20",
                    "label": "大盘低于M20",
                    "severity": "watch",
                    "blocks_promotion": True,
                }],
                promotion_blockers=["大盘低于M20"],
            ),
        }
        with patch("stock_menubar.datetime") as clock, patch("stock_menubar.rumps", _FakeRumps):
            clock.now.return_value = NOW
            self.app.update_selection_menu()

        item_titles = [
            child.title for child in self.app.menu["📈 选股"].children
            if isinstance(child, _FakeMenuItem)
        ]
        self.assertEqual(item_titles[0], "暂无最高档候选（市场门控暂停）")
        self.assertFalse(any("持续观察" in title for title in item_titles))
        self.assertEqual(self.app.menu["📈 选股"].title, "📈 选股 · 观察1")


if __name__ == "__main__":
    unittest.main()
