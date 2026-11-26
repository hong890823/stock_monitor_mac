#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""支撑有效性判定：支撑价位是否「真实有效」。

口径（2026-11-26 用户确认）：近 20 根已完成日线内触及 ≥2 次且从未收破，
或锚点处于 S 态（M20 上行 + 现价站上 M20 + 近 20 日强于大盘）。
不满足时，补仓 / 接回 / 站回 / 回踩买点类操作提醒只留痕不推送。

- touch：bar.low <= support × (1 + 容差)（触及含等于）
- closed_below：bar.close < support × (1 - 容差)（收破严格小于，恰好收在线上不算）
- 容差默认 0.5%，与 intraday_tactics.BREAK_TOLERANCE 同口径
- 窗口 = 支撑推导用的同一批已完成日线（不含当日未完 K 线），由调用方保证
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Optional, Sequence

TOUCH_TOLERANCE_PCT = 0.5
BREAK_TOLERANCE_PCT = 0.5
MIN_TOUCHES = 2

VIA_ANCHOR_S = "anchor_s"
VIA_TOUCH_RULE = "touch_rule"
VIA_NONE = "none"


@dataclass(frozen=True)
class SupportValidity:
    valid: bool
    via: str  # anchor_s | touch_rule | none
    touches: int
    closed_below: bool
    reason: str

    def to_dict(self) -> dict:
        return {
            "valid": self.valid,
            "via": self.via,
            "touches": self.touches,
            "closed_below": self.closed_below,
            "reason": self.reason,
        }


def _number(value: Any) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _bar_value(bar: Any, key: str) -> Optional[float]:
    if isinstance(bar, dict):
        return _number(bar.get(key))
    return _number(getattr(bar, key, None))


def assess_support_validity(
    *,
    support: Any,
    bars: Sequence[Any],
    anchor_state: Any = None,
    window: int = 20,
    touch_tolerance_pct: float = TOUCH_TOLERANCE_PCT,
    break_tolerance_pct: float = BREAK_TOLERANCE_PCT,
) -> SupportValidity:
    """评估支撑有效性；任何数据缺失一律保守判无效（"数据不足"）。"""
    support_price = _number(support)
    if support_price is None or support_price <= 0:
        return SupportValidity(False, VIA_NONE, 0, False, "数据不足：缺少有效支撑价")

    # S 态锚点本身就是「真实有效」证据，不再要求触及次数。
    if str(anchor_state or "").upper() == "S":
        return SupportValidity(True, VIA_ANCHOR_S, 0, False, "S态上行锚点")

    rows = []
    for bar in list(bars or [])[-max(1, int(window)):]:
        low = _bar_value(bar, "low")
        close = _bar_value(bar, "close")
        if low is None or close is None or low <= 0 or close <= 0:
            continue
        rows.append((low, close))
    if len(rows) < 2:
        return SupportValidity(False, VIA_NONE, 0, False, "数据不足：可评估K线不足2根")

    touch_line = support_price * (1 + touch_tolerance_pct / 100)
    break_line = support_price * (1 - break_tolerance_pct / 100)
    # 边界含/不含用 ε 保护：low 恰好在触及线上要算触及，close 恰好在破位线上不算收破。
    touch_eps = 1e-9 * max(1.0, abs(touch_line))
    break_eps = 1e-9 * max(1.0, abs(break_line))
    touches = sum(1 for low, _ in rows if low <= touch_line + touch_eps)
    closed_below = any(close < break_line - break_eps for _, close in rows)

    if closed_below:
        return SupportValidity(False, VIA_NONE, touches, True, "曾收破支撑")
    if touches >= MIN_TOUCHES:
        return SupportValidity(
            True, VIA_TOUCH_RULE, touches, False,
            f"近{len(rows)}根K线触及{touches}次未收破",
        )
    return SupportValidity(False, VIA_NONE, touches, False, f"触及不足{MIN_TOUCHES}次")
