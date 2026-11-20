#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor
import json
import re
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

import requests


EASTMONEY_URL = (
    "https://np-listapi.eastmoney.com/comm/web/getNewsByColumns"
    "?client=web&biz=web_news&column=350&order=1&needInteractData=0"
    "&page_index=1&page_size=50"
)
SINA_URL = (
    "https://feed.mix.sina.com.cn/api/roll/get"
    "?pageid=153&lid=2516&k=&num=50&page=1"
)
WALLSTREETCN_IMPORTANT_URL = (
    "https://api-one.wallstcn.com/apiv1/content/lives?"
    "channel=global-channel&limit=50&score=2"
)
WALLSTREETCN_HEADERS = {
    "Referer": "https://wallstreetcn.com/live/global",
    "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36",
}
TECH_FEED_SOURCES = (
    ("TECHMEME", "Techmeme", "https://techmeme.com/feed.xml"),
    ("INFOQ", "InfoQ", "https://www.infoq.com/feed/"),
    ("JIQIZHIXIN", "机器之心", "https://www.jiqizhixin.com/rss"),
    ("36KR", "36氪", "https://36kr.com/feed"),
)
SHANGHAI = ZoneInfo("Asia/Shanghai")


class MarketNewsError(RuntimeError):
    pass


@dataclass(frozen=True)
class NewsItem:
    title: str
    published_at: datetime
    publisher_source: str
    fetch_channel: str
    url: Optional[str] = None
    raw_category: Optional[str] = None


@dataclass(frozen=True)
class ImportantNews:
    """华尔街见闻 score=2 快讯，保留展示和本地匹配所需的原始边界。"""
    news_id: str
    title: str
    published_at: datetime
    url: Optional[str]
    channels: tuple[str, ...]


Fetcher = Callable[..., str]


def _json_payload(text: str) -> Any:
    trimmed = str(text or "").strip()
    start = trimmed.find("{")
    end = trimmed.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("新闻响应不是 JSON/JSONP")
    return json.loads(trimmed[start:end + 1])


def _walk_path(payload: Any, path: str) -> Any:
    current = payload
    for key in path.split("."):
        if not isinstance(current, Mapping) or key not in current:
            return None
        current = current[key]
    return current


def _first_array(payload: Any, paths: Sequence[str]) -> list[Mapping[str, Any]]:
    for path in paths:
        value = _walk_path(payload, path)
        if isinstance(value, list):
            return [row for row in value if isinstance(row, Mapping)]
    return []


def _first_value(row: Mapping[str, Any], keys: Iterable[str]) -> Optional[Any]:
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip() not in {"", "-", "None", "null"}:
            return value
    return None


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        raw = float(text)
        if raw >= 100_000_000_000:
            return datetime.fromtimestamp(raw / 1000, tz=SHANGHAI).replace(tzinfo=None)
        if raw > 0:
            return datetime.fromtimestamp(raw, tz=SHANGHAI).replace(tzinfo=None)
    except (ValueError, OverflowError, OSError):
        pass
    try:
        parsed = parsedate_to_datetime(text)
        if parsed.tzinfo:
            parsed = parsed.astimezone(SHANGHAI).replace(tzinfo=None)
        return parsed
    except (TypeError, ValueError, OverflowError):
        pass
    for pattern in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
    ):
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    return None


def _normalize_url(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    if text.startswith("//"):
        return "https:" + text
    return text


def _items_from_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    fetch_channel: str,
    title_keys: Sequence[str],
    time_keys: Sequence[str],
    source_keys: Sequence[str],
    url_keys: Sequence[str],
    category_keys: Sequence[str],
) -> list[NewsItem]:
    items = []
    for row in rows:
        title = str(_first_value(row, title_keys) or "").strip()
        published_at = _parse_timestamp(_first_value(row, time_keys))
        if not title or published_at is None:
            continue
        publisher = str(_first_value(row, source_keys) or "").strip()
        items.append(
            NewsItem(
                title=re.sub(r"\s+", " ", title),
                published_at=published_at,
                publisher_source=publisher or "未标注发布来源",
                fetch_channel=fetch_channel,
                url=_normalize_url(_first_value(row, url_keys)),
                raw_category=(
                    str(_first_value(row, category_keys)).strip()
                    if _first_value(row, category_keys) is not None
                    else None
                ),
            )
        )
    return items


def parse_eastmoney(text: str) -> list[NewsItem]:
    payload = _json_payload(text)
    rows = _first_array(
        payload,
        ("data.list", "data.newslist", "data.items", "list", "newslist"),
    )
    return _items_from_rows(
        rows,
        fetch_channel="EASTMONEY",
        title_keys=("title", "name"),
        time_keys=("showtime", "time", "pubtime", "date", "publishTime"),
        source_keys=("media", "source", "mediaName"),
        url_keys=("url", "link", "wapurl"),
        category_keys=("category", "column", "type"),
    )


def parse_sina(text: str) -> list[NewsItem]:
    payload = _json_payload(text)
    rows = _first_array(
        payload,
        ("result.data", "result.newslist", "data", "newslist"),
    )
    return _items_from_rows(
        rows,
        fetch_channel="SINA",
        title_keys=("title", "name"),
        time_keys=("ctime", "time", "pubtime", "date"),
        source_keys=("media_name", "mediaName", "source"),
        url_keys=("url", "link"),
        category_keys=("category", "type"),
    )


def parse_wallstreetcn_important(text: str) -> list[ImportantNews]:
    """解析华尔街见闻全局频道的 score=2 重要快讯。

    查询参数不足以防止服务端日后静默返回全部内容，因此这里逐条二次校验。
    """
    payload = _json_payload(text)
    try:
        success = int(payload.get("code")) == 20000
    except (AttributeError, TypeError, ValueError):
        success = False
    if not success:
        message = payload.get("message") if isinstance(payload, Mapping) else None
        raise ValueError(f"华尔街见闻快讯返回失败：{message or '未知错误'}")

    items: list[ImportantNews] = []
    for row in _first_array(payload, ("data.items",)):
        if str(row.get("score") or "").strip() != "2":
            continue
        fallback = re.sub(r"\s+", " ", str(row.get("content_text") or "")).strip()
        title = str(row.get("title") or "").strip()
        if not title:
            title = str(row.get("highlight_title") or "").strip()
        if not title:
            title = fallback[:220]
        published_at = _parse_timestamp(row.get("display_time"))
        if not title or published_at is None:
            continue
        raw_channels = row.get("channels")
        channels = tuple(
            str(channel).strip()
            for channel in raw_channels
            if str(channel).strip()
        ) if isinstance(raw_channels, list) else ()
        items.append(ImportantNews(
            news_id=str(row.get("id") or "").strip(),
            title=re.sub(r"\s+", " ", title),
            published_at=published_at,
            url=_normalize_url(row.get("uri")),
            channels=channels,
        ))
    return sorted(items, key=lambda item: item.published_at, reverse=True)


def wallstreetcn_news_items(items: Sequence[ImportantNews]) -> list[NewsItem]:
    """转为今日要闻的通用新闻项，保留渠道标签作分类和溯源辅助。"""
    return [
        NewsItem(
            title=item.title,
            published_at=item.published_at,
            publisher_source="华尔街见闻",
            fetch_channel="WALLSTREETCN",
            url=item.url,
            raw_category="；".join(item.channels) or None,
        )
        for item in items
    ]


def parse_wallstreetcn(text: str) -> list[NewsItem]:
    return wallstreetcn_news_items(parse_wallstreetcn_important(text))


def _local_name(tag: Any) -> str:
    return str(tag or "").rsplit("}", 1)[-1]


def _child_text(row: ET.Element, names: Sequence[str]) -> Optional[str]:
    wanted = {name.casefold() for name in names}
    for child in row:
        if _local_name(child.tag).casefold() in wanted:
            value = "".join(child.itertext()).strip()
            if value:
                return value
    return None


def _feed_link(row: ET.Element) -> Optional[str]:
    fallback = None
    for child in row:
        if _local_name(child.tag).casefold() != "link":
            continue
        value = _normalize_url(child.attrib.get("href") or child.text)
        if not value:
            continue
        if child.attrib.get("rel", "alternate") == "alternate":
            return value
        fallback = fallback or value
    return fallback


def parse_feed(
    text: str,
    *,
    publisher_source: str,
    fetch_channel: str,
) -> list[NewsItem]:
    root = ET.fromstring(str(text or ""))
    root_name = _local_name(root.tag).casefold()
    if root_name == "rss":
        channel = next(
            (child for child in root if _local_name(child.tag).casefold() == "channel"),
            None,
        )
        rows = (
            [child for child in channel or [] if _local_name(child.tag).casefold() == "item"]
        )
    elif root_name == "feed":
        rows = [child for child in root if _local_name(child.tag).casefold() == "entry"]
    else:
        raise ValueError("新闻响应不是 RSS/Atom")

    items = []
    for row in rows:
        title = _child_text(row, ("title",))
        published_at = _parse_timestamp(
            _child_text(row, ("pubDate", "published", "updated", "date", "time"))
        )
        if not title or published_at is None:
            continue
        items.append(
            NewsItem(
                title=re.sub(r"\s+", " ", title).strip(),
                published_at=published_at,
                publisher_source=publisher_source,
                fetch_channel=fetch_channel,
                url=_feed_link(row),
                raw_category=_child_text(row, ("category", "topic")),
            )
        )
    return items


def _local_date(value: datetime, now: datetime) -> bool:
    current = now.astimezone(SHANGHAI) if now.tzinfo else now
    candidate = value.astimezone(SHANGHAI) if value.tzinfo else value
    return candidate.date() == current.date()


def _default_fetcher(url: str, **kwargs: Any) -> str:
    response = requests.get(url, timeout=12, **kwargs)
    response.raise_for_status()
    return response.text


def fetch_wallstreetcn_important(
    *, fetcher: Optional[Fetcher] = None,
) -> list[ImportantNews]:
    """单独拉取一次 score=2 快讯，供 AI 和持仓复盘使用。"""
    active_fetcher = fetcher or _default_fetcher
    return parse_wallstreetcn_important(
        active_fetcher(WALLSTREETCN_IMPORTANT_URL, headers=WALLSTREETCN_HEADERS)
    )


def fetch_today(
    now: Optional[datetime] = None,
    *,
    fetcher: Optional[Fetcher] = None,
) -> list[NewsItem]:
    now = now or datetime.now(SHANGHAI)
    fetcher = fetcher or _default_fetcher
    sources = [
        (
            EASTMONEY_URL,
            {"Referer": "https://finance.eastmoney.com/"},
            parse_eastmoney,
        ),
        (
            SINA_URL,
            {"Referer": "https://finance.sina.com.cn/"},
            parse_sina,
        ),
        (
            WALLSTREETCN_IMPORTANT_URL,
            WALLSTREETCN_HEADERS,
            parse_wallstreetcn,
        ),
    ]
    sources.extend(
        (
            url,
            {"Referer": f"https://{url.split('/')[2]}/"},
            lambda text, channel=channel, publisher=publisher: parse_feed(
                text,
                publisher_source=publisher,
                fetch_channel=channel,
            ),
        )
        for channel, publisher, url in TECH_FEED_SOURCES
    )

    def fetch_source(
        source: tuple[str, dict[str, str], Callable[[str], list[NewsItem]]]
    ) -> tuple[list[NewsItem], Optional[Exception]]:
        url, headers, parser = source
        try:
            return parser(fetcher(url, headers=headers)), None
        except (
            requests.RequestException,
            ValueError,
            TypeError,
            ET.ParseError,
        ) as error:
            return [], error

    errors = []
    collected = []
    with ThreadPoolExecutor(max_workers=len(sources)) as executor:
        for items, error in executor.map(fetch_source, sources):
            collected.extend(items)
            if error is not None:
                errors.append(error)

    today_items = [item for item in collected if _local_date(item.published_at, now)]
    if today_items:
        return today_items

    if errors:
        raise MarketNewsError("今日要闻请求失败") from errors[-1]
    return []
