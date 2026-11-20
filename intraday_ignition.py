#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘中量价异动：短窗量能突增 + 有效突破整理平台上沿。

2026-10-22 华天科技 13:50–13:55 一根 5 分钟量能 ~4 倍于前 30 分钟均量、
价格突破 14.08 的整理平台上沿，约 5 分钟后封板。封板本身追不上，追得上
的是这根点火柱。回测（2022-07~2026-08）显示突破信号跑输无条件买入，
所以这里只提示盘面异动事实，不给买卖指令。

普通量价异动（15 秒行情快照驱动，不拉 K 线）：
- 短窗（默认 5 分钟）成交量 ≥ 3 × 基线窗（默认前 30 分钟）的同长均量；
- 且现价有效突破「爆量前整理平台」上沿 = 基线窗内的最高价；
- 突破幅度至少 0.3% 且不少于 3 个最小价位，5 分钟成交额不少于 200 万元；
- 现价不低于当日成交均价，避免只有成交股数脉冲却没有价格承接；
- 每只每天最多报 1 次（封板通常一天一段，重复点火不刷屏）。

满足更严格条件时升级为强提醒“盘中点火”：量比 ≥ 4、有效突破 ≥ 0.5%、
5 分钟成交额 ≥ 500 万元且现价创当日新高。强提醒第一时间弹窗，但仍只报
盘面事实，不给买卖指令。14:50 后标为尾盘异动；14:57 收盘集合竞价起停检。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from typing import List, Optional, Tuple

from intraday_fund_flow import (
    FundFlowContext,
    assess_fund_flow,
    format_fund_flow_summary,
)

SHORT_WINDOW_SEC = 300.0
BASELINE_WINDOW_SEC = 1800.0
VOLUME_BURST_RATIO = 3.0
MIN_BREAKOUT_PCT = 0.003
MIN_BREAKOUT_TICKS = 3.0
PRICE_TICK = 0.01
MIN_SHORT_TURNOVER = 2_000_000.0
STRONG_VOLUME_RATIO = 4.0
STRONG_BREAKOUT_PCT = 0.005
STRONG_SHORT_TURNOVER = 5_000_000.0
TAIL_START = time(14, 50)
CLOSING_AUCTION_START = time(14, 57)
MORNING_START = time(9, 30)
MORNING_END = time(11, 30)
AFTERNOON_START = time(13, 0)
AFTERNOON_END = time(15, 0)


@dataclass
class IgnitionSample:
    """一轮行情快照。cumulative_volume 为当日累计成交量（股）。"""
    code: str
    name: str
    price: float
    cumulative_volume: float
    timestamp: float
    cumulative_turnover: float = 0.0
    session_high: float = 0.0


@dataclass
class IgnitionAlert:
    code: str
    name: str
    price: float
    volume_ratio: float
    platform_top: float
    breakout_pct: float = 0.0
    short_turnover: float = 0.0
    level: str = "ignition"
    tail: bool = False
    fund_flow_tone: str = "unavailable"
    fund_flow_summary: str = (
        "资金数据不足：不据此升级强提醒；资金流按主动成交订单规模估算，不代表机构身份。"
    )


class _IgnitionState:
    __slots__ = (
        "samples",
        "fired",
        "last_timestamp",
        "last_cumulative_volume",
        "last_cumulative_turnover",
    )

    def __init__(self) -> None:
        self.samples: List[Tuple[float, float, float, float, float]] = []
        self.fired = False
        self.last_timestamp = float("-inf")
        self.last_cumulative_volume = float("-inf")
        self.last_cumulative_turnover = float("-inf")


class IgnitionTracker:
    """按代码滚动采样，量能/平台双条件都满足才报一次。"""

    def __init__(
        self,
        short_window: float = SHORT_WINDOW_SEC,
        baseline_window: float = BASELINE_WINDOW_SEC,
        volume_ratio: float = VOLUME_BURST_RATIO,
        min_breakout_pct: float = MIN_BREAKOUT_PCT,
        min_breakout_ticks: float = MIN_BREAKOUT_TICKS,
        min_short_turnover: float = MIN_SHORT_TURNOVER,
        strong_volume_ratio: float = STRONG_VOLUME_RATIO,
        strong_breakout_pct: float = STRONG_BREAKOUT_PCT,
        strong_min_short_turnover: float = STRONG_SHORT_TURNOVER,
    ) -> None:
        self.short_window = float(short_window)
        self.baseline_window = float(baseline_window)
        self.volume_ratio = float(volume_ratio)
        self.min_breakout_pct = float(min_breakout_pct)
        self.min_breakout_ticks = float(min_breakout_ticks)
        self.min_short_turnover = float(min_short_turnover)
        self.strong_volume_ratio = float(strong_volume_ratio)
        self.strong_breakout_pct = float(strong_breakout_pct)
        self.strong_min_short_turnover = float(strong_min_short_turnover)
        self._states: dict = {}
        self._day = None

    def update(
        self,
        sample: IgnitionSample,
        day: Optional[str] = None,
        fund_flow: Optional[FundFlowContext] = None,
    ) -> Optional[IgnitionAlert]:
        if day and day != self._day:
            self._states.clear()
            self._day = day
        elif self._day is None and day:
            self._day = day

        state = self._states.get(sample.code)
        if state is None:
            state = _IgnitionState()
            self._states[sample.code] = state

        now = float(sample.timestamp)
        price = float(sample.price)
        cum = float(sample.cumulative_volume)
        turnover = float(sample.cumulative_turnover)
        session_high = float(sample.session_high or price)
        if not all(map(_finite, (now, price, cum, turnover, session_high))):
            return None
        if price <= 0 or cum < 0 or turnover < 0 or session_high < price:
            return None

        if now <= state.last_timestamp:
            return None
        if cum < state.last_cumulative_volume or turnover < state.last_cumulative_turnover:
            return None

        state.samples.append((now, cum, price, turnover, session_high))
        state.last_timestamp = now
        state.last_cumulative_volume = cum
        state.last_cumulative_turnover = turnover
        horizon = self.short_window + self.baseline_window
        state.samples = [row for row in state.samples if row[0] > now - horizon - 60.0]

        if state.fired:
            return None

        # 基线窗要攒满才算得出均量；否则早盘脉冲全是假信号。
        oldest = state.samples[0][0]
        if oldest > now - horizon:
            return None

        cum_short = _value_at(state.samples, now - self.short_window, 1)
        cum_base = _value_at(state.samples, now - horizon, 1)
        turnover_short = _value_at(state.samples, now - self.short_window, 3)
        if cum_short is None or cum_base is None or turnover_short is None:
            return None
        short_vol = cum - cum_short
        base_vol = cum_short - cum_base
        short_turnover = turnover - turnover_short
        base_same_window = base_vol * (self.short_window / self.baseline_window)
        if base_same_window <= 0 or short_vol <= 0 or short_turnover < self.min_short_turnover:
            return None
        ratio = short_vol / base_same_window
        if ratio < self.volume_ratio:
            return None

        # 整理平台上沿 = 基线窗（短窗开始前的 30 分钟）内的最高价；
        # 早于基线窗的样本不参与，避免把更早的脉冲高点误当平台上沿。
        platform_top = max((
            row[2] for row in state.samples
            if now - horizon <= row[0] <= now - self.short_window
        ), default=None)
        if platform_top is None:
            return None
        breakout = price - platform_top
        required_breakout = max(
            platform_top * self.min_breakout_pct,
            PRICE_TICK * self.min_breakout_ticks,
        )
        if breakout < required_breakout:
            return None
        day_vwap = turnover / cum if cum > 0 and turnover > 0 else price
        if price < day_vwap:
            return None

        state.fired = True
        strong_breakout = max(
            platform_top * self.strong_breakout_pct,
            PRICE_TICK * self.min_breakout_ticks,
        )
        fund_flow_tone = assess_fund_flow(fund_flow)
        flow_confirmed = fund_flow_tone in {"supportive", "turning_strong"}
        is_strong = (
            ratio >= self.strong_volume_ratio
            and breakout >= strong_breakout
            and short_turnover >= self.strong_min_short_turnover
            and price >= session_high
            and flow_confirmed
        )
        return IgnitionAlert(
            code=sample.code,
            name=sample.name or sample.code,
            price=price,
            volume_ratio=ratio,
            platform_top=platform_top,
            breakout_pct=breakout / platform_top if platform_top else 0.0,
            short_turnover=short_turnover,
            level="ignition" if is_strong else "anomaly",
            tail=_is_tail_session_elapsed(now),
            fund_flow_tone=fund_flow_tone,
            fund_flow_summary=format_fund_flow_summary(fund_flow),
        )

    def export_state(self) -> dict:
        """持久化状态（重启恢复防重报，采样缓冲一并落盘）。

        缓冲不落盘的话重启后基线窗要重攒 30 分钟——等于又盲一段；
        恢复后过期采样由 update() 的时间窗裁剪自然丢弃。
        """
        return {
            "day": self._day,
            "states": {
                code: {
                    "fired": state.fired,
                    "samples": [list(row) for row in state.samples],
                }
                for code, state in self._states.items()
            },
        }

    def restore_state(self, data) -> None:
        """恢复 export_state 的输出；坏数据逐条忽略。"""
        if not isinstance(data, dict):
            return
        day = data.get("day")
        if isinstance(day, str) and day:
            self._day = day
        states = data.get("states")
        if not isinstance(states, dict):
            return
        for code, item in states.items():
            if not isinstance(item, dict):
                continue
            try:
                state = _IgnitionState()
                state.fired = bool(item.get("fired"))
                for row in item.get("samples") or []:
                    ts, cum, price = float(row[0]), float(row[1]), float(row[2])
                    if ts > 100_000:
                        continue
                    turnover = float(row[3]) if len(row) > 3 else 0.0
                    session_high = float(row[4]) if len(row) > 4 else price
                    state.samples.append((ts, cum, price, turnover, session_high))
                    state.last_timestamp = max(state.last_timestamp, ts)
                    state.last_cumulative_volume = max(state.last_cumulative_volume, cum)
                    state.last_cumulative_turnover = max(
                        state.last_cumulative_turnover, turnover,
                    )
            except (TypeError, ValueError, IndexError):
                continue
            self._states[str(code)] = state


def _finite(value) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return number == number and number not in (float("inf"), float("-inf"))


def _value_at(
    samples: List[Tuple[float, float, float, float, float]],
    cutoff: float,
    index: int,
) -> Optional[float]:
    """cutoff 时刻（含）之前的最新字段值；没有采样返回 None。"""
    result = None
    for row in samples:
        ts = row[0]
        if ts <= cutoff:
            result = row[index]
        else:
            break
    return result


def is_ignition_detection_time(at: datetime) -> bool:
    current = at.time()
    in_morning = MORNING_START <= current <= MORNING_END
    in_afternoon = AFTERNOON_START <= current < CLOSING_AUCTION_START
    return in_morning or in_afternoon


def session_elapsed_seconds(at: datetime) -> float:
    """把 A 股交易时间映射为连续秒数，午休不计入量能窗口。"""
    current = at.time()
    if current < MORNING_START:
        return 0.0
    if current <= MORNING_END:
        return _seconds_since(MORNING_START, current)
    if current < AFTERNOON_START:
        return _seconds_since(MORNING_START, MORNING_END)
    if current <= AFTERNOON_END:
        morning = _seconds_since(MORNING_START, MORNING_END)
        return morning + _seconds_since(AFTERNOON_START, current)
    return _seconds_since(MORNING_START, MORNING_END) + _seconds_since(
        AFTERNOON_START, AFTERNOON_END,
    )


def _is_tail_session_elapsed(elapsed: float) -> bool:
    morning = _seconds_since(MORNING_START, MORNING_END)
    tail_elapsed = morning + _seconds_since(AFTERNOON_START, TAIL_START)
    return elapsed >= tail_elapsed


def _seconds_since(start: time, current: time) -> float:
    start_seconds = start.hour * 3600 + start.minute * 60 + start.second
    current_seconds = current.hour * 3600 + current.minute * 60 + current.second
    return float(current_seconds - start_seconds)
