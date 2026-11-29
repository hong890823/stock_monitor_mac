from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math
from statistics import mean
from typing import Any, Literal, Mapping, Optional, Tuple

import pandas as pd

from entry_structure import INVALID_BREAK_PCT
from sector_leaders import effective_limit_pct, limit_up_price as compute_limit_up_price


LOT = 100

# 亏损季哨兵值：当季净利 ≤ 0 时 profit_yoy 无定义（None），quarter_trends 用
# 该极端负增长哨兵记录该季，使「最近两季双降」否决用真实最近两季判定（否则
# 亏损季被跳过、窗口回退到更早季度）。真实 profit_yoy 数学上恒 > -100，
# 因此 <= 该值即无歧义地表示「亏损季」。fundamental_health 侧用
# net_profit<=0 直接判定，不依赖此常量（保持提醒链 import 轻量）。
LOSS_QUARTER_SENTINEL = -100.0


@dataclass(frozen=True)
class Bar:
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    completed: bool = True


@dataclass(frozen=True)
class FundamentalSnapshot:
    analyzed_at: str
    score: int
    health_level: str
    revenue_yoy: Optional[float]
    profit_yoy: Optional[float]
    deduct_ratio: Optional[float]
    gross_margin: Optional[float]
    net_margin: Optional[float]
    ocf_to_profit: Optional[float]
    roe: Optional[float]
    current_pe: Optional[float]
    current_pb: Optional[float]
    pe_percentile: Optional[float]
    pb_percentile: Optional[float]
    fair_low: Optional[float]
    fair_high: Optional[float]
    risks: Tuple[str, ...] = ()
    notes: Tuple[str, ...] = ()
    quarter_trends: Tuple[Tuple[float, float], ...] = ()
    # analyzed_at 是财报报告期；fetched_at 是实际抓取时间。30 天新鲜度
    # 必须看抓取时间，否则季报发布一个月后所有评估都会被误判过期。
    fetched_at: str = ""


@dataclass(frozen=True)
class HoldingAssessmentInput:
    code: str
    name: str
    quantity: float
    cost: float
    price: float
    total_capital: float
    # None=未填（未知，不封顶）；0=真实无现金（不给数量）。
    available_capital: Optional[float]
    max_position_pct: float
    daily_history: pd.DataFrame
    technical: Mapping[str, Any]
    fundamental: Optional[FundamentalSnapshot]
    missing: Tuple[str, ...] = ()
    initial_entry_pct: float = 5.0


@dataclass(frozen=True)
class AdditionRecommendation:
    code: str
    name: str
    selected: bool
    composite_score: float
    technical_score: float
    fundamental_score: float
    yearly_score: float
    monthly_score: float
    weekly_score: float
    shares: int
    amount: float
    stop_price: float
    position_pct_before: float
    position_pct_after: float
    reasons: Tuple[str, ...]
    missing: Tuple[str, ...]
    legacy_technical_score: float = 0.0
    # 筑底阶段轻仓试错（2026-10）：不进入正常加仓排名（selected 恒 False），
    # 报告侧用 probe 单独展示，避免把试错包装成普通买入/加仓。
    probe: bool = False
    probe_cap_amount: Optional[float] = None
    passed_checks: Tuple[str, ...] = ()
    signal_blockers: Tuple[str, ...] = ()
    data_issues: Tuple[str, ...] = ()
    capital_issues: Tuple[str, ...] = ()
    assessment_error: bool = False
    diagnostics_available: bool = False


@dataclass(frozen=True)
class ResampledHistory:
    frequency: Literal["W", "M", "Y"]
    completed: Tuple[Bar, ...]
    current: Optional[Bar]


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, float(value)))


def snapshot_from_result(
    result: Any,
    analyzed_at: str,
    health_level: str,
    fetched_at: str = "",
) -> FundamentalSnapshot:
    """FundamentalResult → FundamentalSnapshot（加仓链快照转换）。

    供 PortfolioAdditionService 与 fundamental_health.publish_shared 共用
    （双缓存统一：一次抓取同时写提醒链内存缓存与本快照）。
    """
    quarters = list(getattr(result, "quarters", []) or [])
    quarter_trends = []
    for quarter in quarters:
        revenue = getattr(quarter, "revenue_yoy", None)
        profit = getattr(quarter, "profit_yoy", None)
        if profit is None:
            profit = getattr(quarter, "net_profit_yoy", None)
        if profit is None:
            net_profit = getattr(quarter, "net_profit", None)
            if isinstance(net_profit, (int, float)) and not isinstance(net_profit, bool) and net_profit <= 0:
                # 亏损季（含由盈转亏）同比无定义：记哨兵值让该季参与
                # 「最近两季」判定，避免 quarter_trends[-2:] 窗口回退错位。
                profit = LOSS_QUARTER_SENTINEL
        if revenue is not None and profit is not None:
            quarter_trends.append((float(revenue), float(profit)))
    latest = quarters[-1] if quarters else None
    revenue_yoy = getattr(latest, "revenue_yoy", None) if latest else None
    profit_yoy = getattr(latest, "profit_yoy", None) if latest else None
    if latest and profit_yoy is None:
        profit_yoy = getattr(latest, "net_profit_yoy", None)
    risks = []
    for risk in list(getattr(result, "risks", []) or []):
        # GOOD 级是正面确认项（净现金为正/现金流落袋等），不是风险；
        # 混进 risks 会让 portfolio_addition 的治理分反向扣分——基本面越好扣越狠
        level = getattr(risk, "level", None)
        if getattr(level, "name", "") == "GOOD":
            continue
        text = str(getattr(risk, "text", "") or "")
        if text:
            risks.append(text)
    return FundamentalSnapshot(
        analyzed_at=analyzed_at,
        score=int(getattr(result, "score", 0)),
        health_level=health_level,
        revenue_yoy=None if revenue_yoy is None else float(revenue_yoy),
        profit_yoy=None if profit_yoy is None else float(profit_yoy),
        deduct_ratio=getattr(result, "deduct_ratio", None),
        gross_margin=getattr(result, "gross_margin", None),
        net_margin=getattr(result, "net_margin", None),
        ocf_to_profit=getattr(result, "ocf_to_profit", None),
        roe=getattr(result, "roe", None),
        current_pe=getattr(result, "current_pe", None),
        current_pb=getattr(result, "current_pb", None),
        pe_percentile=getattr(result, "pe_percentile", None),
        pb_percentile=getattr(result, "pb_percentile", None),
        fair_low=getattr(result, "fair_low", None),
        fair_high=getattr(result, "fair_high", None),
        risks=tuple(risks),
        notes=tuple(str(note) for note in list(getattr(result, "notes", []) or [])),
        quarter_trends=tuple(quarter_trends),
        fetched_at=fetched_at,
    )


def _valid_history(history: pd.DataFrame) -> pd.DataFrame:
    frame = history.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    for column in ("open", "high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame = frame.dropna(subset=["date", "open", "high", "low", "close", "volume"])
    frame = frame[frame["volume"] >= 0]
    return frame.sort_values("date").reset_index(drop=True)


def _period_key(timestamp: pd.Timestamp, frequency: str):
    if frequency == "W":
        days_to_friday = (4 - timestamp.weekday()) % 7
        return (timestamp + pd.Timedelta(days=days_to_friday)).date()
    if frequency == "M":
        return (timestamp.replace(day=1) + pd.offsets.MonthEnd(1)).date()
    if frequency == "Y":
        return timestamp.replace(month=12, day=31).date()
    raise ValueError("frequency must be W, M or Y")


def resample_ohlcv(
    history: pd.DataFrame,
    frequency: Literal["W", "M", "Y"],
    now: datetime,
) -> ResampledHistory:
    frame = _valid_history(history)
    if frame.empty:
        raise ValueError("history has no valid OHLCV rows")
    frame["period_key"] = frame["date"].map(lambda value: _period_key(value, frequency))
    bars = []
    for period_key, group in frame.groupby("period_key", sort=True):
        bars.append(Bar(
            date=str(group["date"].iloc[-1].date()),
            open=float(group["open"].iloc[0]),
            high=float(group["high"].max()),
            low=float(group["low"].min()),
            close=float(group["close"].iloc[-1]),
            volume=float(group["volume"].sum()),
            completed=period_key < now.date(),
        ))
    completed = tuple(bar for bar in bars if bar.completed)
    current = next((bar for bar in reversed(bars) if not bar.completed), None)
    return ResampledHistory(frequency=frequency, completed=completed, current=current)


def calculate_ma250(history: pd.DataFrame) -> Optional[float]:
    frame = _valid_history(history)
    if len(frame) < 250:
        return None
    return float(frame["close"].tail(250).mean())


def score_period(bars, price, ma250) -> float:
    if len(bars) < 3:
        raise ValueError("period history requires at least 3 completed bars")
    closes = [bar.close for bar in bars]
    highs = [bar.high for bar in bars]
    lows = [bar.low for bar in bars]
    volumes = [bar.volume for bar in bars]
    ma20 = mean(closes[-20:])
    ma20_prev = mean(closes[max(0, len(closes) - 21):-1])
    ma50 = mean(closes[-50:])
    high20 = max(highs[-20:])
    low20 = min(lows[-20:])
    location = (price - low20) / (high20 - low20) if high20 > low20 else 0.5

    trend = 0.0
    trend += 15 if price > ma20 else 0
    trend += 10 if ma20 > ma20_prev else 0
    trend += 5 if price > ma50 else 0
    trend += 5 if ma20 > ma50 else 0
    if ma250 is not None:
        trend += 5 if price > ma250 else 0

    if 0.35 <= location <= 0.75:
        position = 25.0
    elif 0.20 <= location <= 0.85:
        position = 18.0
    else:
        position = 8.0

    momentum = 0.0
    momentum += 8 if closes[-1] > closes[max(0, len(closes) - 4)] else 0
    momentum += 7 if closes[-1] > closes[max(0, len(closes) - 7)] else 0
    momentum += 5 if bars[-1].close > bars[-1].open else 0

    average_volume = mean(volumes[max(0, len(volumes) - 21):-1])
    volume_ratio = volumes[-1] / average_volume if average_volume > 0 else 0
    positive_periods = sum(
        1 for index in range(1, len(closes)) if closes[index] > closes[index - 1]
    )
    obv = sum(
        volumes[index] if closes[index] > closes[index - 1] else
        -volumes[index] if closes[index] < closes[index - 1] else 0
        for index in range(1, len(closes))
    )
    volume_score = 0.0
    volume_score += 8 if 0.8 <= volume_ratio <= 2.0 and closes[-1] > closes[-2] else 0
    volume_score += 4 if obv > 0 else 0
    volume_score += 3 if positive_periods > len(closes) / 2 and volume_ratio >= 1 else 0
    return clamp(trend + position + momentum + volume_score)


def score_technical(technical, yearly_score, monthly_score, weekly_score) -> float:
    base = 50.0 + float(technical.get("score") or 0) * 8.0
    if technical.get("entry_can_buy"):
        base += 15.0
    if technical.get("trend_weak"):
        base -= 30.0
    daily = clamp(base)
    return clamp(
        float(yearly_score) * 0.35
        + float(monthly_score) * 0.30
        + float(weekly_score) * 0.20
        + daily * 0.15
    )


def fundamental_blockers(
    snapshot: Optional[FundamentalSnapshot],
    current_price: float,
) -> Tuple[str, ...]:
    if snapshot is None:
        return ("基本面快照缺失",)
    blockers = []
    try:
        datetime.fromisoformat(snapshot.analyzed_at)
    except (TypeError, ValueError):
        blockers.append("基本面分析日期无效")
    if snapshot.health_level == "ALERT":
        blockers.append("基本面等级为 ALERT")
    trends = tuple(snapshot.quarter_trends or ())
    if trends and trends[-1][1] <= LOSS_QUARTER_SENTINEL:
        # 亏损季哨兵：最近一季单季亏损（由盈转亏口径），业绩变脸。
        blockers.append("最近一季单季亏损（由盈转亏），业绩变脸")
    if len(trends) >= 2 and all(
        revenue_yoy <= -20 and profit_yoy <= -20
        for revenue_yoy, profit_yoy in trends[-2:]
    ):
        blockers.append("最近两季营收、净利润同比均下降超过 20%")
    if snapshot.score < 55:
        blockers.append("基本面综合分低于 55")
    risk_text = "；".join(snapshot.risks)
    for keyword in ("立案", "重大违规", "重大减值", "持续减持"):
        if keyword in risk_text:
            blockers.append(f"存在治理风险：{keyword}")
    fair_high = snapshot.fair_high
    latest_growth = bool(
        snapshot.revenue_yoy is not None
        and snapshot.profit_yoy is not None
        and snapshot.revenue_yoy > 0
        and snapshot.profit_yoy > 0
    )
    if (
        fair_high is not None
        and math.isfinite(float(fair_high))
        and fair_high > 0
        and current_price > fair_high * 1.20
        and not latest_growth
    ):
        blockers.append("价格高于合理区间上沿 20% 且缺少最新营收、净利同步增长")
    if snapshot.fair_low is None or snapshot.fair_high is None:
        blockers.append("基本面合理估值区间缺失")
    return tuple(blockers)


def score_fundamental(
    snapshot: Optional[FundamentalSnapshot],
    current_price: float,
) -> float:
    if snapshot is None:
        return 0.0
    financial = 35.0 * clamp(snapshot.score) / 100.0
    ocf_score = clamp((snapshot.ocf_to_profit or 0) * 75)
    margin_score = clamp((snapshot.net_margin or 0) * 5)
    roe_score = clamp((snapshot.roe or 0) * 6)
    quality = (ocf_score + margin_score + roe_score) / 3.0 * 0.25

    fair_low = snapshot.fair_low
    fair_high = snapshot.fair_high
    valuation_base = 0.0
    if (
        fair_low is not None and fair_high is not None
        and fair_high > fair_low > 0 and current_price > 0
    ):
        if current_price <= fair_high:
            valuation_base = 25.0
        elif current_price <= fair_high * 1.20:
            excess_ratio = (current_price - fair_high) / fair_high
            valuation_base = 25.0 * max(0.0, 1.0 - excess_ratio / 0.20)
    percentiles = [
        value for value in (snapshot.pe_percentile, snapshot.pb_percentile)
        if value is not None and math.isfinite(float(value))
    ]
    percentile_factor = 0.5 + (100.0 - mean(percentiles)) / 200.0 if percentiles else 0.5
    valuation = valuation_base * clamp(percentile_factor, 0.0, 1.0)

    governance = 15.0
    for risk in snapshot.risks:
        risk_text = str(risk)
        if any(keyword in risk_text for keyword in ("立案", "重大违规", "重大减值", "持续减持")):
            governance -= 15
        else:
            governance -= 5
    governance = clamp(governance, 0.0, 15.0)
    return clamp(financial + quality + valuation + governance)


def weekly_stop_from_bars(completed_bars) -> float:
    """周线结构失效位：近 20 根完整周K收盘均值 × (1 - INVALID_BREAK_PCT)。

    与日线「有效跌破 M20（容差 INVALID_BREAK_PCT）」的失效口径对称；
    只用已收盘周（resample_ohlcv(...).completed），避免未完成周让止损位
    随盘中波动抖动。完整周K不足 20 根时该侧不可用，返回 0.0。
    """
    closes = [float(bar.close) for bar in tuple(completed_bars or ())[-20:]]
    if len(closes) < 20:
        return 0.0
    value = mean(closes) * (1 - INVALID_BREAK_PCT)
    return value if math.isfinite(value) and value > 0 else 0.0


def trusted_stop_price(technical, price, computed_weekly_stop: float = 0.0) -> float:
    """可信止损位：日线失效位与周线结构失效位中更近现价（较大）且低于现价者。

    周线侧取值优先级：technical 显式给出 weekly_stop_price 且为正 → 优先
    （显式覆盖，兼容旧契约）；否则用 computed_weekly_stop（由周K计算）。
    """
    weekly = float(technical.get("weekly_stop_price") or 0)
    if not (math.isfinite(weekly) and weekly > 0):
        weekly = float(computed_weekly_stop or 0)
    values = [
        float(technical.get("entry_stop_price") or 0),
        weekly,
    ]
    values = [
        value for value in values
        if math.isfinite(value) and 0 < value < float(price)
    ]
    return max(values) if values else 0.0


def suggest_add_quantity(
    *,
    price: float,
    stop_price: float,
    total_capital: float,
    available_capital: Optional[float],
    current_value: float,
    max_position_pct: float,
) -> int:
    values = (price, stop_price, total_capital, current_value, max_position_pct)
    if not all(math.isfinite(float(value)) for value in values):
        return 0
    if price <= 0 or stop_price <= 0 or stop_price >= price:
        return 0
    if total_capital <= 0 or current_value < 0 or max_position_pct <= 0:
        return 0
    # 可用资金口径（2026-10 双义修复）：None=未填（未知，不拿未知数据绕过
    # 仓位上限）；数值 0（或负数）= 真实无现金，不输出买入数量。
    if available_capital is not None:
        try:
            available_capital = float(available_capital)
            if not math.isfinite(available_capital):
                available_capital = None
        except (TypeError, ValueError):
            available_capital = None
        if available_capital is not None and available_capital <= 0:
            return 0
    distance = max((price - stop_price) / price, 0.01)
    if distance > 0.10:
        return 0
    risk_shares = (total_capital * 0.005) / (price * distance)
    max_value = total_capital * max_position_pct / 100.0
    cap_shares = max(0.0, max_value - current_value) / price
    shares = min(risk_shares, cap_shares)
    if available_capital is not None and available_capital > 0:
        shares = min(shares, available_capital / price)
    return int(shares // LOT) * LOT


def rank_addition_candidates(candidates) -> Optional[AdditionRecommendation]:
    eligible = [
        item for item in candidates
        if item.selected
        and item.composite_score >= 70
        and item.technical_score >= 65
        and item.shares > 0
    ]
    if not eligible:
        return None
    return sorted(
        eligible,
        key=lambda item: (
            -item.composite_score,
            -item.fundamental_score,
            -item.yearly_score,
            -item.monthly_score,
            -item.weekly_score,
            item.position_pct_before,
            item.code,
        ),
    )[0]


def _fresh_fundamental(snapshot, now) -> Tuple[bool, str]:
    if snapshot is None:
        return False, "基本面快照缺失"
    try:
        analyzed_at = datetime.fromisoformat(
        snapshot.fetched_at or snapshot.analyzed_at
    )
    except (TypeError, ValueError):
        return False, "基本面分析日期无效"
    if analyzed_at.tzinfo is not None:
        current = now.astimezone(timezone.utc) if now.tzinfo else now.replace(tzinfo=timezone.utc)
        analyzed_at = analyzed_at.astimezone(timezone.utc)
    else:
        current = now.replace(tzinfo=None) if now.tzinfo else now
    age_days = (current - analyzed_at).total_seconds() / 86400.0
    if age_days < -1:
        return False, "基本面分析日期在未来"
    if age_days > 30:
        return False, "基本面快照超过30天"
    return True, f"基本面抓取于{(snapshot.fetched_at or snapshot.analyzed_at)[:10]}"


def _range_position_60(frame: pd.DataFrame, price: float) -> Optional[float]:
    sample = frame.tail(60)
    if len(sample) < 60:
        return None
    low = float(sample["low"].min())
    high = float(sample["high"].max())
    if not math.isfinite(low) or not math.isfinite(high) or high <= low:
        return None
    return (price - low) / (high - low)


def _capital_issues(item: HoldingAssessmentInput, stop_price: float) -> Tuple[str, ...]:
    issues = []
    total_valid = math.isfinite(item.total_capital) and item.total_capital > 0
    if not total_valid:
        issues.append("总资金未设置或无效，无法计算风险预算；请核实资金配置")
    cash = item.available_capital
    if cash is None:
        issues.append("可用资金未填写，参考数量未按现金封顶，执行前需核实")
    else:
        try:
            cash = float(cash)
        except (TypeError, ValueError):
            cash = float("nan")
        if not math.isfinite(cash):
            issues.append("可用资金配置无效，参考数量未按现金封顶，执行前需核实")
        elif cash <= 0:
            issues.append("可用资金设置为0或负数，不安排数量；配置值不代表已核实账户余额")
        elif item.price > 0 and cash < item.price * LOT:
            issues.append("按可用资金配置不足买入一手")
    if not math.isfinite(item.max_position_pct) or item.max_position_pct <= 0:
        issues.append("单股仓位上限未设置或无效")
    elif total_valid and item.price > 0:
        remaining = item.total_capital * item.max_position_pct / 100 - item.quantity * item.price
        if remaining <= 0:
            issues.append("单股仓位已达上限，无新增空间")
        elif remaining < item.price * LOT:
            issues.append("单股剩余仓位空间不足一手")
    if total_valid and 0 < stop_price < item.price:
        distance = max((item.price - stop_price) / item.price, .01)
        if distance <= .10 and item.total_capital * .005 / (item.price * distance) < LOT:
            issues.append("按现有止损距离和总资金计算的风险预算不足一手")
    return tuple(issues)


def assess_holding(item: HoldingAssessmentInput, now: datetime) -> AdditionRecommendation:
    missing = list(item.missing)
    reasons = []
    passed_checks = []
    data_issues = []
    try:
        assessment = item.technical.get("technical_assessment") or item.technical.get("unified_technical_assessment") or {}
        unified_score = assessment.get("technical_score")
        try:
            unified_technical_score = float(unified_score)
            if not math.isfinite(unified_technical_score):
                raise ValueError
        except (TypeError, ValueError):
            unified_technical_score = 0.0
            assessment = {}
            missing.append("统一技术评估待重算")
        trend_info = item.technical.get("trend_assessment") or {}
        major_trend = str(trend_info.get("major_trend") or "")
        high_info = item.technical.get("high_position") or {}
        high_state = str(high_info.get("state") or "").upper()
        permissions = item.technical.get("trade_permissions") or {}
        major_down = major_trend in {"DOWN", "大趋势向下"}
        bottoming = major_trend in {"BOTTOMING", "筑底阶段"}
        probe_allowed = False
        probe_cap_amount = None
        history = _valid_history(item.daily_history)
        history = history[history["date"] <= pd.Timestamp(now)]
        if len(history) < 250:
            missing.append("有效日线不足250根")
        ma250 = calculate_ma250(history)
        if ma250 is None:
            missing.append("MA250年线不可计算")

        resampled = {
            frequency: resample_ohlcv(history, frequency, now)
            for frequency in ("Y", "M", "W")
        }
        minimums = {"Y": 3, "M": 12, "W": 60}
        for frequency, minimum in minimums.items():
            if len(resampled[frequency].completed) < minimum:
                missing.append(f"完整{frequency}周期不足{minimum}根")

        if missing:
            yearly_score = monthly_score = weekly_score = 0.0
            legacy_technical_score = 0.0
        else:
            passed_checks.append("日线、MA250及年/月/周完整周期数据齐备")
            yearly_score = score_period(
                resampled["Y"].completed, item.price, ma250
            )
            monthly_score = score_period(
                resampled["M"].completed, item.price, ma250
            )
            weekly_score = score_period(
                resampled["W"].completed, item.price, ma250
            )
            legacy_technical_score = score_technical(
                item.technical, yearly_score, monthly_score, weekly_score
            )
        technical_score = unified_technical_score
        if assessment:
            reasons.append(f"统一技术评估：{technical_score:.0f}/100")
        else:
            reasons.append("统一技术评估待重算")

        fresh_fundamental, freshness_text = _fresh_fundamental(item.fundamental, now)
        if fresh_fundamental:
            reasons.append(freshness_text)
            passed_checks.append(freshness_text)
            fundamental_score = score_fundamental(item.fundamental, item.price)
            blockers = list(fundamental_blockers(item.fundamental, item.price))
            if "基本面合理估值区间缺失" in blockers:
                data_issues.append("基本面合理估值区间缺失")
            if not blockers:
                passed_checks.append("基本面未触发否决条件")
        else:
            fundamental_score = 0.0
            blockers = [freshness_text]
            data_issues.append(freshness_text)

        stop_price = trusted_stop_price(
            item.technical,
            item.price,
            weekly_stop_from_bars(resampled["W"].completed),
        )
        if stop_price <= 0:
            blockers.append("可信止损位缺失")
            data_issues.append("可信止损位缺失")
        elif (item.price - stop_price) / item.price > 0.10:
            blockers.append("止损距离超过10%")
        else:
            passed_checks.append("可信止损距离不超过10%")

        range_position = _range_position_60(history, item.price)
        if range_position is not None and range_position >= 0.85:
            blockers.append("近60日区间位置达到85%以上")
        elif range_position is not None:
            reasons.append(f"近60日区间位置{range_position * 100:.0f}%")
            passed_checks.append("近60日区间位置低于85%")

        limit_up_price = item.technical.get("limit_up_price")
        if limit_up_price is None:
            # 生产技术数据不直接给 limit_up_price；用昨收 + 板块涨跌停幅度补算，
            # 否则“现价处于涨停价附近不得新增”是永远不触发的死门。
            previous_close = (
                (item.technical.get("opening") or {}).get("previous_close")
            )
            limit_up_price = compute_limit_up_price(
                previous_close, effective_limit_pct(item.code)
            )
        if (
            limit_up_price is not None
            and math.isfinite(float(limit_up_price))
            and item.price >= float(limit_up_price) * 0.995
        ):
            blockers.append("现价处于涨停价附近")

        if not item.technical.get("entry_can_buy"):
            blockers.append("日线没有可执行入场结构")
        else:
            passed_checks.append("日线入场结构通过")
        if item.technical.get("trend_weak"):
            blockers.append("日线趋势转弱")
        if assessment.get("trend_weak") or assessment.get("level") == "风险优先":
            blockers.append("统一技术评估风险优先，禁止新增资金")
        if assessment and not bool(assessment.get("allows_add_position", True)):
            blockers.append("统一技术评估不允许加仓")
        if not missing and yearly_score < 45:
            blockers.append("年K趋势偏弱")
        if not missing and monthly_score < 45:
            blockers.append("月K趋势偏弱")
        if not missing and yearly_score >= 45 and monthly_score >= 45:
            passed_checks.append("年K、月K趋势分均不低于45")

        composite_score = clamp(
            technical_score * 0.60 + fundamental_score * 0.40
        )
        current_value = item.quantity * item.price
        shares = suggest_add_quantity(
            price=item.price,
            stop_price=stop_price,
            total_capital=item.total_capital,
            available_capital=item.available_capital,
            current_value=current_value,
            max_position_pct=item.max_position_pct,
        )
        if major_down:
            blockers.append("大趋势向下，禁止新增资金")
            shares = 0
        elif bottoming:
            high_safe = high_state in {"", "NOT_HIGH", "非高位", "SECOND_WAVE_CONFIRMED", "二波确认"}
            probe_allowed = bool(permissions.get("allow_probe", False)) and high_safe
            probe_cap_amount = None
            if not probe_allowed:
                blockers.append("筑底阶段只允许观察，暂不安排轻仓试错")
                shares = 0
            else:
                cap_amount = float(permissions.get("probe_cap_amount") or 0.0)
                if not math.isfinite(cap_amount) or cap_amount <= 0:
                    cap_amount = (
                        item.total_capital
                        * max(0.0, float(item.initial_entry_pct or 0.0))
                        / 100.0
                        * 0.25
                    )
                probe_cap_amount = cap_amount
                cap_shares = int(cap_amount // item.price // LOT) * LOT if item.price > 0 else 0
                # 可用资金 None=未知（不封顶）；数值 0=真实无现金（试错也不安排）。
                if item.available_capital is None:
                    cash_shares = cap_shares
                elif item.available_capital <= 0:
                    cash_shares = 0
                else:
                    cash_shares = (
                        int(item.available_capital // item.price // LOT) * LOT
                        if item.price > 0 else 0
                    )
                shares = min(shares, cap_shares, cash_shares)
                reasons.append("筑底阶段仅安排不超过初始仓位金额25%的轻仓试错")
        else:
            high_blocked = high_state in {
                "MISSING",
                "数据不足",
                "HIGH_PENDING",
                "高位待定",
                "DISTRIBUTION_RISK",
                "高位派发风险",
                "SECOND_WAVE_CANDIDATE",
                "二波候选",
            }
            if high_blocked:
                blockers.append(f"高位结构不允许新增资金：{high_state or '数据不足'}")
                shares = 0
            if not bool(permissions.get("allow_add", True)):
                blockers.append("统一交易门控不允许新增资金")
                shares = 0
        if composite_score < 70:
            blockers.append("综合分低于70")
        if technical_score < 65:
            blockers.append("技术分低于65")
        elif assessment:
            passed_checks.append("统一技术分不低于65")
        if composite_score >= 70:
            passed_checks.append("综合分不低于70")
        if not assessment:
            shares = 0
        elif (
            assessment.get("level") == "风险优先"
            or assessment.get("trend_weak")
            or not bool(assessment.get("allows_add_position", True))
        ):
            shares = 0
        if shares < LOT:
            blockers.append("参考数量不足一手")

        capital_issues = list(_capital_issues(item, stop_price))
        if bottoming and probe_allowed and probe_cap_amount is not None and item.price > 0:
            if probe_cap_amount < item.price * LOT:
                capital_issues.append("筑底试错金额上限不足一手")
        data_issues = list(dict.fromkeys(missing + data_issues))
        signal_blockers = [reason for reason in blockers if reason not in data_issues]
        if high_state in {"MISSING", "数据不足"}:
            data_issues.append("高位结构数据不足，新增资金门控待确认")
            high_blocker = f"高位结构不允许新增资金：{high_state}"
            if high_blocker in signal_blockers:
                signal_blockers.remove(high_blocker)
        unavailable_scores = []
        if not assessment:
            unavailable_scores.append("技术分低于65")
            data_issues.append("统一技术分待重算，未判定分数是否达标")
        if not assessment or not fresh_fundamental:
            unavailable_scores.append("综合分低于70")
            data_issues.append("综合分依赖的数据未齐备，未判定分数是否达标")
        signal_blockers = [reason for reason in signal_blockers if reason not in unavailable_scores]
        if "参考数量不足一手" in signal_blockers and (
            capital_issues or data_issues or len(signal_blockers) > 1
        ):
            signal_blockers.remove("参考数量不足一手")

        selected = not missing and not blockers and not bottoming and not major_down
        # 筑底轻仓试错：selected 保持 False（不进正常加仓排名），但 probe 股数
        # 与理由通过 probe 字段单独透出，报告侧独立展示。
        probe = bool(bottoming and probe_allowed and shares >= LOT)
        if selected:
            reasons.extend((
                f"综合分{composite_score:.1f}",
                f"技术分{technical_score:.1f}",
                f"基本面分{fundamental_score:.1f}",
                f"年K{yearly_score:.1f}、月K{monthly_score:.1f}、周K{weekly_score:.1f}",
            ))
        else:
            reasons.extend(blockers)

        position_before = (
            current_value / item.total_capital * 100
            if item.total_capital > 0 else 0.0
        )
        position_after = (
            (current_value + shares * item.price) / item.total_capital * 100
            if item.total_capital > 0 else 0.0
        )
        return AdditionRecommendation(
            code=item.code,
            name=item.name,
            selected=selected,
            composite_score=composite_score,
            technical_score=technical_score,
            fundamental_score=fundamental_score,
            yearly_score=yearly_score,
            monthly_score=monthly_score,
            weekly_score=weekly_score,
            shares=shares if (selected or bottoming) and assessment else 0,
            amount=shares * item.price if (selected or bottoming) and assessment else 0.0,
            stop_price=stop_price,
            position_pct_before=position_before,
            position_pct_after=position_after,
            reasons=tuple(reasons),
            missing=tuple(missing),
            legacy_technical_score=legacy_technical_score,
            probe=probe,
            probe_cap_amount=probe_cap_amount if probe else None,
            passed_checks=tuple(passed_checks),
            signal_blockers=tuple(signal_blockers),
            data_issues=tuple(data_issues),
            capital_issues=tuple(capital_issues),
            diagnostics_available=True,
        )
    except (TypeError, ValueError, KeyError, AttributeError) as error:
        return AdditionRecommendation(
            code=item.code,
            name=item.name,
            selected=False,
            composite_score=0.0,
            technical_score=0.0,
            fundamental_score=0.0,
            yearly_score=0.0,
            monthly_score=0.0,
            weekly_score=0.0,
            shares=0,
            amount=0.0,
            stop_price=0.0,
            position_pct_before=0.0,
            position_pct_after=0.0,
            reasons=(f"评估失败：{error}",),
            missing=(str(error),),
            legacy_technical_score=0.0,
            assessment_error=True,
            diagnostics_available=True,
        )


def select_addition_candidate(
    inputs,
    now: datetime,
) -> Optional[AdditionRecommendation]:
    candidates = [assess_holding(item, now) for item in inputs]
    return rank_addition_candidates(candidates)
