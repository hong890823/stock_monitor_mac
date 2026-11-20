"""做T双边费用、滑点与预期净收益的保守估算。"""

from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True)
class TRoundTripEstimate:
    shares: int
    sell_fill_price: float
    rebuy_fill_price: float
    sell_fee: float
    buy_fee: float
    expected_net_pnl: float
    expected_net_edge_pct: float
    break_even_rebuy_price: float
    confirmed: bool
    reason: str = ""


# 保守默认费率：佣金0.025%（单边最低5元）、卖出印花税0.05%、沪市过户费0.001%、
# 双向滑点0.1%。这是提醒估算，不代替券商实际结算单。
COMMISSION_RATE = 0.00025
MIN_COMMISSION = 5.0
SELL_STAMP_DUTY_RATE = 0.0005
SH_TRANSFER_RATE = 0.00001
SLIPPAGE_RATE = 0.001
MIN_NET_EDGE_PCT = 0.0015
MIN_NET_PNL = 20.0


def _fee(notional, side, code):
    commission = max(MIN_COMMISSION, notional * COMMISSION_RATE)
    transfer = notional * SH_TRANSFER_RATE if str(code or "").lower().startswith("sh") else 0.0
    stamp_duty = notional * SELL_STAMP_DUTY_RATE if side == "sell" else 0.0
    return commission + transfer + stamp_duty


def estimate_t_round_trip(code, sell_price, rebuy_anchor, shares):
    """估算卖出后在回踩锚点接回的净收益，费用和滑点均已计入。"""
    try:
        sell_price = float(sell_price)
        rebuy_anchor = float(rebuy_anchor)
        shares = int(shares)
    except (TypeError, ValueError, OverflowError):
        return TRoundTripEstimate(0, 0, 0, 0, 0, 0, 0, 0, False, "价格或数量无效")
    if not all(math.isfinite(value) and value > 0 for value in (sell_price, rebuy_anchor)):
        return TRoundTripEstimate(0, 0, 0, 0, 0, 0, 0, 0, False, "缺少有效回踩接回锚点")
    if shares < 100 or shares % 100:
        return TRoundTripEstimate(shares, 0, 0, 0, 0, 0, 0, 0, False, "可做T数量不足一手")
    if rebuy_anchor >= sell_price:
        return TRoundTripEstimate(shares, 0, 0, 0, 0, 0, 0, 0, False, "回踩锚点不低于卖出价")

    sell_fill = sell_price * (1 - SLIPPAGE_RATE)
    rebuy_fill = rebuy_anchor * (1 + SLIPPAGE_RATE)
    sell_fee = _fee(sell_fill * shares, "sell", code)
    buy_fee = _fee(rebuy_fill * shares, "buy", code)
    expected = (sell_fill - rebuy_fill) * shares - sell_fee - buy_fee
    edge_pct = expected / (sell_fill * shares) if sell_fill > 0 else 0.0
    # 令 (sell_fill - rebuy)×shares - sell_fee - buy_fee(rebuy) = 0，
    # buy_fee 在最低佣金与比例佣金间分段；用保守二分求解避免低价小单误判。
    low, high = 0.0, sell_fill
    for _ in range(40):
        middle = (low + high) / 2
        pnl = (sell_fill - middle) * shares - sell_fee - _fee(middle * shares, "buy", code)
        if pnl >= 0:
            low = middle
        else:
            high = middle
    break_even = low
    confirmed = math.isfinite(expected) and math.isfinite(edge_pct) and expected > 0 and expected >= MIN_NET_PNL and edge_pct >= MIN_NET_EDGE_PCT
    reason = "" if confirmed else "预期价差不足以覆盖双边费用和滑点后的最低净收益"
    return TRoundTripEstimate(
        shares, sell_fill, rebuy_fill, sell_fee, buy_fee, expected,
        edge_pct, break_even, confirmed, reason,
    )


def approved_t_estimate(estimate, shares):
    return (isinstance(estimate, TRoundTripEstimate)
            and shares >= 100 and shares % 100 == 0 and estimate.shares == shares
            and estimate.confirmed and math.isfinite(estimate.expected_net_pnl)
            and estimate.expected_net_pnl > 0 and estimate.expected_net_pnl >= MIN_NET_PNL
            and math.isfinite(estimate.expected_net_edge_pct)
            and estimate.expected_net_edge_pct >= MIN_NET_EDGE_PCT)
