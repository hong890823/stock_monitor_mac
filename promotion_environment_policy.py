#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Optional, Sequence


INDEX_RISK_PCT = -0.8
BOARD_WEAK_PCT = -1.0
LIMIT_DOWN_BREADTH_COUNT = 20


@dataclass(frozen=True)
class PromotionEnvironmentInput:
    shanghai_change_pct: Optional[float]
    shenzhen_change_pct: Optional[float]
    limit_up_count: Optional[int]
    limit_down_count: Optional[int]
    board_changes: Sequence[Optional[float]] = ()


@dataclass(frozen=True)
class PromotionEnvironmentDecision:
    blocked: bool
    reason: Optional[str]
    evidence: tuple[str, ...]
    # 展示排序使用的市场风险层级；None 表示当轮没有足够市场输入，不能伪造为正常。
    market_risk: Optional[str] = None


def _finite(value: Optional[float]) -> bool:
    try:
        return value is not None and math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _count(value: Optional[int]) -> Optional[int]:
    try:
        if value is None:
            return None
        number = int(value)
        return number if number >= 0 and number == value else None
    except (TypeError, ValueError):
        return None


def evaluate_environment(
    environment: PromotionEnvironmentInput,
    *,
    enabled: bool = False,
) -> PromotionEnvironmentDecision:
    evidence = []
    index_changes = [
        float(value)
        for value in (
            environment.shanghai_change_pct,
            environment.shenzhen_change_pct,
        )
        if _finite(value)
    ]
    index_risk = any(value <= INDEX_RISK_PCT for value in index_changes)
    if index_changes:
        evidence.append(
            "主要指数变化：" + "、".join(f"{value:+.2f}%" for value in index_changes)
        )

    limit_up_count = _count(environment.limit_up_count)
    limit_down_count = _count(environment.limit_down_count)
    breadth_risk = (
        limit_up_count is not None
        and limit_down_count is not None
        and limit_down_count >= LIMIT_DOWN_BREADTH_COUNT
        and limit_down_count > limit_up_count
    )
    if limit_up_count is not None and limit_down_count is not None:
        evidence.append(f"涨跌停广度：涨停{limit_up_count}只、跌停{limit_down_count}只")

    board_changes = [
        float(value) for value in environment.board_changes if _finite(value)
    ]
    if board_changes:
        evidence.append(
            "已知板块变化：" + "、".join(f"{value:+.2f}%" for value in board_changes)
        )

    # 板块只保留为同档候选的最终平手裁决证据，不参与状态门控或市场风险分级。
    # 指数与涨跌停广度才描述全市场风险。
    if len(index_changes) >= 2 and all(value <= INDEX_RISK_PCT for value in index_changes):
        market_risk = "HIGH_QUALITY_ONLY"
    elif index_risk:
        market_risk = "TIGHTENED"
    elif index_changes:
        market_risk = "NORMAL"
    else:
        market_risk = None
    if breadth_risk:
        market_risk = "BLOCKED"

    if not enabled:
        return PromotionEnvironmentDecision(
            blocked=False,
            reason=None,
            evidence=tuple(evidence),
            market_risk=market_risk,
        )

    if breadth_risk:
        reason = "跌停数量明显偏多，市场承接转弱，暂缓候选晋级"
    elif index_risk:
        reason = "主要指数进入风险区，暂缓候选晋级"
    else:
        reason = None
    return PromotionEnvironmentDecision(
        blocked=reason is not None,
        reason=reason,
        evidence=tuple(evidence),
        market_risk=market_risk,
    )
