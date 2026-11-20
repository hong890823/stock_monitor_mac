"""候选池技术、主线、核心角色和可信度评分及展示排序。"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional


@dataclass(frozen=True)
class CandidateScoreBreakdown:
    technical_points: int
    sector_points: int
    role_points: int
    confidence_points: int
    total: int
    score_ceiling: int = 100
    missing_components: tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, int]:
        return {
            "technical_points": self.technical_points,
            "sector_points": self.sector_points,
            "role_points": self.role_points,
            "confidence_points": self.confidence_points,
            "total": self.total,
            "score_ceiling": self.score_ceiling,
            "missing_components": list(self.missing_components),
        }


@dataclass(frozen=True)
class CandidateScoreResult:
    breakdown: CandidateScoreBreakdown

    @property
    def candidate_composite_score(self) -> int:
        return self.breakdown.total

    @property
    def score_ceiling(self) -> int:
        return self.breakdown.score_ceiling

    @property
    def missing_components(self) -> tuple[str, ...]:
        return self.breakdown.missing_components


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
    """候选综合分与展示排序的纯策略。

    综合分保留给说明候选证据，不能决定展示顺位。展示顺位先看当前状态档位，
    再看个股结构、相对强度、市场风险和真实技术快照；板块角色/强度仅在此前
    条件均相同才裁决，避免以板块热度越过个股风险或状态门控。
    """

    STRUCTURE_RANKS = {
        "NONE": 0,
        "SETUP_WATCH": 1,
        "BREAKOUT_CONFIRMED": 2,
        "M20_PULLBACK_CONFIRMED": 3,
        "POST_LIMIT_DAILY_BASE": 4,
        "SECOND_WAVE_CONFIRMED": 5,
    }
    MARKET_RISK_RANKS = {
        "NORMAL": 0,
        "TIGHTENED": 1,
        "HIGH_QUALITY_ONLY": 2,
        "BLOCKED": 3,
    }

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
        sector_available = bool(is_mainline or strong_watch or latest_strong)
        # 分数上限按“当前已接入的证据”计算。没有主线/角色输入时，35+10
        # 就是实际可得分天花板，不再把 45/100 误读成“股票只有 45 分”。
        capacity_inputs_available = bool(
            is_mainline
            and sector_change is not None
            and stock_change is not None
            and stock_rank is not None
        )
        emotion_inputs_available = bool(
            is_mainline
            and streak is not None
            and seal_quality is not None
            and seal_coverage is not None
        )
        sector_ceiling = 35 if sector_available else 0
        role_ceiling = 10 * int(capacity_inputs_available) + 10 * int(emotion_inputs_available)
        score_ceiling = 35 + sector_ceiling + role_ceiling + 10
        missing_components = []
        if not sector_ceiling:
            missing_components.append("缺主线/板块证据")
        if role_ceiling < 20:
            missing_components.append("缺核心角色证据")
        if not any(confidence_groups):
            missing_components.append("缺量价/板块置信输入")
        breakdown = CandidateScoreBreakdown(
            technical_points=technical_points,
            sector_points=sector_points,
            role_points=role_points,
            confidence_points=confidence_points,
            total=technical_points + sector_points + role_points + confidence_points,
            score_ceiling=score_ceiling,
            missing_components=tuple(missing_components),
        )
        return CandidateScoreResult(breakdown=breakdown)

    @classmethod
    def display_sort_key(
        cls,
        record: Mapping[str, Any],
        *,
        tier: int = 0,
    ) -> tuple:
        """返回稳定的展示排序键，不从缺失数据推断质量或风险。"""
        structure_rank = cls.STRUCTURE_RANKS.get(
            str(record.get("structure_quality") or "NONE").upper(), 0
        )
        relative_strength = _finite(record.get("relative_strength_pct"))
        market_risk = str(record.get("market_risk") or "").upper()
        market_rank = cls.MARKET_RISK_RANKS.get(market_risk)
        snapshot = record.get("technical_trend_snapshot")
        technical_score = _finite(
            snapshot.get("technical_score") if isinstance(snapshot, Mapping) else None
        )
        confirmation_rounds = _finite(record.get("confirmation_rounds")) or 0.0
        reviewed_date = str(
            record.get("last_reviewed_date") or record.get("first_observed_date") or ""
        )
        confirmed_at = str(record.get("entry_confirmed_at") or "")
        breakdown = record.get("candidate_score_breakdown")
        breakdown = breakdown if isinstance(breakdown, Mapping) else {}
        # 板块只在所有候选本体条件相同后才参与平手裁决。
        board_role = _finite(breakdown.get("role_points")) or 0.0
        board_sector = _finite(breakdown.get("sector_points")) or 0.0
        return (
            int(tier),
            -structure_rank,
            0 if relative_strength is not None else 1,
            -(relative_strength if relative_strength is not None else 0.0),
            0 if market_rank is not None else 1,
            market_rank if market_rank is not None else len(cls.MARKET_RISK_RANKS),
            0 if technical_score is not None else 1,
            -(technical_score if technical_score is not None else 0.0),
            -confirmation_rounds,
            0 if reviewed_date else 1,
            _descending_text(reviewed_date),
            0 if confirmed_at else 1,
            _descending_text(confirmed_at),
            -board_role,
            -board_sector,
            str(record.get("code") or ""),
        )

    @classmethod
    def rank_records(
        cls,
        records: Iterable[Mapping[str, Any]],
        *,
        tier_of: Optional[Callable[[Mapping[str, Any]], int]] = None,
    ) -> List[Mapping[str, Any]]:
        tier_of = tier_of or (lambda _: 0)
        return sorted(
            records,
            key=lambda record: cls.display_sort_key(record, tier=tier_of(record)),
        )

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


def _descending_text(value: str) -> tuple[int, ...]:
    """把日期/时间文本转换为可用于升序排序的倒序稳定键。"""
    return tuple(-ord(char) for char in str(value))
