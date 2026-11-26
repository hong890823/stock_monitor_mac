#!/usr/bin/env python3
"""盘中确定性动作与A股T+1交易资格。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum

from intraday_bars import TimeframeEvidence
from t_round_trip import approved_t_estimate
from trend_assessment import action_blockers


LOT = 100


class DecisionAction(Enum):
    WAIT = "等待确认"
    BUY_SMALL = "小仓买入"
    RISK_EXIT = "风险离场"
    RISK_REDUCE = "分批减仓"
    NORMAL_EXIT = "分批卖出"
    T_SELL = "做T减仓"
    HOLD = "持有观察"
    NEXT_DAY_REVIEW = "下一交易日处置"


@dataclass(frozen=True)
class PositionEligibility:
    total_quantity: int = 0
    sellable_quantity: int = 0
    today_locked_quantity: int = 0
    buy_capacity_quantity: int = 0
    ledger_consistent: bool = True
    rolling_quantity: int = 0


@dataclass(frozen=True)
class TradeDecision:
    action: DecisionAction
    message: str
    max_sell_quantity: int = 0
    max_buy_quantity: int = 0
    invalidation_price: float = 0.0
    t_round_trip: object = None


def _wait(message: str) -> TradeDecision:
    return TradeDecision(action=DecisionAction.WAIT, message=message)


def _next_day_review(eligibility: PositionEligibility, reason: str) -> TradeDecision:
    locked = max(0, int(eligibility.today_locked_quantity))
    lock_text = f"今日新增{locked}股" if locked else "今日无可卖仓位"
    return TradeDecision(
        action=DecisionAction.NEXT_DAY_REVIEW,
        message=f"{reason}；{lock_text}受A股T+1限制，下一交易日优先复核处置。",
    )


def _value(source, key, default=None):
    if isinstance(source, Mapping):
        return source.get(key, default)
    return getattr(source, key, default)


def ordinary_sell_quantity(eligibility):
    total = max(0, int(eligibility.total_quantity))
    sellable = min(total, max(0, int(eligibility.sellable_quantity)))
    rolling = max(0, int(eligibility.rolling_quantity))
    return min(sellable // 3, rolling) // LOT * LOT


def evaluate_trade_action(
    intent: str,
    evidence: TimeframeEvidence,
    eligibility: PositionEligibility,
    invalidation_price: float,
    permissions=None,
    trend=None,
    high_position=None,
    volume_context=None,
    t_round_trip=None,
) -> TradeDecision:
    intent = str(intent or "").lower().strip()
    sellable = max(0, int(eligibility.sellable_quantity))
    invalidation = float(invalidation_price or 0.0)
    if not eligibility.ledger_consistent:
        return _wait("持仓账本数量不一致，暂不生成可卖股数；核对券商持仓后再执行。")
    if intent in {"buy", "add", "reentry", "t_buy", "t_sell", "do_t"} and permissions is not None:
        allowed = {
            "buy": _value(permissions, "allow_normal_buy", False),
            "add": _value(permissions, "allow_add", False),
            "reentry": _value(permissions, "allow_reentry", False),
            "t_buy": _value(permissions, "allow_reentry", False),
            "t_sell": _value(permissions, "allow_t", False),
            "do_t": _value(permissions, "allow_t", False),
        }.get(intent, False)
        if not allowed:
            blockers = "；".join(action_blockers(permissions, intent))
            return _wait((blockers or "趋势或高位结构不允许该动作") + "，仅观察，不执行。")

    if intent in {"buy", "add", "reentry", "t_buy"}:
        if intent in {"reentry", "t_buy"}:
            return _wait("缺少真实成交价格、费用与未接回配对数量，仅观察，不自动接回。")
        if invalidation <= 0:
            return _wait("缺少明确失效价，仅观察，不执行买入。")
        if (
            not evidence.complete
            or evidence.m15_confirmations < 2
            or not evidence.m30_aligned
            or not evidence.clearance_confirmed
        ):
            return _wait("15/30分钟站稳距离不足，仅观察，不执行买入。")
        if evidence.last_bar_rejected:
            return _wait("15分钟K线出现明显上影拒绝，仅观察，不执行买入。")
        if evidence.divergence_state in {"BREAKDOWN_RISK", "BREAKDOWN_CONFIRMED"}:
            return _wait("盘中结构已进入破位风险，否决正常分歧买入，仅观察。")
        if bool(_value(volume_context, "blowoff_risk", False)):
            return _wait("上涨放量但出现冲高回落迹象，量价证据冲突，仅观察，不执行买入。")
        market_change = _value(volume_context, "market_change_pct", None)
        try:
            market_is_falling = market_change is not None and float(market_change) < 0
        except (TypeError, ValueError):
            market_is_falling = True
        if (
            market_is_falling
            and _value(volume_context, "market_bottom_confirmed", False) is not True
        ):
            return _wait("大盘仍处下跌过程中，下跌动能减弱且两市成交额放大条件未同时确认，仅观察，不抄底买入。")
        if intent in {"reentry", "t_buy"}:
            if not evidence.pullback_stabilized:
                return _wait("回踩后15分钟尚未止跌抬高，仅观察，不接回。")
            if _value(volume_context, "pullback_volume_confirmed", None) is not True:
                return _wait("回踩缩量或反弹量能未同时确认，仅观察，不接回。")
            if (
                _value(volume_context, "market_reentry_confirmed", None) is not True
                and _value(volume_context, "market_bottom_confirmed", False) is not True
            ):
                return _wait("大盘方向或量能未确认，仅观察，不接回。")
            if _value(volume_context, "sector_reentry_confirmed", None) is not True:
                return _wait("所属板块未确认企稳，仅观察，不接回。")
        elif (
            _value(volume_context, "stock_volume_confirming", None) is not True
            or _value(volume_context, "market_expanding", None) is not True
        ):
            return _wait("个股或两市量能证据不足，仅观察，不执行买入。")
        buy_quantity = (int(eligibility.buy_capacity_quantity) // LOT) * LOT
        if buy_quantity < LOT:
            return _wait("仓位边界不允许至少一手，仅观察，不执行买入。")
        return TradeDecision(
            action=DecisionAction.BUY_SMALL,
            message=(
                (
                    "盘中正常分歧已确认；"
                    if evidence.divergence_state == "NORMAL_DIVERGENCE"
                    else ""
                )
                + f"15/30分钟条件已确认，可小仓买入约{buy_quantity}股；"
                + f"失效价{invalidation:.2f}，重新跌破则停止执行；"
                + "今日新增仓位受A股T+1限制，当日不可卖出。"
            ),
            max_buy_quantity=buy_quantity,
            invalidation_price=invalidation,
        )

    if intent in {"risk_exit", "stop", "break_support"}:
        if not evidence.risk_complete or not evidence.risk_confirmed:
            return _wait("风险条件尚未由已完成15分钟K线确认，继续观察。")
        if evidence.risk_confirmations < 2:
            return _wait("首次破位仅作风险观察，等待连续两根15分钟K线确认。")
        if evidence.risk_level == "NORMAL" and evidence.risk_confirmations < 3:
            return _wait("历史风险级别一般，等待第三根15分钟K线确认后再分批减仓。")
        if sellable <= 0:
            return _next_day_review(eligibility, "15分钟风险条件已确认")
        absorption = bool(_value(volume_context, "absorption_confirmed", False))
        if absorption and evidence.risk_level != "CRITICAL":
            return TradeDecision(
                action=DecisionAction.RISK_REDUCE,
                message=(
                    "放量下杀后出现承接迹象，首批仅减100股，继续观察是否收复支撑；"
                    "今日新增仓位受A股T+1限制，不纳入本次卖出。"
                ),
                max_sell_quantity=LOT,
            )
        if evidence.risk_level == "CRITICAL" and evidence.risk_confirmations >= 3:
            return TradeDecision(
                action=DecisionAction.RISK_EXIT,
                message=(
                    f"连续3根15分钟K线确认且历史结构失效，使用今日可卖{sellable}股分批离场；"
                    "今日新增仓位受A股T+1限制，不纳入本次卖出。"
                ),
                max_sell_quantity=sellable,
            )
        reduce_quantity = max(LOT, ((sellable // 3) // LOT) * LOT)
        reduce_quantity = min(sellable, reduce_quantity)
        return TradeDecision(
            action=DecisionAction.RISK_REDUCE,
            message=(
                f"连续15分钟风险已确认，首批最多减{reduce_quantity}股；"
                "今日新增仓位受A股T+1限制，不纳入本次卖出。"
            ),
            max_sell_quantity=reduce_quantity,
        )

    if intent in {"normal_exit", "exit", "resistance"}:
        if not evidence.complete or evidence.m15_confirmations < 1 or not evidence.m30_aligned:
            return _wait("15/30分钟卖点尚未共同确认，仅观察，不执行卖出。")
        if sellable <= 0:
            return _next_day_review(eligibility, "普通卖点已确认")
        sellable = ordinary_sell_quantity(eligibility)
        if sellable < LOT:
            return _wait("可卖滚动仓不足一手或分仓未配置，仅观察，不动底仓凑整。")
        return TradeDecision(
            action=DecisionAction.NORMAL_EXIT,
            message=(
                f"15/30分钟卖点已确认，可使用原有可卖{sellable}股分批卖出；"
                "今日新增仓位受A股T+1限制，不纳入本次卖出。"
            ),
            max_sell_quantity=sellable,
        )

    if intent in {"t_sell", "do_t"}:
        if not evidence.complete or evidence.m15_confirmations < 1 or not evidence.m30_aligned:
            return _wait("15/30分钟做T条件尚未共同确认，仅观察，不做T。")
        if sellable <= 0:
            return _next_day_review(eligibility, "普通做T条件已确认")
        planned = ordinary_sell_quantity(eligibility)
        if planned <= 0:
            return _wait(
                "分仓未配置或可卖滚动仓按策略取整后不足一手，仅观察，不执行做T；"
                "今日新增仓位受A股T+1限制，不纳入本次做T。"
            )
        max_sell = min(sellable, planned)
        if not approved_t_estimate(t_round_trip, max_sell):
            reason = _value(t_round_trip, "reason", "缺少可验证的回踩接回价差")
            return _wait(f"预期做T净收益未覆盖双边费用和滑点：{reason}，仅观察，不做T。")
        net_pnl = float(_value(t_round_trip, "expected_net_pnl", 0.0) or 0.0)
        edge_pct = float(_value(t_round_trip, "expected_net_edge_pct", 0.0) or 0.0) * 100
        return TradeDecision(
            action=DecisionAction.T_SELL,
            message=(
                f"15/30分钟条件已确认，回踩接回的预期净收益约{net_pnl:+.2f}元（{edge_pct:+.2f}%），"
                f"已覆盖双边费用和滑点；可用原有可卖滚动仓做T，最多减{max_sell}股；"
                "保留配置底仓，不保证实际盈利，未成交不生成接回额度。"
            ),
            max_sell_quantity=max_sell,
            invalidation_price=invalidation,
            t_round_trip=t_round_trip,
        )

    return TradeDecision(
        action=DecisionAction.HOLD,
        message="当前维持持有观察，不新增确定性买卖动作。",
    )
