
from datetime import datetime
import math

from candidate_ranking_policy import CandidateRankingPolicy
from candidate_risk_evidence import (
    MARKET_BELOW_MA20,
    MARKET_GATE_KINDS,
    facts_level,
    is_deferral,
    is_market_gate,
    summarize,
)
from limit_up_policy import rank_limit_down, rank_limit_up


SECTION_META = (
    ("buy", "🎯", "可参与"),
    ("priority_reentry", "🟣", "优先复评"),
    ("near", "🟡", "其他待确认"),
    ("observing", "⚪", "观察中"),
    ("deferred", "⏸", "暂缓参与"),
    ("risk", "⚠️", "风险观察"),
)
SECTION_RANKS = {key: index for index, (key, _, _) in enumerate(SECTION_META)}


def _today_alert(record, at):
    alert = record.get("last_entry_alert") or {}
    try:
        stamp = datetime.fromisoformat(alert["at"])
        price = float(alert["price"])
        if (alert["date"] == at.date().isoformat() == stamp.date().isoformat()
                and stamp <= at and alert["code"] == record["code"]
                and alert["first_observed_date"] == record["first_observed_date"]
                and alert.get("delivery_status", "sent") == "sent"
                and math.isfinite(price) and price > 0):
            return alert
    except (ValueError, TypeError, KeyError):
        pass
    return None


def _price(value):
    try:
        return f"{float(value):.2f}" if math.isfinite(float(value)) and float(value) > 0 else "--"
    except (TypeError, ValueError):
        return "--"


def _state_for(record):
    state = record.get("state")
    if state in {"OBSERVING", "NEAR_ENTRY", "BUY_CANDIDATE", "ELIMINATED"}:
        return state
    return {
        "ready": "NEAR_ENTRY",
        "expired": "ELIMINATED",
        "eliminated": "ELIMINATED",
    }.get(record.get("status"), "OBSERVING")


def _canonical_destination(strategy):
    return {
        "PRE_BREAKOUT": "PRE_BREAKOUT / 启动前潜力",
        "LEADER": "LEADER / 强势龙头",
        "LIMIT_UP_CONTINUATION": "LIMIT_UP_CONTINUATION / 涨停持续观察",
    }.get(strategy, f"{strategy} / 未分类")


def _contains_risk_text(record):
    evidence = " ".join(str(item) for item in (record.get("risk_evidence") or []))
    reason = f"{record.get('reason') or ''} {evidence}"
    return any(token in reason for token in (
        "风险未解除", "突破下杀", "突破失败", "高位派发", "派发风险",
        "连续2轮", "不晋级", "趋势向下", "趋势走弱", "破位",
    ))


def _is_risk(record):
    # 新缓存：只认结构化事实，severity=high 才是真正的风险观察。
    if "risk_facts" in record:
        facts = record.get("risk_facts") or []
        stock_facts = [
            item for item in facts
            if isinstance(item, dict)
            and str(item.get("kind") or "").upper() not in MARKET_GATE_KINDS
        ]
        if facts_level(stock_facts) == "high":
            return True
        return False
    # 旧缓存兜底：保持升级前的行为，等下一次复核写入 risk_facts 后自动切换。
    breakout = record.get("breakout_risk") or {}
    if not isinstance(breakout, dict):
        breakout = {}
    technical = record.get("technical_assessment") or {}
    return (
        str(record.get("market_risk") or "").upper() == "BLOCKED"
        or bool(record.get("limit_up_shrink_acceleration"))
        or bool(breakout.get("risk"))
        or bool(technical.get("trend_weak"))
        or str(technical.get("level") or "") == "风险优先"
        or _contains_risk_text(record)
    )


def _is_pending_review(record):
    return str(record.get("data_status") or "").startswith("待复核")


def _is_temporary_deferral(record):
    # 资金流持续流出是“暂停晋级”的观察级证据，不能进入优先复评最高两档。
    if record.get("_flow_blocks_promotion"):
        return True
    if "risk_facts" in record:
        return bool(record.get("limit_up_blocked")) or is_deferral(
            record.get("risk_facts") or []
        )
    if is_deferral(record.get("risk_facts") or []):
        return True
    reason = str(record.get("reason") or "")
    return (
        _is_pending_review(record)
        or bool(record.get("limit_up_blocked"))
        or "封板" in reason
        or "数据缺失" in reason
        or "数据不足" in reason
        or "暂缓" in reason
    )


def is_near_entry_ready(record):
    """个股结构已进入可跟踪区间，但不冒充完整买点。"""
    technical = record.get("technical_assessment") or {}
    strong_state = str(record.get("strong_state") or "")
    structure_rank = CandidateRankingPolicy.STRUCTURE_RANKS.get(
        str(record.get("structure_quality") or "NONE").upper(), 0
    )
    return bool(
        structure_rank >= 1
        and str(technical.get("level") or "") != "风险优先"
        and not bool(record.get("trend_weak"))
        and strong_state not in {
            "EXTENDED_CONTINUATION", "REJECTED_BREAKOUT",
            "M20_BREAK_RISK", "M5_BREAK_RISK", "DISTRIBUTION_RISK",
        }
    )


def _is_priority_reentry(record):
    technical = record.get("technical_assessment") or {}
    high_quality_setup = (
        is_near_entry_ready(record)
        and str(technical.get("level") or "") == "较强待确认"
    )
    return (
        _state_for(record) == "NEAR_ENTRY"
        and str(record.get("structure_quality") or "NONE").upper() != "NONE"
        and (
            str(record.get("highest_state") or record.get("state") or "")
            == "BUY_CANDIDATE"
            or high_quality_setup
        )
        and not _is_risk(record)
        and not _is_temporary_deferral(record)
    )


def candidate_section(record):
    """只按候选自身状态和风险分流，不让板块抬升展示层级。"""
    state = _state_for(record)
    if state == "ELIMINATED":
        return "risk"
    if _is_pending_review(record):
        return "deferred"
    if _is_risk(record):
        return "risk"
    if _is_temporary_deferral(record):
        return "deferred"
    if state == "BUY_CANDIDATE":
        return "buy"
    if _is_priority_reentry(record):
        return "priority_reentry"
    if state == "NEAR_ENTRY":
        return "near"
    return "observing"


def candidate_tier(record):
    return SECTION_RANKS[candidate_section(record)]


def _item_for(record, at):
    state = _state_for(record)
    strategy = record.get("strategy") or (
        "LIMIT_UP_CONTINUATION" if "limit" in record.get("sources", [])
        else "LEADER" if "strong" in record.get("sources", [])
        else "PRE_BREAKOUT"
    )
    destination = record.get("entry_destination") or {
        "PRE_BREAKOUT": "PRE_BREAKOUT / 启动前潜力",
        "LEADER": "LEADER / 强势龙头",
        "LIMIT_UP_CONTINUATION": "LIMIT_UP_CONTINUATION / 涨停持续观察",
    }[strategy]
    return {
        "code": record.get("code"),
        "name": record.get("name") or record.get("code"),
        "state": state,
        "strategy": strategy,
        "entry_destination": destination,
        "score": record.get("score", 0),
        "technical_assessment": record.get("technical_assessment"),
        "technical_trend_snapshot": record.get("technical_trend_snapshot"),
        "candidate_score_breakdown": record.get("candidate_score_breakdown"),
        "candidate_composite_score": record.get("candidate_composite_score"),
        "mainline_evidence": record.get("mainline_evidence"),
        "structure_quality": record.get("structure_quality"),
        "relative_strength_pct": record.get("relative_strength_pct"),
        "market_risk": record.get("market_risk"),
        "confirmation_rounds": record.get("confirmation_rounds", 0),
        "highest_state": record.get("highest_state"),
        "limit_up_blocked": record.get("limit_up_blocked", False),
        "limit_up_shrink_acceleration": record.get("limit_up_shrink_acceleration", False),
        "price": record.get("price"),
        "stop_price": record.get("stop_price"),
        "risk_line": record.get("risk_line"),
        "risk_price": record.get("risk_price"),
        "flow_window": record.get("flow_window") or [],
        "chip_line": record.get("chip_line"),
        "chip_metrics": record.get("chip_metrics"),
        "structure_evidence": record.get("structure") or record.get("reason"),
        "risk_evidence": record.get("risk_evidence") or [],
        "risk_facts": record.get("risk_facts") or [],
        "risk_level": record.get("risk_level"),
        "risk_summary": summarize(
            _display_risk_facts(record.get("risk_facts") or []),
            limit=2,
            include_detail=True,
        ),
        "promotion_blockers": record.get("promotion_blockers") or [],
        "reason": record.get("reason"),
        "last_reviewed_date": record.get("last_reviewed_date"),
        "entry_confirmed_at": record.get("entry_confirmed_at"),
        "expanded": False,
    }


def _display_risk_facts(facts):
    """大盘 M20 门控已在报告节首统一说明，逐股行不再重复同一句。"""
    items = [item for item in (facts or []) if isinstance(item, dict)]
    specific = [
        item for item in items
        if str(item.get("kind") or "").upper() != MARKET_BELOW_MA20
    ]
    return specific or items


def build_observation_view(pool, at=None, page=1, expanded=False):
    at = at or datetime.now()
    view = {
        "focus_lines": [], "badges": {}, "ranks": {}, "buy_count": 0,
        "ready_count": 0, "has_pool": pool is not None, "items": [],
        "groups": {}, "sections": {key: [] for key, _, _ in SECTION_META},
        "section_counts": {key: 0 for key, _, _ in SECTION_META},
        "page": max(1, int(page)), "page_count": 1,
        "expanded": bool(expanded),
    }
    if pool is None:
        return view
    if getattr(pool, "load_error", None):
        view["focus_lines"] = [f"⚠️ 买点状态不可用：{pool.load_error}"]
        return view

    alerts, withdrawn, active_items = [], [], []
    labels = {"eliminated": "已淘汰", "expired": "观察到期"}
    for record in list(pool.records.values()):
        code = record["code"]
        alert = _today_alert(record, at)
        state = _state_for(record)
        active = state != "ELIMINATED"
        reviewed = record.get("data_status", "已复核") == "已复核"
        if active and reviewed and alert:
            badge, rank = f"📋【今日曾提醒 {alert['at'][11:16]}·非当前买点】", 0
            alerts.append((record, alert))
        elif not active:
            state_label = labels.get(record.get("status"), "待复核")
            badge, rank = f"⚠️【{state_label}】", 6
            if alert:
                withdrawn.append(f"⚠️ 今日曾触发 {record['name']}({code})｜现{state_label}，请重新确认")
        else:
            section = candidate_section(record)
            icon, label = next((icon, label) for key, icon, label in SECTION_META if key == section)
            badge, rank = f"{icon}【{label}】", candidate_tier(record)
            item = _item_for(record, at)
            item["display_section"] = section
            active_items.append(item)
            view["sections"][section].append(item)
            if not reviewed and alert:
                withdrawn.append(f"⚠️ 今日曾触发 {record['name']}({code})｜现待复核，请重新确认")
        view["badges"][code] = badge
        view["ranks"][code] = rank

    for key, _, _ in SECTION_META:
        view["sections"][key].sort(key=_candidate_sort_key)
        view["section_counts"][key] = len(view["sections"][key])
    view["groups"] = view["sections"]
    view["buy_count"] = len(alerts)
    view["ready_count"] = (
        view["section_counts"]["priority_reentry"] + view["section_counts"]["near"]
    )

    lines = [f"📋 今日提醒记录 · {len(alerts)}只（非当前买点）"]
    for record, alert in sorted(alerts, key=lambda pair: (pair[1]["at"], pair[0]["code"]), reverse=True):
        lines.append(f"📋 {record['name']}({record['code']}) | {alert['at'][11:16]}触发{_price(alert['price'])} | 历史失效参考{_price(alert.get('stop_price'))}")
    if not alerts:
        lines.append("⚪ 暂无今日盘中提醒记录")
    lines.append("记录仅表示当时发送过提醒，并非当前仍可买入；以触发时间为准")
    lines.extend(withdrawn)
    lines.append("涨停附近只观察、不发新买点提醒；回落后须重新确认结构与承接，不是开板即买点")
    for key, icon, label in SECTION_META:
        rows = view["sections"][key]
        lines.append(f"{icon} {label} · {len(rows)}只")
        for row in rows[:8]:
            suffix = "｜待当日复评" if key == "priority_reentry" else ""
            lines.append(
                f"{icon} {row['name']}({row['code']}) | 日线{row.get('last_reviewed_date') or '--'}{suffix}"
            )
        if len(rows) > 8:
            lines.append(f"其余{len(rows) - 8}只候选见「🔎 持续观察池」")

    total = len(active_items)
    page_size = 8
    view["page_count"] = max(1, math.ceil(total / page_size))
    view["page"] = min(view["page"], view["page_count"])
    start = (view["page"] - 1) * page_size
    active_items.sort(key=_candidate_sort_key)
    view["items"] = active_items[start:start + page_size]
    view["focus_lines"] = lines
    return view


def build_limit_views(up_rows, down_rows):
    return {
        "limit_up": rank_limit_up(up_rows or []),
        "limit_down": rank_limit_down(down_rows or []),
        "expanded": False,
    }


def prioritize_stocks(rows, view):
    return sorted(rows, key=lambda stock: view["ranks"].get(stock.get("code"), 3))


def decorate_stock(text, stock, view):
    if not view["has_pool"]:
        return text
    badge = view["badges"].get(stock.get("code"), "⚪【筛选命中·未确认】")
    assessment = stock.get("technical_assessment") or {}
    if not assessment:
        return f"{badge} {text}｜统一评估待重算"
    technical_score = assessment.get("technical_score", 0)
    structure = stock.get("structure_quality") or "待评估"
    suffix = f"｜技{technical_score}/100｜{structure}"
    composite = stock.get("candidate_composite_score")
    breakdown = stock.get("candidate_score_breakdown") or {}
    if hasattr(breakdown, "to_dict"):
        breakdown = breakdown.to_dict()
    if composite is not None:
        if isinstance(breakdown, dict) and breakdown:
            ceiling = int(breakdown.get("score_ceiling") or 100)
            missing = breakdown.get("missing_components") or []
            suffix += (
                f"｜候选 {int(composite)}/{ceiling}"
                f"（技{int(breakdown.get('technical_points') or 0)}/35"
                f" 主{int(breakdown.get('sector_points') or 0)}/35"
                f" 角{int(breakdown.get('role_points') or 0)}/20"
                f" 信{int(breakdown.get('confidence_points') or 0)}/10"
                "；不决定档位"
            )
            if missing:
                suffix += f"；{'、'.join(str(item) for item in missing[:2])}"
            suffix += "）"
        else:
            suffix += f"｜候选 {int(composite)}/100"
    mainline = stock.get("mainline_evidence")
    if isinstance(mainline, dict):
        mainline_label = mainline.get("label") or ""
    else:
        mainline_label = getattr(mainline, "label", "") or ""
    if mainline_label:
        suffix += f"｜{mainline_label}"
    blockers = stock.get("promotion_blockers") or []
    if blockers:
        suffix += f"｜阻断：{'、'.join(str(item) for item in blockers[:2])}"
    return f"{badge} {text}{suffix}"


def _candidate_sort_key(item):
    return CandidateRankingPolicy.display_sort_key(item, tier=candidate_tier(item))


def indicator_color(text):
    if text.startswith("📋"):
        return "gray"
    if text.startswith("🎯"):
        return "red"
    if text.startswith(("🟡", "🟣")):
        return "blue"
    if text.startswith(("⚪", "⚠️", "⏸")) or any(indicator in text for indicator in ("RSI", "KDJ", "MACD")):
        return "gray"
    return "white"
