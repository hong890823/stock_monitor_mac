#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成交量加权筹码分布估算（纯函数，无 IO，不等同真实筹码分布）。

口径（与历史验证一致）：
- 取最近 lookback 根「已完成」日线（默认 250 根约一年：窗口太短会截掉
  高位套牢筹码、低估抛压；当日 K 线未收盘时不计入分布，
  与 trend_assessment 的完成 K 线规则一致）；
- 每根 K 线的成交量按其 [low, high] 区间重叠比例分摊到价格桶，
  并按 decay = 0.5 + 0.5*(i+1)/n 做线性换手衰减（越近权重越高）；
- 获利盘 = 现价及下方筹码占比；上方 +N% 套牢密度 = 现价上方 N% 区间筹码占比；
- 压力位 = 现价上方密度最高的价格桶；
- 近 N 日买入者成本 = 近 N 根（含当日，若调用方传入）收盘×成交量加权均价。

只作成交量加权估算证据，不能单独证明主力控盘、筹码锁定或洗盘完成。
"""
from __future__ import annotations

from datetime import datetime, time
from typing import Any, Iterable, Mapping, Optional, Sequence

_BINS = 100          # 分布细网格
_PEAK_BUCKETS = 20   # 兼容 peaks 展示的粗桶数
_TRAPPED_BANDS = (3, 5, 8)


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _insufficient(method: str) -> dict:
    return {
        "avg_cost": None,
        "peaks": [],
        "chip70_lower": None,
        "chip70_upper": None,
        "chip70_width_pct": None,
        "concentration": "数据不足",
        "method": method,
        "profit_ratio_pct": None,
        "trapped_above_3_pct": None,
        "trapped_above_5_pct": None,
        "trapped_above_8_pct": None,
        "pressure_price": None,
        "pressure_distance_pct": None,
        "recent_5d_cost": None,
        "recent_5d_float_pct": None,
        "recent_20d_cost": None,
        "recent_20d_float_pct": None,
    }


def _records(source: Any) -> Sequence[Mapping[str, Any]]:
    """接受 DataFrame（to_dict）或映射行序列。"""
    if source is None:
        return []
    if hasattr(source, "to_dict"):
        try:
            return source.to_dict("records")
        except TypeError:
            return []
    if isinstance(source, Mapping):
        return []
    try:
        return [row for row in source if isinstance(row, Mapping)]
    except TypeError:
        return []


def _validated_rows(source: Any, dates: Optional[Sequence[Any]] = None):
    """归一化为按日期升序的行列表；返回 (rows, used_dates)。

    行要求 open/high/low/close/volume 可转数值、OHLC 逻辑成立、volume >= 0；
    date 列可来自行内 "date" 键、dates 序列，或缺失（缺失则不做完成K线过滤）。
    """
    rows = []
    raw_dates = []
    for index, row in enumerate(_records(source)):
        open_ = _finite(row.get("open"))
        high = _finite(row.get("high"))
        low = _finite(row.get("low"))
        close = _finite(row.get("close"))
        volume = _finite(row.get("volume"))
        if None in (open_, high, low, close) or volume is None or volume < 0:
            continue
        if not (low <= min(open_, close, high) and high >= max(open_, close, low)):
            continue
        day = str(row.get("date") or (dates[index] if dates is not None and index < len(dates) else ""))[:10]
        rows.append({"open": open_, "high": high, "low": low, "close": close, "volume": volume})
        raw_dates.append(day or None)
    order = sorted(range(len(rows)), key=lambda i: (raw_dates[i] or "", i))
    rows = [rows[i] for i in order]
    used_dates = [raw_dates[i] for i in order]
    return rows, used_dates


def _is_completed(day: Optional[str], now: datetime) -> bool:
    if not day:
        return True  # 无日期信息时不过滤
    today = now.strftime("%Y-%m-%d")
    if day < today:
        return True
    if day > today:
        return False
    return now.time() >= time(15, 0)


def _interp_quantile(centers: Sequence[float], dens: Sequence[float], quantile: float) -> Optional[float]:
    total = sum(dens)
    if total <= 0 or not centers:
        return None
    target = quantile * total
    cumulative = 0.0
    prev_center = centers[0]
    prev_cum = 0.0
    for center, weight in zip(centers, dens):
        cumulative += weight
        if cumulative >= target and weight > 0:
            frac = (target - prev_cum) / weight
            return prev_center + (center - prev_center) * frac
        prev_center = center
        prev_cum = cumulative
    return centers[-1]


def _weighted_mean(pairs: Iterable[tuple]) -> Optional[float]:
    total_weight = 0.0
    total_value = 0.0
    for value, weight in pairs:
        if weight and weight > 0:
            total_value += value * weight
            total_weight += weight
    return total_value / total_weight if total_weight > 0 else None


def compute_chip_distribution(
    source: Any,
    *,
    price: Optional[float] = None,
    now: Optional[datetime] = None,
    dates: Optional[Sequence[Any]] = None,
    lookback: int = 250,
    recent_windows: Sequence[int] = (5, 20),
) -> dict:
    """估算筹码分布与抛压结构；数据不足时返回各指标为 None 的字典。

    source: DataFrame 或 {date, open, high, low, close, volume} 行序列。
    price: 现价（默认取最后一根已完成 K 线收盘）。
    now: 评估时刻（默认 datetime.now()）；当日 15:00 前不把当日 K 线计入分布。
    dates: source 行内无 date 键时的平行日期序列。
    """
    now = now or datetime.now()
    rows, used_dates = _validated_rows(source, dates)
    if not rows:
        return _insufficient("无有效价格数据")

    completed = [row for row, day in zip(rows, used_dates) if _is_completed(day, now)]
    window = completed[-max(1, lookback):] if completed else []
    if not window:
        return _insufficient("无已完成日线，无法估算筹码分布")

    current_price = _finite(price)
    if current_price is None or current_price <= 0:
        current_price = window[-1]["close"]
    if current_price is None or current_price <= 0:
        return _insufficient("现价缺失或无效")

    result = _insufficient("")  # 模板，稍后覆写各键

    # 近N日买入者成本（含当日未完成K线，与分布口径分离：当日成交是真实的换手）
    for days in recent_windows:
        recent = rows[-max(1, days):]
        cost = _weighted_mean((row["close"], row["volume"]) for row in recent)
        result[f"recent_{days}d_cost"] = cost
        result[f"recent_{days}d_float_pct"] = (
            (current_price / cost - 1) * 100 if cost and cost > 0 else None
        )

    low_price = min(row["low"] for row in window)
    high_price = max(row["high"] for row in window)
    result["avg_cost"] = _weighted_mean((row["close"], row["volume"]) for row in window)

    if high_price <= low_price:
        result["method"] = "价格无波动，无法形成峰值区间"
        result["peaks"] = [(current_price, 100.0)]
        return result

    # 线性换手衰减 + 按当日 [low, high] 重叠比例分摊到价格桶
    width = (high_price - low_price) / _BINS
    centers = [low_price + (i + 0.5) * width for i in range(_BINS)]
    dens = [0.0] * _BINS
    count = len(window)
    for index, row in enumerate(window):
        weight = row["volume"] * (0.5 + 0.5 * (index + 1) / count)
        if weight <= 0:
            continue
        span = row["high"] - row["low"]
        if span <= 0:
            bucket = int((row["close"] - low_price) / width)
            dens[min(max(bucket, 0), _BINS - 1)] += weight
            continue
        for bucket in range(_BINS):
            bin_low = low_price + bucket * width
            bin_high = bin_low + width
            overlap = min(bin_high, row["high"]) - max(bin_low, row["low"])
            if overlap > 0:
                dens[bucket] += weight * overlap / span

    total = sum(dens)
    if total <= 0:
        return _insufficient("有效成交量为零，无法估算筹码分布")

    result["profit_ratio_pct"] = sum(
        d for center, d in zip(centers, dens) if center <= current_price
    ) / total * 100
    for band in _TRAPPED_BANDS:
        upper = current_price * (1 + band / 100)
        result[f"trapped_above_{band}_pct"] = sum(
            d for center, d in zip(centers, dens)
            if current_price < center <= upper
        ) / total * 100

    above = [(center, d) for center, d in zip(centers, dens) if center > current_price and d > 0]
    if above:
        pressure_price, _ = max(above, key=lambda item: item[1])
        result["pressure_price"] = pressure_price
        result["pressure_distance_pct"] = (pressure_price / current_price - 1) * 100

    result["chip70_lower"] = _interp_quantile(centers, dens, 0.15)
    result["chip70_upper"] = _interp_quantile(centers, dens, 0.85)
    if result["chip70_lower"] is not None and result["chip70_upper"] is not None:
        mid = (result["chip70_lower"] + result["chip70_upper"]) / 2
        result["chip70_width_pct"] = (
            (result["chip70_upper"] - result["chip70_lower"]) / mid * 100 if mid else None
        )
    if result["chip70_width_pct"] is None:
        result["concentration"] = "数据不足"
    elif result["chip70_width_pct"] <= 12:
        result["concentration"] = "较集中"
    elif result["chip70_width_pct"] <= 25:
        result["concentration"] = "中等"
    else:
        result["concentration"] = "较分散"

    # 兼容 peaks：粗桶 top3
    coarse = [0.0] * _PEAK_BUCKETS
    per_bucket = _BINS // _PEAK_BUCKETS
    for bucket, value in enumerate(dens):
        coarse[bucket // per_bucket] += value
    coarse_centers = [
        low_price + (i + 0.5) * (high_price - low_price) / _PEAK_BUCKETS
        for i in range(_PEAK_BUCKETS)
    ]
    ranked = sorted(range(_PEAK_BUCKETS), key=lambda i: -coarse[i])[:3]
    result["peaks"] = [
        (coarse_centers[i], coarse[i] / sum(coarse) * 100)
        for i in sorted(ranked) if coarse[i] > 0
    ]
    result["method"] = (
        f"近{count}根已完成日线成交量按高低区间加权估算（线性换手衰减）；"
        "70%区间取加权15%至85%分位"
    )
    return result


def format_chip_line(chip: Optional[Mapping[str, Any]]) -> Optional[str]:
    """单行摘要：筹码：获利盘x%｜压力位p（距+y%）｜近20日浮盈+z%。数据不足返回 None。"""
    if not isinstance(chip, Mapping):
        return None
    profit = _finite(chip.get("profit_ratio_pct"))
    if profit is None:
        return None
    parts = [f"筹码：获利盘{profit:.0f}%"]
    pressure = _finite(chip.get("pressure_price"))
    distance = _finite(chip.get("pressure_distance_pct"))
    if pressure is not None and distance is not None:
        parts.append(f"压力位{pressure:.2f}（距+{distance:.1f}%）")
    float_20 = _finite(chip.get("recent_20d_float_pct"))
    if float_20 is not None:
        parts.append(f"近20日浮盈{float_20:+.1f}%")
    return "｜".join(parts)


def format_chip_pressure_line(chip: Optional[Mapping[str, Any]]) -> Optional[str]:
    """副行：上方套牢密度。数据不足返回 None。"""
    if not isinstance(chip, Mapping):
        return None
    values = []
    for band in _TRAPPED_BANDS:
        number = _finite(chip.get(f"trapped_above_{band}_pct"))
        if number is None:
            return None
        values.append(f"+{band}%内{number:.1f}%")
    return "上方套牢：" + "｜".join(values) + "（成交量加权估算）"
