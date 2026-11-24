#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分层回踩锚点与追高劝阻（纯函数）。

策略文档：docs/strategies/分层回踩与分批进场执行策略.md
- 锚点分层：S 强势态锚「上行 MA20 / 前高平台」取较高者（更近、够得着）；
  N 震荡态锚 20 日低（现行口径）；W 弱势态（趋势转弱 / 大趋势向下）不提供加仓锚点。
- 深度失效线 = 止损价与 20 日低取较高者（早失效、偏保守），仅用于失效判定，
  不是买入目标。
- 追高劝阻：3 日累计涨幅、乖离 M20、放量大阳三个触发，命中降级为
  「等回踩锚点，不追」；只挡买入类建议，不挡风险/卖出路径。
- 锚点退化：关键输入缺失时回退 20 日低并显式标注「锚点退化（数据不足）」，
  不静默换锚。

全部纯函数、只做标量计算，不依赖 pandas / 网络 / UI，方便单测。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

# 复用 entry_structure 的口径常量，避免两套趋势/乖离判断打架
from entry_structure import BIAS_FAR_PCT, Ma20Slope, PULLBACK_NEAR_PCT, _classify_ma20_slope

# ── 参数（可调） ─────────────────────────────────────────────────────────────

ANCHOR_BAND_PCT = PULLBACK_NEAR_PCT * 100   # S 态锚带宽 ±2.5%（复用「回踩到 M20 附近」容差）
LOW20_BAND_PCT = 1.5                        # N 态锚带宽 ±1.5%（沿用现行可补区间口径）
CHASE_3D_GAIN_PCT = 12.0                    # 追高劝阻：近 3 个交易日累计涨幅（经验值，未经回测）
CHASE_YANG_PCT = 5.0                        # 追高劝阻：放量大阳单日涨幅（经验值，未经回测）
CHASE_YANG_VOLUME_RATIO = 1.5               # 追高劝阻：放量大阳量比（与入场放量标准同值）

STATE_STRONG = "S"
STATE_NORMAL = "N"
STATE_WEAK = "W"

KIND_MA20 = "MA20"
KIND_PRIOR_HIGH = "PRIOR_HIGH"
KIND_LOW20 = "LOW20"
KIND_NONE = "NONE"

_LABELS = {
    KIND_MA20: "上行M20",
    KIND_PRIOR_HIGH: "前高平台",
    KIND_LOW20: "20日低",
    KIND_NONE: "无锚",
}


@dataclass(frozen=True)
class PullbackAnchor:
    """分层回踩锚点结论。

    state: S 强势 / N 震荡 / W 弱势（无加仓锚点）。
    price: 锚价（0 = 无锚）。band_pct: 锚带宽（%）。
    invalidation: 深度失效线（max(止损价, 20日低)），仅失效判定用。
    deep_reference: 20 日低，仅展示用（与失效线区分）。
    degraded: 是否因数据不足退化（回退 20 日低锚并标注）。
    """

    state: str
    kind: str
    price: float
    band_pct: float
    invalidation: float
    deep_reference: float
    degraded: bool = False
    reasons: List[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return _LABELS.get(self.kind, self.kind)

    @property
    def ready(self) -> bool:
        return self.price > 0

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "kind": self.kind,
            "label": self.label,
            "price": self.price,
            "band_pct": self.band_pct,
            "invalidation": self.invalidation,
            "deep_reference": self.deep_reference,
            "degraded": self.degraded,
            "reasons": list(self.reasons),
        }


def assess_pullback_anchor(
    *,
    price: Optional[float],
    ma20: Optional[float],
    ma20_prev: Optional[float],
    prior_high: Optional[float],
    low20: Optional[float],
    stop_price: float = 0.0,
    relative_strength: Optional[float] = None,
    trend_weak: bool = False,
    major_trend_down: bool = False,
) -> PullbackAnchor:
    """按趋势状态分层选出回踩锚点。

    S 判定（三者齐备）：M20 上行（entry_structure 同口径）+ 现价 > M20
    + 近 20 日强于大盘（relative_strength > 0）。
    - 锚1：上行 MA20；锚2：前高平台（仅当 prior_high <= 现价，即突破结构完好、
      前高是下方支撑；若价格已跌回前高之下，前高变阻力、不再是回踩目标）。
      取较高者——更近、够得着，治「强势股回踩价偏低等不到」。
    - 深度失效线 = max(stop_price, low20)，比止损价更早失效（偏保守）。

    N：锚 = 20 日低（现行口径），带宽 ±1.5%。

    W（trend_weak 或大趋势向下）：不提供加仓锚点，风险路径优先。

    相对强弱缺失时不判 S：宁可退化为 N 锚并标注，也不静默按强势处理。
    """
    price_v = _positive(price)
    low20_v = _positive(low20)
    stop_v = _positive(stop_price)
    deep_ref = low20_v or 0.0
    invalidation = max(value for value in (stop_v, low20_v) if value is not None) if (stop_v or low20_v) else 0.0

    if trend_weak or major_trend_down:
        return PullbackAnchor(
            state=STATE_WEAK, kind=KIND_NONE, price=0.0, band_pct=0.0,
            invalidation=invalidation, deep_reference=deep_ref,
            reasons=["趋势转弱或大趋势向下，不提供回踩加仓锚点"],
        )

    if price_v is None or low20_v is None:
        return PullbackAnchor(
            state=STATE_NORMAL, kind=KIND_NONE, price=0.0, band_pct=0.0,
            invalidation=invalidation, deep_reference=deep_ref,
            degraded=True, reasons=["锚点退化（数据不足）：现价或20日低缺失，不给锚点"],
        )

    ma20_v = _positive(ma20)
    ma20_prev_v = _positive(ma20_prev)
    if ma20_v is None or ma20_prev_v is None:
        return PullbackAnchor(
            state=STATE_NORMAL, kind=KIND_LOW20, price=low20_v,
            band_pct=LOW20_BAND_PCT, invalidation=invalidation,
            deep_reference=deep_ref, degraded=True,
            reasons=["锚点退化（数据不足）：MA20 或斜率参照缺失，回退20日低锚"],
        )

    slope_up = _classify_ma20_slope(ma20_v, ma20_prev_v) == Ma20Slope.UP
    strength_known = relative_strength is not None
    strong = (
        slope_up
        and price_v > ma20_v
        and strength_known
        and relative_strength > 0
    )

    if strong:
        candidates = [(ma20_v, KIND_MA20)]
        prior_high_v = _positive(prior_high)
        if prior_high_v is not None and prior_high_v <= price_v:
            candidates.append((prior_high_v, KIND_PRIOR_HIGH))
        anchor_price, kind = max(candidates, key=lambda item: item[0])
        reasons = ["M20上行、现价站上M20、近20日强于大盘"]
        if kind == KIND_PRIOR_HIGH:
            reasons.append("前高平台是下方支撑（突破结构完好），取较高者为锚")
        return PullbackAnchor(
            state=STATE_STRONG, kind=kind, price=anchor_price,
            band_pct=ANCHOR_BAND_PCT, invalidation=invalidation,
            deep_reference=deep_ref, reasons=reasons,
        )

    reasons = []
    if not slope_up:
        reasons.append("M20未上行")
    if price_v <= ma20_v:
        reasons.append("现价未站上M20")
    if not strength_known:
        reasons.append("锚点退化（数据不足）：相对强弱缺失，未按强势处理")
    elif relative_strength <= 0:
        reasons.append("近20日未强于大盘")
    return PullbackAnchor(
        state=STATE_NORMAL, kind=KIND_LOW20, price=low20_v,
        band_pct=LOW20_BAND_PCT, invalidation=invalidation,
        deep_reference=deep_ref,
        degraded=not strength_known,
        reasons=reasons or ["未满足强势条件"],
    )


def chase_blocker(
    change_3d_pct: Optional[float] = None,
    bias_pct: Optional[float] = None,
    change_pct: Optional[float] = None,
    volume_ratio: Optional[float] = None,
) -> Optional[str]:
    """追高劝阻：命中任一返回劝阻理由，否则 None。

    只用于买入类建议的降级（「等回踩锚点，不追」），不作用于风险/卖出路径。
    阈值为经验值（策略文档参数表），未经回测；缺数据的触发项跳过不猜。
    """
    if change_3d_pct is not None and change_3d_pct >= CHASE_3D_GAIN_PCT:
        return f"近3日累计涨幅 {change_3d_pct:.1f}%，等回踩锚点，不追"
    if bias_pct is not None and bias_pct >= BIAS_FAR_PCT * 100:
        return f"乖离 M20 达 {bias_pct:.1f}%，等回踩锚点，不追"
    if (
        change_pct is not None
        and volume_ratio is not None
        and change_pct >= CHASE_YANG_PCT
        and volume_ratio >= CHASE_YANG_VOLUME_RATIO
    ):
        return (
            f"放量大阳（{change_pct:+.1f}%／量比 {volume_ratio:.1f}），"
            "等回踩锚点，不追"
        )
    return None


def format_anchor_line(anchor_dict: Optional[dict], stop_price: float = 0.0) -> str:
    """逐股明细/通知的锚点展示行；无有效锚时返回空串。

    格式（策略文档显示语义）：直接给回踩买入区间，不让用户算：
    `回踩买点 14.04~14.76（前高平台 14.40）（第1/2批）｜失效 14.05｜20日低 11.04（不是买点）`
    """
    anchor = anchor_dict or {}
    try:
        anchor_price = float(anchor.get("price") or 0)
    except (TypeError, ValueError):
        return ""
    if anchor_price <= 0:
        return ""
    try:
        band_pct = float(anchor.get("band_pct") or 0)
        invalidation = float(anchor.get("invalidation") or 0)
        deep_ref = float(anchor.get("deep_reference") or 0)
    except (TypeError, ValueError):
        return ""
    lower = anchor_price * (1 - band_pct / 100)
    upper = anchor_price * (1 + band_pct / 100)
    parts = [
        f"回踩买点 {lower:.2f}~{upper:.2f}"
        f"（{anchor.get('label') or '锚'} {anchor_price:.2f}）（第1/2批）"
    ]
    if invalidation > 0:
        parts.append(f"失效 {invalidation:.2f}")
    if deep_ref > 0 and abs(deep_ref - invalidation) > 1e-9:
        parts.append(f"20日低 {deep_ref:.2f}（不是买点）")
    if anchor.get("degraded"):
        parts.append("锚点退化（数据不足）")
    return "｜".join(parts)


def _positive(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None
