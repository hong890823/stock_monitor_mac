# -*- coding: utf-8 -*-

from dataclasses import dataclass, field
from datetime import datetime
import math
from typing import List, Mapping

from candidate_risk_evidence import is_market_gate
from observation_ui import _candidate_sort_key, _is_pending_review, candidate_section
from alert_push_policy import TODAY_SIGNAL_KINDS, TODAY_SIGNAL_SIGNAL_TYPES


TOP_SECTIONS = ("buy", "priority_reentry")
NEAR_BUY_SECTIONS = TOP_SECTIONS
NEAR_BUY_LABELS = {
    "buy": "可择机",
    "priority_reentry": "优先复评",
    "near": "临近买点",
}

# 选股「今日信号」：被投递分类降级但有操作价值的当日信号（含结局标注）
TODAY_SIGNAL_LABELS = {
    "FIRST_BOARD_RECLAIM_OBSERVATION": "首板转强观察",
    "放量突破": "放量突破",
    "回踩支撑": "回踩买点",
    "IGNITION": "点火观察",
    "IGNITION_OUTCOME": "点火结果",
    "OBSERVATION_ENTRY": "买点确认",
}

# 买点语义的信号行：命中尾盘复核映射时追加「尾盘复核」标注（2026-11-30）
BUY_POINT_KEYS = {"OBSERVATION_ENTRY", "回踩支撑", "放量突破"}
_REVIEW_STATUS_LABELS = {"valid": "仍成立", "invalidated": "已失效"}


@dataclass
class SelectionSections:
    promoted: List[str]
    near_entry: List[str]
    observing: List[str]
    today_alerts: List[str]
    promoted_count: int
    near_entry_count: int
    observing_count: int
    today_alert_count: int
    priority_reentry: List[str] = field(default_factory=list)
    temporarily_deferred: List[str] = field(default_factory=list)
    risk: List[str] = field(default_factory=list)
    priority_reentry_count: int = 0
    temporarily_deferred_count: int = 0
    risk_count: int = 0


@dataclass
class SelectionPage:
    rows: List[str]
    actionable_rows: List[str]
    pool_count: int
    actionable_count: int
    deferred_count: int
    risk_count: int
    market_gate_count: int
    today_signal_rows: List[str] = field(default_factory=list)
    today_signal_count: int = 0


def _candidate_state(record):
    state = record.get("state")
    if state:
        return state
    if record.get("entry_confirmed_at"):
        return "BUY_CANDIDATE"
    return "NEAR_ENTRY" if record.get("status") == "ready" else "OBSERVING"


def _is_visible(record):
    return (
        (record.get("data_status") == "已复核" or _is_pending_review(record))
        and record.get("status") in {None, "observing", "ready"}
        and _candidate_state(record) != "ELIMINATED"
    )


def _compact_reason(reason, limit=28):
    text = str(reason or "").split("；", 1)[0].strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _line(record, icon):
    price = record.get("price")
    price_text = f"{price:.2f}" if isinstance(price, (int, float)) else "--"
    rounds = record.get("confirmation_rounds", 0)
    detail = record.get("risk_summary") or _compact_reason(record.get("reason"))
    suffix = f"｜{detail}" if detail else ""
    return (
        f"{icon} {record.get('name', record.get('code', '--'))}({record.get('code', '--')})"
        f"｜¥{price_text}｜确认{rounds}轮{suffix}"
    )


def _near_buy_line(record, section):
    price = record.get("price")
    try:
        value = float(price)
        price_text = f"¥{value:.2f}" if math.isfinite(value) else "¥--"
    except (TypeError, ValueError):
        price_text = "¥--"
    label = NEAR_BUY_LABELS[section]
    if _market_gate(record) or bool(record.get("_environment_blocked")):
        label += "（市场暂停）"
    return (
        f"• {record.get('name', record.get('code', '--'))}"
        f"({record.get('code', '--')})｜{price_text}"
        f"｜{label}"
    )


def _market_gate(record):
    return is_market_gate(record.get("risk_facts") or [])


def _today_signal_label(record, key_field):
    kind = str(record.get("kind") or "")
    phase = str(record.get("phase") or "")
    result = str(record.get("result") or "")
    if key_field == "IGNITION":
        return "点火确认" if phase == "confirm" else "点火观察"
    if key_field == "IGNITION_OUTCOME":
        return "点火确认" if result == "confirmed" else "点火回落"
    return TODAY_SIGNAL_LABELS.get(key_field, key_field or "信号")


def build_today_signal_rows(records, at=None, entry_reviews=None) -> tuple:
    """聚合当日提醒记录中的可操作观察信号，每只股票取最新一条。

    records：alert_history 记录列表（含 kind/signal_type/at 等字段）。
    entry_reviews：当日买点回执的尾盘复核映射 {code: "valid"|"invalidated"}
    （来自 ObservationPool.entry_review_statuses），买点语义行（BUY_POINT_KEYS）
    命中时追加「尾盘复核：仍成立/已失效」标注；默认 None 保持旧行为。
    返回 (行文本列表, 去重后的股票数)；行文 `⚡ 名称(代码)｜标签｜HH:MM`。
    """
    today = (at or datetime.now()).date().isoformat()
    latest = {}
    for record in records or []:
        if not isinstance(record, Mapping):
            continue
        stamp = str(record.get("at") or "")
        if stamp[:10] != today:
            continue
        kind = str(record.get("kind") or "")
        signal_type = str(record.get("signal_type") or "")
        if kind in TODAY_SIGNAL_KINDS:
            key_field = kind
        elif kind == "INTRADAY_SIGNAL" and signal_type in TODAY_SIGNAL_SIGNAL_TYPES:
            key_field = signal_type
        else:
            continue
        code = str(record.get("code") or "")
        if not code:
            continue
        previous = latest.get(code)
        if previous is None or stamp >= previous[0]:
            latest[code] = (stamp, record, key_field)
    rows = []
    for stamp, record, key_field in sorted(
        latest.values(), key=lambda item: item[0], reverse=True,
    ):
        code = str(record.get("code") or "")
        name = str(record.get("name") or code)
        hhmm = stamp[11:16] if len(stamp) >= 16 else ""
        label = _today_signal_label(record, key_field)
        if key_field in BUY_POINT_KEYS:
            review = (entry_reviews or {}).get(code)
            review_label = _REVIEW_STATUS_LABELS.get(str(review or ""))
            if review_label:
                label = f"{label}｜尾盘复核：{review_label}"
        rows.append(f"⚡ {name}({code})｜{label}｜{hhmm}".rstrip("｜"))
    return rows, len(rows)


def build_selection_page(
    records: Mapping[str, Mapping],
    today_signal_rows=None,
    today_signal_count=0,
) -> SelectionPage:
    """只构建最高两档：可参与与优先复评；低档股票不进入选股页。"""
    visible = [dict(record) for record in records.values() if _is_visible(record)]
    deferred = sorted(
        [record for record in visible if candidate_section(record) == "deferred"],
        key=_candidate_sort_key,
    )
    risk = sorted(
        [record for record in visible if candidate_section(record) == "risk"],
        key=_candidate_sort_key,
    )
    market_gate_count = sum(1 for record in visible if _market_gate(record))
    ordered = []
    for record in visible:
        section = candidate_section(record)
        if section in TOP_SECTIONS:
            ordered.append((TOP_SECTIONS.index(section), record))
    ordered.sort(key=lambda item: (item[0], _candidate_sort_key(item[1])))
    actionable_rows = [
        _near_buy_line(record, TOP_SECTIONS[index])
        for index, record in ordered
    ]
    if actionable_rows:
        rows = actionable_rows
    elif market_gate_count:
        rows = ["暂无最高档候选（市场门控暂停）"]
    else:
        rows = ["暂无最高档候选"]
    return SelectionPage(
        rows=rows,
        actionable_rows=actionable_rows,
        pool_count=len(visible),
        actionable_count=len(actionable_rows),
        deferred_count=len(deferred),
        risk_count=len(risk),
        market_gate_count=market_gate_count,
        today_signal_rows=list(today_signal_rows or []),
        today_signal_count=int(today_signal_count or 0),
    )


def build_near_buy_rows(records: Mapping[str, Mapping]) -> List[str]:
    """只返回最高两档候选，不暴露档位说明。

    观察、临近、暂缓、风险和历史提醒都继续留在后台状态与完整报告里。
    选股二级页只展示「可参与」与「优先复评」，避免弱信号占据菜单。
    """
    visible = [dict(record) for record in records.values() if _is_visible(record)]
    ordered = []
    for record in visible:
        section = candidate_section(record)
        if section in NEAR_BUY_SECTIONS:
            ordered.append((NEAR_BUY_SECTIONS.index(section), record))
    ordered.sort(key=lambda item: (item[0], _candidate_sort_key(item[1])))
    return [
        _near_buy_line(record, NEAR_BUY_SECTIONS[index])
        for index, record in ordered
    ]


def _ordered(records):
    return sorted(records, key=lambda record: _candidate_sort_key(record))


def _today_sent_alert(record, today, at=None):
    alert = record.get("last_entry_alert")
    if (
        not isinstance(alert, dict)
        or alert.get("delivery_status", "sent") != "sent"
    ):
        return None
    try:
        price = float(alert.get("price"))
        stamp = datetime.fromisoformat(str(alert.get("at") or ""))
    except (TypeError, ValueError):
        return None
    if (
        alert.get("date") != today
        or stamp.date().isoformat() != today
        or (at is not None and stamp > at)
        or alert.get("code") != record.get("code")
        or alert.get("first_observed_date") != record.get("first_observed_date")
        or not math.isfinite(price)
        or price <= 0
    ):
        return None
    return alert


def build_selection_sections(
    records: Mapping[str, Mapping],
    at: datetime,
    per_group: int = 8,
) -> SelectionSections:
    if per_group < 0:
        raise ValueError("per_group 不能为负数")

    visible = [dict(record) for record in records.values() if _is_visible(record)]
    by_section = {
        key: [] for key in (
            "buy", "priority_reentry", "near", "observing", "deferred", "risk"
        )
    }
    for record in visible:
        by_section[candidate_section(record)].append(record)
    for rows in by_section.values():
        rows[:] = _ordered(rows)

    today = at.strftime("%Y-%m-%d")
    today_alerts = []
    for record in visible:
        alert = _today_sent_alert(record, today, at=at)
        if alert is not None:
            today_alerts.append(_line(record, "📋"))

    def lines(key, icon):
        return [_line(record, icon) for record in by_section[key][:per_group]]

    return SelectionSections(
        promoted=lines("buy", "🎯"),
        near_entry=lines("near", "🟡"),
        observing=lines("observing", "⚪"),
        today_alerts=today_alerts[:per_group],
        promoted_count=len(by_section["buy"]),
        near_entry_count=len(by_section["near"]),
        observing_count=len(by_section["observing"]),
        today_alert_count=len(today_alerts),
        priority_reentry=lines("priority_reentry", "🟣"),
        temporarily_deferred=lines("deferred", "⏸"),
        risk=lines("risk", "⚠️"),
        priority_reentry_count=len(by_section["priority_reentry"]),
        temporarily_deferred_count=len(by_section["deferred"]),
        risk_count=len(by_section["risk"]),
    )
