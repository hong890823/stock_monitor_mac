#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""放量加速末端：日报、观察池、盘中信号共用的研究观察口径。

来源：docs/strategies/主力跟随与散户反向分层.md 与 backtest_retail_reversal.py。
事件研究显示「贴近高位 + 近 5 日 ≥10% + 量比 ≥1.3」的加速组 5 日超额为负，
但**未经实盘验证**。因此本模块只提供三档用法：

1. `watch_label`：日报展示标签，不参与任何判定；
2. `breakout_note` / `t_sell_note`：盘中文案证据，不新增信号；
3. `entry_blocker`：观察池/买点确认时「暂缓一轮」，不淘汰候选，且对龙头与
   涨停延续策略豁免。

不要把它当预测下跌的模型：单票胜率只有 35%–43%，它的价值是避免在加速末端
追高，而不是提前判断顶部。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Optional, Sequence


NEAR_HIGH_RATIO = 0.97
RUN5_PCT = 10.0
VOLUME_RATIO = 1.3
CONTINUE_PCT = 1.0

# 研究阶段开关：关闭后 entry_blocker 一律返回 None，展示标签不受影响
ENTRY_BLOCK_ENABLED = True

HIGH_STATES = {
    "高位", "偏高", "高位待定", "高位派发风险", "高位整理蓄势", "二波候选", "二波确认",
    "HIGH", "HIGH_PENDING", "DISTRIBUTION_RISK", "HIGH_CONSOLIDATION",
    "SECOND_WAVE_CANDIDATE", "SECOND_WAVE_CONFIRMED",
}
LEADER_STRATEGIES = {"LEADER", "LIMIT_UP_CONTINUATION"}


class AccelerationState(str, Enum):
    ACCELERATING = "ACCELERATING"
    DIVERGING = "DIVERGING"
    CLEAR = "CLEAR"
    INSUFFICIENT = "INSUFFICIENT"


@dataclass(frozen=True)
class AccelerationAssessment:
    state: AccelerationState
    run5_pct: Optional[float] = None
    volume_ratio: Optional[float] = None
    high_60: Optional[float] = None
    today_pct: Optional[float] = None
    basis: str = ""


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _classify(
    *,
    near_high: Optional[bool],
    run5_pct: Optional[float],
    volume_ratio: Optional[float],
    today_pct: Optional[float],
    high_60: Optional[float] = None,
    basis: str = "",
) -> AccelerationAssessment:
    if near_high is None or run5_pct is None or volume_ratio is None or today_pct is None:
        return AccelerationAssessment(
            AccelerationState.INSUFFICIENT, run5_pct, volume_ratio, high_60, today_pct,
            basis or "缺高位/5日涨幅/量比/当日涨幅",
        )
    if not near_high or run5_pct < RUN5_PCT or volume_ratio < VOLUME_RATIO:
        return AccelerationAssessment(
            AccelerationState.CLEAR, run5_pct, volume_ratio, high_60, today_pct,
            basis or "未同时满足贴近高位、5日≥10%、量比≥1.3",
        )
    state = AccelerationState.ACCELERATING if today_pct > CONTINUE_PCT else AccelerationState.DIVERGING
    return AccelerationAssessment(state, run5_pct, volume_ratio, high_60, today_pct,
                                  basis or "贴近高位且放量延伸")


def assess_metrics(
    *,
    price: Any,
    run5_pct: Any,
    volume_ratio: Any,
    high_60: Any,
    today_pct: Any,
) -> AccelerationAssessment:
    """由已算好的标量判定；金额单位为元，涨幅/百分比均为百分数。"""
    price_value = _number(price)
    high_value = _number(high_60)
    near_high = None
    if price_value is not None and high_value is not None and high_value > 0:
        near_high = price_value >= high_value * NEAR_HIGH_RATIO
    return _classify(
        near_high=near_high,
        run5_pct=_number(run5_pct),
        volume_ratio=_number(volume_ratio),
        today_pct=_number(today_pct),
        high_60=high_value,
    )


def assess_from_bars(bars: Sequence[Mapping[str, Any]], *, price: Any = None,
                     volume_ratio: Any = None) -> AccelerationAssessment:
    """日线序列（末根为今日）→ 加速判定；量比可传入盘中统一口径。"""
    if len(bars) < 6:
        return AccelerationAssessment(AccelerationState.INSUFFICIENT, basis="日线不足6根")
    closes = [_number(bar.get("close")) for bar in bars]
    highs = [_number(bar.get("high")) for bar in bars]
    volumes = [_number(bar.get("volume")) for bar in bars]
    if any(value is None for value in closes[-6:]) or closes[-6] <= 0:
        return AccelerationAssessment(AccelerationState.INSUFFICIENT, basis="收盘价缺失")

    last_price = _number(price)
    if last_price is None or last_price <= 0:
        last_price = closes[-1]
    recent_highs = [value for value in highs[-60:] if value is not None]
    high_60 = max(recent_highs + [last_price]) if recent_highs else last_price
    today_pct = (last_price / closes[-2] - 1) * 100 if closes[-2] else None
    run5_pct = (last_price / closes[-6] - 1) * 100

    ratio = _number(volume_ratio)
    if ratio is None:
        prior = [value for value in volumes[-21:-1] if value is not None]
        if prior and sum(prior) > 0:
            ratio = volumes[-1] / (sum(prior) / len(prior))
    return assess_metrics(
        price=last_price, run5_pct=run5_pct, volume_ratio=ratio,
        high_60=high_60, today_pct=today_pct,
    )


def assess_from_result(result: Any) -> AccelerationAssessment:
    """分析结果字典 → 加速判定；缺字段返回 INSUFFICIENT。"""
    if not isinstance(result, Mapping):
        return AccelerationAssessment(AccelerationState.INSUFFICIENT, basis="结果不是字典")
    position = result.get("price_position") or {}
    trend = (result.get("entry_structure") or {}).get("trend_assessment") or {}
    ratio = result.get("unified_volume_ratio")
    if ratio is None:
        ratio = result.get("volume_ratio")
    return assess_metrics(
        price=result.get("price"),
        run5_pct=trend.get("change_5d_pct"),
        volume_ratio=ratio,
        high_60=position.get("range_high"),
        today_pct=result.get("price_change"),
    )


def assess_intraday(
    *,
    today_pct: Any,
    run5_pct: Any,
    volume_ratio: Any,
    high_position: Any,
) -> AccelerationAssessment:
    """盘中上下文：用高位状态代替 60 日高点（盘中只有状态，没有区间字段）。"""
    state_text = ""
    if isinstance(high_position, Mapping):
        state_text = str(high_position.get("state") or "").strip()
    near_high = None
    if state_text:
        near_high = state_text in HIGH_STATES or state_text.upper() in HIGH_STATES
    return _classify(
        near_high=near_high,
        run5_pct=_number(run5_pct),
        volume_ratio=_number(volume_ratio),
        today_pct=_number(today_pct),
        basis="盘中以高位状态代替60日高点",
    )


def watch_label(assessment: AccelerationAssessment) -> Optional[str]:
    if assessment.state is AccelerationState.ACCELERATING:
        return "放量加速（研究观察，未验证，不追高）"
    if assessment.state is AccelerationState.DIVERGING:
        return "高位放量分歧（研究观察，未验证）"
    return None


def breakout_note(assessment: AccelerationAssessment) -> Optional[str]:
    if assessment.state is AccelerationState.ACCELERATING:
        return "近5日放量加速，突破仅观察不追"
    return None


def t_sell_note(assessment: AccelerationAssessment) -> Optional[str]:
    if assessment.state is AccelerationState.ACCELERATING:
        return "近5日放量加速且贴近高位，优先了结"
    return None


def entry_blocker(
    assessment: AccelerationAssessment,
    *,
    leader: bool = False,
    strategy: Optional[str] = None,
    confirmed_pullback: bool = False,
) -> Optional[str]:
    """买点确认的暂缓理由；不淘汰候选，龙头/涨停延续与独立回踩豁免。"""
    if not ENTRY_BLOCK_ENABLED:
        return None
    if assessment.state is not AccelerationState.ACCELERATING:
        return None
    if leader or (strategy or "").upper() in LEADER_STRATEGIES or confirmed_pullback:
        return None
    run5 = assessment.run5_pct if assessment.run5_pct is not None else 0.0
    ratio = assessment.volume_ratio if assessment.volume_ratio is not None else 0.0
    return (
        f"近5日涨{run5:.1f}%且量比{ratio:.1f}，贴近60日高；"
        "放量加速末端暂缓晋级，等待回踩确认"
    )
