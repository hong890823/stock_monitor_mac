#!/usr/bin/env python3
"""自选股、持仓股和候选池共用的纯技术综合评分。"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Dict, Optional

from multi_timeframe_trend import PeriodTrend
from pullback_anchor_policy import chase_blocker


TREND_LABELS = {
    PeriodTrend.UP: "向上",
    PeriodTrend.REPAIR: "趋势修复",
    PeriodTrend.STABILIZING: "下跌企稳",
    PeriodTrend.WEAK: "偏弱",
    PeriodTrend.MISSING: "数据不足",
}


@dataclass(frozen=True)
class TechnicalAssessment:
    technical_score: int
    trend_points: int
    structure_points: int
    momentum_points: int
    risk_points: int
    level: str
    primary_advice: str
    reason: str
    trend_weak: bool
    broken_support: bool
    hot_risk: bool
    allows_add_position: bool

    @property
    def score(self) -> int:
        return self.technical_score

    @property
    def component_summary(self) -> str:
        return (
            f"趋势 {self.trend_points}/35｜均线结构 {self.structure_points}/25｜"
            f"量价动量 {self.momentum_points}/20｜风险控制 {self.risk_points}/20"
        )


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _nested(mapping: Any, *keys: str) -> Any:
    value = mapping or {}
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _price(value: Any) -> str:
    number = _number(value)
    return f"{number:.2f}" if number is not None and number > 0 else "暂缺"


class TechnicalAssessmentPolicy:
    @staticmethod
    def evaluate(
        technical: Dict[str, Any],
        weekly_trend: PeriodTrend,
        monthly_trend: PeriodTrend,
    ) -> TechnicalAssessment:
        trend_points = TechnicalAssessmentPolicy._trend_points(
            technical, weekly_trend, monthly_trend
        )
        structure_points = TechnicalAssessmentPolicy._structure_points(technical)
        momentum_points = TechnicalAssessmentPolicy._momentum_points(technical)
        risk_points = TechnicalAssessmentPolicy._risk_points(technical)
        raw_score = trend_points + structure_points + momentum_points + risk_points

        entry = technical.get("entry_structure") or {}
        trend = entry.get("trend_assessment") or {}
        short_trend = str(
            technical.get("short_trend")
            or trend.get("short_trend")
            or _nested(technical, "entry_structure", "trend_assessment", "short_trend")
            or ""
        ).upper()
        major_trend = str(
            technical.get("major_trend")
            or trend.get("major_trend")
            or ""
        ).upper()
        price = _number(technical.get("price"))
        support = _number(technical.get("support"))
        resistance = _number(technical.get("resistance"))
        trend_weak = bool(entry.get("trend_weak"))
        broken_support = (
            support is not None and support > 0 and price is not None and price < support
        )
        broken = (
            trend_weak
            or major_trend in {"DOWN", "大趋势向下"}
            or short_trend in {"DOWN", "近期偏弱"}
            or broken_support
        )
        rsi = _number(technical.get("rsi"))
        price_change = _number(technical.get("price_change")) or 0.0
        volume_ratio = _number(technical.get("volume_ratio"))
        near_resistance = (
            resistance is not None
            and resistance > 0
            and price is not None
            and price >= resistance * 0.99
        )
        hot_risk = (
            TechnicalAssessmentPolicy._high_risk_priority(technical)
            or TechnicalAssessmentPolicy._divergence_state(technical) in {"TOP", "顶背离"}
            or (rsi is not None and rsi > 78)
            or (
                price_change >= 5
                and volume_ratio is not None
                and volume_ratio >= 1.8
                and near_resistance
            )
        )
        score = min(raw_score, 45) if broken else min(raw_score, 55) if hot_risk else raw_score
        score = max(0, min(100, score))
        if broken:
            level = "风险优先"
        elif score >= 80:
            level = "强势可参与"
        elif score >= 65:
            level = "较强待确认"
        elif score >= 45:
            level = "中性观察"
        else:
            level = "偏弱谨慎"

        data_age_days = _number(technical.get("data_age_days"))
        stale_data = data_age_days is not None and data_age_days > 10
        allows_add_position = score >= 70 and not broken and not trend_weak and not stale_data
        advice = TechnicalAssessmentPolicy._build_advice(
            technical=technical,
            score=score,
            broken=broken,
            hot_risk=hot_risk,
            weekly_trend=weekly_trend,
            monthly_trend=monthly_trend,
        )
        if "MA20" not in advice:
            advice += (
                f" 短线关键均线看 MA20（{_price(technical.get('ma20'))}），"
                f"趋势参考 MA60（{_price(technical.get('ma60'))}）。"
            )
        if broken:
            reason = "日/周/月趋势中出现破位或明确转弱，综合分已按风险规则封顶"
        elif hot_risk:
            reason = "短线过热或高位风险偏高，综合分已按风险规则封顶"
        else:
            reason = "日/周/月趋势与均线、量价和技术风险综合判断"
        return TechnicalAssessment(
            technical_score=score,
            trend_points=trend_points,
            structure_points=structure_points,
            momentum_points=momentum_points,
            risk_points=risk_points,
            level=level,
            primary_advice=advice,
            reason=reason,
            trend_weak=trend_weak,
            broken_support=broken_support,
            hot_risk=hot_risk,
            allows_add_position=allows_add_position,
        )

    @staticmethod
    def _trend_points(
        technical: Dict[str, Any],
        weekly_trend: PeriodTrend,
        monthly_trend: PeriodTrend,
    ) -> int:
        entry = technical.get("entry_structure") or {}
        trend = entry.get("trend_assessment") or {}
        raw = str(
            technical.get("short_trend")
            or trend.get("short_trend")
            or ""
        ).upper()
        daily = {
            "EXTENDED": 15,
            "连续拉升": 15,
            "UP": 14,
            "近期向上": 14,
            "REBOUND": 10,
            "修复反弹": 10,
            "RANGE": 6,
            "BOX": 6,
            "横盘震荡": 6,
            "箱体震荡": 6,
        }.get(raw, 0)
        return daily + TechnicalAssessmentPolicy._cycle_points(weekly_trend) + TechnicalAssessmentPolicy._cycle_points(monthly_trend)

    @staticmethod
    def _cycle_points(trend: PeriodTrend) -> int:
        return {
            PeriodTrend.UP: 10,
            PeriodTrend.REPAIR: 7,
            PeriodTrend.STABILIZING: 5,
            PeriodTrend.WEAK: 0,
            PeriodTrend.MISSING: 0,
        }[PeriodTrend(trend)]

    @staticmethod
    def _structure_points(technical: Dict[str, Any]) -> int:
        price = _number(technical.get("price"))
        ma5 = _number(technical.get("ma5"))
        ma10 = _number(technical.get("ma10"))
        ma20 = _number(technical.get("ma20"))
        ma60 = _number(technical.get("ma60"))
        support = _number(technical.get("support"))
        resistance = _number(technical.get("resistance"))
        signals = [
            price is not None and ma5 is not None and price >= ma5,
            ma5 is not None and ma10 is not None and ma5 >= ma10,
            ma10 is not None and ma20 is not None and ma10 >= ma20,
            ma20 is not None and ma60 is not None and ma20 >= ma60,
        ]
        points = sum(signals) * 3
        if support is not None and support > 0 and price is not None and price >= support:
            points += 4
        if support is not None and resistance is not None and resistance > support and price is not None:
            midpoint = (support + resistance) / 2
            points += 3 if price > resistance or price >= midpoint else 1
        entry = technical.get("entry_structure") or {}
        state = str(entry.get("state") or entry.get("type") or "").upper()
        has_structure = state not in {"", "NONE", "NO_STRUCTURE", "暂未形成有效入场结构"}
        confirmed = bool(entry.get("confirmed", has_structure and not entry.get("blockers")))
        volume_confirmed = bool(
            entry.get("volume_confirmed", entry.get("volume_state") in {"缩量", "放量"})
        )
        points += sum((has_structure, confirmed, volume_confirmed)) * 2
        return min(25, points)

    @staticmethod
    def _momentum_points(technical: Dict[str, Any]) -> int:
        macd = technical.get("macd") or {}
        dif = _number(macd.get("dif"))
        dea = _number(macd.get("dea"))
        hist = _number(macd.get("hist"))
        previous_hist = _number(macd.get("previous_hist"))
        macd_points = sum((
            hist is not None and hist > 0,
            dif is not None and dea is not None and dif > dea,
            hist is not None and previous_hist is not None and hist > previous_hist,
        )) * 2
        rsi = _number(technical.get("rsi"))
        rsi_points = 0
        if rsi is not None:
            if 45 <= rsi <= 70:
                rsi_points = 3
            elif 35 <= rsi <= 78:
                rsi_points = 1
        kdj = technical.get("kdj") or {}
        k = _number(kdj.get("k"))
        d = _number(kdj.get("d"))
        j = _number(kdj.get("j"))
        kdj_points = (
            2 if k is not None and d is not None and k > d else 0
        ) + (2 if j is not None and 20 <= j <= 95 else 0)
        strength = technical.get("trend_strength") or {}
        adx = _number(strength.get("adx"))
        plus_di = _number(strength.get("plus_di"))
        minus_di = _number(strength.get("minus_di"))
        positive = plus_di is not None and minus_di is not None and plus_di > minus_di
        if adx is not None and adx >= 20 and positive:
            di_points = 5
        elif adx is not None and positive:
            di_points = 3
        else:
            di_points = 0
        obv_change = _number(technical.get("obv_change"))
        divergence = TechnicalAssessmentPolicy._divergence_state(technical)
        obv_points = (
            1 if obv_change is not None and obv_change > 0 else 0
        ) + (1 if divergence in {"BOTTOM", "SYNC", "底背离", "量价同步"} else 0)
        return min(20, macd_points + rsi_points + kdj_points + di_points + obv_points)

    @staticmethod
    def _risk_points(technical: Dict[str, Any]) -> int:
        entry = technical.get("entry_structure") or {}
        trend = entry.get("trend_assessment") or {}
        short_trend = str(technical.get("short_trend") or trend.get("short_trend") or "").upper()
        major_trend = str(technical.get("major_trend") or trend.get("major_trend") or "").upper()
        price = _number(technical.get("price"))
        support = _number(technical.get("support"))
        resistance = _number(technical.get("resistance"))
        deduction = 0
        if (
            entry.get("trend_weak")
            or major_trend in {"DOWN", "大趋势向下"}
            or short_trend in {"DOWN", "近期偏弱"}
        ):
            deduction += 10
        if support is not None and support > 0 and price is not None and price < support:
            deduction += 20
        if TechnicalAssessmentPolicy._high_risk_priority(technical):
            deduction += 7
        high_state = str(_nested(technical, "high_position", "state") or "").upper()
        if high_state in {
            "EXTENDED_WATCH", "DISTRIBUTION_RISK", "UNCERTAIN",
            "高位待定", "高位派发风险", "不确定",
        }:
            deduction += 4
        if TechnicalAssessmentPolicy._divergence_state(technical) in {"TOP", "顶背离"}:
            deduction += 4
        atr_pct = _number(_nested(technical, "volatility", "atr_pct"))
        if atr_pct is not None and atr_pct > 8:
            deduction += 3
        elif atr_pct is not None and atr_pct > 5:
            deduction += 1
        rsi = _number(technical.get("rsi"))
        if rsi is not None and rsi > 78:
            deduction += 3
        macd = technical.get("macd") or {}
        dif = _number(macd.get("dif"))
        dea = _number(macd.get("dea"))
        hist = _number(macd.get("hist"))
        if hist is not None and dif is not None and dea is not None and hist < 0 and dif < dea:
            deduction += 3
        price_change = _number(technical.get("price_change")) or 0.0
        volume_ratio = _number(technical.get("volume_ratio"))
        near_resistance = (
            resistance is not None and resistance > 0 and price is not None and price >= resistance * 0.99
        )
        if price_change >= 5 and volume_ratio is not None and volume_ratio >= 1.8 and near_resistance:
            deduction += 3
        return max(0, min(20, 20 - deduction))

    @staticmethod
    def _high_risk_priority(technical: Dict[str, Any]) -> bool:
        if bool(_nested(technical, "high_position", "risk_priority")):
            return True
        state = str(_nested(technical, "high_position", "state") or "").upper()
        return state in {"RISK_PRIORITY", "DISTRIBUTION_RISK", "高位派发风险"}

    @staticmethod
    def _divergence_state(technical: Dict[str, Any]) -> str:
        return str(_nested(technical, "obv_divergence", "state") or "").upper()

    @staticmethod
    def _build_advice(
        technical: Dict[str, Any],
        score: int,
        broken: bool,
        hot_risk: bool,
        weekly_trend: PeriodTrend,
        monthly_trend: PeriodTrend,
    ) -> str:
        price = _number(technical.get("price"))
        support = _number(technical.get("support"))
        resistance = _number(technical.get("resistance"))
        ma20 = _price(technical.get("ma20"))
        ma60 = _price(technical.get("ma60"))
        # 回踩参考用分层锚点（S 强势锚上行 M20/前高，N 震荡锚 20 日低）；
        # 「跌破支撑」的风险路径继续用 support（20 日最低），风险口径不漂移。
        anchor = technical.get("pullback_anchor") or {}
        anchor_price = _number(anchor.get("price"))
        anchor_ready = anchor_price is not None and anchor_price > 0
        ref_price = anchor_price if anchor_ready else support
        ref_label = str(anchor.get("label") or "锚") if anchor_ready else "支撑"
        if anchor_ready:
            band_pct = _number(anchor.get("band_pct")) or 0.0
            ref_range = (
                f"{ref_price * (1 - band_pct / 100):.2f}~{ref_price * (1 + band_pct / 100):.2f}"
            )
        else:
            ref_range = _price(ref_price)
        entry = technical.get("entry_structure") or {}
        trend = entry.get("trend_assessment") or {}
        short_trend = str(technical.get("short_trend") or trend.get("short_trend") or "").upper()
        major_trend = str(technical.get("major_trend") or trend.get("major_trend") or "").upper()
        trend_text = (
            f"周K{TREND_LABELS[PeriodTrend(weekly_trend)]}、"
            f"月K{TREND_LABELS[PeriodTrend(monthly_trend)]}"
        )
        if broken and support is not None and support > 0 and price is not None and price < support:
            return (
                f"减仓或退出：现价 {_price(price)} 已跌破支撑 {_price(support)}，"
                "先控制仓位；重新站稳后再评估是否接回。"
            )
        if (
            entry.get("trend_weak")
            or major_trend in {"DOWN", "大趋势向下"}
            or short_trend in {"DOWN", "近期偏弱"}
        ):
            if PeriodTrend.STABILIZING in {PeriodTrend(weekly_trend), PeriodTrend(monthly_trend)}:
                return (
                    f"暂不补仓：{trend_text}出现下跌企稳迹象；短线关键均线看 MA20（{ma20}），"
                    f"趋势参考 MA60（{ma60}），等待连续站稳后再评估。"
                )
            return (
                f"暂不补仓：{trend_text}仍偏弱；短线关键均线看 MA20（{ma20}），"
                f"趋势参考 MA60（{ma60}），等待重新站稳。"
            )
        near_support = ref_price is not None and ref_price > 0 and price is not None and price <= ref_price * 1.02
        near_resistance = resistance is not None and resistance > 0 and price is not None and price >= resistance * 0.98
        # 追高劝阻：只降级买入类建议（等回踩锚点，不追），不作用于风险/卖出/持有观察路径
        chase = chase_blocker(
            change_3d_pct=_number((entry.get("recent_trend") or {}).get("change_3d_pct")),
            bias_pct=_number(entry.get("bias_pct")),
            change_pct=_number(technical.get("price_change")),
            volume_ratio=_number(technical.get("volume_ratio") or technical.get("unified_volume_ratio")),
        )
        if hot_risk:
            return f"等待回踩确认：{trend_text}存在过热或高位风险，不追高；回踩不破{ref_label}再评估。"
        if support is not None and resistance is not None and resistance > support and price is not None and support < price < resistance:
            return (
                f"持有观察：现价 {_price(price)} 仍在压力 {_price(resistance)} "
                f"与{ref_label} {ref_range} 之间，不追高。"
            )
        if score >= 70:
            # 追高劝阻只拦「不在锚点还追价」；已回踩到锚点带的建议照常给
            #（回踩给的是位置，不是劝阻对象）。
            if chase and not near_support:
                return f"等回踩锚点，不追：{chase}；回踩买点 {ref_range}（{ref_label}）企稳再评估。"
            state = str(entry.get("state") or entry.get("type") or "").upper()
            has_structure = state not in {"", "NONE", "NO_STRUCTURE", "暂未形成有效入场结构"}
            confirmed = bool(entry.get("confirmed", has_structure and not entry.get("blockers")))
            volume_confirmed = bool(entry.get("volume_confirmed", entry.get("volume_state") in {"缩量", "放量"}))
            if confirmed and volume_confirmed:
                return f"可分批参与：{trend_text}和量价基本配合，首次仓位宜轻，跌破支撑或 MA20（{ma20}）先降风险。"
            if has_structure:
                return f"观察入场结构：{trend_text}已有结构但尚未完全确认，等待确认后再分批。"
            if near_resistance:
                return f"等待突破确认：现价接近压力 {_price(resistance)}，站稳后再评估，不直接追入。"
            if near_support:
                return (
                    f"可小仓观察：现价接近回踩买点 {ref_range}（{ref_label}），"
                    "等回踩企稳和量能配合后再分批。"
                )
            return f"可关注分批参与：{trend_text}和量价基本配合，先以小仓观察为主。"
        return (
            f"持有观察：{trend_text}与量价尚未形成高置信度入场条件；"
            f"短线关键均线看 MA20（{ma20}），趋势参考 MA60（{ma60}），等待方向进一步确认。"
        )
