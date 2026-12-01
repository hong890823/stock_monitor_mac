# -*- coding: utf-8 -*-
"""删除监控股票对话框：范围覆盖整个监控列表 + 序号输入。

回归背景（2026-11-30）：
- 旧实现只把 show_in_bar（顶部栏显示）的个股列为候选，监控列表里
  未上顶部栏的个股无法通过对话框删除；
- 列表展示序号但输入解析不认序号，输入 "3" 直接"未找到"。

回归背景（2026-12-01）：
- 持仓股随持仓合并显示在“监控.龙空龙”菜单，但此入口只管理自选股；
  输入持仓股名称只弹“未找到”，用户误以为删不掉。命中持仓股时应
  指引到 📦 持仓信息 → ➖ 删除监控股票。
"""
from types import SimpleNamespace
import unittest

from stock_menubar import (
    StockMenuBar,
    parse_watchlist_delete_keyword,
    watchlist_deletable_stocks,
)


def _watchlist():
    return [
        {"code": "sh000001", "name": "上证", "show_in_bar": True},
        {"code": "sz399006", "name": "创业", "show_in_bar": False},
        {"code": "sh600522", "name": "中天", "show_in_bar": True},
        {"code": "sh600884", "name": "杉杉", "show_in_bar": False},
        {"code": "sz002459", "name": "晶澳", "show_in_bar": False},
    ]


class WatchlistDeletableStocksTests(unittest.TestCase):
    def test_excludes_indices_and_keeps_order(self):
        stocks = watchlist_deletable_stocks(_watchlist())
        self.assertEqual(
            [item["code"] for item in stocks],
            ["sh600522", "sh600884", "sz002459"],
        )

    def test_includes_stocks_not_shown_in_bar(self):
        codes = {item["code"] for item in watchlist_deletable_stocks(_watchlist())}
        self.assertIn("sh600884", codes)   # 未上顶部栏
        self.assertIn("sz002459", codes)   # 未上顶部栏


class ParseDeleteKeywordTests(unittest.TestCase):
    def setUp(self):
        self.candidates = watchlist_deletable_stocks(_watchlist())

    def test_number_input_selects_row_by_index(self):
        kind, payload = parse_watchlist_delete_keyword(self.candidates, "2")
        self.assertEqual(kind, "index")
        self.assertEqual(payload["code"], "sh600884")

    def test_index_out_of_range_falls_back_to_code_substring(self):
        # 600522 是纯数字但序号越界：应退回子串匹配命中 sh600522
        kind, payload = parse_watchlist_delete_keyword(self.candidates, "600522")
        self.assertEqual(kind, "matches")
        self.assertEqual([item["code"] for item in payload], ["sh600522"])

    def test_code_regex_returns_code(self):
        kind, payload = parse_watchlist_delete_keyword(self.candidates, "SZ002459")
        self.assertEqual(kind, "code")
        self.assertEqual(payload, "sz002459")

    def test_name_substring_matches_multiple(self):
        kind, payload = parse_watchlist_delete_keyword(
            [{"code": "sh600001", "name": "甲科技"},
             {"code": "sh600002", "name": "乙科技"},
             {"code": "sh600003", "name": "丙股份"}], "科技",
        )
        self.assertEqual(kind, "matches")
        self.assertEqual(len(payload), 2)

    def test_empty_and_unknown_return_none(self):
        self.assertEqual(parse_watchlist_delete_keyword(self.candidates, ""), ("none", None))
        self.assertEqual(parse_watchlist_delete_keyword(self.candidates, "不存在"), ("none", None))


class _FakeResponse:
    def __init__(self, text, clicked=True):
        self.text = text
        self.clicked = clicked


class DeleteStockDialogFlowTests(unittest.TestCase):
    """用假窗口驱动 delete_stock_dialog 全流程（不实例化 rumps.App）。"""

    def _run(self, inputs, watchlist=None, search_results=None, portfolio=None):
        deleted = []
        alerts = []
        windows = []

        def fake_window(**kwargs):
            windows.append(kwargs)
            return SimpleNamespace(run=lambda: _FakeResponse(inputs.pop(0)))

        fake = SimpleNamespace(
            watchlist=watchlist if watchlist is not None else _watchlist(),
            portfolio=portfolio if portfolio is not None else {"positions": []},
            _window=fake_window,
            _alert=lambda **kwargs: alerts.append(kwargs),
            search_stock=lambda keyword: list(search_results or []),
            _delete_stock_by_code=lambda code: deleted.append(code),
        )
        StockMenuBar.delete_stock_dialog(fake, None)
        return deleted, alerts, windows

    def test_index_input_deletes_stock_not_shown_in_bar(self):
        # 序号 3 = sz002459（未上顶部栏）：两个回归点一起锁
        deleted, alerts, windows = self._run(["3"])
        self.assertEqual(deleted, ["sz002459"])
        self.assertEqual(alerts, [])
        self.assertIn("（未上顶部栏）", windows[0]["message"])

    def test_full_list_is_offered_not_only_bar_stocks(self):
        _, _, windows = self._run([""])
        message = windows[0]["message"]
        self.assertIn("sh600884", message)
        self.assertIn("sz002459", message)
        self.assertNotIn("sh000001", message)  # 指数不进候选

    def test_pinyin_fallback_intersects_search_results_with_watchlist(self):
        deleted, _, _ = self._run(
            ["zt"], search_results=[{"code": "sh600522", "name": "中天"}],
        )
        self.assertEqual(deleted, ["sh600522"])

    def test_multi_match_second_dialog_accepts_index(self):
        deleted, _, windows = self._run(
            ["科技", "1"], watchlist=[
                {"code": "sh600001", "name": "甲科技", "show_in_bar": True},
                {"code": "sh600002", "name": "乙科技", "show_in_bar": True},
            ],
        )
        self.assertEqual(len(windows), 2)  # 列表框 + 选择框
        self.assertIn("请输入序号或股票代码", windows[1]["message"])
        self.assertEqual(deleted, ["sh600001"])  # 选择框序号 1

    def test_unknown_keyword_reports_not_found(self):
        deleted, alerts, _ = self._run(["不存在"])
        self.assertEqual(deleted, [])
        self.assertEqual(alerts[0]["title"], "未找到")

    def test_position_stock_hint_points_to_portfolio_entry(self):
        # 持仓股随持仓显示在“监控.龙空龙”菜单里，但此入口只管理自选股；
        # 输入持仓股名称时应明确指引到 📦 持仓信息 的删除入口（2026-12-01）。
        deleted, alerts, _ = self._run(
            ["鼎龙"],
            portfolio={
                "positions": [
                    {"code": "sh603004", "name": "鼎龙科技", "quantity": 300},
                ]
            },
        )
        self.assertEqual(deleted, [])
        self.assertEqual(alerts[0]["title"], "这是持仓股")
        self.assertIn("删除监控股票", alerts[0]["message"])
        self.assertIn("sh603004", alerts[0]["message"])

    def test_position_hint_matches_by_code_substring(self):
        deleted, alerts, _ = self._run(
            ["603004"],
            portfolio={
                "positions": [
                    {"code": "sh603004", "name": "鼎龙科技", "quantity": 300},
                ]
            },
        )
        self.assertEqual(deleted, [])
        self.assertEqual(alerts[0]["title"], "这是持仓股")

    def test_position_hint_not_shown_for_plain_unknown_keyword(self):
        _, alerts, _ = self._run(
            ["不存在"],
            portfolio={
                "positions": [
                    {"code": "sh603004", "name": "鼎龙科技", "quantity": 300},
                ]
            },
        )
        self.assertEqual(alerts[0]["title"], "未找到")


if __name__ == "__main__":
    unittest.main()
