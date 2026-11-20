#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from datetime import datetime
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from market_news_client import NewsItem
from stock_menubar import StockMenuBar
from today_headlines import TodayHeadlinesState


NOW = datetime(2026, 10, 23, 10)


class TodayHeadlinesServiceTests(unittest.TestCase):
    def app(self, directory):
        app = StockMenuBar.__new__(StockMenuBar)
        app.log_dir = directory
        app.today_headlines_file = str(Path(directory) / "today_headlines.json")
        app._today_headlines_report_file = str(Path(directory) / "_today_headlines.txt")
        app._today_headlines_state = TodayHeadlinesState()
        app._today_headlines_lock = threading.Lock()
        app._today_headlines_refreshing = False
        app.log = lambda *args: None
        return app

    def test_refresh_persists_current_items_and_keeps_fetch_channel(self):
        with tempfile.TemporaryDirectory() as directory:
            app = self.app(directory)
            item = NewsItem(
                title="央行发布政策",
                published_at=NOW,
                publisher_source="第一财经",
                fetch_channel="EASTMONEY",
                url="https://example.com/news",
            )
            with patch("stock_menubar.fetch_today", return_value=[item]):
                app._refresh_today_headlines(at=NOW)
            self.assertEqual(app._today_headlines_state.items[0].publisher_source, "第一财经")
            self.assertEqual(app._today_headlines_state.items[0].fetch_channel, "EASTMONEY")
            self.assertTrue(Path(app.today_headlines_file).exists())
            text = app.today_headlines_text(detail=True, now=NOW)
            self.assertIn("来源：第一财经", text)
            self.assertIn("抓取渠道：东方财富", text)

    def test_failed_refresh_keeps_last_valid_items(self):
        with tempfile.TemporaryDirectory() as directory:
            app = self.app(directory)
            item = NewsItem(
                title="昨日缓存",
                published_at=NOW,
                publisher_source="第一财经",
                fetch_channel="EASTMONEY",
            )
            app._today_headlines_state.refresh_succeeded([item], NOW)
            with patch("stock_menubar.fetch_today", side_effect=RuntimeError("offline")):
                app._refresh_today_headlines(at=NOW.replace(hour=11))
            self.assertEqual(app._today_headlines_state.items[0].title, "昨日缓存")
            self.assertIn("offline", app._today_headlines_state.error)

    def test_limit_stocks_prefers_eastmoney_pool_and_marks_source(self):
        app = StockMenuBar.__new__(StockMenuBar)
        app._limit_stocks = {}
        app._limit_stocks_at = None
        app._limit_review_key = None
        app._build_board_map = lambda: {"浦发银行": ["银行"]}
        app.log = lambda *args: None
        app._save_screen_results = lambda: None
        app._refresh_observation_pool = lambda hits, at: None
        app._sina_batch_quote = lambda codes: self.fail("东财成功时不应扫描新浪")
        row = {
            "code": "sh600000", "name": "浦发银行", "change_pct": 10.0,
            "source": "EASTMONEY_LIMIT_POOL",
        }
        result = {
            "up": [row], "down": [], "source": "EASTMONEY_LIMIT_POOL",
        }
        with patch("stock_menubar.fetch_pools", return_value=result) as fetch:
            stocks = app.get_limit_stocks(at=NOW)
        fetch.assert_called_once()
        self.assertEqual(stocks["source"], "EASTMONEY_LIMIT_POOL")
        self.assertEqual(stocks["up"][0]["boards"], ["银行"])
        self.assertEqual(stocks["up_boards"], {"银行": ["浦发银行"]})

    def test_fresh_limit_pool_is_queued_for_review_without_new_screen_scan(self):
        class ImmediateThread:
            def __init__(self, target, args=(), daemon=None):
                self.target = target
                self.args = args

            def start(self):
                self.target(*self.args)

        with tempfile.TemporaryDirectory() as directory:
            app = StockMenuBar.__new__(StockMenuBar)
            app._limit_stocks = {"up": [], "down": []}
            app._limit_stocks_at = None
            app._limit_review_key = None
            app._build_board_map = lambda: {}
            app.log = lambda *args: None
            app._save_screen_results = lambda: None
            reviews = []
            app._refresh_observation_pool = lambda hits, at: reviews.append((hits, at))
            row = {
                "code": "sh600000", "name": "涨停股", "price": 10.0,
                "change_pct": 10.0, "source": "EASTMONEY_LIMIT_POOL",
                "limit_streak": 2, "open_count": 0,
                "seal_to_turnover_pct": 20.0,
            }
            with patch("stock_menubar.fetch_pools", return_value={"up": [row], "down": []}), \
                 patch("stock_menubar.threading.Thread", ImmediateThread):
                app.get_limit_stocks(at=datetime(2026, 10, 25, 20, 30))

            hits, reviewed_at = reviews[0]
            self.assertEqual(hits[0]["code"], "sh600000")
            self.assertEqual(hits[0]["source"], "limit")
            self.assertEqual(reviewed_at, datetime(2026, 10, 25, 20, 30))

    def test_limit_review_retries_when_background_thread_cannot_start(self):
        class FailingThread:
            def __init__(self, target, args=(), daemon=None):
                self.target = target
                self.args = args

            def start(self):
                raise RuntimeError("thread start failed")

        class ImmediateThread:
            def __init__(self, target, args=(), daemon=None):
                self.target = target
                self.args = args

            def start(self):
                self.target(*self.args)

        app = StockMenuBar.__new__(StockMenuBar)
        app._limit_stocks = {
            "up": [{
                "code": "sh600000", "name": "涨停股", "price": 10.0,
                "change_pct": 10.0, "source": "EASTMONEY_LIMIT_POOL",
                "limit_streak": 1, "open_count": 0,
                "seal_to_turnover_pct": 20.0,
            }],
            "down": [],
            "source": "EASTMONEY_LIMIT_POOL",
        }
        app._limit_stocks_at = NOW
        app._limit_review_key = None
        reviews = []
        app._refresh_observation_pool = lambda hits, at: reviews.append((hits, at))

        with patch("stock_menubar.threading.Thread", FailingThread):
            with self.assertRaises(RuntimeError):
                app._schedule_limit_observation_review(NOW)
        with patch("stock_menubar.threading.Thread", ImmediateThread):
            app._schedule_limit_observation_review(NOW)

        self.assertEqual(len(reviews), 1)
        self.assertEqual(reviews[0][0][0]["code"], "sh600000")


if __name__ == "__main__":
    unittest.main()
