#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""严格/宽松指标选股的纯判定口径。

严格档要求 MACD 与 KDJ 的近期金叉不必发生在同一天，避免把先后出现的
反转信号误判为“永远不命中”。宽松档只做低位预警，不直接进入观察池。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Optional, Sequence


STRICT_CROSS_LOOKBACK = 5
STRICT_RSI_MAX = 45.0
STRICT_K_MAX = 45.0
RELAXED_RSI_MAX = 45.0
RELAXED_K_MAX = 50.0
LOW_POSITION_GAIN_60D_MAX_PCT = 30.0
LOW_POSITION_RANGE_MAX = 0.85


@dataclass(frozen=True)
class IndicatorSignal:
    hit: bool
    score: int
    detail: str
    macd_ok: bool
    rsi_ok: bool
    kdj_ok: bool
    structure_ok: bool = True


def _number(value: Any) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _value(values: Sequence[Any], offset: int = -1) -> Optional[float]:
    try:
        position = len(values) + offset
        if position < 0 or position >= len(values):
            return None
        value = values.iloc[position] if hasattr(values, "iloc") else values[position]
    except (IndexError, TypeError, ValueError):
        return None
    return _number(value)


def recent_golden_cross(fast: Sequence[Any], slow: Sequence[Any], lookback: int) -> bool:
    """最近 lookback 个交易日内是否出现 fast 上穿 slow。"""
    if lookback <= 0:
        return False
    start = max(1, len(fast) - lookback)
    for index in range(start, len(fast)):
        fast_previous = _number(fast.iloc[index - 1]) if hasattr(fast, "iloc") else _number(fast[index - 1])
        slow_previous = _number(slow.iloc[index - 1]) if hasattr(slow, "iloc") else _number(slow[index - 1])
        fast_current = _number(fast.iloc[index]) if hasattr(fast, "iloc") else _number(fast[index])
        slow_current = _number(slow.iloc[index]) if hasattr(slow, "iloc") else _number(slow[index])
        if None in (fast_previous, slow_previous, fast_current, slow_current):
            continue
        if fast_previous <= slow_previous and fast_current > slow_current:
            return True
    return False


def strict_signal(
    *,
    dif: Sequence[Any],
    dea: Sequence[Any],
    rsi: Sequence[Any],
    k: Sequence[Any],
    d: Sequence[Any],
    close: Sequence[Any],
    ma5: Sequence[Any],
) -> IndicatorSignal:
    """严格档：低位反转四项确认。MACD/KDJ 允许在近 5 日内先后金叉。"""
    latest_dif = _value(dif)
    latest_dea = _value(dea)
    previous_dif = _value(dif, -2)
    latest_rsi = _value(rsi)
    latest_k = _value(k)
    latest_d = _value(d)
    latest_close = _value(close)
    latest_ma5 = _value(ma5)

    macd_cross = recent_golden_cross(dif, dea, STRICT_CROSS_LOOKBACK)
    macd_ok = bool(
        macd_cross
        and latest_dif is not None
        and latest_dea is not None
        and latest_dif > latest_dea
        and previous_dif is not None
        and latest_dif > previous_dif
    )
    rsi_ok = latest_rsi is not None and latest_rsi < STRICT_RSI_MAX
    kdj_cross = recent_golden_cross(k, d, STRICT_CROSS_LOOKBACK)
    kdj_ok = bool(
        kdj_cross
        and latest_k is not None
        and latest_d is not None
        and latest_k > latest_d
        and latest_k < STRICT_K_MAX
    )
    structure_ok = bool(
        latest_close is not None and latest_ma5 is not None and latest_close >= latest_ma5
    )
    conditions = (macd_ok, rsi_ok, kdj_ok, structure_ok)
    detail_parts = []
    if macd_ok:
        detail_parts.append("MACD近5日金叉")
    if rsi_ok:
        detail_parts.append(f"RSI<{STRICT_RSI_MAX:.0f}")
    if kdj_ok:
        detail_parts.append("KDJ近5日金叉")
    if structure_ok:
        detail_parts.append("站上MA5")
    return IndicatorSignal(
        hit=all(conditions),
        score=sum(conditions),
        detail="+".join(detail_parts) or "无严格信号",
        macd_ok=macd_ok,
        rsi_ok=rsi_ok,
        kdj_ok=kdj_ok,
        structure_ok=structure_ok,
    )


def relaxed_signal(
    *,
    dif: Sequence[Any],
    dea: Sequence[Any],
    rsi: Sequence[Any],
    k: Sequence[Any],
    d: Sequence[Any],
    close: Sequence[Any],
    ma5: Sequence[Any],
    gain60_pct: Optional[float],
    range_position: Optional[float],
) -> IndicatorSignal:
    """宽松档：低位 MACD 反转 + RSI/KDJ，至少两项且收盘站上 MA5。"""
    latest_dif = _value(dif)
    latest_dea = _value(dea)
    previous_dif = _value(dif, -2)
    latest_hist = (
        latest_dif - latest_dea
        if latest_dif is not None and latest_dea is not None else None
    )
    previous_hist = (
        previous_dif - _value(dea, -2)
        if previous_dif is not None and _value(dea, -2) is not None else None
    )
    latest_rsi = _value(rsi)
    latest_k = _value(k)
    latest_d = _value(d)
    latest_close = _value(close)
    latest_ma5 = _value(ma5)

    low_position = bool(
        gain60_pct is not None
        and range_position is not None
        and gain60_pct <= LOW_POSITION_GAIN_60D_MAX_PCT
        and range_position < LOW_POSITION_RANGE_MAX
    )
    macd_cross_zero = bool(
        previous_hist is not None
        and latest_hist is not None
        and previous_hist < 0 <= latest_hist
    )
    macd_narrow_rising = bool(
        previous_hist is not None
        and latest_hist is not None
        and latest_hist < 0
        and latest_hist > previous_hist
        and latest_dif is not None
        and previous_dif is not None
        and latest_dif > previous_dif
    )
    macd_ok = low_position and (macd_cross_zero or macd_narrow_rising)
    rsi_ok = latest_rsi is not None and latest_rsi < RELAXED_RSI_MAX
    kdj_ok = bool(
        latest_k is not None
        and latest_d is not None
        and latest_k > latest_d
        and latest_k < RELAXED_K_MAX
    )
    structure_ok = bool(
        latest_close is not None and latest_ma5 is not None and latest_close >= latest_ma5
    )
    score = sum((macd_ok, rsi_ok, kdj_ok))
    detail_parts = []
    if macd_cross_zero:
        detail_parts.append("MACD柱体转正")
    elif macd_narrow_rising:
        detail_parts.append("MACD柱体收窄+DIF↑")
    if rsi_ok:
        detail_parts.append(f"RSI<{RELAXED_RSI_MAX:.0f}")
    if kdj_ok:
        detail_parts.append("KDJ金叉")
    return IndicatorSignal(
        hit=bool(score >= 2 and structure_ok and low_position),
        score=score,
        detail="+".join(detail_parts) or "无预警信号",
        macd_ok=macd_ok,
        rsi_ok=rsi_ok,
        kdj_ok=kdj_ok,
        structure_ok=structure_ok,
    )

