#!/usr/bin/env python3
# -*- coding: utf-8 -*-

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Mapping, Optional


MIN_CONFIRMATION_GAP_MINUTES = 15
MAX_CONFIRMATION_WINDOW_MINUTES = 45
# 日频复核（盘后 15:10 复核链路）按“每个复核交易日计一轮”处理；
# 相邻复核间隔超过该自然日天数（覆盖周末与常见小长假）视为窗口过期重新计时
MAX_CONFIRMATION_WINDOW_DAYS = 4
MAX_WEAK_DAYS = 3
MAX_OBSERVATION_DAYS = 10
# 文档《选股持续观察池》状态规则：日线候选要求“至少两个完整交易日”。
# 未满该天数时即使门槛全部通过也保持观察，不晋级
MIN_OBSERVATION_DAYS = 2


class CandidateStrategy(str, Enum):
    PRE_BREAKOUT = "PRE_BREAKOUT"
    LEADER = "LEADER"
    LIMIT_UP_CONTINUATION = "LIMIT_UP_CONTINUATION"


class CandidateState(str, Enum):
    OBSERVING = "OBSERVING"
    NEAR_ENTRY = "NEAR_ENTRY"
    BUY_CANDIDATE = "BUY_CANDIDATE"
    ELIMINATED = "ELIMINATED"


@dataclass(frozen=True)
class CandidateReviewInput:
    at: datetime
    ordinary_gates_passed: bool
    trend_weak: bool
    price_trend_valid: bool
    fresh_sample: bool
    sealed: bool
    limit_streak: int
    environment_blocked: bool
    # 结构风险由观察池的真实日线评估提供；它不会被历史确认覆盖。
    structure_risk: bool = False
    # 观察级风险或市场暂缓：限制晋级，但不清空已累计确认轮次。
    soft_structure_blocked: bool = False
    deferral_blocked: bool = False
    # 个股结构已进入可跟踪区间，但尚未满足完整买入门槛。
    near_entry_ready: bool = False
    # 市场/晋级环境门控只否决执行，不阻止个股结构晋级，也不消耗观察期限。
    market_gate_blocked: bool = False


@dataclass(frozen=True)
class CandidateTransition:
    record: dict
    state: CandidateState
    blockers: tuple[str, ...]
    changed: bool


def required_confirmation_rounds(limit_streak: Optional[int]) -> int:
    try:
        streak = int(limit_streak or 0)
    except (TypeError, ValueError):
        streak = 0
    return 3 if streak >= 3 else 2


def route_source(
    source: str,
    *,
    strong_candidate: bool = False,
    limit_candidate: bool = False,
) -> CandidateStrategy:
    if limit_candidate:
        return CandidateStrategy.LIMIT_UP_CONTINUATION
    normalized = str(source or "").strip().lower()
    if normalized == "limit":
        return CandidateStrategy.LEADER
    if strong_candidate or normalized in {"strong", "强势延续", "强势龙头"}:
        return CandidateStrategy.LEADER
    return CandidateStrategy.PRE_BREAKOUT


def _parse_timestamp(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _unique_dates(values: Any, new_date: Optional[str]) -> list[str]:
    result = []
    for value in values if isinstance(values, list) else []:
        text = str(value)[:10]
        if text and text not in result:
            result.append(text)
    if new_date and new_date not in result:
        result.append(new_date)
    return sorted(result)


def _set_gated_date(record: dict, date: str, gated: bool) -> None:
    """维护不参与观察期限计算的复核日。

    同一交易日可能先因数据缺失暂缓、收盘后再补齐数据；因此这里既支持
    加入也支持移除，不能简单按“曾经门控过”永久跳过。
    """
    dates = {
        str(value)[:10]
        for value in (record.get("gated_dates") or [])
        if str(value).strip()
    }
    if gated:
        dates.add(date)
    else:
        dates.discard(date)
    observed = {
        str(value)[:10]
        for value in (record.get("observation_dates") or [])
        if str(value).strip()
    }
    record["gated_dates"] = sorted(dates & observed)


def effective_observation_dates(record: Mapping[str, Any]) -> list[str]:
    """返回真正用于十日老化淘汰的交易日。

    弱市、数据缺失等全局门控日仍保留在 observation_dates 供审计，但不
    应把结构尚未失效的候选熬到 10 日淘汰。
    """
    gated = {
        str(value)[:10]
        for value in (record.get("gated_dates") or [])
        if str(value).strip()
    }
    return [
        str(value)[:10]
        for value in (record.get("observation_dates") or [])
        if str(value).strip() and str(value)[:10] not in gated
    ]


def _reset_confirmation(record: dict) -> None:
    record["confirmation_rounds"] = 0
    record["confirmation_started_at"] = None
    record["last_confirmation_at"] = None


def _highest_state(record: Mapping[str, Any]) -> CandidateState:
    """读取兼容旧缓存的历史最高状态，绝不把降档误当作从未确认。"""
    raw = record.get("highest_state") or record.get("state")
    try:
        return CandidateState(raw)
    except (TypeError, ValueError):
        return CandidateState.OBSERVING


def _preserve_highest_state(record: dict, at: datetime) -> None:
    current = CandidateState(record.get("state", CandidateState.OBSERVING.value))
    highest = _highest_state(record)
    if current == CandidateState.BUY_CANDIDATE and highest != CandidateState.BUY_CANDIDATE:
        record["highest_state"] = CandidateState.BUY_CANDIDATE.value
        record["highest_state_date"] = at.date().isoformat()
        record["highest_state_at"] = at.isoformat()
    elif record.get("highest_state") not in {item.value for item in CandidateState}:
        record["highest_state"] = highest.value


def _transition(record: dict, original: Mapping[str, Any], state: CandidateState,
                blockers: tuple[str, ...], at: datetime) -> CandidateTransition:
    _preserve_highest_state(record, at)
    return CandidateTransition(
        record=record,
        state=state,
        blockers=blockers,
        changed=record != dict(original),
    )


def advance_candidate(
    record: Mapping[str, Any],
    review: CandidateReviewInput,
) -> CandidateTransition:
    original = dict(record)
    updated = deepcopy(dict(record))
    if not isinstance(review.at, datetime) or not review.fresh_sample:
        return CandidateTransition(
            record=original,
            state=CandidateState(record.get("state", CandidateState.OBSERVING.value)),
            blockers=("样本缺失、失效或不是时间分离的新行情，不推进确认。",),
            changed=False,
        )

    current_state = CandidateState(record.get("state", CandidateState.OBSERVING.value))
    previously_confirmed = _highest_state(record) == CandidateState.BUY_CANDIDATE
    if current_state == CandidateState.ELIMINATED:
        return CandidateTransition(
            record=original,
            state=current_state,
            blockers=("候选已淘汰，重新入池前不推进状态。",),
            changed=False,
        )

    if review.sealed:
        # 封板期间不累计观察日期：封板/涨停池持续观察的天数不应计入
        # MAX_OBSERVATION_DAYS 上限，否则脱离涨停池后首次未封板复核即触发淘汰
        updated["state"] = CandidateState.OBSERVING.value
        updated["continuous_observation"] = True
        updated["limit_up_blocked"] = True
        updated["last_limit_seal_at"] = review.at.isoformat()
        _reset_confirmation(updated)
        return _transition(
            updated, original, CandidateState.OBSERVING, (), review.at,
        )

    observation_date = review.at.date().isoformat()
    updated["observation_dates"] = _unique_dates(
        updated.get("observation_dates"), observation_date
    )
    _set_gated_date(
        updated,
        observation_date,
        bool(review.market_gate_blocked or review.deferral_blocked),
    )

    updated["limit_up_blocked"] = False
    blockers = []
    if review.trend_weak:
        updated["weak_dates"] = _unique_dates(updated.get("weak_dates"), observation_date)
    else:
        # 「连续」语义：非弱复核日清零累计，否则弱一天、强一周、再弱两天
        # 也会被按“连续走弱”淘汰，理由文案失实
        updated["weak_dates"] = []

    if len(updated.get("weak_dates", [])) >= MAX_WEAK_DAYS:
        updated["state"] = CandidateState.ELIMINATED.value
        updated["eliminated_reason"] = (
            f"连续{MAX_WEAK_DAYS}个交易日走弱，淘汰观察"
        )
        _reset_confirmation(updated)
        return _transition(
            updated, original, CandidateState.ELIMINATED, (), review.at,
        )

    if len(effective_observation_dates(updated)) >= MAX_OBSERVATION_DAYS:
        updated["state"] = CandidateState.ELIMINATED.value
        updated["eliminated_reason"] = (
            f"有效观察{MAX_OBSERVATION_DAYS}个交易日仍未确认，淘汰观察"
        )
        _reset_confirmation(updated)
        return _transition(
            updated, original, CandidateState.ELIMINATED, (), review.at,
        )

    if review.structure_risk:
        updated["state"] = CandidateState.OBSERVING.value
        _reset_confirmation(updated)
        return _transition(
            updated,
            original,
            CandidateState.OBSERVING,
            ("结构风险未解除，转入风险观察。",),
            review.at,
        )

    if review.deferral_blocked or review.soft_structure_blocked:
        # 数据缺失或观察级个股风险没有确认破位：最多降到待确认，不把前几日
        # 的确认全部清零，避免数据补齐或风险解除后又从头等两个交易日。
        updated["state"] = (
            CandidateState.NEAR_ENTRY.value
            if (
                review.near_entry_ready
                or current_state in {CandidateState.NEAR_ENTRY, CandidateState.BUY_CANDIDATE}
            )
            else CandidateState.OBSERVING.value
        )
        updated.pop("entry_confirmed_at", None)
        if review.deferral_blocked:
            blockers.append("数据门控暂缓，保留确认轮次，补齐后继续复核。")
        else:
            blockers.append("观察级风险未解除，暂缓晋级并保留确认轮次。")
        return _transition(
            updated, original, CandidateState(updated["state"]), tuple(blockers), review.at,
        )

    if review.environment_blocked or review.market_gate_blocked:
        # 市场弱只否决执行，不抹掉个股结构晋级进度；真正能否下单仍由
        # 盘中同日大盘、结构和承接条件独立确认。
        blockers.append("市场环境暂缓执行；个股结构确认继续累计。")

    if not review.ordinary_gates_passed or not review.price_trend_valid or review.trend_weak:
        if not review.ordinary_gates_passed:
            blockers.append("普通买入门槛尚未全部通过。")
        if not review.price_trend_valid:
            blockers.append("价格趋势条件未确认。")
        if review.structure_risk or review.trend_weak:
            updated["state"] = CandidateState.OBSERVING.value
        elif review.near_entry_ready or previously_confirmed:
            updated["state"] = CandidateState.NEAR_ENTRY.value
            if review.near_entry_ready and not review.ordinary_gates_passed:
                blockers.append("结构已进入待买区间，等待完整入场条件。")
        else:
            updated["state"] = CandidateState.OBSERVING.value
        _reset_confirmation(updated)
        return _transition(
            updated, original, CandidateState(updated["state"]), tuple(blockers), review.at,
        )

    required_rounds = required_confirmation_rounds(review.limit_streak)
    started_at = _parse_timestamp(updated.get("confirmation_started_at"))
    last_confirmation_at = _parse_timestamp(updated.get("last_confirmation_at"))
    try:
        rounds = int(updated.get("confirmation_rounds") or 0)
    except (TypeError, ValueError):
        rounds = 0

    if rounds <= 0 or started_at is None or last_confirmation_at is None:
        updated["confirmation_rounds"] = 1
        updated["confirmation_started_at"] = review.at.isoformat()
        updated["last_confirmation_at"] = review.at.isoformat()
    elif review.at.date() != last_confirmation_at.date():
        # 日频复核节奏（review.at 固定为复核日 15:00）：相邻复核日间隔必然
        # 远超 45 分钟窗口，此时按“每个新的复核交易日计一轮”，否则
        # rounds 每天被重置为 1，BUY_CANDIDATE 永远不可达
        day_gap = (review.at.date() - last_confirmation_at.date()).days
        if day_gap <= MAX_CONFIRMATION_WINDOW_DAYS:
            updated["confirmation_rounds"] = rounds + 1
            updated["last_confirmation_at"] = review.at.isoformat()
        else:
            updated["confirmation_rounds"] = 1
            updated["confirmation_started_at"] = review.at.isoformat()
            updated["last_confirmation_at"] = review.at.isoformat()
            blockers.append(
                f"距上一轮确认超过{MAX_CONFIRMATION_WINDOW_DAYS}天，按新样本重新计时。"
            )
    else:
        elapsed_minutes = (review.at - started_at).total_seconds() / 60
        gap_minutes = (review.at - last_confirmation_at).total_seconds() / 60
        if elapsed_minutes > MAX_CONFIRMATION_WINDOW_MINUTES:
            updated["confirmation_rounds"] = 1
            updated["confirmation_started_at"] = review.at.isoformat()
            updated["last_confirmation_at"] = review.at.isoformat()
            blockers.append(
                f"确认窗口超过{MAX_CONFIRMATION_WINDOW_MINUTES}分钟，按新样本重新计时。"
            )
        elif gap_minutes < MIN_CONFIRMATION_GAP_MINUTES:
            blockers.append(
                f"新样本距上一轮不足{MIN_CONFIRMATION_GAP_MINUTES}分钟，不计确认轮次。"
            )
        else:
            updated["confirmation_rounds"] = rounds + 1
            updated["last_confirmation_at"] = review.at.isoformat()

    # 完整交易日门槛看真实复核天数；全局门控日仍能验证结构是否连续稳定。
    # 只有“十日仍未确认”的老化淘汰排除门控日，避免弱市把整池熬到过期。
    min_observation_days_met = (
        len(updated.get("observation_dates", [])) >= MIN_OBSERVATION_DAYS
    )
    if not min_observation_days_met:
        updated["state"] = CandidateState.OBSERVING.value
        blockers.append(
            f"未满{MIN_OBSERVATION_DAYS}个完整交易日，暂不晋级日线候选。"
        )
    elif updated["confirmation_rounds"] >= required_rounds:
        updated["state"] = CandidateState.BUY_CANDIDATE.value
    else:
        updated["state"] = CandidateState.NEAR_ENTRY.value

    if updated["state"] != CandidateState.BUY_CANDIDATE.value:
        updated.pop("entry_confirmed_at", None)
    else:
        updated["entry_confirmed_at"] = review.at.isoformat()

    return _transition(
        updated,
        original,
        CandidateState(updated["state"]),
        tuple(blockers),
        review.at,
    )
