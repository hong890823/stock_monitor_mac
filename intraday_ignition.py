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

分级双段（2026-11-26）：点火瞬间只出「点火观察」并附四维诱多风险评级
（环境/位置/脉冲/资金，见 assess_ignition_quality），不再即时弹窗；
随后进入确认窗（CONFIRM_WINDOW_SEC）——现价守住平台上沿且量能延续则
出「点火确认」（此刻才弹窗），跌回平台下沿或量能衰竭则出结果行
（IgnitionOutcome）不再打扰。结果回写选股「今日信号」形成反馈闭环。
14:50 后标为尾盘异动；14:57 收盘集合竞价起停检。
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

# ── 分级双段：确认窗与四维诱多评级 ──────────────────────────────────────────
CONFIRM_WINDOW_SEC = 150.0        # 点火确认窗（2.5 分钟；华天科技点火到封板约 5 分钟）
CONFIRM_VOLUME_RATIO = 1.5        # 确认窗量能延续门槛（基线同长均量的倍数）
QUALITY_RATING_GOOD = "点火质量高"
QUALITY_RATING_CAUTION = "谨慎"
QUALITY_RATING_TRAP = "疑似诱多"
FUND_FLOW_RISK_TONES = {"divergent", "mixed"}
POSITION_PRESSURE_PCT = 1.0       # 现价距压力位该比例以内算「贴压力冲高」
POSITION_EXTENSION_5D_PCT = 15.0  # 近 5 日涨幅达到该比例算「加速末端」
PULSE_CONCENTRATION = 0.5         # 单样本占短窗爆量比例超过该值算「单笔脉冲」
PULSE_FADE_PCT = 0.5              # 现价较高点回落超过该百分比算「脉冲后衰竭」


@dataclass(frozen=True)
class IgnitionQuality:
    """四维诱多风险评级：命中维度数 0-1 质量高、2 谨慎、≥3 疑似诱多。

    缺数据的维度记中性（不计风险），不误判诱多。
    """
    rating: str
    risk_count: int
    reasons: Tuple[str, ...]


@dataclass(frozen=True)
class IgnitionOutcome:
    """确认窗结果：confirmed=守住平台且量能延续；faded=跌回平台或量能衰竭。"""
    code: str
    name: str
    result: str
    reason: str
    price: float
    platform_top: float


def assess_ignition_quality(
    *,
    market_change_pct=None,
    sector_change_pct=None,
    resistance=None,
    price=None,
    recent_change_5d_pct=None,
    burst_concentration=None,
    fade_from_high_pct=None,
    fund_flow_tone=None,
) -> IgnitionQuality:
    """四维诱多评级：环境 / 位置 / 脉冲 / 资金，各维度独立命中计数。"""
    reasons = []
    # 环境：大盘或板块偏弱
    env_hit = False
    for value in (market_change_pct, sector_change_pct):
        number = _finite_value(value)
        if number is not None and number < 0:
            env_hit = True
    if env_hit:
        reasons.append("环境：大盘/板块偏弱")
    # 位置：贴压力冲高，或连续大涨后的加速末端
    position_hit = False
    res = _finite_value(resistance)
    px = _finite_value(price)
    if res and px and res > 0 and px > 0 and abs(px - res) / res <= POSITION_PRESSURE_PCT / 100:
        position_hit = True
    ext = _finite_value(recent_change_5d_pct)
    if ext is not None and ext >= POSITION_EXTENSION_5D_PCT:
        position_hit = True
    if position_hit:
        reasons.append("位置：贴压力/加速末端")
    # 脉冲：单笔脉冲主导，或较脉冲高点已明显回落
    pulse_hit = False
    concentration = _finite_value(burst_concentration)
    if concentration is not None and concentration > PULSE_CONCENTRATION:
        pulse_hit = True
    fade = _finite_value(fade_from_high_pct)
    if fade is not None and fade > PULSE_FADE_PCT:
        pulse_hit = True
    if pulse_hit:
        reasons.append("脉冲：急拉缺承接/冲高后衰竭")
    # 资金：主动成交口径背离或分歧
    fund_hit = str(fund_flow_tone or "").strip().lower() in FUND_FLOW_RISK_TONES
    if fund_hit:
        reasons.append("资金：主动买卖背离/分歧")

    count = len(reasons)
    if count <= 1:
        rating = QUALITY_RATING_GOOD
    elif count == 2:
        rating = QUALITY_RATING_CAUTION
    else:
        rating = QUALITY_RATING_TRAP
    return IgnitionQuality(rating=rating, risk_count=count, reasons=tuple(reasons))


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
    quality_rating: str = ""
    quality_reasons: Tuple[str, ...] = ()
    burst_concentration: float = 0.0
    fade_from_high_pct: float = 0.0


class _IgnitionState:
    __slots__ = (
        "samples",
        "fired",
        "last_timestamp",
        "last_cumulative_volume",
        "last_cumulative_turnover",
        "watch_since",
        "fire_platform_top",
        "fire_cum",
        "base_rate",
        "outcome_emitted",
    )

    def __init__(self) -> None:
        self.samples: List[Tuple[float, float, float, float, float]] = []
        self.fired = False
        self.last_timestamp = float("-inf")
        self.last_cumulative_volume = float("-inf")
        self.last_cumulative_turnover = float("-inf")
        self.watch_since: Optional[float] = None
        self.fire_platform_top: float = 0.0
        self.fire_cum: float = 0.0
        self.base_rate: float = 0.0
        self.outcome_emitted: bool = False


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
        quality_context: Optional[dict] = None,
    ) -> Optional[object]:
        """采样推进：触发时返回 IgnitionAlert，确认窗出结果时返回 IgnitionOutcome。"""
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
            return self._advance_watch(state, sample, now, price, cum)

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
        # 分级双段：脉冲指标 + 四维评级 + 确认窗状态
        burst_concentration = _burst_concentration(
            state.samples, now, self.short_window, short_vol,
        )
        short_high = max(
            (row[2] for row in state.samples if row[0] >= now - self.short_window),
            default=price,
        )
        fade_from_high_pct = (short_high - price) / short_high * 100 if short_high > 0 else 0.0
        context = dict(quality_context or {})
        quality = assess_ignition_quality(
            price=price,
            burst_concentration=burst_concentration,
            fade_from_high_pct=fade_from_high_pct,
            fund_flow_tone=fund_flow_tone,
            market_change_pct=context.get("market_change_pct"),
            sector_change_pct=context.get("sector_change_pct"),
            resistance=context.get("resistance"),
            recent_change_5d_pct=context.get("recent_change_5d_pct"),
        )
        state.watch_since = now
        state.fire_platform_top = platform_top
        state.fire_cum = cum
        state.base_rate = (cum_short - cum_base) / self.baseline_window
        state.outcome_emitted = False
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
            quality_rating=quality.rating,
            quality_reasons=quality.reasons,
            burst_concentration=burst_concentration,
            fade_from_high_pct=fade_from_high_pct,
        )

    def _advance_watch(self, state, sample, now, price, cum) -> Optional[IgnitionOutcome]:
        """确认窗推进：守住平台且量能延续 → confirmed；跌回平台或量能衰竭 → faded。"""
        if state.outcome_emitted or state.watch_since is None:
            return None
        platform_top = state.fire_platform_top
        if price < platform_top:
            state.outcome_emitted = True
            return IgnitionOutcome(
                code=sample.code,
                name=sample.name or sample.code,
                result="faded",
                reason="跌回整理平台上沿",
                price=price,
                platform_top=platform_top,
            )
        elapsed = now - state.watch_since
        if elapsed < CONFIRM_WINDOW_SEC:
            return None
        window_vol = max(0.0, cum - state.fire_cum)
        required = state.base_rate * elapsed * CONFIRM_VOLUME_RATIO
        state.outcome_emitted = True
        if window_vol >= required:
            return IgnitionOutcome(
                code=sample.code,
                name=sample.name or sample.code,
                result="confirmed",
                reason="守住平台且量能延续",
                price=price,
                platform_top=platform_top,
            )
        return IgnitionOutcome(
            code=sample.code,
            name=sample.name or sample.code,
            result="faded",
            reason="量能衰竭未延续",
            price=price,
            platform_top=platform_top,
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
                    "watch_since": state.watch_since,
                    "fire_platform_top": state.fire_platform_top,
                    "fire_cum": state.fire_cum,
                    "base_rate": state.base_rate,
                    "outcome_emitted": state.outcome_emitted,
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
            for key, target in (
                ("watch_since", "watch_since"),
                ("fire_platform_top", "fire_platform_top"),
                ("fire_cum", "fire_cum"),
                ("base_rate", "base_rate"),
            ):
                try:
                    value = item.get(key)
                except AttributeError:
                    value = None
                if value is not None:
                    try:
                        setattr(state, target, float(value))
                    except (TypeError, ValueError):
                        pass
            state.outcome_emitted = bool(item.get("outcome_emitted", False))
            self._states[str(code)] = state


def _finite(value) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return number == number and number not in (float("inf"), float("-inf"))


def _finite_value(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _burst_concentration(samples, now, short_window, short_vol) -> float:
    """短窗内单个采样间隔的成交量占整个爆量的最大比例（单笔脉冲指标）。"""
    if short_vol <= 0:
        return 0.0
    boundary = _value_at(samples, now - short_window, 1)
    if boundary is None:
        return 0.0
    deltas = []
    previous = boundary
    for row in samples:
        if row[0] <= now - short_window:
            continue
        deltas.append(max(0.0, row[1] - previous))
        previous = row[1]
    if not deltas:
        return 0.0
    return max(deltas) / short_vol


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
