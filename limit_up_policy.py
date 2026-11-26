#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Optional, Sequence


EASTMONEY_LIMIT_POOL = "EASTMONEY_LIMIT_POOL"
MIN_SEAL_TO_FLOAT_PCT = 0.5
MIN_SEAL_TO_TURNOVER_PCT = 10.0
MAX_OPEN_COUNT = 1


@dataclass(frozen=True)
class SealQualityResult:
    score: Optional[int]
    coverage_pct: int
    components: Mapping[str, int]


def _finite(value: Any) -> bool:
    try:
        number = float(value)
        return math.isfinite(number)
    except (TypeError, ValueError):
        return False


def _number(row: Mapping[str, Any], key: str) -> Optional[float]:
    value = row.get(key)
    return float(value) if _finite(value) else None


class LimitCandidatePolicy:
    MIN_SEAL_TO_FLOAT_PCT = MIN_SEAL_TO_FLOAT_PCT
    MIN_SEAL_TO_TURNOVER_PCT = MIN_SEAL_TO_TURNOVER_PCT
    MAX_OPEN_COUNT = MAX_OPEN_COUNT

    @staticmethod
    def eligible(stock: Mapping[str, Any]) -> bool:
        if stock.get("source") != EASTMONEY_LIMIT_POOL:
            return False
        streak = _number(stock, "limit_streak")
        open_count = _number(stock, "open_count")
        if streak is None or streak < 1 or open_count is None:
            return False
        if open_count < 0 or open_count > MAX_OPEN_COUNT or open_count != int(open_count):
            return False
        seal_to_float = _number(stock, "seal_to_float_pct")
        seal_to_turnover = _number(stock, "seal_to_turnover_pct")
        return (
            seal_to_float is not None and seal_to_float >= MIN_SEAL_TO_FLOAT_PCT
        ) or (
            seal_to_turnover is not None and seal_to_turnover >= MIN_SEAL_TO_TURNOVER_PCT
        )


def _chip_points(chip: Any) -> Optional[int]:
    """筹码维度 20 分：获利盘 8 正向 + 近端套牢 8 反向 + 压力位距离 4 正向。

    获利盘正向表示上方套牢少、上行阻力小；任一子项数据缺失则整个维度
    不计分（走 coverage 机制），不给部分分。现价上方无筹码（无压力位）
    视为压力距离满分，不算缺失。
    """
    if not isinstance(chip, Mapping):
        return None
    profit = _number(chip, "profit_ratio_pct")
    trapped = _number(chip, "trapped_above_5_pct")
    if profit is None or trapped is None or profit < 0 or trapped < 0:
        return None
    distance = _number(chip, "pressure_distance_pct")
    if distance is None:
        if chip.get("pressure_price") is not None:
            return None
        distance_points = 4
    else:
        distance_points = int(round(4 * min(1.0, max(0.0, distance) / 12)))
    points = min(8, int(round(8 * profit / 60)))
    points += int(round(8 * (1 - min(1.0, trapped / 25))))
    points += distance_points
    return points


def seal_quality_score(stock: Mapping[str, Any], chip: Optional[Mapping[str, Any]] = None) -> SealQualityResult:
    """五维封板质量分：封流32 + 封成24 + 炸板12 + 连板12 + 筹码20 = 100。

    score 按已出分维度归一化到 0-100（Σ分/Σ可用满分×100），
    coverage_pct 为已出分维度满分占比；无筹码数据时 coverage=80，
    归一化后分数与旧四维口径同值，reliable_seal 70/80 阈值语义不漂移。
    """
    components = {}
    maximums = {
        "seal_to_float": 32,
        "seal_to_turnover": 24,
        "open_count": 12,
        "limit_streak": 12,
        "chip": 20,
    }

    seal_to_float = _number(stock, "seal_to_float_pct")
    if seal_to_float is not None and seal_to_float >= 0:
        components["seal_to_float"] = min(32, int(round(seal_to_float / 0.5 * 32)))

    seal_to_turnover = _number(stock, "seal_to_turnover_pct")
    if seal_to_turnover is not None and seal_to_turnover >= 0:
        components["seal_to_turnover"] = min(24, int(round(seal_to_turnover / 50.0 * 24)))

    open_count = _number(stock, "open_count")
    if open_count is not None and open_count in (0, 1):
        components["open_count"] = 12 if open_count == 0 else 6

    streak = _number(stock, "limit_streak")
    if streak is not None and streak >= 1:
        components["limit_streak"] = min(12, int(round(streak / 4.0 * 12)))

    chip_score = _chip_points(chip)
    if chip_score is not None:
        components["chip"] = min(20, chip_score)

    available_max = sum(maximums[key] for key in components)
    if available_max == 0:
        return SealQualityResult(score=None, coverage_pct=0, components={})
    coverage_pct = int(round(available_max / sum(maximums.values()) * 100))
    normalized = int(round(sum(components.values()) / available_max * 100))
    return SealQualityResult(
        score=normalized,
        coverage_pct=coverage_pct,
        components=components,
    )


def rank_limit_up(stocks: Sequence[Mapping[str, Any]]) -> list[dict]:
    decorated = []
    for position, stock in enumerate(stocks):
        existing_score = _number(stock, "seal_quality_score")
        quality = seal_quality_score(stock, chip=stock.get("chip_metrics"))
        row = dict(stock)
        row["seal_quality_score"] = (
            int(existing_score) if existing_score is not None else quality.score
        )
        row["seal_quality_coverage_pct"] = (
            _number(stock, "seal_quality_coverage_pct")
            if _number(stock, "seal_quality_coverage_pct") is not None
            else quality.coverage_pct
        )
        row["_position"] = position
        decorated.append(row)
    return [
        {key: value for key, value in row.items() if key != "_position"}
        for row in sorted(decorated, key=_seal_rank_key)
    ]


def _seal_rank_key(item: Mapping[str, Any]):
    """按归一化分×coverage 排序（等价按原始总分，防单维度满贯插队）。

    coverage 缺失或为 0（历史分数无法重算证据）时退回按分数排；无分排最后。
    """
    score = _number(item, "seal_quality_score")
    coverage = _number(item, "seal_quality_coverage_pct")
    if score is None:
        return (1, 0.0, item["_position"])
    if coverage is None or coverage <= 0:
        return (0, -score, item["_position"])
    return (0, -(score * coverage), item["_position"])


def rank_limit_down(stocks: Sequence[Mapping[str, Any]]) -> list[dict]:
    decorated = []
    for position, stock in enumerate(stocks):
        row = dict(stock)
        row.pop("seal_quality_score", None)
        row.pop("seal_quality_coverage_pct", None)
        change = _number(stock, "change_pct")
        row["_position"] = position
        row["_change"] = change if change is not None else float("inf")
        decorated.append(row)
    return [
        {
            key: value
            for key, value in row.items()
            if key not in {"_position", "_change"}
        }
        for row in sorted(decorated, key=lambda item: (item["_change"], item["_position"]))
    ]
