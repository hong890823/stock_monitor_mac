#!/usr/bin/env python3
"""板块主线持续性的纯策略判定。"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple


class SectorType(str, Enum):
    INDUSTRY = "INDUSTRY"
    CONCEPT = "CONCEPT"


@dataclass(frozen=True)
class SectorStrengthPoint:
    sector_type: SectorType
    name: str
    code: str
    date: str
    change_pct: Optional[float] = None
    change_rank_pct: Optional[float] = None
    turnover_rank_pct: Optional[float] = None
    main_net_ratio_pct: Optional[float] = None

    @property
    def is_strong(self) -> bool:
        return (
            _finite(self.change_pct) is not None
            and _finite(self.change_rank_pct) is not None
            and self.change_pct >= 1
            and self.change_rank_pct <= 25
            and (
                (_finite(self.turnover_rank_pct) is not None and self.turnover_rank_pct <= 25)
                or (_finite(self.main_net_ratio_pct) is not None and self.main_net_ratio_pct > 0)
            )
        )

    @property
    def is_break(self) -> bool:
        return (
            (_finite(self.change_pct) is not None and self.change_pct <= -2)
            or (_finite(self.change_rank_pct) is not None and self.change_rank_pct >= 75)
            or (_finite(self.main_net_ratio_pct) is not None and self.main_net_ratio_pct <= -3)
        )


@dataclass(frozen=True)
class SectorStrengthDay:
    date: str
    points: Tuple[SectorStrengthPoint, ...]


@dataclass(frozen=True)
class MainlineEvidence:
    is_mainline: bool
    strong_watch: bool
    strong_days: int
    evaluated_days: int
    latest_strong: bool
    first_divergence: bool
    severe_break: bool
    history_days: int
    label: str
    reason: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_mainline": self.is_mainline,
            "strong_watch": self.strong_watch,
            "strong_days": self.strong_days,
            "evaluated_days": self.evaluated_days,
            "latest_strong": self.latest_strong,
            "first_divergence": self.first_divergence,
            "severe_break": self.severe_break,
            "history_days": self.history_days,
            "label": self.label,
            "reason": self.reason,
        }


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def normalize_sector_name(value: Any) -> str:
    text = str(value or "").strip()
    text = re.sub(r"（[^）]*）|\([^)]*\)", "", text)
    text = re.sub(r"[\s\-—_·()（）]+", "", text)
    while True:
        normalized = re.sub(r"(概念|板块|行业|相关|产业链)+$", "", text)
        if normalized == text:
            return normalized
        text = normalized


def sector_names_match(left: Any, right: Any) -> bool:
    first = normalize_sector_name(left)
    second = normalize_sector_name(right)
    return bool(first and second and (first == second or first in second or second in first))


def _matches(point: SectorStrengthPoint, current: SectorStrengthPoint) -> bool:
    if point.code and current.code:
        return point.code == current.code
    return sector_names_match(point.name, current.name)


class MainlineStrengthPolicy:
    @staticmethod
    def assess(
        history: Iterable[SectorStrengthDay],
        current: SectorStrengthPoint,
    ) -> MainlineEvidence:
        by_date: Dict[str, SectorStrengthPoint] = {}
        for entry in history or ():
            if isinstance(entry, SectorStrengthDay):
                for point in entry.points:
                    if _matches(point, current):
                        by_date[str(entry.date)[:10]] = point
            elif isinstance(entry, SectorStrengthPoint) and _matches(entry, current):
                by_date[str(entry.date)[:10]] = entry
        by_date[str(current.date)[:10]] = current
        rows = [by_date[key] for key in sorted(by_date)][-5:]
        history_days = len(by_date)
        strong_days = sum(point.is_strong for point in rows)
        latest_strong = current.is_strong
        severe_break = current.is_break
        prior = rows[:-1]
        prior_strong = sum(point.is_strong for point in prior)
        prior_weak_days = sum(not point.is_strong for point in prior)
        established_before_current = prior_strong >= 3 or (
            len(prior) >= 4 and prior_strong >= 3
        )
        first_divergence = (
            not latest_strong
            and not severe_break
            and established_before_current
            and prior_weak_days == 0
        )
        previous_weak = bool(prior and not prior[-1].is_strong and not prior[-1].is_break)
        retained_divergence = first_divergence or (
            not latest_strong
            and not severe_break
            and established_before_current
            and not previous_weak
        )
        is_mainline = (
            not severe_break
            and (
                (latest_strong and strong_days >= 3)
                or retained_divergence
            )
        )
        if severe_break:
            label = "严重转弱·退出主线"
            reason = "最新板块跌幅、排名或主力净流出达到破位条件，主线立即退出"
        elif latest_strong and is_mainline:
            label = "持续主线"
            reason = f"最近5个交易日{strong_days}/5强势，最新一日仍保持强势"
        elif is_mainline:
            label = "主线观察·首次分歧"
            reason = "已形成主线后出现首个非强势但未破位日，保留一次主线观察"
        elif latest_strong:
            label = "单日强势·尚未形成主线"
            reason = "最新一日强势，但最近5个交易日不足3日强势"
        else:
            label = "非主线"
            reason = "主线持续性不足或已连续转弱"
        return MainlineEvidence(
            is_mainline=is_mainline,
            strong_watch=is_mainline and not latest_strong,
            strong_days=strong_days,
            evaluated_days=len(rows),
            latest_strong=latest_strong,
            first_divergence=is_mainline and not latest_strong,
            severe_break=severe_break,
            history_days=history_days,
            label=label,
            reason=reason,
        )
