#!/usr/bin/env python3
"""候选池技术、主线、核心角色和可信度的固定权重综合评分。"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, Iterable, List, Mapping, Optional

from mainline_strength import MainlineEvidence


@dataclass(frozen=True)
class CandidateScoreBreakdown:
    technical_points: int
    sector_points: int
    role_points: int
    confidence_points: int
    total: int

    def to_dict(self) -> Dict[str, int]:
        return {
            "technical_points": self.technical_points,
            "sector_points": self.sector_points,
            "role_points": self.role_points,
            "confidence_points": self.confidence_points,
            "total": self.total,
        }


@dataclass(frozen=True)
class CandidateScoreResult:
    breakdown: CandidateScoreBreakdown

    @property
    def candidate_composite_score(self) -> int:
        return self.breakdown.total


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _evidence_value(mainline: Any, key: str, default: Any = None) -> Any:
    if isinstance(mainline, Mapping):
        return mainline.get(key, default)
    return getattr(mainline, key, default)


class CandidateRankingPolicy:
    @staticmethod
    def score(
        *,
        technical_score: Any,
        mainline: Any,
        sector_change_pct: Any = None,
        sector_change_rank_pct: Any = None,
        sector_turnover_rank_pct: Any = None,
        sector_main_net_ratio_pct: Any = None,
        stock_change_pct: Any = None,
        stock_turnover_rank_pct: Any = None,
        limit_streak: Any = None,
        open_count: Any = None,
        seal_quality_score: Any = None,
        seal_quality_coverage_pct: Any = None,
    ) -> CandidateScoreResult:
        technical = _finite(technical_score) or 0.0
        technical_points = int(round(max(0.0, min(100.0, technical)) * 35 / 100))
        is_mainline = bool(_evidence_value(mainline, "is_mainline", False))
        strong_watch = bool(_evidence_value(mainline, "strong_watch", False))
        latest_strong = bool(_evidence_value(mainline, "latest_strong", False))
        if is_mainline and strong_watch:
            sector_points = 25
        elif is_mainline and latest_strong:
            sector_points = 35
        elif latest_strong:
            sector_points = 18
        else:
            sector_points = 0

        sector_change = _finite(sector_change_pct)
        stock_change = _finite(stock_change_pct)
        stock_rank = _finite(stock_turnover_rank_pct)
        capacity_leader = (
            is_mainline
            and sector_change is not None
            and stock_change is not None
            and stock_change >= sector_change
            and stock_rank is not None
            and stock_rank <= 10
        )
        streak = _finite(limit_streak)
        open_count_value = _finite(open_count)
        seal_quality = _finite(seal_quality_score)
        seal_coverage = _finite(seal_quality_coverage_pct)
        reliable_seal = (
            seal_quality is not None
            and seal_quality >= 70
            and seal_coverage is not None
            and seal_coverage >= 80
        )
        emotion_core = is_mainline and streak is not None and streak >= 1 and reliable_seal
        role_points = 10 * int(capacity_leader) + 10 * int(emotion_core)

        confidence_groups = (
            sector_change is not None and _finite(sector_change_rank_pct) is not None,
            (
                _finite(sector_turnover_rank_pct) is not None
                or _finite(sector_main_net_ratio_pct) is not None
            ),
            stock_change is not None and stock_rank is not None,
            (streak is not None and streak >= 1) or reliable_seal or open_count_value is not None,
            _finite(_evidence_value(mainline, "history_days", 0)) is not None
            and float(_evidence_value(mainline, "history_days", 0)) >= 3,
        )
        confidence_points = 2 * sum(confidence_groups)
        breakdown = CandidateScoreBreakdown(
            technical_points=technical_points,
            sector_points=sector_points,
            role_points=role_points,
            confidence_points=confidence_points,
            total=technical_points + sector_points + role_points + confidence_points,
        )
        return CandidateScoreResult(breakdown=breakdown)

    @staticmethod
    def rank(results: Iterable[CandidateScoreResult]) -> List[CandidateScoreResult]:
        indexed = list(enumerate(results))
        indexed.sort(key=lambda item: (
            -item[1].breakdown.total,
            -item[1].breakdown.role_points,
            -item[1].breakdown.sector_points,
            item[0],
        ))
        return [result for _, result in indexed]
