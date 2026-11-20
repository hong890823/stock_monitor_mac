# -*- coding: utf-8 -*-
"""候选风险证据。

把技术评估、入场结构、环境门控里分散的判断收敛成可展示、可排序的具体事实。
展示层只消费这里的结构化结果，不再用 reason 文本关键词猜风险。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

SEVERITY_RANK = {"none": 0, "info": 1, "watch": 2, "high": 3}

# 具体风险类型。新增类型时优先复用，避免同一件事出现多个说法。
MA20_BREAK = "MA20_BREAK"                     # 有效跌破 M20
MA20_NOT_RECLAIMED = "MA20_NOT_RECLAIMED"     # 跌破 M20 后未重新站稳
SUPPORT_BREAK = "SUPPORT_BREAK"               # 跌破 20 日支撑
BREAKOUT_FAILED = "BREAKOUT_FAILED"           # 突破后回落/突破失败
DISTRIBUTION = "DISTRIBUTION_RISK"            # 高位派发
MAJOR_TREND_DOWN = "MAJOR_TREND_DOWN"         # 日线大趋势向下
SHORT_TREND_WEAK = "SHORT_TREND_WEAK"         # 短期趋势偏弱
OVERHEATED = "OVERHEATED"                     # 高位/过热
HIGH_BIAS = "HIGH_BIAS"                       # 乖离过大
WEEKLY_WEAK = "WEEKLY_WEAK"                   # 周线弱
MONTHLY_WEAK = "MONTHLY_WEAK"                 # 月线弱
MARKET_BELOW_MA20 = "MARKET_BELOW_MA20"       # 大盘低于自身 M20
MARKET_BLOCKED = "MARKET_BLOCKED"             # 大盘风险等级为 BLOCKED
ENV_BLOCKED = "ENV_BLOCKED"                   # 晋级环境阻断
FLOW_OUT = "FLOW_OUT"                         # 资金窗口持续净流出
SECTOR_WEAK = "SECTOR_WEAK"                   # 所属板块明确弱势
LIMIT_SHRINK = "LIMIT_SHRINK_ACCEL"           # 涨停缩量加速（承接待确认）
TECH_RISK = "TECH_RISK"                       # 技术评估风险优先但未能细分
DATA_INCOMPLETE = "DATA_INCOMPLETE"           # 周期数据缺失

MARKET_GATE_KINDS = {
    MARKET_BELOW_MA20,
    MARKET_BLOCKED,
    ENV_BLOCKED,
}

# 只有数据不足会阻止候选继续做个股结构晋级；市场弱只否决执行。
DEFERRAL_KINDS = {DATA_INCOMPLETE}


def _text(value: Any) -> str:
    return str(value or "").strip()


def _number(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def fact(
    kind: str,
    label: str,
    detail: str = "",
    *,
    severity: str = "watch",
    blocks_promotion: bool = False,
    price: Any = None,
    reference: Any = None,
    date: str = "",
) -> Dict[str, Any]:
    """构造一条风险事实。价格/参考位保留数值，便于后续展示和排序。"""
    return {
        "kind": _text(kind).upper(),
        "label": _text(label),
        "detail": _text(detail),
        "severity": severity if severity in SEVERITY_RANK else "watch",
        "blocks_promotion": bool(blocks_promotion),
        "price": _number(price),
        "reference": _number(reference),
        "date": _text(date),
    }


def merge_facts(*groups: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """合并多组事实，按类型+细节去重，严重度高的在前。"""
    merged: List[Dict[str, Any]] = []
    seen = set()
    for group in groups:
        for item in group or []:
            if not isinstance(item, Mapping):
                continue
            kind = _text(item.get("kind")).upper()
            if not kind:
                continue
            key = (kind, _text(item.get("detail")))
            if key in seen:
                continue
            seen.add(key)
            merged.append(dict(item))
    merged.sort(key=lambda item: -SEVERITY_RANK.get(_text(item.get("severity")), 1))
    return merged


def facts_level(facts: Iterable[Mapping[str, Any]]) -> str:
    """high=有确定性风险；watch=有观察级证据；none=无。"""
    items = [item for item in (facts or []) if isinstance(item, Mapping)]
    if any(_text(item.get("severity")) == "high" for item in items):
        return "high"
    if any(
        _text(item.get("severity")) in {"high", "watch"} and item.get("blocks_promotion")
        for item in items
    ):
        return "watch"
    if items:
        return "info"
    return "none"


def blocking_facts(facts: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    return [
        dict(item) for item in (facts or [])
        if isinstance(item, Mapping) and item.get("blocks_promotion")
    ]


def hard_blocking_facts(facts: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """确定性风险：才允许把候选打回观察并清空确认轮次。"""
    return [
        item for item in blocking_facts(facts)
        if _text(item.get("severity")) == "high"
    ]


def soft_blocking_facts(facts: Iterable[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """观察级阻断：暂停晋级，但不清空已累计的确认轮次。"""
    return [
        item for item in blocking_facts(facts)
        if _text(item.get("severity")) in {"watch", "info"}
    ]


def promotion_blockers(facts: Iterable[Mapping[str, Any]], limit: int = 4) -> List[str]:
    labels = []
    for item in blocking_facts(facts):
        label = _text(item.get("label"))
        if label and label not in labels:
            labels.append(label)
    return labels[:limit]


def summarize(
    facts: Iterable[Mapping[str, Any]],
    *,
    limit: int = 2,
    include_detail: bool = True,
) -> str:
    parts = []
    for item in list(facts or [])[:limit]:
        if not isinstance(item, Mapping):
            continue
        label = _text(item.get("label"))
        detail = _text(item.get("detail"))
        if not label:
            continue
        parts.append(f"{label}（{detail}）" if include_detail and detail else label)
    return "、".join(parts)


def evidence_lines(facts: Iterable[Mapping[str, Any]], limit: int = 4) -> List[str]:
    lines = []
    for item in facts or []:
        if not isinstance(item, Mapping):
            continue
        label = _text(item.get("label"))
        detail = _text(item.get("detail"))
        if not label:
            continue
        line = f"{label}：{detail}" if detail else label
        if line not in lines:
            lines.append(line)
        if len(lines) >= limit:
            break
    return lines


def is_deferral(facts: Iterable[Mapping[str, Any]]) -> bool:
    return any(
        _text(item.get("kind")).upper() in DEFERRAL_KINDS
        for item in (facts or [])
        if isinstance(item, Mapping)
    )


def is_market_gate(facts: Iterable[Mapping[str, Any]]) -> bool:
    return any(
        _text(item.get("kind")).upper() in MARKET_GATE_KINDS
        for item in (facts or [])
        if isinstance(item, Mapping)
    )


def legacy_facts(record: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """把旧缓存里已有的判断迁移成结构化事实，不额外推断新结论。"""
    technical = record.get("technical_assessment") or {}
    trend = record.get("trend_assessment") or {}
    snapshot = record.get("technical_trend_snapshot") or {}
    high_position = record.get("high_position") or {}
    evidence = trend.get("evidence") or {}
    date = _text(record.get("last_reviewed_date"))
    price = _number(record.get("price"))
    ma20 = _number(evidence.get("ma20"))

    facts: List[Dict[str, Any]] = []

    if bool(technical.get("trend_weak")):
        facts.append(fact(
            MA20_BREAK, "有效跌破M20",
            f"收盘{price:.2f} < M20 {ma20:.2f}" if price and ma20 else _text(technical.get("reason")),
            severity="high", blocks_promotion=True, price=price, reference=ma20, date=date,
        ))
    elif int(_number(evidence.get("closes_below_ma20")) or 0) >= 2 and price and ma20 and price < ma20:
        facts.append(fact(
            MA20_NOT_RECLAIMED, "跌破M20后未重新站稳",
            f"连续{int(_number(evidence.get('closes_below_ma20')) or 0)}日收在M20下方",
            severity="high", blocks_promotion=True, price=price, reference=ma20, date=date,
        ))

    if str(high_position.get("state") or "") in {"高位派发风险", "DISTRIBUTION_RISK"}:
        facts.append(fact(
            DISTRIBUTION, "高位派发风险",
            "、".join((high_position.get("reasons") or [])[:2]),
            severity="high", blocks_promotion=True, price=price, date=date,
        ))

    major = _text(trend.get("major_trend"))
    if major.startswith("大趋势向下"):
        facts.append(fact(
            MAJOR_TREND_DOWN, "日线大趋势向下",
            "价格位于MA60下方且趋势未修复", severity="watch", blocks_promotion=True,
            price=price, date=date,
        ))
    short = _text(trend.get("short_trend"))
    if short in {"近期偏弱", "向下"} and not bool(technical.get("trend_weak")):
        facts.append(fact(
            SHORT_TREND_WEAK, "短期趋势偏弱",
            short, severity="watch", blocks_promotion=True, price=price, date=date,
        ))

    if bool(technical.get("broken_support")):
        facts.append(fact(
            SUPPORT_BREAK, "跌破20日支撑", "收盘低于近20日最低价",
            severity="high", blocks_promotion=True, price=price, date=date,
        ))
    if bool(technical.get("hot_risk")):
        hot_detail = (
            "；".join((trend.get("reasons") or [])[:2])
            or _text(technical.get("reason"))
            or "短线涨幅或位置偏高"
        )
        facts.append(fact(
            OVERHEATED, "短线高位/过热",
            hot_detail, severity="watch", blocks_promotion=False,
            price=price, date=date,
        ))
    if str(_text(technical.get("level"))) == "风险优先" and not facts:
        facts.append(fact(
            TECH_RISK, "技术评估风险优先",
            _text(technical.get("reason")), severity="watch", blocks_promotion=True,
            price=price, date=date,
        ))

    weekly = _text(snapshot.get("weekly_trend")).upper()
    monthly = _text(snapshot.get("monthly_trend")).upper()
    if weekly == "WEAK":
        facts.append(fact(
            WEEKLY_WEAK, "周线转弱", "周K走弱，仅降低仓位容忍度",
            severity="watch", blocks_promotion=True, date=date,
        ))
    if monthly == "WEAK":
        facts.append(fact(
            MONTHLY_WEAK, "月线偏弱", "月K仍弱，作为环境约束而非个股破位",
            severity="info", blocks_promotion=False, date=date,
        ))

    if record.get("benchmark_ok") is False:
        facts.append(fact(
            MARKET_BELOW_MA20, "大盘低于M20",
            "上证收盘低于自身20日均线，暂停晋级",
            severity="watch", blocks_promotion=True, date=date,
        ))
    if _text(record.get("market_risk")).upper() == "BLOCKED":
        facts.append(fact(
            MARKET_BLOCKED, "市场风险阻断", "涨跌停广度转弱",
            severity="watch", blocks_promotion=True, date=date,
        ))
    if record.get("_flow_blocks_promotion"):
        facts.append(fact(
            FLOW_OUT, "资金持续净流出", "近3个有效交易日平均净流向为负",
            severity="watch", blocks_promotion=True, date=date,
        ))
    if record.get("limit_up_shrink_acceleration"):
        facts.append(fact(
            LIMIT_SHRINK, "涨停缩量加速", "封板缩量，承接需次日确认",
            severity="watch", blocks_promotion=False, date=date,
        ))

    return merge_facts(facts)
