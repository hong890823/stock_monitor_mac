"""重大风险预警：ST/风险警示、立案调查、行政处罚等。

为什么单独一层：公司治理扫描（fundamentals.scan_announcements）只看最近 180 天，
用来解释「近期公告」。但立案调查到被实施风险警示可能隔半年以上，等 ST 落地时
原始立案公告已经掉出窗口，报告就会只剩一条「风险警示」，看不出前因。

这里做三件事：

1. 用行情简称识别 ST / *ST / 退市整理，不依赖公告接口；
2. 对立案、处罚、风险警示、资金占用、违规担保等重大合规事项按 730 天回溯；
3. 识别后续的结案/撤销公告，避免把已经解除的事项一直当未决风险。

输出只用于展示与健康分级：不直接改评分，不生成买卖指令。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

# 重大合规事项的回溯窗口。立案到风险警示常跨半年，180 天不够。
MAJOR_WINDOW_DAYS = 730

ST_OTHER = "ST_OTHER"
ST_DELISTING = "ST_DELISTING"
DELISTING = "DELISTING"
RISK_WARNING = "RISK_WARNING"
INVESTIGATION = "INVESTIGATION"
PENALTY = "PENALTY"
MARKET_BAN = "MARKET_BAN"
FUND_OCCUPATION = "FUND_OCCUPATION"
GUARANTEE = "GUARANTEE"
AUDIT = "AUDIT"
FREEZE = "FREEZE"
OTHER = "OTHER"

_KIND_LABELS = {
    ST_OTHER: "其他风险警示（ST）",
    ST_DELISTING: "退市风险警示（*ST）",
    DELISTING: "退市/终止上市",
    RISK_WARNING: "风险警示",
    INVESTIGATION: "立案调查",
    PENALTY: "行政处罚",
    MARKET_BAN: "市场禁入",
    FUND_OCCUPATION: "资金占用",
    GUARANTEE: "违规担保",
    AUDIT: "审计意见非标",
    FREEZE: "股份/账户冻结",
    OTHER: "重大合规事项",
}

# 顺序有意义：先识别更具体的风险警示类型，再落到泛化关键词。
_TITLE_RULES: List[Tuple[str, str]] = [
    ("退市风险警示", ST_DELISTING),
    ("其他风险警示", ST_OTHER),
    ("风险警示", RISK_WARNING),
    ("终止上市", DELISTING),
    ("退市整理", DELISTING),
    ("退市", DELISTING),
    ("立案", INVESTIGATION),
    ("行政处罚", PENALTY),
    ("处罚决定", PENALTY),
    ("事先告知书", PENALTY),
    ("市场禁入", MARKET_BAN),
    ("资金占用", FUND_OCCUPATION),
    ("违规担保", GUARANTEE),
    ("公开谴责", OTHER),
    ("纪律处分", OTHER),
    ("监管措施", OTHER),
    ("警示函", OTHER),
    ("无法表示意见", AUDIT),
    ("否定意见", AUDIT),
    ("保留意见", AUDIT),
    ("冻结", FREEZE),
]

_NOTES = {
    ST_OTHER: "已被实施其他风险警示；涨跌幅限制、流动性与退市规则不同于普通股票，具体以交易所公告为准。",
    ST_DELISTING: "已被实施退市风险警示（*ST），存在终止上市风险；具体以交易所公告为准。",
    DELISTING: "涉及终止上市或退市整理，流动性与交易规则显著变化，优先核对交易所决定。",
    RISK_WARNING: "公司股票被实施风险警示，通常伴随停牌或简称变更；先核对生效日、触发原因和撤销条件。",
    INVESTIGATION: "立案调查可能持续数月到数年；未看到结案/撤销公告前按未决合规风险处理，严重时可能触发处罚、风险警示或退市。",
    PENALTY: "行政处罚可能伴随罚款、整改、风险警示甚至退市；需核对处罚决定书认定的违规事实、金额和整改期限。",
    MARKET_BAN: "市场禁入会限制相关责任人的任职与交易资格，需核对涉及人员和期限。",
    FUND_OCCUPATION: "资金占用可能触发其他风险警示；需核对占用金额、归还计划和整改期限。",
    GUARANTEE: "违规担保可能触发其他风险警示；需核对担保余额、解除安排和对净资产的影响。",
    AUDIT: "审计意见非标可能触发退市风险警示；需核对具体意见类型和涉及事项。",
    FREEZE: "股份或账户冻结可能影响控制权与流动性；需核对冻结原因、金额和解除进展。",
    OTHER: "属于重大合规事项，需打开公告原文核对事实、金额和后续处理。",
}


@dataclass
class RiskWarning:
    kind: str
    date: Optional[str]
    title: str
    note: str
    from_name: bool = False

    @property
    def label(self) -> str:
        return _KIND_LABELS.get(self.kind, "重大合规事项")


@dataclass
class RiskWarningAssessment:
    stock_name: str
    warnings: List[RiskWarning] = field(default_factory=list)
    unresolved_investigation: bool = False
    investigation_and_st_linked: bool = False

    @property
    def has_warning(self) -> bool:
        return bool(self.warnings)


def _parse_date(value: Any) -> Optional[datetime]:
    text = str(value or "")[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return None


def st_kind(name: Optional[str]) -> Optional[str]:
    """行情简称里的 ST 状态；只认前缀，避免公司名中间带 ST 被误判。"""
    normalized = str(name or "").strip().upper().replace(" ", "")
    if not normalized:
        return None
    if normalized.startswith("退"):
        return DELISTING
    if normalized.startswith("S*ST") or normalized.startswith("*ST"):
        return ST_DELISTING
    if normalized.startswith("SST") or normalized.startswith("ST"):
        return ST_OTHER
    return None


def match_kind(title: str) -> Optional[str]:
    for keyword, kind in _TITLE_RULES:
        if keyword not in title:
            continue
        # 「非经营性资金占用及其他关联资金往来情况汇总表」是定期披露，不是风险事项；
        # 只有带违规/整改/风险警示/清偿等语境时才按资金占用风险处理。
        if kind == FUND_OCCUPATION and not any(
            context in title
            for context in ("违规", "整改", "风险警示", "被占用", "清偿", "归还", "监管")
        ):
            continue
        return kind
    return None


def is_major_compliance_title(title: str) -> bool:
    """是否属于本策略接管的重大合规标题（用于避免与普通公告风险重复入列）。"""
    if match_kind(title):
        return True
    text = title or ""
    return any(k in text for k in ("结案", "终止调查", "调查终止", "不予立案", "撤销立案"))


def _resolution_dates(items: List[Any]) -> Dict[str, List[datetime]]:
    result: Dict[str, List[datetime]] = {
        "investigation": [],
        "penalty": [],
        "risk_warning": [],
        "freeze": [],
    }
    for item in items:
        title = str(getattr(item, "title", "") or "")
        date = _parse_date(getattr(item, "date", ""))
        if date is None:
            continue
        if any(k in title for k in ("结案", "终止调查", "调查终止", "不予立案", "撤销立案")):
            result["investigation"].append(date)
        if "撤销" in title and "处罚" in title:
            result["penalty"].append(date)
        if "撤销" in title and ("风险警示" in title or "ST" in title.upper()):
            result["risk_warning"].append(date)
        if "解除" in title and "冻结" in title:
            result["freeze"].append(date)
    return result


def _is_resolved(kind: str, newest: datetime, dates: Dict[str, List[datetime]]) -> bool:
    key = {
        INVESTIGATION: "investigation",
        PENALTY: "penalty",
        RISK_WARNING: "risk_warning",
        ST_OTHER: "risk_warning",
        ST_DELISTING: "risk_warning",
        FREEZE: "freeze",
    }.get(kind)
    if key is None:
        return False
    return any(day >= newest for day in dates.get(key, []))


def assess(
    stock_name: Optional[str],
    announcements: Optional[List[Any]],
    reference_date: str,
) -> RiskWarningAssessment:
    """汇总行情简称与公告里的重大风险，按「名称状态 → 风险警示 → 立案/处罚 → 其他」排序。"""
    name = str(stock_name or "").strip()
    items = list(announcements or [])
    reference = _parse_date(reference_date)

    direct = st_kind(name)
    warnings: List[RiskWarning] = []
    if direct:
        warnings.append(RiskWarning(
            kind=direct,
            date=None,
            title=f"行情简称：{name}",
            note=_NOTES.get(direct, ""),
            from_name=True,
        ))

    if reference is None:
        return RiskWarningAssessment(stock_name=name, warnings=warnings)

    resolutions = _resolution_dates(items)
    by_kind: Dict[str, Tuple[datetime, Any]] = {}
    for item in items:
        date = _parse_date(getattr(item, "date", ""))
        if date is None or date > reference:
            continue
        if (reference - date).days > MAJOR_WINDOW_DAYS:
            continue
        kind = match_kind(str(getattr(item, "title", "") or ""))
        if kind is None:
            continue
        current = by_kind.get(kind)
        if current is None or date > current[0]:
            by_kind[kind] = (date, item)

    for kind, (date, item) in by_kind.items():
        if kind in (ST_OTHER, ST_DELISTING) and direct:
            # 名称已经给出当前状态；公告只保留“风险警示”事件本身，避免重复。
            continue
        if _is_resolved(kind, date, resolutions):
            continue
        warnings.append(RiskWarning(
            kind=kind,
            date=str(getattr(item, "date", ""))[:10],
            title=str(getattr(item, "title", "") or ""),
            note=_NOTES.get(kind, ""),
        ))

    priority = {
        ST_DELISTING: 0,
        ST_OTHER: 0,
        DELISTING: 1,
        RISK_WARNING: 2,
        INVESTIGATION: 3,
        PENALTY: 4,
        MARKET_BAN: 5,
        FUND_OCCUPATION: 6,
        GUARANTEE: 7,
        AUDIT: 8,
        FREEZE: 9,
        OTHER: 10,
    }
    warnings.sort(key=lambda w: (priority.get(w.kind, 99), w.date or "9999-12-31"), reverse=False)

    investigation_open = any(
        w.kind == INVESTIGATION and not w.from_name for w in warnings
    )
    linked = bool(direct) and investigation_open
    if linked:
        for warning in warnings:
            if warning.kind == INVESTIGATION:
                warning.note = (
                    "历史立案调查未看到结案/撤销公告；与当前风险警示可能相关，"
                    "需核对公告原文。立案调查可能持续数月到数年，未结案前按未决合规风险处理。"
                )
                break

    return RiskWarningAssessment(
        stock_name=name,
        warnings=warnings,
        unresolved_investigation=investigation_open,
        investigation_and_st_linked=linked,
    )


def banner_lines(assessment: Optional[RiskWarningAssessment]) -> List[str]:
    """报告顶部置顶的风险预警；没有风险时返回空列表。"""
    if assessment is None or not assessment.has_warning:
        return []
    lines = ["⛔ 风险预警（优先看）"]
    for warning in assessment.warnings:
        if warning.from_name:
            lines.append(f"· {warning.label}：{warning.title}；{warning.note}")
        else:
            date = warning.date or "日期未知"
            lines.append(f"· {date} {warning.label}：《{warning.title}》——{warning.note}")
    conclusion = (
        "结论：风险警示/重大合规风险优先于财务评分；"
        "在风险警示未撤销、立案未结案前，不用低估值或超跌作为买入理由。"
    )
    lines.append(conclusion)
    return lines


def risk_texts(assessment: Optional[RiskWarningAssessment]) -> List[str]:
    """写进风险清单的文本；与报告顶部同源，避免两处口径不一致。"""
    if assessment is None or not assessment.has_warning:
        return []
    texts: List[str] = []
    for warning in assessment.warnings:
        if warning.from_name:
            texts.append(f"风险警示：{warning.title}，{warning.label}")
        else:
            texts.append(
                f"公告提示：{warning.label}——{warning.title}（{warning.date or '日期未知'}）"
            )
    return texts


class RiskWarningPolicy:
    """函数式实现的类门面，便于调用方按 `RiskWarningPolicy.assess` 使用。"""

    MAJOR_WINDOW_DAYS = MAJOR_WINDOW_DAYS
    st_kind = staticmethod(st_kind)
    match_kind = staticmethod(match_kind)
    is_major_compliance_title = staticmethod(is_major_compliance_title)
    assess = staticmethod(assess)
    banner_lines = staticmethod(banner_lines)
    risk_texts = staticmethod(risk_texts)
