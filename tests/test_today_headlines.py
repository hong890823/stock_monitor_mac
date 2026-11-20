#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import market_news_client
from market_news_client import (
    NewsItem,
    fetch_today,
    parse_eastmoney,
    parse_sina,
    parse_wallstreetcn_important,
)
from news_digest_policy import NewsCategory, classify_title, select_headlines
from today_headlines import TodayHeadlinesState, format_headlines, load_state, save_state


def item(title, minute, source="第一财经", channel="EASTMONEY", day=23):
    return NewsItem(
        title=title,
        published_at=datetime(2026, 10, day, 10, minute),
        publisher_source=source,
        fetch_channel=channel,
        url="https://example.com/news",
    )


class NewsSelectionTests(unittest.TestCase):
    def test_select_filters_today_deduplicates_and_ranks(self):
        rows = [
            item("市场快讯", 1),
            item("央行发布政策", 2),
            item("半导体行业订单增加", 3),
            item("公司披露业绩", 4),
            item("央行发布政策", 2, source="其他媒体"),
            item("旧闻", 0, source="新华社", channel="SINA", day=22),
        ]
        selection = select_headlines(rows, datetime(2026, 10, 23, 12, 0))
        self.assertEqual(selection.detail[0].category, NewsCategory.TECHNOLOGY)
        self.assertEqual(len(selection.detail), 4)
        self.assertEqual(selection.card[0].item.title, "半导体行业订单增加")

    def test_select_prioritizes_high_value_technology_news(self):
        self.assertTrue(hasattr(NewsCategory, "TECHNOLOGY"))
        rows = [
            item("央行发布政策", 4),
            item("英伟达发布新一代AI芯片", 3),
            item("机器人行业获得重大订单", 2),
        ]
        selection = select_headlines(rows, datetime(2026, 10, 23, 12, 0))
        self.assertEqual(selection.detail[0].category, NewsCategory.TECHNOLOGY)
        self.assertEqual(selection.detail[1].category, NewsCategory.TECHNOLOGY)
        self.assertEqual(selection.detail[2].category, NewsCategory.MACRO_POLICY)

    def test_select_prefers_wallstreetcn_for_exact_duplicate_title(self):
        rows = [
            item("央行发布政策", 10, source="其他媒体", channel="SINA"),
            item("央行发布政策", 5, source="华尔街见闻", channel="WALLSTREETCN"),
            item("半导体行业订单增加", 3),
        ]
        selection = select_headlines(rows, datetime(2026, 10, 23, 12, 0))
        duplicate = next(row.item for row in selection.detail if row.item.title == "央行发布政策")
        self.assertEqual("WALLSTREETCN", duplicate.fetch_channel)
        self.assertEqual("半导体行业订单增加", selection.detail[0].item.title)

    def test_select_keeps_newer_source_for_normalized_but_nonexact_title(self):
        rows = [
            item("Policy Update", 10, source="其他媒体", channel="SINA"),
            item("policy   update", 5, source="华尔街见闻", channel="WALLSTREETCN"),
        ]
        selection = select_headlines(rows, datetime(2026, 10, 23, 12, 0))
        self.assertEqual("SINA", selection.detail[0].item.fetch_channel)

    def test_technology_english_keywords_use_word_boundaries(self):
        self.assertEqual(classify_title("Daily market update"), NewsCategory.MARKET_GENERAL)
        self.assertEqual(classify_title("NVIDIA AI platform update"), NewsCategory.TECHNOLOGY)

    def test_card_and_detail_limits(self):
        rows = [item(f"央行新闻{i}", i) for i in range(25)]
        selection = select_headlines(
            rows, datetime(2026, 10, 23, 12, 0), card_limit=5, detail_limit=20
        )
        self.assertEqual(len(selection.card), 5)
        self.assertEqual(len(selection.detail), 20)

    def test_format_keeps_publisher_and_fetch_channel_separate(self):
        selection = select_headlines([item("央行发布政策", 2)], datetime(2026, 10, 23, 12))
        text = format_headlines(selection, datetime(2026, 10, 23, 12), detail=True)
        self.assertIn("来源：第一财经", text)
        self.assertIn("抓取渠道：东方财富", text)
        self.assertIn("https://example.com/news", text)


class NewsClientTests(unittest.TestCase):
    def test_parse_eastmoney_preserves_publisher_and_url(self):
        payload = json.dumps({"data": {"list": [{
            "title": "央行发布政策",
            "showtime": "2026-10-23 10:02:00",
            "media": "第一财经",
            "url": "//example.com/east",
        }]}})
        rows = parse_eastmoney(payload)
        self.assertEqual(rows[0].publisher_source, "第一财经")
        self.assertEqual(rows[0].fetch_channel, "EASTMONEY")
        self.assertEqual(rows[0].url, "https://example.com/east")

    def test_parse_sina_jsonp_preserves_separate_channel(self):
        payload = 'callback({"result":{"data":[{"title":"行业订单增加","ctime":"2026-10-23 11:00:00","media_name":"财联社","url":"https://example.com/sina"}]}})'
        rows = parse_sina(payload)
        self.assertEqual(rows[0].publisher_source, "财联社")
        self.assertEqual(rows[0].fetch_channel, "SINA")

    def test_parse_wallstreetcn_requires_score_two_and_applies_title_fallback(self):
        payload = json.dumps({"code": 20000, "data": {"items": [
            {"id": 1, "score": 2, "title": "", "highlight_title": "重要快讯", "display_time": 1792720980,
             "uri": "https://wallstreetcn.com/livenews/1", "channels": ["A股", "宏观"]},
            {"id": 2, "score": 1, "title": "不应出现", "display_time": 1792721000},
        ]}})
        rows = parse_wallstreetcn_important(payload)
        self.assertEqual(1, len(rows))
        self.assertEqual("重要快讯", rows[0].title)
        self.assertEqual(datetime(2026, 10, 23, 10, 3), rows[0].published_at)
        self.assertEqual(("A股", "宏观"), rows[0].channels)

    def test_fetch_wallstreetcn_passes_verified_request_headers(self):
        payload = json.dumps({"code": 20000, "data": {"items": []}})
        calls = []

        def fetcher(url, **kwargs):
            calls.append((url, kwargs))
            return payload

        rows = market_news_client.fetch_wallstreetcn_important(fetcher=fetcher)

        self.assertEqual([], rows)
        self.assertEqual(market_news_client.WALLSTREETCN_IMPORTANT_URL, calls[0][0])
        self.assertEqual(
            "https://wallstreetcn.com/live/global",
            calls[0][1]["headers"]["Referer"],
        )
        self.assertIn("Mozilla/5.0", calls[0][1]["headers"]["User-Agent"])

    def test_parse_rss_feed_preserves_source_channel_and_url(self):
        self.assertTrue(hasattr(market_news_client, "parse_feed"))
        payload = """<?xml version="1.0"?>
        <rss version="2.0"><channel>
          <item>
            <title>AI 芯片进入新一轮竞争</title>
            <pubDate>Fri, 23 Oct 2026 10:03:00 +0800</pubDate>
            <link>https://example.com/tech</link>
            <category>人工智能</category>
          </item>
        </channel></rss>
        """
        rows = market_news_client.parse_feed(
            payload,
            publisher_source="Techmeme",
            fetch_channel="TECHMEME",
        )
        self.assertEqual(rows[0].title, "AI 芯片进入新一轮竞争")
        self.assertEqual(rows[0].published_at, datetime(2026, 10, 23, 10, 3))
        self.assertEqual(rows[0].publisher_source, "Techmeme")
        self.assertEqual(rows[0].fetch_channel, "TECHMEME")
        self.assertEqual(rows[0].url, "https://example.com/tech")

    def test_fetch_merges_financial_and_technology_sources(self):
        east = json.dumps({"data": {"list": [{
            "title": "公司披露业绩", "showtime": "2026-10-23 10:01:00", "media": "A"
        }]}})
        sina = json.dumps({"result": {"data": [{
            "title": "行业订单增加", "ctime": "2026-10-23 10:02:00", "media_name": "B"
        }]}})
        tech = """<rss version="2.0"><channel><item>
          <title>AI 芯片进入新一轮竞争</title>
          <pubDate>Fri, 23 Oct 2026 10:03:00 +0800</pubDate>
          <link>https://example.com/tech</link>
        </item></channel></rss>"""
        wallstreetcn = json.dumps({"code": 20000, "data": {"items": [{
            "id": 3, "score": 2, "title": "华尔街见闻重要快讯", "display_time": 1792720980
        }]}})
        calls = []

        def fetcher(url, **kwargs):
            calls.append(url)
            if "eastmoney" in url:
                return east
            if "sina" in url:
                return sina
            if "wallstcn" in url:
                return wallstreetcn
            return tech

        rows = fetch_today(datetime(2026, 10, 23, 12), fetcher=fetcher)
        self.assertGreaterEqual(len(calls), 4)
        self.assertEqual(
            {row.fetch_channel for row in rows},
            {"EASTMONEY", "SINA", "WALLSTREETCN", "TECHMEME", "INFOQ", "JIQIZHIXIN", "36KR"},
        )
        self.assertEqual(len(rows), 7)


class TodayHeadlinesStateTests(unittest.TestCase):
    def test_refresh_window_and_thirty_minute_interval(self):
        state = TodayHeadlinesState(last_attempt_at=datetime(2026, 10, 23, 9, 0))
        self.assertFalse(state.should_refresh(datetime(2026, 10, 23, 9, 15)))
        self.assertTrue(state.should_refresh(datetime(2026, 10, 23, 9, 30)))
        self.assertFalse(state.should_refresh(datetime(2026, 10, 23, 8, 29)))
        self.assertFalse(state.should_refresh(datetime(2026, 10, 23, 22, 1)))
        self.assertTrue(state.should_refresh(datetime(2026, 10, 23, 22, 1), force=True))

    def test_display_items_hide_older_news(self):
        state = TodayHeadlinesState(items=[item("今日", 1), item("昨日", 1, day=22)])
        self.assertEqual([row.title for row in state.display_items(datetime(2026, 10, 23))], ["今日"])

    def test_state_round_trip_retains_last_valid_items(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "headlines.json"
            state = TodayHeadlinesState(
                items=[item("今日", 1)],
                updated_at=datetime(2026, 10, 23, 12),
                last_attempt_at=datetime(2026, 10, 23, 12),
            )
            save_state(path, state)
            loaded = load_state(path)
            self.assertEqual(loaded.items[0].title, "今日")
            self.assertEqual(loaded.updated_at, datetime(2026, 10, 23, 12))


if __name__ == "__main__":
    unittest.main()
