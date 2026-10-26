#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘中正常分歧与破位状态的纯计算。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import math
from typing import Any, Mapping, Optional, Sequence, Tuple


BREACH_TOLERANCE = 0.005
PULLBACK_SHRINK_RATIO = 0.8
PULLBACK_EXPAND_RATIO = 1.3
HIGH_BIAS_PCT = 8.0
KNOWN_PRICE_LOCATIONS = {"HIGH", "MID", "MID_LOW", "LOW"}


class IntradayDivergenceState(str, Enum):
    NORMAL_DIVERGENCE = "NORMAL_DIVERGENCE"
    BREAKDOWN_RISK = "BREAKDOWN_RISK"
    BREAKDOWN_CONFIRMED = "BREAKDOWN_CONFIRMED"
    DATA_INSUFFICIENT = "DATA_INSUFFICIENT"


@dataclass(frozen=True)
class IntradayDivergenceResult:
    state: IntradayDivergenceState
    confidence: str
    support_kind: str
    reasons: Tuple[str, ...]
    pullback_volume_ratio: Optional[float] = None
    m30_trend_up: Optional[bool] = None
    m60_trend_up: Optional[bool] = None


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _valid_bar(bar: Mapping[str, Any]) -> bool:
    values = [_finite(bar.get(key)) for key in ("open", "high", "low", "close", "volume")]
    if any(value is None for value in values):
        return False
    open_price, high, low, close, volume = values
    return bool(
        open_price > 0
        and high > 0
        and low > 0
        and close > 0
        and volume > 0
        and low <= min(open_price, close) <= max(open_price, close) <= high
    )


def _completed_bars(
    bars: Sequence[Mapping[str, Any]],
    now: datetime,
    *,
    day: Optional[str] = None,
) -> list[Mapping[str, Any]]:
    parsed = []
    seen = set()
    for bar in bars or ():
        timestamp = str(bar.get("timestamp", ""))
        try:
            parsed_timestamp = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if parsed_timestamp > now or not _valid_bar(bar):
            continue
        if day is not None and parsed_timestamp.strftime("%Y-%m-%d") != day:
            continue
        key = parsed_timestamp.strftime("%Y-%m-%d %H:%M:%S")
        if key in seen:
            continue
        seen.add(key)
        parsed.append(bar)
    return sorted(parsed, key=lambda bar: str(bar.get("timestamp", "")))


def _current_day_bars(
    bars: Sequence[Mapping[str, Any]],
    quote_date: str,
    now: datetime,
) -> list[Mapping[str, Any]]:
    day = str(quote_date or "")[:10]
    return _completed_bars(bars, now, day=day)


def _average(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _trend_up(bars: Sequence[Mapping[str, Any]]) -> Optional[bool]:
    closes = [_finite(bar.get("close")) for bar in bars]
    closes = [value for value in closes if value is not None]
    if len(closes) < 3:
        return None
    window = min(3, (len(closes) + 1) // 2)
    recent = _average(closes[-window:])
    prior = _average(closes[-2 * window:-window])
    return recent > prior


def _pullback_volume(
    bars: Sequence[Mapping[str, Any]],
) -> Tuple[Optional[float], Optional[int]]:
    pullback_index = None
    for index in range(len(bars) - 1, 0, -1):
        current = bars[index]
        previous = bars[index - 1]
        if (
            _finite(current.get("close")) < _finite(current.get("open"))
            or _finite(current.get("close")) < _finite(previous.get("close"))
        ):
            pullback_index = index
            break
    if pullback_index is None:
        return None, None
    base_volumes = [
        _finite(bar.get("volume"))
        for bar in bars[max(0, pullback_index - 3):pullback_index]
    ]
    base_volumes = [value for value in base_volumes if value is not None and value > 0]
    if not base_volumes:
        return None, pullback_index
    pullback_volume = _finite(bars[pullback_index].get("volume"))
    if pullback_volume is None:
        return None, pullback_index
    return pullback_volume / _average(base_volumes), pullback_index


def _two_lower_lows(bars: Sequence[Mapping[str, Any]]) -> bool:
    if len(bars) < 3:
        return False
    lows = [_finite(bar.get("low")) for bar in bars[-3:]]
    return bool(
        None not in lows
        and lows[0] > lows[1] > lows[2]
    )


def assess_intraday_divergence(
    bars15: Sequence[Mapping[str, Any]],
    bars30: Sequence[Mapping[str, Any]],
    bars60: Sequence[Mapping[str, Any]],
    *,
    current_price: Any,
    support: Any,
    now: datetime,
    reference_support: Optional[float] = None,
    ma5: Optional[float] = None,
    ma20: Optional[float] = None,
    quote_date: str,
    price_location: Optional[str] = None,
    bias_pct: Optional[float] = None,
) -> IntradayDivergenceResult:
    price = _finite(current_price)
    support_value = _finite(support)
    if price is None or support_value is None or price <= 0 or support_value <= 0:
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.DATA_INSUFFICIENT,
            confidence="LOW",
            support_kind="UNKNOWN",
            reasons=("现价或动态支撑缺失",),
        )

    location = str(price_location or "").upper()
    bias_value = _finite(bias_pct)
    high_position = (
        location == "HIGH"
        or (bias_value is not None and bias_value >= HIGH_BIAS_PCT)
    )
    if location not in KNOWN_PRICE_LOCATIONS and (
        bias_value is None or bias_value < HIGH_BIAS_PCT
    ):
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.DATA_INSUFFICIENT,
            confidence="LOW",
            support_kind="UNKNOWN",
            reasons=("价格位置或乖离数据不足，无法选择MA5/MA20",),
        )
    support_kind = "MA5" if high_position else "MA20"
    current15 = _current_day_bars(bars15, quote_date, now)
    current30 = _current_day_bars(bars30, quote_date, now)
    context60 = _completed_bars(bars60, now)[-12:]
    if len(current15) < 2 or len(current30) < 2:
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.DATA_INSUFFICIENT,
            confidence="LOW",
            support_kind=support_kind,
            reasons=("15/30分钟完成K线不足，无法确认盘中分歧结构",),
        )

    selected_ma = _finite(ma5 if high_position else ma20)
    reference_value = _finite(reference_support)
    if selected_ma is None or selected_ma <= 0:
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.DATA_INSUFFICIENT,
            confidence="LOW",
            support_kind=support_kind,
            reasons=(f"缺少有效的{support_kind}均线值",),
        )
    if reference_value is not None and not math.isclose(
        reference_value, selected_ma, rel_tol=1e-9, abs_tol=1e-9
    ):
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.DATA_INSUFFICIENT,
            confidence="LOW",
            support_kind=support_kind,
            reasons=(f"动态支撑与所选{support_kind}均线不一致",),
        )
    effective_support = selected_ma
    breach_threshold = effective_support * (1 - BREACH_TOLERANCE)
    current_breach = price < breach_threshold
    support_hold = price >= breach_threshold
    strict_support_hold = price >= effective_support
    m30_breach = _finite(current30[-1].get("close")) < breach_threshold
    m15_breach = all(
        _finite(bar.get("close")) < breach_threshold
        for bar in current15[-2:]
    )
    volume_ratio, _ = _pullback_volume(current30)
    volume_expanding = (
        volume_ratio is not None and volume_ratio >= PULLBACK_EXPAND_RATIO
    )
    volume_shrinking = (
        volume_ratio is not None and volume_ratio <= PULLBACK_SHRINK_RATIO
    )
    lower_lows = _two_lower_lows(current30)
    m30_trend_up = _trend_up(current30)
    m60_trend_up = _trend_up(context60)

    reasons = []
    if current_breach:
        reasons.append(f"盘中现价刺破{support_kind}，但尚需完成K线确认")
    if m30_breach:
        reasons.append(f"30分钟收盘跌破{support_kind}")
    if m15_breach:
        reasons.append(f"连续两根15分钟收盘跌破{support_kind}")
    if volume_expanding:
        reasons.append("回踩量能放大")
    if lower_lows:
        reasons.append("连续出现更低低点")
    if m30_trend_up is False:
        reasons.append("30分钟趋势未保持上行")
    if m60_trend_up is False:
        reasons.append(
            "60分钟趋势背景走弱"
            if high_position
            else "60分钟趋势未保持上行"
        )
    if support_hold and not strict_support_hold:
        reasons.append("现价位于支撑容忍带内，尚未达到破位阈值")

    completed_breach = bool(m30_breach or m15_breach)
    destructive_context = bool(volume_expanding or lower_lows)
    if completed_breach and destructive_context:
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.BREAKDOWN_CONFIRMED,
            confidence="HIGH" if m60_trend_up is not None else "MEDIUM",
            support_kind=support_kind,
            reasons=tuple(reasons),
            pullback_volume_ratio=volume_ratio,
            m30_trend_up=m30_trend_up,
            m60_trend_up=m60_trend_up,
        )

    adverse = bool(
        current_breach
        or completed_breach
        or volume_expanding
        or lower_lows
        or m30_trend_up is False
        or (not high_position and m60_trend_up is False)
    )
    if adverse:
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.BREAKDOWN_RISK,
            confidence="HIGH" if completed_breach else "MEDIUM",
            support_kind=support_kind,
            reasons=tuple(reasons),
            pullback_volume_ratio=volume_ratio,
            m30_trend_up=m30_trend_up,
            m60_trend_up=m60_trend_up,
        )

    if m30_trend_up is None:
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.DATA_INSUFFICIENT,
            confidence="LOW",
            support_kind=support_kind,
            reasons=tuple(reasons + ["30分钟趋势证据不足"]),
            pullback_volume_ratio=volume_ratio,
            m30_trend_up=m30_trend_up,
            m60_trend_up=m60_trend_up,
        )
    if not high_position and m60_trend_up is None:
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.DATA_INSUFFICIENT,
            confidence="LOW",
            support_kind=support_kind,
            reasons=tuple(reasons + ["60分钟趋势证据不足"]),
            pullback_volume_ratio=volume_ratio,
            m30_trend_up=m30_trend_up,
            m60_trend_up=m60_trend_up,
        )

    if volume_ratio is None:
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.DATA_INSUFFICIENT,
            confidence="LOW",
            support_kind=support_kind,
            reasons=tuple(reasons + ["无法识别回踩段或缺少可比量能"]),
            pullback_volume_ratio=volume_ratio,
            m30_trend_up=m30_trend_up,
            m60_trend_up=m60_trend_up,
        )

    trend_supported = bool(m30_trend_up) and (
        high_position or bool(m60_trend_up)
    )
    if support_hold and volume_shrinking and trend_supported:
        normal_reasons = [
            f"价格守住{support_kind}（含0.5%容忍）",
            "上涨后回踩量能收缩",
            "30分钟未形成连续下移结构",
        ]
        if high_position:
            normal_reasons.append("高位高乖离按MA5强趋势特例观察")
        else:
            normal_reasons.append("中低位按MA20趋势回踩观察")
        return IntradayDivergenceResult(
            state=IntradayDivergenceState.NORMAL_DIVERGENCE,
            confidence=(
                "HIGH"
                if m60_trend_up is True
                else "MEDIUM"
                if m60_trend_up is None
                else "LOW"
            ),
            support_kind=support_kind,
            reasons=tuple(normal_reasons),
            pullback_volume_ratio=volume_ratio,
            m30_trend_up=m30_trend_up,
            m60_trend_up=m60_trend_up,
        )

    reasons.append("回踩量能未明显收缩或趋势支撑不足")
    return IntradayDivergenceResult(
        state=IntradayDivergenceState.BREAKDOWN_RISK,
        confidence="MEDIUM",
        support_kind=support_kind,
        reasons=tuple(reasons),
        pullback_volume_ratio=volume_ratio,
        m30_trend_up=m30_trend_up,
        m60_trend_up=m60_trend_up,
    )
