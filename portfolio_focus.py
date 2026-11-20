"""Pure holdings focus policy; focus is a review priority, never an order."""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from types import SimpleNamespace

from portfolio_addition import rank_addition_candidates
from portfolio_priority import decision_for_result, number, sort_key


_FUNDING_FIELDS = (
    "total_capital", "available_capital", "max_position_pct", "initial_entry_pct",
)
_SCORE_FIELDS = (
    "composite_score", "technical_score", "fundamental_score", "yearly_score",
    "monthly_score", "weekly_score", "position_pct_before",
)


def _get(item, key, default=None):
    return item.get(key, default) if isinstance(item, Mapping) else getattr(item, key, default)


def _holdings(positions):
    if isinstance(positions, Mapping):
        positions = positions.get("positions")
    return [item for item in positions or () if number(item.get("quantity")) > 0]


def _by_code(items):
    if isinstance(items, Mapping):
        return {str(code): item for code, item in items.items()}
    return {str(_get(item, "code", "")): item for item in items or ()}


def _candidate(rec, code):
    if rec is None:
        return None, "加仓未评估，等待完整评估，不据此新增配置"
    if _get(rec, "diagnostics_available") is not True:
        return None, "结构化诊断缺失，原评估不能直接升级重点"
    if _get(rec, "assessment_error") is not False or _get(rec, "error"):
        return None, "评估异常或错误状态缺失，等待重新核实"
    for field, label in (
        ("missing", "评估数据缺失"), ("signal_blockers", "入场条件未通过"),
        ("data_issues", "数据存在问题"), ("capital_issues", "资金/仓位未核实或受限"),
    ):
        issues = _get(rec, field)
        if not isinstance(issues, (tuple, list)):
            return None, f"{label}：诊断字段缺失或无效"
        if issues:
            return None, f"{label}，暂不列入重点"
    if _get(rec, "warnings") or _get(rec, "warning"):
        return None, "评估仍有警告待核实，暂不列入重点"
    if _get(rec, "probe") is not False:
        return None, "试错或普通加仓资格未确认，不列普通加仓重点"
    if _get(rec, "selected") is not True:
        return None, "普通加仓条件未通过，继续观察"
    if number(_get(rec, "shares")) < 100:
        return None, "普通加仓参考数量不足一手，继续观察"
    scores = {field: number(_get(rec, field), float("nan")) for field in _SCORE_FIELDS}
    if not all(math.isfinite(value) for value in scores.values()):
        return None, "候选评分或仓位数据缺失，无法可靠排序"
    if scores["composite_score"] < 70 or scores["technical_score"] < 65:
        return None, "候选评分未达到既有排序门槛，继续观察"
    return SimpleNamespace(code=code, selected=True, shares=number(_get(rec, "shares")), **scores), ""


def build_focus_plan(positions, results, evaluations, now, limit=3) -> dict:
    """Keep every positive holding; unavailable result evidence pauses the portfolio.

    Inputs accept a positions list (or portfolio mapping), result dictionaries and
    recommendation objects/dictionaries, either in lists or keyed by code. Missing
    evaluations stay observable, never qualifying by an old selected flag alone.
    Eligible focus names retained during a portfolio pause are observation only.
    """
    as_of = now.date().isoformat()
    results_by_code = _by_code(results)
    evaluations_by_code = _by_code(evaluations)
    items = []
    candidates = []
    risk_keys = {}
    paused = False
    for holding in _holdings(positions):
        code = str(holding.get("code") or "")
        item = dict(code=code, name=str(holding.get("name") or code), group="observe", reason="")
        result = results_by_code.get(code)
        if not isinstance(result, Mapping) or not result:
            paused = True
            item["reason"] = "持仓分析缺失，组合暂停；等待行情与技术证据核实"
        else:
            decision = decision_for_result(
                dict(result, code=code, quantity=holding["quantity"]), as_of=as_of,
            )
            if decision["order"] <= 3:
                paused = True
                item["group"] = "risk"
                item["reason"] = decision["reason"]
                if result.get("fundamental_level") == "ALERT":
                    item["reason"] = "基本面红灯，先核实财报/公告，暂不新增，不等于立即卖出"
                    if decision["order"] < 3:
                        item["reason"] += "；" + decision["reason"]
                risk_keys[code] = sort_key(decision)
            else:
                candidate, reason = _candidate(evaluations_by_code.get(code), code)
                item["reason"] = reason
                if candidate is not None:
                    candidates.append(candidate)
                    item["reason"] = "普通加仓检查通过，未列本轮重点；继续观察，不按浮亏排序"
        items.append(item)

    focus_codes = []
    for rank in range(max(0, min(3, int(limit)))):
        winner = rank_addition_candidates(candidates)
        if winner is None:
            break
        focus_codes.append(winner.code)
        candidates = [candidate for candidate in candidates if candidate.code != winner.code]
    focus_ranks = {code: rank for rank, code in enumerate(focus_codes, 1)}
    for item in items:
        if item["group"] != "risk" and item["code"] in focus_ranks:
            item["group"] = "focus"
            item["reason"] = f"重点第{focus_ranks[item['code']]}位，普通加仓检查通过，按既有候选评分排序"
            item["reason"] += "；组合暂停，仅观察，不新增配置" if paused else "；仅列跟踪重点，不代表可执行买入"
    group_order = {"risk": 0, "focus": 1, "observe": 2}
    items.sort(key=lambda item: (
        group_order[item["group"]],
        risk_keys.get(item["code"], ()) if item["group"] == "risk" else (),
        focus_ranks.get(item["code"], 0), item["code"],
    ))
    lines = ["重点持仓管理", "组合暂停：仅观察，不新增配置" if paused else "跟踪优先级，不替代交易条件复核"]
    for group, label in (("risk", "风险优先"), ("focus", "重点改善"), ("observe", "持有观察")):
        grouped = [item for item in items if item["group"] == group]
        lines.append(f"{label}：" + ("" if grouped else "暂无"))
        lines.extend(f"{item['name']}（{item['code']}）｜{item['reason']}" for item in grouped)
    return dict(date=as_of, generated_at=now.isoformat(), focus_codes=focus_codes,
                paused=paused, items=items, lines=lines)


def _numeric_token(value):
    if value is None:
        return None
    try:
        parsed = Decimal(str(value))
        if not parsed.is_finite():
            return "invalid"
        return str(parsed.normalize()) if parsed else "0"
    except InvalidOperation:
        return "invalid"


def portfolio_opportunity_fingerprint(portfolio) -> str:
    """Hash only positive quantities/costs and funding settings, never private metadata."""
    config = portfolio if isinstance(portfolio, Mapping) else {}
    positions = []
    for holding in _holdings(portfolio):
        fields = dict(code=str(holding.get("code") or ""),
                      quantity=_numeric_token(holding.get("quantity")),
                      cost=_numeric_token(holding.get("cost")))
        fields["funding"] = {
            key: _numeric_token(holding[key]) for key in _FUNDING_FIELDS if key in holding
        }
        positions.append(fields)
    positions.sort(key=lambda item: json.dumps(item, sort_keys=True))
    payload = dict(positions=positions,
                   funding={key: _numeric_token(config.get(key)) for key in _FUNDING_FIELDS})
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
