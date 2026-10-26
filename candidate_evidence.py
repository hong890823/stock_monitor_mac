#!/usr/bin/env python3
"""候选池主线、板块强度和核心角色证据的纯策略构建。"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Iterable, Mapping, Optional, Sequence

from capital_flow import parse_ratio_pct
from mainline_strength import (
    MainlineEvidence,
    MainlineStrengthPolicy,
    SectorStrengthDay,
    SectorStrengthPoint,
    SectorType,
    sector_names_match,
)


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _first(mapping: Mapping[str, Any], keys: Sequence[str]) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None:
            return value
    return None


def _sector_type(value: Any) -> SectorType:
    text = str(value or "").upper()
    if "CONCEPT" in text or "概念" in text:
        return SectorType.CONCEPT
    return SectorType.INDUSTRY


def _rank_pct(values: Mapping[str, Optional[float]]) -> dict[str, Optional[float]]:
    ranked = sorted(
        ((name, value) for name, value in values.items() if value is not None),
        key=lambda item: (-item[1], item[0]),
    )
    total = len(ranked)
    result = {name: None for name in values}
    for index, (name, _) in enumerate(ranked):
        result[name] = (index + 1) / total * 100
    return result


def _flow_ratio(flow: Any) -> Optional[float]:
    if flow is None:
        return None
    if isinstance(flow, Mapping):
        value = _first(flow, (
            "net_ratio_pct", "main_net_ratio_pct", "main_net_ratio", "ratio_pct"
        ))
        return _ratio_value(value)
    return _ratio_value(getattr(flow, "net_ratio_pct", None))


def _ratio_value(value: Any) -> Optional[float]:
    number = _finite(value)
    if number is not None:
        return number
    return parse_ratio_pct(value) if value is not None else None


def build_sector_strength_day(
    date: str,
    sector_rows: Iterable[Mapping[str, Any]],
    *,
    sector_flows: Optional[Mapping[str, Any]] = None,
) -> SectorStrengthDay:
    rows = [dict(row) for row in (sector_rows or []) if isinstance(row, Mapping)]
    normalized_date = str(date or "")[:10]
    raw_entries = []
    for row in rows:
        name = str(row.get("name") or row.get("sector") or "").strip()
        if not name:
            continue
        flow = (sector_flows or {}).get(name)
        main_ratio = _flow_ratio(flow)
        if main_ratio is None:
            main_ratio = _ratio_value(_first(row, (
                "main_net_ratio_pct", "main_net_ratio", "net_ratio_pct"
            )))
        raw_entries.append((
            row,
            SectorStrengthPoint(
                sector_type=_sector_type(_first(row, ("sector_type", "type"))),
                name=name,
                code=str(row.get("code") or row.get("sector_code") or ""),
                date=normalized_date,
                change_pct=_finite(_first(row, ("change", "change_pct", "pct"))),
                change_rank_pct=None,
                turnover_rank_pct=None,
                main_net_ratio_pct=main_ratio,
            ),
        ))
    raw_points = [point for _, point in raw_entries]
    change_ranks = _rank_pct({
        point.name: point.change_pct for point in raw_points
    })
    turnover_values = {}
    for row, point in raw_entries:
        value = _finite(_first(row, (
            "volume", "turnover", "amount", "turnover_yi", "amount_yi"
        )))
        turnover_values[point.name] = value if value is not None and value > 0 else None
    turnover_ranks = _rank_pct(turnover_values)
    points = tuple(SectorStrengthPoint(
        sector_type=point.sector_type,
        name=point.name,
        code=point.code,
        date=point.date,
        change_pct=point.change_pct,
        change_rank_pct=change_ranks[point.name],
        turnover_rank_pct=turnover_ranks[point.name],
        main_net_ratio_pct=point.main_net_ratio_pct,
    ) for point in raw_points)
    return SectorStrengthDay(normalized_date, points)


@dataclass(frozen=True)
class CandidateEvidence:
    mainline_evidence: MainlineEvidence
    candidate_role_evidence: dict[str, Any]
    selected_sector: Optional[SectorStrengthPoint]

    def to_payload(self) -> dict[str, Any]:
        return {
            "mainline_evidence": self.mainline_evidence.to_dict(),
            "candidate_role_evidence": dict(self.candidate_role_evidence),
        }


def build_candidate_evidence(
    candidate: Mapping[str, Any],
    current: SectorStrengthDay,
    history: Iterable[SectorStrengthDay] = (),
) -> CandidateEvidence:
    related_names = candidate.get("related_sectors") or candidate.get("sectors") or []
    if isinstance(related_names, str):
        related_names = [related_names]
    industry = candidate.get("industry")
    if not related_names and industry:
        related_names = [industry]
    matches = [
        point for point in current.points
        if any(sector_names_match(point.name, name) for name in related_names)
    ]
    if not matches:
        role_evidence = {
            "sector_change_pct": None,
            "sector_change_rank_pct": None,
            "sector_turnover_rank_pct": None,
            "sector_main_net_ratio_pct": None,
            "stock_change_pct": _finite(_first(candidate, (
                "stock_change_pct", "change_pct", "pct"
            ))),
            "stock_turnover_rank_pct": _finite(candidate.get("stock_turnover_rank_pct")),
            "limit_streak": _finite(candidate.get("limit_streak")),
            "open_count": _finite(candidate.get("open_count")),
            "seal_quality_score": _finite(candidate.get("seal_quality_score")),
            "seal_quality_coverage_pct": _finite(candidate.get("seal_quality_coverage_pct")),
        }
        return CandidateEvidence(
            MainlineEvidence(
                is_mainline=False,
                strong_watch=False,
                strong_days=0,
                evaluated_days=0,
                latest_strong=False,
                first_divergence=False,
                severe_break=False,
                history_days=0,
                label="缺少关联板块证据",
                reason="未取得个股关联板块，不借用无关板块的主线分数",
            ),
            role_evidence,
            None,
        )
    history = tuple(history or ())
    candidates = [
        (point, MainlineStrengthPolicy.assess(history, point))
        for point in matches
    ]
    candidates.sort(key=lambda item: (
        not item[1].is_mainline,
        not item[1].latest_strong,
        -item[1].strong_days,
        -(item[0].change_pct if item[0].change_pct is not None else float("-inf")),
        item[0].change_rank_pct if item[0].change_rank_pct is not None else float("inf"),
        item[0].name,
    ))
    selected, mainline = candidates[0]
    role_evidence = {
        "sector_change_pct": selected.change_pct,
        "sector_change_rank_pct": selected.change_rank_pct,
        "sector_turnover_rank_pct": selected.turnover_rank_pct,
        "sector_main_net_ratio_pct": selected.main_net_ratio_pct,
        "stock_change_pct": _finite(_first(candidate, (
            "stock_change_pct", "change_pct", "pct"
        ))),
        "stock_turnover_rank_pct": _finite(candidate.get("stock_turnover_rank_pct")),
        "limit_streak": _finite(candidate.get("limit_streak")),
        "open_count": _finite(candidate.get("open_count")),
        "seal_quality_score": _finite(candidate.get("seal_quality_score")),
        "seal_quality_coverage_pct": _finite(candidate.get("seal_quality_coverage_pct")),
    }
    return CandidateEvidence(mainline, role_evidence, selected)
