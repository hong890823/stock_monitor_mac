import math
from datetime import datetime
from zoneinfo import ZoneInfo


VERSION = "portfolio-priority-v1"
ORDERS = {"EXIT": 0, "REDUCE": 1, "WATCH": 2, "BUY": 4, "HOLD": 5}
LABELS = {"EXIT": "退出评估", "REDUCE": "减仓评估", "WATCH": "风险待确认", "BUY": "买入候选", "HOLD": "持有观察"}


def today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def number(value, default=0.0):
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else default
    except (TypeError, ValueError):
        return default


def evaluate(item, as_of):
    price, support, ma20 = (number(item.get(key)) for key in ("price", "support", "ma20"))
    valid = price > 0 and support > 0 and ma20 > 0
    fresh = bool(valid and as_of and item.get("quote_date") == as_of and item.get("evidence_date") == as_of)
    broken = valid and price < support * 0.995
    weak = valid and price < ma20 * 0.995
    high = item.get("high_risk") is True
    # 结构失效通道：破位防守（含 M5/M20 破位、跌回突破参考位）与派发风险。
    # 不接这条通道时，这些持仓会被判成 HOLD「继续持有观察」，与持仓分析的
    # 「减仓风险」结论互相矛盾，且从「优先处理」清单里消失。
    structural = item.get("structural_risk") is True
    confirmed = item.get("risk_confirmed") is True
    if not fresh:
        state = "WATCH"
    elif confirmed and item.get("exit_triggered") is True and (broken or high or structural):
        state = "EXIT"
    elif confirmed and (broken or high or structural):
        state = "REDUCE"
    elif broken or weak or high or structural:
        state = "WATCH"
    elif item.get("buy_approved") is True and not item.get("fundamental_alert"):
        state = "BUY"
    else:
        state = "HOLD"
    severity = (2 + min(1, max(0, 1 - price / support)) if broken else 2 if (high or structural) and valid
                else 1 + min(1, max(0, 1 - price / ma20)) if weak else 0)
    reasons = {
        "EXIT": "结构失效且风险已确认，核对退出依据与可卖数量；不因深套延后评估",
        "REDUCE": "风险已确认，评估减少风险敞口；实际卖出仍需核验可卖数量与交易限制",
        "BUY": "入场与资金检查通过，仅列候选；执行前重新核对价格、仓位和交易条件",
        "HOLD": "未触发处置条件，继续持有观察，不强行操作",
    }
    reason = reasons.get(state) or (
        "行情或技术数据缺失/日期不一致，先刷新核实，不据此生成买卖动作" if not fresh else
        "跌破支撑待确认，暂不加仓，观察能否收回；不等于立即卖出" if broken else
        "高位结构风险待确认，暂不加仓，不等于立即卖出" if high else
        "结构失效（破位防守/派发风险）待确认，暂不加仓；不等于立即卖出" if structural else
        "趋势转弱，暂不加仓，观察能否重新站稳；跌破均线不等于触发卖出"
    )
    exposure = number(price * number(item.get("quantity")))
    order = 3 if item.get("fundamental_alert") and ORDERS[state] > 2 else ORDERS[state]
    return dict(item, state=state, label=LABELS[state], fresh=fresh, severity=severity,
                exposure=max(0, exposure), order=order, reason=reason)


def sort_key(decision):
    return (decision["order"], -decision["severity"], -int(decision["fresh"]),
            -decision["exposure"], str(decision.get("code") or ""))


def rank(items, as_of):
    return sorted((evaluate(item, as_of) for item in items if number(item.get("quantity")) > 0), key=sort_key)


def summary(items, as_of):
    ranked = rank(items, as_of)
    confirmed = next((item for item in ranked if item["state"] in {"EXIT", "REDUCE"}), None)
    watch = next((item for item in ranked if item["state"] == "WATCH"), None)
    reviews = [item for item in ranked if item.get("fundamental_alert")]
    candidate = next((item for item in ranked if item["state"] == "BUY"), None)
    if confirmed:
        headline = f"当前优先事项：{confirmed['name']}｜{confirmed['label']}｜{confirmed['reason']}"
    else:
        headline = "当前优先事项：暂无已确认的买卖动作"
        if watch:
            headline += f"；优先观察{watch['name']}｜{watch['reason']}"
    review = "风险核实：" + (
        "；".join(f"{item['name']}：{item.get('fundamental_reason') or '具体原因未提供'}" for item in reviews)
        + "；先别加仓，查看最新财报或公告，不是让你马上卖出" if reviews else
        "暂无已识别的基本面红灯；未识别不代表无风险"
    )
    buy = "买入机会：" + (
        "先处理未解决风险，暂不新增" if confirmed or watch or reviews else
        f"{candidate['name']}｜{candidate['reason']}" if candidate else "暂无通过入场与资金检查的候选"
    )
    return [headline, review, buy,
            f"排序口径：{VERSION}｜风险类别→严重程度→数据确认→持仓市值降序→代码；行情/技术日期不一致不生成交易动作"]


def from_result(result):
    evidence = result.get("priority_evidence") or {}
    continuation = str(result.get("continuation_state") or "")
    high = (result.get("price_position") or {}).get("location_key") == "HIGH" and continuation == "DISTRIBUTION_RISK"
    # 破位防守（M5/M20 破位、跌回突破参考位）与派发风险：无论价格位置高低，
    # 都要进入风险待确认通道，不能被 HOLD 吞掉
    structural_risk = continuation in {"BREAK_DEFENSE", "DISTRIBUTION_RISK"}
    return dict(
        code=str(result.get("code") or ""), name=str(result.get("name") or result.get("code") or ""),
        quantity=number(result.get("quantity")), price=number(result.get("price")),
        support=number(result.get("support")), ma20=number(result.get("ma20")),
        quote_date=str(result.get("trade_date") or "")[:10],
        evidence_date=str(result.get("data_as_of") or "")[:10],
        risk_confirmed=evidence.get("risk_confirmed") is True,
        exit_triggered=evidence.get("exit_triggered") is True,
        high_risk=high,
        structural_risk=structural_risk,
        fundamental_alert=result.get("fundamental_level") == "ALERT",
        fundamental_reason="；".join(result.get("fundamental_reasons") or []),
        buy_approved=result.get("priority_buy_approved") is True,
    )


def decision_for_result(result, as_of=None):
    return evaluate(from_result(result), as_of or today())


def summary_for_results(results, as_of=None):
    return summary([from_result(result) for result in results or []], as_of or today())
