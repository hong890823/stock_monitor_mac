from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from observation_pool import ObservationPool
from stock_menubar import StockMenuBar
from tests.test_menu_format import _FakeMenuItem, _FakeRumps
from tests.test_observation_ui import NOW, record


class ObservationUiIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.app = StockMenuBar.__new__(StockMenuBar)
        self.app.observation_pool = ObservationPool()
        self.app.observation_pool.records = {"sh600099": record("sh600099", alert=True),
                                            "sh600098": record("sh600098", "ready")}
        self.app.indicator_data = []
        self.app.relaxed_indicator_data = []
        self.app.strong_candidate_data = []
        self.app.five_one_three_data = []
        self.app.five_one_three_stats = {}
        self.app._limit_stocks = {"up": [], "down": []}
        self.app._limit_stocks_at = None
        self.app.indicator_results_stale = False
        self.app.indicator_results_stale_at = None
        self.app._last_intraday_indicator_at = None
        self.app._observation_last_error = None
        self.app.indicator_refresh_status = lambda: "测试"
        self.app.indicator_refresh_scheduler = SimpleNamespace(last_success_at=lambda: None, last_error=lambda: None)
        self.app._menu = {"📈 选股": _FakeMenuItem("📈 选股")}

    def titles(self):
        with patch("stock_menubar.datetime") as clock:
            clock.now.return_value = NOW
            return self.app.indicator_menu_titles()

    def selection_titles(self):
        with patch("stock_menubar.datetime") as clock:
            clock.now.return_value = NOW
            return self.app.selection_section_titles()

    def test_selection_page_hides_near_entry_and_pool_summary(self):
        titles = self.selection_titles()
        self.assertEqual(titles, ["暂无最高档候选"])
        self.assertNotIn("sh600099", "\n".join(titles))
        self.assertNotIn("sh600098", "\n".join(titles))

    def test_limit_up_pool_is_visible_before_observation_review(self):
        self.app._limit_stocks = {
            "up": [{
                "code": "sh600000",
                "name": "涨停股",
                "price": 10.0,
                "change_pct": 10.0,
                "source": "EASTMONEY_LIMIT_POOL",
                "limit_streak": 2,
                "open_count": 0,
                "seal_to_turnover_pct": 20.0,
            }],
            "down": [],
        }

        titles = self.titles()

        self.assertIn("涨停板（1只）", titles)
        self.assertTrue(any("涨停股(sh600000)" in title for title in titles))

    def test_buy_point_below_screen_limit_is_promoted_and_decorated(self):
        self.app.indicator_data = [dict(code=f"sh{600000 + index}", name=f"普通{index}", price=10, rsi=20, k=20, d=15) for index in range(35)]
        self.app.indicator_data.append(dict(code="sh600099", name="目标", price=10, rsi=20, k=20, d=15))
        titles = self.titles()
        rows = [title for title in titles if "RSI 20 |" in title]
        self.assertTrue(rows[0].startswith("📋【今日曾提醒"))
        self.assertIn("目标", rows[0])
        self.assertEqual(self.app.indicator_data[-1]["name"], "目标")

    def test_all_three_strategy_lists_share_badges_and_focus_deduplicates(self):
        common = dict(code="sh600099", name="目标", price=10)
        self.app.indicator_data = [dict(common, rsi=20, k=20, d=15)]
        self.app.relaxed_indicator_data = [dict(common, relaxed_score=2, rsi_ok=True)]
        self.app.five_one_three_data = [dict(common, progress="形态已确认", detail="测试形态", gain60=2)]
        titles = self.titles()
        self.assertEqual(sum(title.startswith("📋【今日曾提醒") for title in titles), 3)

    def test_candidate_row_never_uses_confirmed_buy_badge(self):
        self.app.indicator_data = [dict(code="sh600098", name="候选", price=10, rsi=20, k=20, d=15)]
        title = next(title for title in self.titles() if "RSI 20 |" in title)
        self.assertTrue(title.startswith("🟡【其他待确认】"))

    def test_native_menu_has_no_low_tier_rows_without_raw_tiers(self):
        with patch("stock_menubar.datetime") as clock, patch("stock_menubar.rumps", _FakeRumps):
            clock.now.return_value = NOW
            self.app.update_selection_menu()
        children = self.app.menu["📈 选股"].children
        self.assertEqual(children[0].title, "暂无最高档候选")
        self.assertTrue(any(child.title == "🔄 重扫选股" for child in children if isinstance(child, _FakeMenuItem)))
        self.assertFalse(any("今日提醒" in getattr(child, "title", "") for child in children))
        self.assertFalse(any("第一档" in getattr(child, "title", "") for child in children))
        self.assertFalse(any(child.title == "🔎 持续观察池" for child in children if isinstance(child, _FakeMenuItem)))

    def test_native_menu_promotes_only_confirmed_candidate(self):
        self.app.observation_pool.records["sh600098"].update(
            status="ready",
            state="BUY_CANDIDATE",
            entry_confirmed_at="2026-10-23T10:30:00",
        )
        with patch("stock_menubar.datetime") as clock, patch("stock_menubar.rumps", _FakeRumps):
            clock.now.return_value = NOW
            self.app.update_selection_menu()
        children = self.app.menu["📈 选股"].children
        self.assertEqual(children[0].title, "• 测试98(sh600098)｜¥10.00｜可择机")

    def test_menu_bar_fallback_has_compact_count_and_current_quotes(self):
        self.app.menu_bar_fallback = Mock()
        self.app._market_turnover_lines = lambda: []
        self.app._update_menu_bar_fallback({
            "indicator": {"items": self.selection_titles(), "near_buy_count": 1},
            "index": {"items": [{"name": "上证", "price": 3000.0, "pct": 1.2}]},
            "stock": {"items": [{"name": "样本", "price": 10.0, "pct": -0.5}]},
        })
        text = self.app.menu_bar_fallback.set_summary.call_args.args[0]
        self.assertIn("📈 重点候选1", text)
        self.assertIn("上证 3000.00 ▲1.20%", text)
        self.assertIn("样本 10.00 ▼0.50%", text)

    def test_pool_menu_uses_same_labels_and_removes_today_badge_next_day(self):
        today = self.app.observation_pool.menu_lines(at=NOW)
        tomorrow = self.app.observation_pool.menu_lines(at=datetime(2026, 10, 15, 11))
        self.assertTrue(today[0].startswith("观察池摘要｜今日提醒1"))
        self.assertIn("当时触发价10.15（非当前买点）", "\n".join(today))
        self.assertTrue(tomorrow[0].startswith("观察池摘要｜今日提醒0"))


if __name__ == "__main__":
    unittest.main()
