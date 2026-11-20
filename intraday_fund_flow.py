#!/usr/bin/env python3
"""盘中点火所需的资金流确认：当日累计 + 最近 5/15 分钟边际。

资金流来自平台按主动成交订单规模的估算，不代表真实机构账户。它只确认
量价异动质量，不独立产生买卖信号。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Dict, List, Optional, Tuple


DAY_SUPPORT_FLOW_PCT = 3.0
RECENT_SUPPORT_FLOW_PCT = 3.0

# A 股午休时段（11:30–13:00）及其时长：午休期间无成交样本，
# 午后首测的回看窗口会天然"跨过"这段空白，需要特殊处理。
LUNCH_BREAK_START = time(11, 30)
LUNCH_BREAK_END = time(13, 0)
LUNCH_BREAK_SECONDS = 90 * 60


@dataclass(frozen=True)
class FundFlowContext:
    day_main_net_yi: Optional[float]
    day_main_net_ratio_pct: Optional[float]
    recent5_main_net_yi: Optional[float]
    recent5_main_net_ratio_pct: Optional[float]
    recent15_main_net_yi: Optional[float]
    recent15_main_net_ratio_pct: Optional[float]


def assess_fund_flow(context: Optional[FundFlowContext]) -> str:
    if context is None:
        return "unavailable"
    values = (
        context.day_main_net_ratio_pct,
        context.recent5_main_net_ratio_pct,
        context.recent15_main_net_ratio_pct,
    )
    if any(value is None or not _finite(value) for value in values):
        return "unavailable"
    day_ratio, recent5_ratio, recent15_ratio = values
    day_positive = day_ratio >= DAY_SUPPORT_FLOW_PCT
    day_negative = day_ratio <= -DAY_SUPPORT_FLOW_PCT
    recent5_positive = recent5_ratio >= RECENT_SUPPORT_FLOW_PCT
    recent5_negative = recent5_ratio <= -RECENT_SUPPORT_FLOW_PCT
    recent15_positive = recent15_ratio > 0
    if recent15_positive and day_positive and recent5_positive:
        return "supportive"
    if recent15_positive and day_negative and recent5_positive:
        return "turning_strong"
    if recent5_negative and (day_positive or day_negative):
        return "divergent"
    return "mixed"


def format_fund_flow_summary(context: Optional[FundFlowContext]) -> str:
    tone = assess_fund_flow(context)
    if context is None or tone == "unavailable":
        return (
            "资金数据不足：缺少完整当日及近5/15分钟窗口，不据此升级强提醒。"
            "资金流按主动成交订单规模估算，不代表机构身份。"
        )
    day = _flow_text(context.day_main_net_yi, context.day_main_net_ratio_pct)
    recent5 = _flow_text(context.recent5_main_net_yi, context.recent5_main_net_ratio_pct)
    recent15 = _flow_text(context.recent15_main_net_yi, context.recent15_main_net_ratio_pct)
    labels = {
        "supportive": f"资金配合：当日主力{day}，近5分钟{recent5}，近15分钟{recent15}。",
        "turning_strong": (
            f"资金转强：当日主力{day}，但近5分钟{recent5}、近15分钟{recent15}。"
        ),
        "divergent": f"资金背离：当日主力{day}，近5分钟{recent5}，近15分钟{recent15}。",
        "mixed": f"资金方向混合：当日主力{day}，近5分钟{recent5}，近15分钟{recent15}。",
    }
    return labels[tone] + "资金流按主动成交订单规模估算，不代表机构身份。"


class FundFlowWindowTracker:
    """用累计资金流快照构建最近 5/15 分钟净流向与净占比。"""

    def __init__(
        self,
        short_window_seconds: float = 300.0,
        long_window_seconds: float = 900.0,
    ) -> None:
        self.short_window_seconds = float(short_window_seconds)
        self.long_window_seconds = float(long_window_seconds)
        self._states: Dict[str, Tuple[str, List[Tuple[datetime, float, Optional[float]]]]] = {}

    def observe(
        self,
        key: str,
        day: str,
        at: datetime,
        net_yi: float,
        net_ratio_pct: Optional[float],
        turnover_yi: Optional[float] = None,
    ) -> FundFlowContext:
        net = _finite_or_none(net_yi)
        ratio = _finite_or_none(net_ratio_pct)
        amount = _finite_or_none(turnover_yi)
        if amount is None and net is not None and ratio not in (None, 0.0):
            amount = net / (ratio / 100.0)
        if amount is not None and amount < 0:
            amount = None
        empty = FundFlowContext(None, None, None, None, None, None)
        if not key or not day or not isinstance(at, datetime) or net is None:
            return empty

        state = self._states.get(key)
        if state is None or state[0] != day:
            state = (day, [])
            self._states[key] = state
        samples = state[1]
        if samples and at <= samples[-1][0]:
            return self._context(samples, net, ratio, at)
        samples.append((at, net, amount))
        horizon = self.long_window_seconds + self.short_window_seconds
        # 会话感知裁剪：默认按墙钟时间回看 horizon 秒。若回看窗口跨过午休
        # （11:30–13:00），则把 cutoff 再往前扩 90 分钟补上午休时长——否则
        # 13:00 后的首次 observe 会把 11:29:5x 的午前末样本裁掉，导致
        # 基线查找落在午休空窗内、recent15/recent5 全部缺失。
        cutoff_at = _shift_seconds(at, -horizon)
        if _spans_lunch_break(cutoff_at, at):
            cutoff_at = _shift_seconds(cutoff_at, -LUNCH_BREAK_SECONDS)
        cutoff = cutoff_at.timestamp()
        samples[:] = [row for row in samples if row[0].timestamp() >= cutoff]
        return self._context(samples, net, ratio, at)

    def context(self, key: str, at: Optional[datetime] = None) -> FundFlowContext:
        state = self._states.get(key)
        if state is None or not state[1]:
            return FundFlowContext(None, None, None, None, None, None)
        samples = state[1]
        current_at = at or samples[-1][0]
        current = _value_at_or_before(samples, current_at)
        if current is None:
            return FundFlowContext(None, None, None, None, None, None)
        return self._context(samples, current[1], None, current_at)

    def _context(
        self,
        samples: List[Tuple[datetime, float, Optional[float]]],
        current_net: float,
        day_ratio: Optional[float],
        at: datetime,
    ) -> FundFlowContext:
        # 基线目标时刻若落在午休空窗内（如 13:05 回看 12:45），
        # _value_at_or_before 会自然回退到午前最后一个样本——前提是裁剪
        # 没把它丢掉，这正是上面会话感知 cutoff 的作用。
        short_base = _value_at_or_before(
            samples, _shift_seconds(at, -self.short_window_seconds)
        )
        long_base = _value_at_or_before(
            samples, _shift_seconds(at, -self.long_window_seconds)
        )
        current_amount = samples[-1][2] if samples else None
        recent5_net = None if short_base is None else current_net - short_base[1]
        recent15_net = None if long_base is None else current_net - long_base[1]
        recent5_amount = (
            None
            if short_base is None or current_amount is None or short_base[2] is None
            else current_amount - short_base[2]
        )
        recent15_amount = (
            None
            if long_base is None or current_amount is None or long_base[2] is None
            else current_amount - long_base[2]
        )
        return FundFlowContext(
            day_main_net_yi=current_net,
            day_main_net_ratio_pct=day_ratio,
            recent5_main_net_yi=recent5_net,
            recent5_main_net_ratio_pct=_ratio_pct(recent5_net, recent5_amount),
            recent15_main_net_yi=recent15_net,
            recent15_main_net_ratio_pct=_ratio_pct(recent15_net, recent15_amount),
        )


def _value_at_or_before(samples, at):
    result = None
    for row in samples:
        if row[0] <= at:
            result = row
        else:
            break
    return result


def _spans_lunch_break(start: datetime, end: datetime) -> bool:
    """判断 [start, end] 回看窗口是否跨过午休时段（11:30–13:00）。

    正常盘中场景只涉及当日；为稳妥起见逐日检查窗口与当日午休区间的
    重叠（闭开语义：窗口端点恰好压在午休边界上也视为跨越）。
    """
    if start >= end:
        return False
    day = start.date()
    while day <= end.date():
        lunch_start = datetime.combine(day, LUNCH_BREAK_START)
        lunch_end = datetime.combine(day, LUNCH_BREAK_END)
        if start < lunch_end and end > lunch_start:
            return True
        day += timedelta(days=1)
    return False


def _shift_seconds(at: datetime, seconds: float) -> datetime:
    return datetime.fromtimestamp(at.timestamp() + seconds)


def _ratio_pct(net: Optional[float], amount: Optional[float]) -> Optional[float]:
    if net is None or amount is None or amount <= 0:
        return None
    return net / amount * 100.0


def _flow_text(amount_yi: Optional[float], ratio_pct: Optional[float]) -> str:
    if amount_yi is None or ratio_pct is None:
        return "净流向暂缺"
    direction = "净流入 " if amount_yi > 0 else "净流出 " if amount_yi < 0 else "净流向为0 "
    return f"{direction}{abs(amount_yi):.2f}亿元（{ratio_pct:+.2f}%）"


def _finite_or_none(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if _finite(number) else None


def _finite(value) -> bool:
    return value == value and value not in (float("inf"), float("-inf"))
