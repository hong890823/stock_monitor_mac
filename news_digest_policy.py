#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import re
from typing import Iterable, Sequence

from market_news_client import NewsItem


class NewsCategory(str, Enum):
    TECHNOLOGY = "TECHNOLOGY"
    MACRO_POLICY = "MACRO_POLICY"
    SECTOR_INDUSTRY = "SECTOR_INDUSTRY"
    COMPANY_EVENT = "COMPANY_EVENT"
    MARKET_GENERAL = "MARKET_GENERAL"

    @property
    def label(self) -> str:
        return {
            NewsCategory.TECHNOLOGY: "科技",
            NewsCategory.MACRO_POLICY: "宏观/政策",
            NewsCategory.SECTOR_INDUSTRY: "行业板块",
            NewsCategory.COMPANY_EVENT: "公司事件",
            NewsCategory.MARKET_GENERAL: "市场快讯",
        }[self]

    @property
    def priority(self) -> int:
        return {
            NewsCategory.TECHNOLOGY: 4,
            NewsCategory.MACRO_POLICY: 3,
            NewsCategory.SECTOR_INDUSTRY: 2,
            NewsCategory.COMPANY_EVENT: 1,
            NewsCategory.MARKET_GENERAL: 0,
        }[self]


@dataclass(frozen=True)
class SelectedHeadline:
    item: NewsItem
    category: NewsCategory


@dataclass(frozen=True)
class HeadlineSelection:
    card: tuple[SelectedHeadline, ...]
    detail: tuple[SelectedHeadline, ...]


TECHNOLOGY_KEYWORDS = (
    "人工智能", "ai", "大模型", "芯片", "半导体", "算力", "gpu", "cpu", "机器人",
    "自动驾驶", "云计算", "数据中心", "量子", "软件", "开源", "网络安全", "消费电子",
    "手机", "操作系统", "数据库", "saas", "英伟达", "台积电", "光刻",
)
MACRO_KEYWORDS = (
    "央行", "国务院", "财政部", "发改委", "证监会", "降准", "降息", "lpr", "pmi", "cpi", "ppi",
    "社融", "信贷", "关税", "汇率", "货币政策", "财政政策", "宏观经济", "稳增长", "逆周期",
)
SECTOR_KEYWORDS = (
    "行业", "板块", "产业", "补贴", "涨价", "订单", "新能源", "半导体", "人工智能", "机器人",
    "券商", "保险", "银行", "房地产", "汽车", "医药", "消费", "有色", "化工", "军工", "科技",
)
COMPANY_KEYWORDS = (
    "业绩", "财报", "年报", "季报", "并购", "重组", "回购", "减持", "增持", "中标", "项目",
    "停牌", "复牌", "退市", "立案", "处罚", "股东", "定增", "配股", "澄清",
)


def _normalize_title(title: str) -> str:
    return re.sub(r"\s+", " ", str(title or "")).strip()


def _contains_keyword(normalized: str, keyword: str) -> bool:
    if keyword.isascii() and keyword.isalnum():
        # \b 在中文语境下不成立（中文字符属于 \w），"7月CPI同比" 会漏配；
        # 改用前后非字母数字边界。
        return re.search(
            rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])",
            normalized,
        ) is not None
    return keyword in normalized


def classify_title(title: str) -> NewsCategory:
    normalized = _normalize_title(title).lower()
    if any(_contains_keyword(normalized, keyword.lower()) for keyword in TECHNOLOGY_KEYWORDS):
        return NewsCategory.TECHNOLOGY
    if any(_contains_keyword(normalized, keyword.lower()) for keyword in MACRO_KEYWORDS):
        return NewsCategory.MACRO_POLICY
    if any(_contains_keyword(normalized, keyword.lower()) for keyword in SECTOR_KEYWORDS):
        return NewsCategory.SECTOR_INDUSTRY
    if any(_contains_keyword(normalized, keyword.lower()) for keyword in COMPANY_KEYWORDS):
        return NewsCategory.COMPANY_EVENT
    return NewsCategory.MARKET_GENERAL


def select_headlines(
    items: Iterable[NewsItem],
    now: datetime,
    *,
    card_limit: int = 5,
    detail_limit: int = 20,
) -> HeadlineSelection:
    by_title = {}
    current_date = now.date()
    for item in items:
        if not item or not _normalize_title(item.title):
            continue
        if item.published_at.date() != current_date:
            continue
        key = _normalize_title(item.title).casefold()
        existing = by_title.get(key)
        # 标题键继续用规范化形式消除普通重复；来源偏好只适用于字面完全相同的标题，
        # 不让空格或大小写不同的近似标题覆盖更晚的新闻。
        exact_duplicate = existing is not None and item.title == existing.title
        prefer_item = exact_duplicate and item.fetch_channel == "WALLSTREETCN"
        prefer_existing = exact_duplicate and existing.fetch_channel == "WALLSTREETCN"
        if (
            existing is None
            or (prefer_item and not prefer_existing)
            or (not exact_duplicate and item.published_at > existing.published_at)
            or (exact_duplicate and prefer_item == prefer_existing and item.published_at > existing.published_at)
        ):
            by_title[key] = item

    selected = [
        SelectedHeadline(item=item, category=classify_title(item.title))
        for item in by_title.values()
    ]
    selected.sort(
        key=lambda row: (
            -row.category.priority,
            -row.item.published_at.timestamp(),
            row.item.title,
        )
    )
    detail = tuple(selected[:max(0, detail_limit)])
    return HeadlineSelection(
        card=detail[:max(0, card_limit)],
        detail=detail,
    )
