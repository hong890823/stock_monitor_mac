#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""推送/仅记录投递分类：决定一条提醒是系统推送还是只留痕。

口径（2026-11-26 用户确认）：
- 处置指令级（跌破支撑减仓/清仓、离场窗口、高位清仓、T+1次日处置、
  复核通过的冲高做T、支撑有效的补仓/接回/站回/回踩买点、买点确认、炸板、
  点火观察/确认）→ 推送；
- 评估/观察级（高开低走评估、趋势转弱、破位待确认、TRADE_WAIT、暂缓做T、
  放量突破、封板/回封、龙头事件、大盘转弱观察、资金观察、首板观察、
  组合观察状态、点火结果、支撑未验证的操作候选）→ 仅记录
  （alert_history 中 delivery_status="record_only"，在选股「今日信号」回看）。

分类器是附加门：只决定投递方式，不放松任何执行守卫。
未知/缺 kind 默认推送（fail-open），测试通知（record_history=False）不走本分类器。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

PUSH = "push"
RECORD_ONLY = "record_only"

# 处置指令级盘中信号（IntradaySignalType 值）
DISPOSAL_SIGNAL_TYPES = {"跌破支撑", "离场风险", "反弹至压力", "T+1次日处置", "冲高做T"}
# 支撑操作类信号：推送需支撑「真实有效」（support_validity.assess_support_validity）
SUPPORT_OP_SIGNAL_TYPES = {"站回支撑", "回踩接回", "回踩支撑"}
# 观察类盘中信号：一律仅记录
OBSERVATION_SIGNAL_TYPES = {
    "强势延续观察", "龙头封板暂缓", "高成交额谨慎观察",
    "趋势转弱观察", "交易条件观察", "高开低走", "放量突破",
}
# 选股「今日信号」成员：被降级但有操作价值的信号（按 kind + signal_type 判定）
# OBSERVATION_ENTRY（观察池买点确认，2026-11-30）：用户抱怨的"盘中可买"正是
# 买点确认事件，纳入今日信号以便承载尾盘复核标注。
TODAY_SIGNAL_KINDS = {"FIRST_BOARD_RECLAIM_OBSERVATION", "IGNITION", "IGNITION_OUTCOME", "OBSERVATION_ENTRY"}
TODAY_SIGNAL_SIGNAL_TYPES = {"放量突破", "回踩支撑"}

# 允许盘后推送的 kind（2026-11-30）：尾盘失效复核在 15:10 后触发，需绕过
# _notify / _deliver_notification 的 _is_market_open 双门。仅限收盘复核类，
# 不改变 _notify 的 allow_after_hours 参数语义（仍为测试通知专用）。
AFTER_HOURS_PUSH_KINDS = {"OBSERVATION_ENTRY_REVIEW"}

ACTIONABLE_GUARD_LEVELS = {"actionable", "next_day"}


@dataclass(frozen=True)
class PushDecision:
    delivery: str  # PUSH | RECORD_ONLY
    reason: str

    @property
    def is_push(self) -> bool:
        return self.delivery == PUSH


def _advice_confirmed(advice: Any) -> bool:
    if isinstance(advice, Mapping):
        return bool(advice.get("confirmed"))
    return bool(getattr(advice, "confirmed", False))


def classify_alert(
    *,
    kind: Any = None,
    signal_type: Any = None,
    guard_level: Any = None,
    advice: Any = None,
    support_valid: Any = None,
    portfolio_state: Any = None,
    suppress_push: bool = False,
    seal_kind: Any = None,
    leader_kind: Any = None,
    alert_type: Any = None,
    alert_level: Any = None,
    phase: Any = None,
) -> PushDecision:
    """按分类表判定投递方式；首个匹配行生效。"""
    kind = str(kind or "").strip()
    signal_type = str(signal_type or "").strip()
    guard = str(guard_level or "").strip().lower()
    confirmed = _advice_confirmed(advice)

    if kind == "OBSERVATION_ENTRY":
        return PushDecision(PUSH, "买点确认保留推送")
    if kind == "OBSERVATION_ENTRY_REVIEW":
        return PushDecision(PUSH, "买点失效复核保留推送")
    if kind == "SEAL_EVENT":
        seal = str(seal_kind or "").strip()
        if seal == "炸板":
            return PushDecision(PUSH, "炸板保留推送")
        if seal in {"封板", "回封"}:
            return PushDecision(RECORD_ONLY, "封板/回封事实只留痕")
        return PushDecision(PUSH, "未知封板事件默认推送")
    if kind == "LEADER_EVENT":
        return PushDecision(RECORD_ONLY, "龙头事件只留痕")
    if kind == "MARKET_ALERT":
        if str(alert_type or "").strip() == "gap_fade":
            return PushDecision(RECORD_ONLY, "大盘高开低走属评估类只留痕")
        if str(alert_level or "").strip().lower() in {"danger", "crash"}:
            return PushDecision(PUSH, "大盘重度风险保留推送")
        return PushDecision(RECORD_ONLY, "大盘观察类只留痕")
    if kind == "DIP_REBOUND":
        return PushDecision(RECORD_ONLY, "下探回升观察只留痕")
    if kind == "IGNITION_OUTCOME" or (kind == "IGNITION" and str(phase or "").strip() == "outcome"):
        return PushDecision(RECORD_ONLY, "点火结果只留痕")
    if kind == "IGNITION":
        return PushDecision(PUSH, "点火观察/确认保留推送")
    if kind == "FLOW_ADVICE_OBSERVATION":
        return PushDecision(RECORD_ONLY, "资金观察只留痕")
    if kind == "FIRST_BOARD_RECLAIM_OBSERVATION":
        return PushDecision(RECORD_ONLY, "首板观察改走今日信号")
    if kind == "PORTFOLIO_INTRADAY_FORWARD":
        return PushDecision(RECORD_ONLY, "盘中信号由盘中管线统一推送")
    if kind == "PORTFOLIO_STATE":
        state = str(portfolio_state or "").strip().upper()
        if state == "WATCH":
            return PushDecision(RECORD_ONLY, "组合观察状态只留痕")
        if state in {"EXIT", "REDUCE"}:
            if suppress_push:
                return PushDecision(RECORD_ONLY, "当日已有同类处置推送")
            return PushDecision(PUSH, "组合处置状态保留推送")
        return PushDecision(PUSH, "未知组合状态默认推送")
    if kind == "HOLDING_ADD_WAIT":
        return PushDecision(RECORD_ONLY, "补仓暂缓只留痕")
    if kind == "HOLDING_ADD":
        if confirmed and support_valid is True:
            return PushDecision(PUSH, "补仓确认且支撑有效")
        return PushDecision(RECORD_ONLY, "补仓未确认或支撑未验证")
    if kind == "ETF_SUPPORT_OBSERVATION":
        return PushDecision(PUSH, "ETF承接观察维持推送")
    if kind == "INTRADAY_SIGNAL":
        return _classify_intraday(signal_type, guard, confirmed, support_valid)
    return PushDecision(PUSH, "未知提醒类型默认推送")


def _classify_intraday(
    signal_type: str, guard: str, confirmed: bool, support_valid: Any,
) -> PushDecision:
    if signal_type == "T+1次日处置":
        return PushDecision(PUSH, "T+1次日处置指令")
    if signal_type in {"跌破支撑", "离场风险"}:
        if guard in ACTIONABLE_GUARD_LEVELS or (not guard and confirmed):
            return PushDecision(PUSH, "风险处置指令")
        return PushDecision(RECORD_ONLY, "风险观察级只留痕")
    if signal_type in {"反弹至压力", "冲高做T"}:
        if guard == "actionable" or (not guard and confirmed):
            return PushDecision(PUSH, "处置/操作指令级")
        return PushDecision(RECORD_ONLY, "候选观察级只留痕")
    if signal_type in SUPPORT_OP_SIGNAL_TYPES:
        if guard == "actionable" and support_valid is True:
            return PushDecision(PUSH, "支撑有效且可执行")
        return PushDecision(RECORD_ONLY, "支撑未验证或观察级只留痕")
    if signal_type in OBSERVATION_SIGNAL_TYPES:
        return PushDecision(RECORD_ONLY, "观察类信号只留痕")
    return PushDecision(PUSH, "未知盘中信号默认推送")
