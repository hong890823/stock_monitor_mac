#!/usr/bin/env python3
"""纯函数计算完整周 K / 月 K 的五档趋势。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import Enum
import math
from typing import Any, Dict, Iterable, Optional, Sequence, Tuple


class PeriodTrend(str, Enum):
    UP = "UP"
    REPAIR = "REPAIR"
    STABILIZING = "STABILIZING"
    WEAK = "WEAK"
    MISSING = "MISSING"


@dataclass(frozen=True)
class MultiTimeframeTrendResult:
    week_trend: PeriodTrend
    month_trend: PeriodTrend
    issues: Tuple[str, ...]
    weekly_bars: Tuple[Dict[str, Any], ...]
    monthly_bars: Tuple[Dict[str, Any], ...]
    ma250: Optional[float]
    as_of: str
    history_start: str

    @property
    def issue(self) -> Optional[str]:
        return "；".join(self.issues) if self.issues else None


def _finite_float(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError("OHLCV 数值无效") from error
    if not math.isfinite(number):
        raise ValueError("OHLCV 数值无效")
    return number


def _average(values: Sequence[float]) -> float:
    return sum(values) / len(values)


def _parse_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return datetime.fromisoformat(str(value)[:10]).date()
    except (TypeError, ValueError) as error:
        raise ValueError("日期格式无效") from error


def _validate_bars(values: Iterable[Any]) -> Tuple[Dict[str, Any], ...]:
    normalized = []
    seen = set()
    for value in values:
        if hasattr(value, "to_dict"):
            value = value.to_dict()
        row = dict(value)
        day = _parse_date(row.get("date"))
        if day in seen:
            raise ValueError("日期不得重复")
        seen.add(day)
        open_price = _finite_float(row.get("open"))
        high = _finite_float(row.get("high"))
        low = _finite_float(row.get("low"))
        close = _finite_float(row.get("close"))
        volume = _finite_float(row.get("volume"))
        if min(open_price, high, low, close) <= 0:
            raise ValueError("价格必须大于 0")
        if volume < 0:
            raise ValueError("成交量不得为负")
        if high < max(open_price, close) or low > min(open_price, close):
            raise ValueError("高低价与开收盘关系错误")
        normalized.append({
            "date": day.isoformat(),
            "open": open_price,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        })
    return tuple(sorted(normalized, key=lambda item: item["date"]))


def _week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _aggregate(
    bars: Sequence[Dict[str, Any]],
    as_of: date,
    period_start,
) -> Tuple[Dict[str, Any], ...]:
    grouped: Dict[date, list] = {}
    for bar in bars:
        grouped.setdefault(period_start(_parse_date(bar["date"])), []).append(bar)
    result = []
    for index, key in enumerate(sorted(grouped)):
        if index == 0 or key >= period_start(as_of):
            continue
        group = sorted(grouped[key], key=lambda item: item["date"])
        result.append({
            "date": group[-1]["date"],
            "open": group[0]["open"],
            "high": max(item["high"] for item in group),
            "low": min(item["low"] for item in group),
            "close": group[-1]["close"],
            "volume": sum(item["volume"] for item in group),
        })
    return tuple(result)


def classify(bars: Sequence[Any], period: int, lag: int) -> PeriodTrend:
    if period <= 0 or lag <= 0:
        raise ValueError("period 和 lag 必须为正数")
    if len(bars) < period + lag:
        return PeriodTrend.MISSING

    closes = [_finite_float(bar["close"]) for bar in bars]
    if any(close <= 0 for close in closes):
        raise ValueError("收盘价必须大于 0")

    average = _average(closes[-period:])
    prior = _average(closes[-(period + lag):-lag])
    if closes[-1] < average:
        return PeriodTrend.WEAK
    if average > prior:
        return PeriodTrend.UP

    before_confirmation = closes[:-2]
    was_weak = (
        len(before_confirmation) >= period
        and before_confirmation[-1] < _average(before_confirmation[-period:])
    )
    confirmed = True
    for offset in range(2):
        end_index = len(closes) - 2 + offset
        start_index = max(0, end_index - period)
        previous_average = _average(closes[start_index:end_index])
        confirmed = confirmed and closes[end_index] >= previous_average

    lows = [_finite_float(bar["low"]) for bar in bars[-3:]]
    no_later_new_low = (
        len(lows) == 3
        and all(previous <= current for previous, current in zip(lows, lows[1:]))
    )
    if was_weak and confirmed and no_later_new_low:
        return PeriodTrend.STABILIZING
    return PeriodTrend.REPAIR


def evaluate(
    history: Any,
    as_of: str,
    trading_dates: Optional[Sequence[str]] = None,
) -> MultiTimeframeTrendResult:
    as_of_date = _parse_date(as_of)
    rows = history.to_dict("records") if hasattr(history, "to_dict") else history
    bars = _validate_bars(rows or ())
    closed = tuple(bar for bar in bars if _parse_date(bar["date"]) < as_of_date)
    if not closed:
        raise ValueError("缺少已结束日线")

    weeks = _aggregate(closed, as_of_date, _week_start)
    months = _aggregate(closed, as_of_date, _month_start)
    ma250 = (
        _average([bar["close"] for bar in closed[-250:]])
        if len(closed) >= 250 else None
    )
    issues = []
    if trading_dates is not None:
        expected = sorted({
            _parse_date(value).isoformat()
            for value in trading_dates
            if _parse_date(value) < as_of_date
        })[-30:]
        actual = {bar["date"] for bar in closed}
        if len(expected) < 30 or any(value not in actual for value in expected):
            issues.append("近期交易日日线不齐，暂停加仓评估")
    if (as_of_date - _parse_date(closed[-1]["date"])).days > 10:
        issues.append("日线长时间未更新，暂停加仓评估")
    if ma250 is None or len(weeks) < 24 or len(months) < 13:
        issues.append("历史不足：需250日日线、24个完整周K及13个完整月K")

    history_qualified = ma250 is not None and len(weeks) >= 24 and len(months) >= 13
    week_trend = (
        classify(weeks, 20, 4)
        if history_qualified and len(weeks) >= 24
        else PeriodTrend.MISSING
    )
    month_trend = (
        classify(months, 12, 1)
        if history_qualified and len(months) >= 13
        else PeriodTrend.MISSING
    )
    return MultiTimeframeTrendResult(
        week_trend=week_trend,
        month_trend=month_trend,
        issues=tuple(dict.fromkeys(issues)),
        weekly_bars=weeks,
        monthly_bars=months,
        ma250=ma250,
        as_of=as_of_date.isoformat(),
        history_start=closed[0]["date"],
    )
