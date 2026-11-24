#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""盘中大盘资金 × 个股/板块资金的四象限建议。

资金流只做既有价格信号的确认、抑制或暂缓，不独立产生买卖信号。
大盘资金是平台按主动成交单规模估算的分类，不代表真实机构账户。
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Iterable, Optional

from intraday_fund_flow import FundFlowContext, assess_fund_flow

# 大盘主力净占比阈值：沪深两市全天主力净额/成交额通常只有个位数百分比，
# ±1% 视为有明显方向。未经收益验证，属于保守工程默认值。
MARKET_DAY_INFLOW_RATIO_PCT = 1.0
MARKET_DAY_OUTFLOW_RATIO_PCT = -1.0

FLOW_ADVICE_ENABLED = True
FLOW_ADVICE_NOTIFY_ENABLED = True
FLOW_ADVICE_COOLDOWN_SECONDS = 1800
FLOW_ADVICE_MAX_PER_DAY = 2
FLOW_ADVICE_GLOBAL_MAX_PER_DAY = 6

NOTIFY_QUADRANTS = {
    "both_outflow",
    "market_inflow_stock_outflow",
    "market_outflow_stock_inflow",
}

RISK_SIGNALS = {"跌破支撑", "离场风险", "趋势转弱观察"}
BUY_SIGNALS = {"回踩支撑", "回踩接回"}
T_SELL_SIGNAL = "冲高做T"

_MARKET_LABELS = {
    "inflow": "流入",
    "outflow": "流出",
    "weakening": "流入转弱",
    "turning": "流出转强",
    "neutral": "方向中性",
    "unavailable": "暂缺",
}


class MarketFlowTone(str, Enum):
    INFLOW = "inflow"
    OUTFLOW = "outflow"
    WEAKENING = "weakening"
    TURNING = "turning"
    NEUTRAL = "neutral"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class FlowAdvice:
    quadrant: str
    label: str
    note: str
    short: str
    level: Optional[str] = None
    suppress_buy: bool = False
    defer_t_sell: bool = False
    strengthen_risk: bool = False

    @property
    def meaningful(self) -> bool:
        """四个方向明确的象限才值得写进通知；混合/缺失不打扰。"""
        return self.quadrant in {
            "both_inflow",
            "market_inflow_stock_outflow",
            "market_outflow_stock_inflow",
            "both_outflow",
        }


def _finite(value) -> bool:
    try:
        return value is not None and float(value) == float(value) and abs(float(value)) != float("inf")
    except (TypeError, ValueError):
        return False


def _flow_text(net_yi: Optional[float], ratio_pct: Optional[float]) -> str:
    if not _finite(net_yi) or not _finite(ratio_pct):
        return "暂缺"
    net = float(net_yi)
    direction = "净流入" if net > 0 else "净流出" if net < 0 else "净流向0"
    return f"{direction}{abs(net):.1f}亿（{float(ratio_pct):+.2f}%）"


def market_tone(context: Optional[FundFlowContext]) -> MarketFlowTone:
    """日累计与近 15 分钟同向才算强方向；单边转弱/转强只算混合。"""
    if context is None:
        return MarketFlowTone.UNAVAILABLE
    day_ratio = context.day_main_net_ratio_pct
    recent15 = context.recent15_main_net_yi
    if not _finite(day_ratio) or not _finite(recent15):
        return MarketFlowTone.UNAVAILABLE
    day_ratio = float(day_ratio)
    recent15 = float(recent15)
    if day_ratio >= MARKET_DAY_INFLOW_RATIO_PCT:
        return MarketFlowTone.INFLOW if recent15 > 0 else MarketFlowTone.WEAKENING
    if day_ratio <= MARKET_DAY_OUTFLOW_RATIO_PCT:
        return MarketFlowTone.OUTFLOW if recent15 < 0 else MarketFlowTone.TURNING
    return MarketFlowTone.NEUTRAL


def stock_tone(context: Optional[FundFlowContext]) -> MarketFlowTone:
    """复用点火/窗口的既有口径，转强未确认按中性处理。"""
    tone = assess_fund_flow(context)
    if tone == "supportive":
        return MarketFlowTone.INFLOW
    if tone == "divergent":
        return MarketFlowTone.OUTFLOW
    if tone == "unavailable":
        return MarketFlowTone.UNAVAILABLE
    return MarketFlowTone.NEUTRAL


def format_market_flow_text(context: Optional[FundFlowContext]) -> str:
    tone = market_tone(context)
    if tone == MarketFlowTone.UNAVAILABLE:
        return "大盘资金：当日或近15分钟窗口暂缺"
    day = _flow_text(context.day_main_net_yi, context.day_main_net_ratio_pct)
    recent15 = _flow_text(context.recent15_main_net_yi, context.recent15_main_net_ratio_pct)
    return f"大盘资金：平台口径主力{day}；近15分钟{recent15}"


def _unavailable() -> FlowAdvice:
    return FlowAdvice(
        quadrant="unavailable",
        label="资金证据不足",
        note="大盘或个股资金窗口不完整，按原规则；不据此生成操作建议。",
        short="",
    )


def combine_flow_advice(
    market: Optional[FundFlowContext],
    stock: Optional[FundFlowContext],
    sector_tone: Optional[str],
    signal_type: Optional[str],
    has_position: bool,
) -> FlowAdvice:
    market_state = market_tone(market)
    stock_state = stock_tone(stock)
    if market_state == MarketFlowTone.UNAVAILABLE or stock_state == MarketFlowTone.UNAVAILABLE:
        return _unavailable()
    weak_market_states = {
        MarketFlowTone.NEUTRAL,
        MarketFlowTone.WEAKENING,
        MarketFlowTone.TURNING,
    }
    if market_state in weak_market_states or stock_state in weak_market_states:
        return FlowAdvice(
            quadrant="mixed",
            label="资金方向混合",
            note=(
                f"大盘资金{_MARKET_LABELS[market_state.value]}，"
                f"个股资金{_MARKET_LABELS[stock_state.value]}；"
                "方向未形成同步，按原规则，不据此强化或暂缓动作。"
            ),
            short="｜资金方向混合",
        )

    market_text = _flow_text(market.day_main_net_yi, market.day_main_net_ratio_pct)
    stock_text = _flow_text(stock.day_main_net_yi, stock.day_main_net_ratio_pct)
    sector_suffix = ""
    if sector_tone == "inflow":
        sector_suffix = " 所属板块资金净流入。"
    elif sector_tone == "outflow":
        sector_suffix = " 所属板块资金净流出。"

    if market_state == MarketFlowTone.INFLOW and stock_state == MarketFlowTone.INFLOW:
        defer = (
            signal_type == T_SELL_SIGNAL
            and has_position
            and sector_tone != "outflow"
        )
        note = (
            f"大盘与个股资金同步流入（大盘{market_text}，个股{stock_text}）；"
            "持仓可持有观察，不追高，做T仍按原阈值。"
        )
        if sector_tone == "inflow":
            note += " 所属板块资金净流入。"
        elif sector_tone == "outflow":
            note += " 所属板块资金净流出，暂不据此暂缓做T。"
        return FlowAdvice(
            quadrant="both_inflow",
            label="资金共振偏多",
            note=note,
            short="｜资金共振偏多",
            defer_t_sell=defer,
        )

    if market_state == MarketFlowTone.INFLOW and stock_state == MarketFlowTone.OUTFLOW:
        return FlowAdvice(
            quadrant="market_inflow_stock_outflow",
            label="大盘流入、个股流出",
            note=(
                f"大盘资金流入（{market_text}），个股资金流出（{stock_text}）；"
                "上涨缺个股资金确认，冲高谨慎，新增仓位需更多确认。" + sector_suffix
            ),
            short="｜个股资金流出",
        )

    if market_state == MarketFlowTone.OUTFLOW and stock_state == MarketFlowTone.INFLOW:
        return FlowAdvice(
            quadrant="market_outflow_stock_inflow",
            label="大盘流出、个股逆势流入",
            note=(
                f"大盘资金流出（{market_text}），个股逆势流入（{stock_text}）；"
                "观察为主，新增仓位需更严格确认，已有持仓不恐慌卖出。" + sector_suffix
            ),
            short="｜大盘资金流出",
        )

    suppress = signal_type in BUY_SIGNALS
    strengthen = signal_type in RISK_SIGNALS
    note = (
        f"大盘与个股资金同步流出（大盘{market_text}，个股{stock_text}）；"
        "风险复核优先，不因股价暂稳而加仓。"
    )
    if strengthen:
        note += " 该股风险信号与资金流出同向，优先按风险事实复核。"
    return FlowAdvice(
        quadrant="both_outflow",
        label="资金同步流出",
        note=note + sector_suffix,
        short="｜大盘与个股资金流出",
        suppress_buy=suppress,
        strengthen_risk=strengthen,
    )


class FlowAdviceTracker:
    """按股票记录四象限切换，做低频观察通知的冷却与每日上限。"""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self.state = {"date": "", "codes": {}, "global_count": 0}
        if self.path.exists():
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(state, dict) or not isinstance(state.get("codes"), dict):
                    raise ValueError("资金建议状态格式无效")
                datetime.fromisoformat(str(state.get("date") or ""))
                for entry in state["codes"].values():
                    if not isinstance(entry, dict):
                        raise ValueError("资金建议状态无效")
                    if not isinstance(entry.get("quadrant", ""), str):
                        raise ValueError("资金建议象限无效")
                    if not isinstance(entry.get("daily_count", 0), int):
                        raise ValueError("资金建议次数无效")
                if not isinstance(state.get("global_count", 0), int):
                    raise ValueError("资金建议全局次数无效")
                self.state = state
            except (ValueError, TypeError) as error:
                raise ValueError("资金建议状态损坏，暂停低频通知，需修复后重启") from error

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent,
                prefix=".flow-advice.", delete=False,
            ) as handle:
                temporary = handle.name
                json.dump(self.state, handle, ensure_ascii=False, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

    def _roll(self, day: str) -> None:
        if self.state.get("date") != day:
            self.state = {"date": day, "codes": {}, "global_count": 0}

    def _cooldown_ready(self, entry: dict, now: datetime, cooldown_seconds: int) -> bool:
        raw = entry.get("last_sent_at")
        if not raw:
            return True
        try:
            sent_at = datetime.fromisoformat(str(raw))
        except (TypeError, ValueError):
            return True
        return (now - sent_at).total_seconds() >= cooldown_seconds

    def observe_many(
        self,
        items: Iterable[tuple[str, str]],
        day: str,
        now: datetime,
        *,
        cooldown_seconds: int = FLOW_ADVICE_COOLDOWN_SECONDS,
        max_per_day: int = FLOW_ADVICE_MAX_PER_DAY,
        global_max: int = FLOW_ADVICE_GLOBAL_MAX_PER_DAY,
    ) -> set[str]:
        """返回本轮应发送通知的代码；同象限/冷却/上限内不重复。"""
        self._roll(day)
        changed = False
        selected: set[str] = set()
        for code, quadrant in items:
            code = str(code or "").strip()
            quadrant = str(quadrant or "").strip()
            if not code or not quadrant:
                continue
            entry = self.state["codes"].setdefault(code, {
                "quadrant": "", "last_sent_at": "", "daily_count": 0,
            })
            if entry.get("quadrant") != quadrant:
                entry["quadrant"] = quadrant
                changed = True
            if quadrant not in NOTIFY_QUADRANTS:
                continue
            if int(entry.get("daily_count", 0)) >= max_per_day:
                continue
            if int(self.state.get("global_count", 0)) >= global_max:
                continue
            if not self._cooldown_ready(entry, now, cooldown_seconds):
                continue
            entry["last_sent_at"] = now.isoformat(timespec="seconds")
            entry["daily_count"] = int(entry.get("daily_count", 0)) + 1
            self.state["global_count"] = int(self.state.get("global_count", 0)) + 1
            selected.add(code)
            changed = True
        if changed:
            self._save()
        return selected