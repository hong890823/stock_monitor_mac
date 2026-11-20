#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""技术分析结构化摘要。

从 analyze_history() 的结果中提取关键指标，生成可读的摘要文本。
包含评分、趋势、量价、动量、支撑压力、操作建议六个维度。

来源：Android 版 TechnicalSummary.kt
"""

from dataclasses import dataclass
import math
from typing import Dict, Optional

from volume_price import VolumePrice, tag as vp_tag
from price_position import PriceLocation
from continuation_hold_policy import format_continuation_hold_info
from strong_continuation_policy import format_strong_risk


@dataclass
class TechnicalSummary:
    """技术分析结构化摘要。"""

    score: int
    score_label: str   # "偏强" / "偏弱" / "中性"
    trend: str         # 趋势描述
    volume: str        # 量价描述
    momentum: str      # 动量指标
    levels: str        # 支撑压力位
    action: str        # 操作建议
    entry: str = ""    # 入场结构状态
    divergence: str = ""   # 量价背离结论（OBV 顶/底背离）
    unified_trend: str = ""
    high_position: str = ""
    strong_risk: str = ""
    hold_strategy: str = ""
    technical_assessment: Optional[Dict] = None
    technical_trend_snapshot: Optional[Dict] = None

    @classmethod
    def from_result(
        cls,
        result: Dict,
        price_context: Optional[Dict] = None,
        volume_ratio: Optional[float] = None,
    ) -> "TechnicalSummary":
        """从 analyze_history() 的结果构建摘要。

        Args:
            result: analyze_history() 返回的字典，包含 price, ma5, ma10,
                    ma20, ma60, macd, rsi, kdj, support, resistance, score,
                    action, volume_ratio, price_change 等字段。
            price_context: 位置上下文字典，可选键：
                - 'location': 'LOW' / 'MID' / 'HIGH'
                - 'rebound_from_low': float
            volume_ratio: 量比（可选，优先使用 result 中的值）。

        Returns:
            TechnicalSummary 实例。
        """
        # ── 提取基础数据 ──
        price = result.get("price", 0)
        ma5 = result.get("ma5", 0)
        ma10 = result.get("ma10", 0)
        ma20 = result.get("ma20", 0)
        ma60 = result.get("ma60", 0)

        macd = result.get("macd", {})
        dif = macd.get("dif", 0)
        dea = macd.get("dea", 0)

        rsi = result.get("rsi", 0)
        try:
            rsi = float(rsi) if math.isfinite(float(rsi)) else 0.0
        except (TypeError, ValueError):
            rsi = 0.0
        kdj = result.get("kdj", {})
        k = kdj.get("k", 0)
        d = kdj.get("d", 0)

        volatility = result.get("volatility", {})
        atr_v = volatility.get("atr", 0)
        atr_pct = volatility.get("atr_pct", 0)

        support = result.get("support", 0)
        resistance = result.get("resistance", 0)
        score = result.get("score", 0)
        technical_assessment = result.get("technical_assessment")
        technical_trend_snapshot = result.get("technical_trend_snapshot")
        if isinstance(technical_assessment, dict) and technical_assessment.get("technical_score") is not None:
            score_label = str(technical_assessment.get("level") or "中性观察")
            action = str(technical_assessment.get("primary_advice") or result.get("action", ""))
        else:
            technical_assessment = None
            technical_trend_snapshot = None
            action = result.get("action", "")

        # 量比：优先使用参数，其次使用 result 中的值
        if volume_ratio is not None:
            vr = volume_ratio
        elif result.get("unified_volume_ratio") is not None:
            vr = result.get("unified_volume_ratio")
        else:
            vr = result.get("volume_ratio")
        change_pct = result.get("price_change", 0)
        if change_pct is None:
            change_pct = 0

        # ── 趋势描述 ──
        if price > ma20 > ma60:
            trend = "中期趋势偏强"
        elif price < ma20 < ma60:
            trend = "中期趋势偏弱"
        else:
            trend = "中期趋势还没确认"

        if ma5 > ma10 > ma20:
            trend += "，短期均线多头排列"
        elif ma5 < ma10 < ma20:
            trend += "，短期均线空头排列"
        else:
            trend += "，短期均线缠绕"

        # ── 量价描述 ──
        if vr is not None:
            volume = f"量比 {vr:.2f} 倍"
        else:
            volume = "量比暂缺"

        signal = VolumePrice.of(vr, change_pct, price_context)
        signal_tag = vp_tag(signal)
        if signal_tag:
            volume += f" {signal_tag}"

        # ── 动量指标 ──
        macd_state = "多头" if dif > dea else "空头"
        momentum = f"MACD {macd_state} | RSI {rsi:.1f} | KDJ K {k:.1f} / D {d:.1f}"

        # ── 支撑压力 ──
        atr_str = f"{atr_v:.2f}" if atr_v else "N/A"
        atr_pct_str = f"{atr_pct:.2f}" if atr_pct else "N/A"
        ma20_str = f"{ma20:.2f}" if ma20 else "N/A"
        levels = (
            f"支撑 {support:.2f} | 压力 {resistance:.2f} "
            f"| MA20 {ma20_str} | ATR {atr_str} ({atr_pct_str}%)"
        )

        # ── 评分标签 ──
        if technical_assessment is None:
            if score >= 4:
                score_label = "偏强"
            elif score <= -4:
                score_label = "偏弱"
            else:
                score_label = "中性"

        # ── 入场结构 ──
        entry_info = result.get("entry_structure") or {}
        entry = entry_info.get("state_label", "暂未形成有效入场结构")
        trend_info = entry_info.get("trend_assessment") or {}
        trend_evidence = trend_info.get("evidence") or {}
        high_info = entry_info.get("high_position") or {}
        strong_info = entry_info.get("strong_continuation") or result.get("strong_continuation") or {}
        hold_info = entry_info.get("continuation_hold") or result.get("continuation_hold") or {}
        hold_strategy = ""
        if hold_info:
            hold_strategy = (
                f"{hold_info.get('state_label') or hold_info.get('state') or '数据不足'}｜"
                f"{format_continuation_hold_info(hold_info, result.get('exit_directive_ok', True))}"
            )
        strong_risk = format_strong_risk(strong_info)
        if entry_info.get("can_enter") or result.get("can_enter"):
            strong_risk = "；".join(filter(None, (strong_risk, "日线就绪（非交易执行）")))
        trend_parts = []
        if trend_info:
            trend_parts.extend([
                f"短期{trend_info.get('short_trend', '数据不足')}",
                f"大趋势{trend_info.get('major_trend', '数据不足')}",
                str(trend_info.get('conflict') or "趋势尚未形成完整共振"),
            ])
        box_upper = _positive_float(trend_evidence.get("box_upper"))
        box_lower = _positive_float(trend_evidence.get("box_lower"))
        if box_upper is not None and box_lower is not None and box_upper > box_lower:
            box_state = str(trend_evidence.get("box_state") or "")
            if box_state not in {"", "箱体震荡", "非箱体", "箱体数据不足"}:
                trend_parts.append(f"箱体状态 {box_state}")
            trend_parts.append(f"箱体上沿 {box_upper:.2f}")
            trend_parts.append(f"箱体下沿 {box_lower:.2f}")
            box_width = _positive_float(trend_evidence.get("box_width_pct"))
            if box_width is not None:
                trend_parts.append(f"区间 {box_width:.1f}%")
        unified_trend = "｜".join(trend_parts) if trend_parts else "统一趋势暂缺"
        high_position = high_info.get("state", "高位结构暂缺")

        # ── 量价背离（OBV 顶/底背离）──
        obv_div = result.get("obv_divergence") or {}
        divergence = obv_div.get("short") or ""

        return cls(
            score=score,
            score_label=score_label,
            trend=trend,
            volume=volume,
            momentum=momentum,
            levels=levels,
            action=action,
            entry=entry,
            divergence=divergence,
            unified_trend=unified_trend,
            high_position=high_position,
            strong_risk=strong_risk,
            hold_strategy=hold_strategy,
            technical_assessment=technical_assessment,
            technical_trend_snapshot=technical_trend_snapshot,
        )


def format_summary(summary: TechnicalSummary) -> str:
    """将 TechnicalSummary 格式化为多行文本。

    Args:
        summary: TechnicalSummary 实例。

    Returns:
        格式化的摘要字符串。
    """
    assessment = summary.technical_assessment or {}
    snapshot = summary.technical_trend_snapshot or {}
    if assessment:
        score_header = (
            f"技术 {assessment.get('technical_score', 0)}/100｜"
            f"周K{snapshot.get('weekly_trend', '数据不足')}｜"
            f"月K{snapshot.get('monthly_trend', '数据不足')}\n"
            f"技术维度：趋势 {assessment.get('trend_points', 0)}/35｜"
            f"均线结构 {assessment.get('structure_points', 0)}/25｜"
            f"量价动量 {assessment.get('momentum_points', 0)}/20｜"
            f"风险控制 {assessment.get('risk_points', 0)}/20\n"
            f"综合档位：{assessment.get('level', summary.score_label)}\n"
            f"旧信号分：{summary.score}（历史兼容口径）\n"
        )
    else:
        score_header = (
            f"评分：{summary.score}分（{summary.score_label}）\n"
            "统一技术评估待重算\n"
        )
    return (
        f"📊 技术分析摘要\n"
        + score_header
        + f"趋势：{summary.trend}\n"
        f"统一趋势：{summary.unified_trend}\n"
        f"高位结构：{summary.high_position}\n"
        + (f"强势风险：{summary.strong_risk}\n" if summary.strong_risk else "")
        + (f"持有策略：{summary.hold_strategy}\n" if summary.hold_strategy else "")
        + f"量价：{summary.volume}\n"
        + (f"{summary.divergence}\n" if summary.divergence else "")
        + f"动量：{summary.momentum}\n"
        f"位置：{summary.levels}\n"
        f"入场结构：{summary.entry}\n"
        f"建议：{summary.action}"
    )


def _positive_float(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None
