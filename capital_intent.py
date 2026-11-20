#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""个股“主力近日意图”的量价推断。

这里不做账户级主力识别：输入只有日线量价、OBV 和相对强弱。输出的是
“近 20 日更像吸筹/拉升/派发/撤离”的行为标签，用于复盘归纳，不独立产生
买卖信号，也不代表真实机构持仓。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional


@dataclass(frozen=True)
class CapitalIntent:
    label: str
    tone: str
    basis: str


def _number(value: Any) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result else None


def _text(value: Any) -> str:
    return str(value or "").strip()


def _nested(mapping: Mapping[str, Any], *keys: str) -> Any:
    current: Any = mapping
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def infer(result: Optional[Mapping[str, Any]]) -> CapitalIntent:
    """把单股技术字段收敛成一句可扫描的主力行为推断。"""
    result = result or {}
    price_change = _number(result.get("price_change")) or 0.0
    volume_ratio = _number(result.get("unified_volume_ratio"))
    if volume_ratio is None:
        volume_ratio = _number(result.get("volume_ratio"))
    relative_strength = _number(result.get("relative_strength"))
    obv_change = _number(result.get("obv_change"))
    tag = _text(result.get("volume_price_tag"))
    opening = _text(_nested(result, "opening", "structure"))

    location = _text(_nested(result, "price_position", "location_key")).upper()
    divergence = _text(_nested(result, "obv_divergence", "state")).upper()
    continuation = _text(result.get("continuation_state")).upper()
    high_state = _text(_nested(result, "entry_structure", "high_position", "state"))
    high_state_key = high_state.upper()
    trend_weak = bool(result.get("trend_weak")) or bool(
        _nested(result, "entry_structure", "trend_weak")
    )
    closes_below = int(_number(result.get("closes_below_ma20")) or 0)
    price = _number(result.get("price")) or 0.0
    ma20 = _number(result.get("ma20")) or 0.0
    below_ma20 = trend_weak or (price > 0 and ma20 > 0 and price < ma20)
    high_location = location == "HIGH" or high_state in {
        "高位", "偏高", "高位待定", "高位派发风险", "高位整理蓄势",
        "二波候选", "二波确认",
    } or high_state_key in {
        "HIGH_PENDING", "DISTRIBUTION_RISK", "HIGH_CONSOLIDATION",
        "SECOND_WAVE_CANDIDATE", "SECOND_WAVE_CONFIRMED",
    }
    shrink = volume_ratio is not None and volume_ratio <= 0.8
    expand = volume_ratio is not None and volume_ratio >= 1.3

    has_core = any(value is not None for value in (volume_ratio, relative_strength, obv_change)) or bool(tag)
    if not has_core:
        return CapitalIntent("数据不足", "unknown", "缺量价/OBV/相对强弱")

    basis = []
    if divergence == "TOP":
        basis.append("OBV顶背离")
    elif divergence == "BOTTOM":
        basis.append("OBV底背离")
    if obv_change is not None:
        basis.append("OBV20日改善" if obv_change > 0 else "OBV20日走弱" if obv_change < 0 else "OBV20日持平")
    if tag:
        basis.append(tag)
    if relative_strength is not None and abs(relative_strength) >= 2:
        direction = "强于" if relative_strength > 0 else "跑输"
        basis.append(f"20日{direction}大盘{abs(relative_strength):.1f}pp")
    if below_ma20:
        basis.append(f"跌破M20({closes_below}日)" if closes_below >= 2 else "跌破M20")
    if high_location:
        basis.append("位置偏高")
    # 同一事实可能出现两次（如标签和跌破 M20 都描述今日），保持顺序去重。
    basis = list(dict.fromkeys(basis))[:3]
    evidence = "、".join(basis) or "量价信号有限"

    if (
        divergence == "TOP"
        or continuation == "DISTRIBUTION_RISK"
        or "放量滞涨" in tag
        or (high_location and ("高开低走" in opening or "冲高回落" in tag))
        or (high_location and price_change < 0 and expand)
    ):
        return CapitalIntent("偏派发", "negative", evidence)

    if (
        divergence == "BOTTOM"
        or (
            location in {"LOW", "MID"}
            and obv_change is not None and obv_change > 0
            and shrink
            and (relative_strength is None or relative_strength >= -2)
        )
    ):
        return CapitalIntent("偏承接", "positive", evidence)

    if (
        relative_strength is not None and relative_strength >= 2
        and below_ma20
        and (shrink or "缩量" in tag)
    ):
        return CapitalIntent("偏洗盘", "neutral", evidence)

    if (
        price_change > 0
        and (expand or "放量上涨" in tag)
        and not below_ma20
        and (obv_change is None or obv_change >= 0)
    ):
        return CapitalIntent("偏拉升", "positive", evidence)

    if (
        (obv_change is not None and obv_change < 0 and (below_ma20 or relative_strength is not None))
        or (relative_strength is not None and relative_strength <= -2 and below_ma20)
    ):
        return CapitalIntent("偏撤离", "negative", evidence)

    if below_ma20 and obv_change is not None and obv_change > 0 and (
        relative_strength is None or relative_strength > 0
    ):
        return CapitalIntent("偏承接", "positive", evidence)

    if below_ma20:
        return CapitalIntent("弱势整理", "negative", evidence)

    if obv_change is not None and obv_change > 0 and relative_strength is not None and relative_strength > 0:
        return CapitalIntent("偏承接", "positive", evidence)

    return CapitalIntent("方向不明", "neutral", evidence)


def format_intent(intent: Optional[CapitalIntent]) -> str:
    if intent is None:
        return "主力意图（近20日）：数据不足"
    return f"主力意图（近20日）：{intent.label}｜{intent.basis}"
