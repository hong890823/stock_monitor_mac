#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""高开低走 / 冲高回落识别（指数与持仓共用口径）。

只回答“今天是否出现值得提醒的高开回落”，不生成任何交易指令。
交易侧仍由 intraday_trade_policy / TradeActionGuard 复核 T+1、可卖数量、
分仓与 15/30 分钟证据；这里只提供事实与风险分级。

口径：
- 高开：开盘价高于昨收；
- 回落：现价较当日最高价回撤；
- 高开低走：高开之后现价跌破开盘价（不是“只要从高点回落”就报）；
- 持仓还允许“低开冲高回落”：日内最高相对昨收至少 +1.5%，
  回撤达到阈值且跌回开盘价下方或转跌。

阈值刻意保守：宁可少报，也不把正常窄幅整理当成出货。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from typing import Optional

# 指数：跳空 0.25% 已属明显高开；从日高回落 0.45% 才构成“低走”。
INDEX_MIN_GAP_UP_PCT = 0.25
INDEX_MIN_FADE_PCT = 0.45
INDEX_DANGER_FADE_PCT = 1.0
INDEX_DANGER_GAIN_PCT = -0.20

# 持仓：高开 0.5% 或日内最高涨幅 1.5%，从日高回落至少 1%（或 0.6×ATR%）。
HOLDING_MIN_GAP_UP_PCT = 0.50
HOLDING_MIN_HIGH_GAIN_PCT = 1.50
HOLDING_MIN_FADE_PCT = 1.00
HOLDING_ATR_FADE_MULTIPLIER = 0.60
HOLDING_MAX_FADE_THRESHOLD = 3.00

# 开盘前 10 分钟价格噪声大，不报“高开低走”。
MIN_SESSION_MINUTES = 10

_OPEN = time(9, 30)
_NOON = time(11, 30)
_AFTERNOON = time(13, 0)
_CLOSE = time(15, 0)


def trading_minutes_since_open(now: Optional[datetime] = None) -> int:
    """当前处于交易时段的第几分钟（午休不计时）。"""
    current = (now or datetime.now()).time()
    if current < _OPEN:
        return 0
    if current <= _NOON:
        return int((datetime.combine(datetime.today(), current) - datetime.combine(datetime.today(), _OPEN)).total_seconds() // 60)
    if current < _AFTERNOON:
        return 120
    if current <= _CLOSE:
        return 120 + int((datetime.combine(datetime.today(), current) - datetime.combine(datetime.today(), _AFTERNOON)).total_seconds() // 60)
    return 240


def _number(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


@dataclass(frozen=True)
class GapFadeFinding:
    kind: str                 # "index" | "holding"
    severity: str             # "warning" | "danger"
    gap_up_pct: float         # 开盘相对昨收
    high_gain_pct: float      # 日内最高相对昨收
    fade_pct: float           # 现价相对日内最高回撤
    gain_pct: float           # 现价相对昨收
    price_vs_open_pct: float  # 现价相对开盘
    broke_open: bool
    broke_prev_close: bool
    pattern: str              # "高开低走" | "冲高回落"


def evaluate_gap_fade(
    *,
    open_price,
    prev_close,
    high_price,
    price,
    atr_pct=None,
    session_minutes: Optional[int] = None,
    holding: bool = False,
) -> Optional[GapFadeFinding]:
    """返回高开低走事实；数据缺失或未达阈值时返回 None。"""
    open_value = _number(open_price)
    prev_value = _number(prev_close)
    high_value = _number(high_price)
    price_value = _number(price)
    if not all(value is not None and value > 0 for value in (open_value, prev_value, high_value, price_value)):
        return None
    if high_value < max(open_value, price_value):
        # 最高价低于开盘/现价属于脏数据，不据此报警。
        return None
    if session_minutes is not None and int(session_minutes) < MIN_SESSION_MINUTES:
        return None

    gap_up_pct = (open_value / prev_value - 1.0) * 100.0
    high_gain_pct = (high_value / prev_value - 1.0) * 100.0
    gain_pct = (price_value / prev_value - 1.0) * 100.0
    fade_pct = (high_value - price_value) / high_value * 100.0
    price_vs_open_pct = (price_value / open_value - 1.0) * 100.0
    broke_open = price_value < open_value
    broke_prev_close = price_value < prev_value

    if holding:
        gap_or_high = (
            gap_up_pct >= HOLDING_MIN_GAP_UP_PCT
            or high_gain_pct >= HOLDING_MIN_HIGH_GAIN_PCT
        )
        atr = _number(atr_pct)
        fade_threshold = max(
            HOLDING_MIN_FADE_PCT,
            min(HOLDING_MAX_FADE_THRESHOLD, atr * HOLDING_ATR_FADE_MULTIPLIER) if atr and atr > 0 else 0.0,
        )
        if not gap_or_high or fade_pct + 1e-9 < fade_threshold:
            return None
        # 必须真正走坏：跌破开盘价，或已经从高点回吐到转跌。
        if not (broke_open or gain_pct <= 0.0):
            return None
        severity = "danger" if gain_pct <= 0.0 else "warning"
        pattern = "高开低走" if gap_up_pct >= HOLDING_MIN_GAP_UP_PCT else "冲高回落"
        return GapFadeFinding(
            kind="holding",
            severity=severity,
            gap_up_pct=round(gap_up_pct, 2),
            high_gain_pct=round(high_gain_pct, 2),
            fade_pct=round(fade_pct, 2),
            gain_pct=round(gain_pct, 2),
            price_vs_open_pct=round(price_vs_open_pct, 2),
            broke_open=broke_open,
            broke_prev_close=broke_prev_close,
            pattern=pattern,
        )

    if gap_up_pct + 1e-9 < INDEX_MIN_GAP_UP_PCT:
        return None
    if fade_pct + 1e-9 < INDEX_MIN_FADE_PCT or not broke_open:
        return None
    severity = "danger" if (gain_pct <= INDEX_DANGER_GAIN_PCT or fade_pct >= INDEX_DANGER_FADE_PCT) else "warning"
    return GapFadeFinding(
        kind="index",
        severity=severity,
        gap_up_pct=round(gap_up_pct, 2),
        high_gain_pct=round(high_gain_pct, 2),
        fade_pct=round(fade_pct, 2),
        gain_pct=round(gain_pct, 2),
        price_vs_open_pct=round(price_vs_open_pct, 2),
        broke_open=True,
        broke_prev_close=broke_prev_close,
        pattern="高开低走",
    )


def index_message(name: str, finding: GapFadeFinding) -> tuple[str, str, str]:
    """指数高开低走的通知文案。"""
    title = f"📉 {name} 高开低走"
    body = (
        f"开盘 {finding.gap_up_pct:+.2f}%（相对昨收），"
        f"日内最高 {finding.high_gain_pct:+.2f}%，"
        f"现价 {finding.gain_pct:+.2f}%，"
        f"较日内高点回落 {finding.fade_pct:.2f}%，已跌破开盘价。"
        "高开买盘未能承接，注意指数回落向持仓传导；"
        "不追高、不在下跌途中补仓，先核对风险位。"
    )
    notification = (
        f"高开{finding.gap_up_pct:+.2f}%→现价{finding.gain_pct:+.2f}%"
        f"｜较日高回落{finding.fade_pct:.2f}%｜核对持仓风险位"
    )
    return title, body, notification


def holding_message(name: str, finding: GapFadeFinding) -> tuple[str, str, str]:
    """持仓高开低走的通知文案：只提示评估，不生成股数。"""
    title = f"📉 {name} {finding.pattern}"
    body = (
        f"开盘 {finding.gap_up_pct:+.2f}%（相对昨收），"
        f"日内最高 {finding.high_gain_pct:+.2f}%，"
        f"现价 {finding.gain_pct:+.2f}%，"
        f"较日内高点回落 {finding.fade_pct:.2f}%，"
        + ("已跌破开盘价。" if finding.broke_open else "已回吐至转跌。")
        + "日内涨幅正在回吐，建议评估做T或减仓："
        "今日新增仓位受A股T+1限制，可卖数量以交易记录为准；"
        "本提醒不生成股数、不自动下单，未成交不接回。"
    )
    notification = (
        f"高开{finding.gap_up_pct:+.2f}%→现价{finding.gain_pct:+.2f}%"
        f"｜较日高回落{finding.fade_pct:.2f}%｜评估做T/减仓（T+1）"
    )
    return title, body, notification
