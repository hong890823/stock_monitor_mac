#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""持仓信息报告：今日盈亏 + 技术面整体分析（菜单入口「📦 持仓信息」）。

只做计算与文案拼装，不碰网络、IO、UI —— 可单测、每次输出一致。
网络与调度在 stock_menubar.py，单股技术面在 portfolio_analysis.py。

三个容易算错的口径，集中在这里、不要散落实现：

1. **组合涨跌幅的基数**。今日盈亏合计是金额，沪指是涨跌幅，两者不可比。
   桥是「昨收持仓市值」day_base = Σ(q×prev_close)，于是
   today_total / day_base 正是组合当日收益率（昨收市值加权）。
   与成本、total_capital、现金全部无关 —— total_capital=0 时也成立。
   反过来，用 total_capital 当基数会把「今日涨跌」和「仓位轻重」混为一谈。

2. **优先处理是分档元组排序，不是打分**。深套只作档内标注，不单独造最高档，
   否则深套股永远霸占榜首、破位的盈利股反而看不见。

3. **交易日判据是行情日期，不是 weekday**。_is_trading_hours / _intraday_indicator_slot
   都只判 weekday()，没有节假日日历。唯一可靠判据是 sina 行情里的 date 字段。
"""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
import math
import re
from datetime import datetime, time
from typing import Any, Dict, List, Optional

from acceleration_policy import assess_from_result, watch_label
from capital_intent import format_intent as format_capital_intent
from capital_intent import infer as infer_capital_intent
from deep_loss_policy import (
    deep_loss_threshold_pct,
    floating_pnl_pct,
    is_deep_loss,
)
from sector_technicals import (
    build_sector_technicals,
    split_vs_own_sector,
)
from market_evidence import (
    build_decision_review,
    build_evidence_cards,
    summarize_t_filter_outcomes,
)
from strong_continuation_policy import format_strong_risk
from pullback_anchor_policy import format_anchor_line
from portfolio_analysis import highest_priority_action
from portfolio_priority import decision_for_result, sort_key, summary_for_results

# ── 口径常量 ──────────────────────────────────────────────

# |超额| ≤ 这个值算「基本同步」，别把 0.01pp 的噪声讲成跑赢
EXCESS_NEUTRAL_PP = 0.15

# 15:00 收盘（自然日的分钟数）
FINALIZE_MINUTE = 900

# 定稿失败后的重试间隔（秒）。没写成定稿时（例如行情日期异常）才需要它 ——
# 不要拿「分析槽位」去重，合成槽位会和 _last_portfolio_analysis_slot 撞车。
FINALIZE_RETRY_SECONDS = 600

# 菜单信息行上限（不含「打开完整报告」与宽度填充）
MENU_SUMMARY_MAX_LINES = 10

# 相对强度强/弱的分档阈值，与 stock_analysis.signals 同口径
RS_STRONG_PP = 2.0
RS_WEAK_PP = -2.0

# priority order >= 4（BUY/HOLD）视为无风险动作；与 portfolio_priority.ORDERS 同口径
PRIORITY_NO_RISK_ORDER = 4

SIGNAL_TREND_WEAK = "趋势转弱观察"

def format_t_filter_events(events) -> str:
    """格式化被强势环境暂缓的做T机会，并显示后续价格结果。"""
    lines = []
    for event in events or []:
        name = event.get("name") or event.get("code") or "未知股票"
        trigger = _safe_float(event.get("trigger_price"), 0.0)
        current = _safe_float(event.get("current_price"), 0.0)
        turnover = _safe_float(event.get("predicted_turnover"), 0.0)
        market = event.get("market_change_pct")
        sector = event.get("sector_change_pct")
        status = event.get("environment_status")
        reasons = [str(item) for item in (event.get("environment_reasons") or []) if item]
        outcome = "当前价格未取到"
        if trigger > 0 and current > 0:
            delta = (current / trigger - 1) * 100
            outcome = f"当前{current:.2f}（相对触发价{delta:+.2f}%）"
        context = []
        if turnover > 0:
            context.append(f"预估成交额{turnover:,.0f}亿")
        if market is not None:
            context.append(f"大盘{_safe_float(market):+.2f}%")
        if sector is not None:
            context.append(f"板块{_safe_float(sector):+.2f}%")
        context_text = "，".join(context)
        evidence = f"；环境判断：{status}" if status else ""
        if reasons:
            evidence += f"（{'；'.join(reasons[-3:])}）"
        max_favorable = event.get("max_favorable_pct")
        max_adverse = event.get("max_adverse_pct")
        if max_favorable is not None or max_adverse is not None:
            evidence += (
                f"；观察区间最高相对触发价{_safe_float(max_favorable):+.2f}%"
                f"、最低{_safe_float(max_adverse):+.2f}%"
            )
        lines.append(
            f"{name}：触发价{trigger:.2f}，{outcome}"
            + (f"；{context_text}" if context_text else "")
            + evidence
        )
    return "\n".join(lines)


# ── 小工具 ──────────────────────────────────────────────

def _safe_float(value, default=0.0):
    """任意来源的数值字段收敛成 float；None/空串/脏字符串/NaN 一律退默认值。

    行情与配置字段随时段和数据源会给出 None 或空串，直接参与比较或格式化
    会抛 TypeError，把整次报告生成打断（项目里为此立过 tests/test_menu_format.py）。
    """
    try:
        if value is None:
            return default
        result = float(value)
        if result != result:  # NaN
            return default
        return result
    except (TypeError, ValueError):
        return default


def _positive_float(value) -> Optional[float]:
    number = _safe_float(value, default=None)
    return number if number is not None and math.isfinite(number) and number > 0 else None


def acceleration_watch_tag(result) -> Optional[str]:
    """价近 60 日高位且近 5 日放量加速/滞涨时的研究观察标签。

    口径来自新闻/回测文档「主力跟随与散户反向分层」：5 日涨幅 ≥10%、量比 ≥1.3、
    现价 ≥60 日区间高点 ×97%。事件研究显示加速组 5 日跑输，但**未经实盘验证**，
    所以这里只做展示，不参与评分、排序、动作、通知或任何 gate。
    """
    return watch_label(assess_from_result(result))


def _fmt_amount(value) -> str:
    """金额：带正负号与千分位，如 +1,234 / -770。"""
    return f"{_safe_float(value):+,.0f}"


def _fmt_pnl_amount(value) -> str:
    """盈亏金额保留到分，避免显示值和实际计算值出现小额偏差。"""
    return f"{_safe_float(value):+,.2f}"


def _fmt_pct(value, digits=2) -> Optional[str]:
    """百分比：带正负号；None 返回 None（调用方决定怎么降级）。"""
    if value is None:
        return None
    return f"{_safe_float(value):+.{digits}f}%"


def _ceil_half(n: int) -> int:
    return (n + 1) // 2


# ── 盈亏（从 stock_menubar._build_daily_pnl 抽出，语义不变）──

def _quote_is_fresh(live: Mapping[str, Any], as_of: Optional[datetime]) -> bool:
    if as_of is None:
        return True
    quote_date = str(live.get("date") or "")[:10]
    if not quote_date:
        return True
    if quote_date != as_of.date().isoformat():
        return False

    quote_time = str(live.get("time") or "")[:8]
    if not quote_time:
        return True
    try:
        quote_at = datetime.combine(
            as_of.date(),
            time.fromisoformat(quote_time),
        )
    except ValueError:
        return False

    if quote_at > as_of.replace(tzinfo=None):
        return False
    age_seconds = (as_of.replace(tzinfo=None) - quote_at).total_seconds()
    now_time = as_of.time()
    if time(11, 30) <= now_time < time(13, 0):
        return quote_at.time() >= time(11, 30)
    if now_time >= time(15, 0):
        return quote_at.time() >= time(15, 0)
    if now_time >= time(13, 0):
        return quote_at.time() >= time(13, 0) and age_seconds <= 300
    return age_seconds <= 300


def compute_pnl(
    positions,
    quotes,
    as_of: Optional[datetime] = None,
) -> Dict[str, Any]:
    """持仓今日盈亏（相对昨收）与浮动盈亏（相对成本）。

    口径：
    - 只统计实际持仓（quantity>0）；观察股数量填 0，不参与盈亏。
    - 缺行情或行情过期的票不计入合计与 day_base，单独计数；存在缺口时合计返回
      None，避免把部分组合的旧数或小计当成完整盈亏。
    - 成本为 0（未填）时不算浮动盈亏，避免把市值当成利润。
    - 今日盈亏统一为当前持仓数量×(现价−昨收)，与同花顺持仓当日参考盈亏一致；
      当日买入的成本只影响浮动盈亏，不混入今日盈亏。
    """
    rows = []
    today_total = 0.0
    float_total = 0.0
    float_ready = False
    float_complete = True
    day_base = 0.0
    missing = 0
    watched_only = 0

    for position in positions or []:
        code = str(position.get("code", "") or "")
        name = position.get("name") or code
        quantity = _safe_float(position.get("quantity"), 0.0)
        if quantity <= 0:
            watched_only += 1
            continue
        cost = _safe_float(position.get("cost"), 0.0)
        if cost <= 0:
            float_complete = False
        live = (quotes or {}).get(code) or {}
        price = _safe_float(live.get("price"), 0.0)
        prev_close = _safe_float(live.get("prev_close"), 0.0)
        if price <= 0 or prev_close <= 0 or not _quote_is_fresh(live, as_of):
            rows.append({
                "code": code, "name": name, "quantity": quantity, "cost": cost,
                "price": 0.0, "prev_close": 0.0, "pct": None,
                "today": None, "floating": None, "market_value": 0.0,
            })
            missing += 1
            continue
        today = quantity * (price - prev_close)
        opening_base = quantity * prev_close
        floating = quantity * (price - cost) if cost > 0 else None
        rows.append({
            "code": code, "name": name, "quantity": quantity, "cost": cost,
            "price": price, "prev_close": prev_close,
            "pct": (price - prev_close) / prev_close * 100,
            "today": today,
            "floating": floating,
            "market_value": quantity * price,
        })
        today_total += today
        day_base += opening_base
        if floating is not None:
            float_total += floating
            float_ready = True

    complete = missing == 0
    return {
        "rows": rows,
        "today_total": today_total if complete else None,
        "float_total": float_total if complete and float_ready else None,
        "float_complete": float_complete,
        "day_base": day_base,
        "missing": missing,
        "watched_only": watched_only,
    }


def compute_account_pnl(positions, quotes, trades, adjustments, as_of) -> Dict[str, Any]:
    """按账户当日盈亏口径计算持仓变动、当日成交和费用。

    当天真实成交使用成交价，卖出部分按成交价相对昨收计入；当日买入仍持有的
    部分按现价相对买入价计入。手工数量调整没有成交价或费用，不能伪造为真实
    成交，故账户合计返回数据不足，而当前持仓损益仍可单独展示。
    """
    if isinstance(as_of, datetime):
        trade_date = as_of.date().isoformat()
    else:
        trade_date = str(as_of)[:10]

    manual_adjustments = [
        adjustment for adjustment in (adjustments or [])
        if str(getattr(adjustment, "effective_date", ""))[:10] == trade_date
        and _safe_float(getattr(adjustment, "quantity_delta", 0), 0.0) != 0
    ]
    adjustment_reasons = [
        f"{getattr(item, 'name', getattr(item, 'code', '未知持仓'))}："
        "今日手工数量调整未记录成交价/费用"
        for item in manual_adjustments
    ]
    if adjustment_reasons:
        return {
            "status": "incomplete",
            "today_total": None,
            "holdings_today_total": None,
            "realized_total": None,
            "fees": None,
            "day_base": 0.0,
            "reasons": adjustment_reasons,
        }

    day_trades = [
        trade for trade in (trades or [])
        if str(getattr(trade, "trade_date", ""))[:10] == trade_date
    ]
    buys_by_code: Dict[str, float] = {}
    sells_by_code: Dict[str, List[Any]] = {}
    fees = 0.0
    for trade in day_trades:
        code = str(getattr(trade, "code", "") or "").lower()
        if not code:
            continue
        quantity = _safe_float(getattr(trade, "quantity", 0), 0.0)
        if quantity <= 0:
            continue
        fee = _safe_float(getattr(trade, "fee", 0.0), 0.0)
        if fee < 0:
            return {
                "status": "incomplete", "today_total": None,
                "holdings_today_total": None, "realized_total": None,
                "fees": None, "day_base": 0.0,
                "reasons": [f"{code}：交易费用无效"],
            }
        fees += fee
        if getattr(trade, "side", "") == "buy":
            buys_by_code[code] = buys_by_code.get(code, 0.0) + quantity
        elif getattr(trade, "side", "") == "sell":
            sells_by_code.setdefault(code, []).append(trade)

    quantities = {
        str(item.get("code") or "").lower(): _safe_float(item.get("quantity"), 0.0)
        for item in (positions or [])
    }
    all_codes = set(quantities) | set(buys_by_code) | set(sells_by_code)
    holdings_total = 0.0
    realized_total = 0.0
    day_base = 0.0
    reasons = []

    for code in all_codes:
        quote = (quotes or {}).get(code) or {}
        price = _safe_float(quote.get("price"), 0.0)
        prev_close = _safe_float(quote.get("prev_close"), 0.0)
        if price <= 0 or prev_close <= 0 or not _quote_is_fresh(quote, as_of):
            reasons.append(f"{code}：缺少当日行情")
            continue
        current_quantity = quantities.get(code, 0.0)
        bought_quantity = buys_by_code.get(code, 0.0)
        opening_remaining = current_quantity - bought_quantity
        if opening_remaining < -1e-9:
            reasons.append(f"{code}：当前数量小于当日买入数量")
            continue
        holdings_total += opening_remaining * (price - prev_close)
        day_base += opening_remaining * prev_close
        for trade in [item for item in day_trades
                      if str(getattr(item, "code", "") or "").lower() == code
                      and getattr(item, "side", "") == "buy"]:
            quantity = _safe_float(getattr(trade, "quantity", 0), 0.0)
            trade_price = _safe_float(getattr(trade, "price", 0), 0.0)
            if trade_price <= 0:
                reasons.append(f"{code}：买入成交价无效")
                continue
            holdings_total += quantity * (price - trade_price)
            # 当日买入的盈亏进入分子时，买入成本也必须进入分母，否则
            # “小幅加仓、当天上涨”会把组合涨跌幅放大成几十个百分点。
            day_base += quantity * trade_price
        for trade in sells_by_code.get(code, []):
            quantity = _safe_float(getattr(trade, "quantity", 0), 0.0)
            trade_price = _safe_float(getattr(trade, "price", 0), 0.0)
            if trade_price <= 0:
                reasons.append(f"{code}：卖出成交价无效")
                continue
            realized_total += quantity * (trade_price - prev_close)
            day_base += quantity * prev_close

    if reasons:
        return {
            "status": "incomplete", "today_total": None,
            "holdings_today_total": None, "realized_total": None,
            "fees": None, "day_base": day_base, "reasons": reasons,
        }
    return {
        "status": "complete",
        "today_total": holdings_total + realized_total - fees,
        "holdings_today_total": holdings_total,
        "realized_total": realized_total,
        "fees": fees,
        "day_base": day_base,
        "reasons": [],
    }


def apply_account_pnl(holding_pnl, account_pnl) -> Dict[str, Any]:
    """将账户口径附加到持仓盈亏；完整时由账户合计驱动菜单与报告总额。"""
    result = dict(holding_pnl or {})
    account = dict(account_pnl or {})
    result["account"] = account
    result["holdings_today_total"] = result.get("today_total")
    if account.get("status") == "complete":
        result["today_total"] = account.get("today_total")
        result["day_base"] = account.get("day_base")
    return result


def day_return_pct(pnl) -> Optional[float]:
    """组合今日涨跌幅（%）；基数不足时返回 None，不硬算。"""
    record = pnl or {}
    if record.get("today_total") is None:
        # compute_pnl 在存在缺行情持仓时把 today_total 置 None（口径不完整），
        # 不能吞成 0.0 —— 否则缺行情会被当成“今日 0%”，进而给出虚假的
        # “跑赢大盘”结论
        return None
    base = _safe_float(record.get("day_base"), 0.0)
    if base <= 0:
        return None
    return _safe_float(record.get("today_total"), 0.0) / base * 100


def compare_to_index(portfolio_pct, index_pct) -> Optional[Dict[str, Any]]:
    """组合涨跌幅与指数涨跌幅比较（都是百分点，量纲一致才可比）。"""
    if portfolio_pct is None:
        return None
    portfolio_pct = _safe_float(portfolio_pct)
    if index_pct is None:
        return {
            "portfolio_pct": portfolio_pct, "index_pct": None,
            "excess_pp": None, "verdict": "无法比较（缺沪指行情）",
        }
    index_pct = _safe_float(index_pct)
    excess = portfolio_pct - index_pct
    if excess > EXCESS_NEUTRAL_PP:
        verdict = "跑赢"
    elif excess < -EXCESS_NEUTRAL_PP:
        verdict = "跑输"
    else:
        verdict = "基本同步"
    return {
        "portfolio_pct": portfolio_pct, "index_pct": index_pct,
        "excess_pp": excess, "verdict": verdict,
    }


# ── 单股 ──────────────────────────────────────────────

def atr_pct_of(result, price=None) -> Optional[float]:
    """深套阈值用的 ATR%。

    优先 volatility.atr_pct（analyze_history 直接算好），退回 atr/现价。
    注意 result["atr"] 是 2026-10-12 补上的透传字段 —— 在那之前
    stock_menubar._check_intraday_signals 读 result.get("atr") 恒为 None，
    深套阈值静默退回固定 -20%，和报告这边的 ATR 缩放阈值不一致。
    """
    result = result or {}
    vol = result.get("volatility") or {}
    pct = _safe_float(vol.get("atr_pct"), 0.0)
    if pct > 0:
        return pct
    atr = _safe_float(result.get("atr"), 0.0) or _safe_float(vol.get("atr"), 0.0)
    px = _safe_float(price, 0.0) or _safe_float(result.get("price"), 0.0)
    if atr > 0 and px > 0:
        return atr / px * 100
    return None


def floating_pct_of(result) -> Optional[float]:
    """相对成本的浮亏幅度；成本未填返回 None。"""
    result = result or {}
    return floating_pnl_pct(result.get("cost"), result.get("price"))


def deep_loss_threshold_of(result) -> float:
    """这只股的深套阈值（负百分比），按 ATR 缩放。"""
    return deep_loss_threshold_pct(atr_pct_of(result))


def is_deep(result) -> bool:
    """是否深套。阈值口径只用 deep_loss_policy，不在这里重实现。"""
    result = result or {}
    return is_deep_loss(result.get("cost"), result.get("price"), atr_pct_of(result))


def is_broken(result) -> bool:
    """是否破位（跌破风险支撑）。破位是风险事件，优先级高于「趋势转弱」。"""
    result = result or {}
    support = _safe_float(result.get("support"), 0.0)
    price = _safe_float(result.get("price"), 0.0)
    return support > 0 and price > 0 and price < support * 0.995


def _is_below_ma20(result) -> bool:
    result = result or {}
    if result.get("trend_weak"):
        return True
    ma20 = _safe_float(result.get("ma20"), 0.0)
    price = _safe_float(result.get("price"), 0.0)
    return ma20 > 0 and price > 0 and price < ma20


def priority_tier(result) -> int:
    return decision_for_result(result or {})["order"]


def priority_sort_key(result, pnl_row=None) -> tuple:
    return sort_key(decision_for_result(result or {}))


# ── 组合聚合 ──────────────────────────────────────────

def _row_by_code(pnl) -> Dict[str, dict]:
    return {r.get("code"): r for r in (pnl or {}).get("rows", [])}


def _stocks_with_sector_rs(results, sector_map) -> List[dict]:
    """给 split_vs_own_sector 准备输入：每股带自己的 rs 与所属板块。

    一只股落在多个板块时取第一个 —— 新浪口径下 A 股是单行业归属，
    概念板块才是多归属，这里按行业算。
    """
    out = []
    for result in results or []:
        code = result.get("code", "")
        sectors = (sector_map or {}).get(code) or []
        if not sectors:
            continue
        out.append({
            "code": code,
            "name": result.get("name") or code,
            "sector": sectors[0],
            "rs": result.get("relative_strength"),
        })
    return out


def _top_by(rows, key, reverse, limit=3, require_sign=None):
    """取 |key| 最大的前 N 行。require_sign='neg' 只要负数，'pos' 只要正数。"""
    picked = []
    for row in rows:
        value = row.get(key)
        if value is None:
            continue
        value = _safe_float(value)
        if require_sign == "neg" and value >= 0:
            continue
        if require_sign == "pos" and value <= 0:
            continue
        picked.append(row)
    picked.sort(key=lambda r: abs(_safe_float(r.get(key), 0.0)), reverse=reverse)
    return picked[:limit]


def build_actions(results, pnl) -> List[dict]:
    """优先处理清单：只含实际持有且有行情的票，按优先级排好序。"""
    row_by_code = _row_by_code(pnl)
    items = []
    for result in results or []:
        code = result.get("code", "")
        row = row_by_code.get(code)
        if row is None or row.get("today") is None:
            continue  # 缺行情不进清单，另行计数
        if _safe_float(result.get("quantity"), 0.0) <= 0:
            continue  # 观察股
        decision = decision_for_result(result)
        items.append({
            "code": code,
            "name": result.get("name") or code,
            "priority_key": sort_key(decision),
            "tier": decision["order"],
            "tier_label": "基本面核实" if decision["order"] == 3 else decision["label"],
            "today": row.get("today"),
            "floating": row.get("floating"),
            "floating_pct": floating_pct_of(result),
            "signal": result.get("signal"),
            "score": _safe_float(result.get("score"), 0.0),
            "support": _safe_float(result.get("support"), 0.0),
            "stop_price": result.get("entry_stop_price"),
            "deep": is_deep(result),
            "action": decision["reason"],
            "action_core": decision["reason"],
            "situation_notes": list(result.get("situation_notes") or []),
        })
    items.sort(key=lambda item: item["priority_key"])
    return items


def build_cautions(overview) -> List[str]:
    """组合级固定话术，规则触发。这里说的是「组合」的判断，不是个股。"""
    cautions = []
    n = int(overview.get("n_holdings") or 0)
    if n <= 0:
        return cautions
    trend = overview.get("trend") or {}
    risk_break = int(trend.get("risk_break") or 0)
    deep_loss = int(trend.get("deep_loss") or 0)
    half = _ceil_half(n)

    if risk_break >= half:
        cautions.append(
            f"过半持仓（{risk_break}/{n}）处于破位风险，组合层面先控总仓位再逐只处理；"
            f"若多只同日破位属系统性走弱，更不建议逐只补仓摊平。"
        )
    if deep_loss >= half:
        cautions.append(
            f"过半持仓（{deep_loss}/{n}）深套，避免同时补仓摊平，"
            "浮亏不自动升级或豁免风险，不因深套延后已确认的退出评估，也不自动做T。"
        )
    vs_index = overview.get("vs_index") or {}
    if (vs_index.get("excess_pp") is not None
            and _safe_float(vs_index.get("excess_pp")) < 0
            and vs_index.get("index_pct") is not None
            and _safe_float(vs_index.get("index_pct")) < -1.0):
        cautions.append(
            "今日下跌以跟跌大盘为主；看第二节相对强弱计数，判断个股是否超跌于大盘。"
        )
    actions = overview.get("actions") or []
    if actions and all(it.get("tier", 0) >= PRIORITY_NO_RISK_ORDER for it in actions):
        cautions.append("今日无破位/深套风险，维持观察即可，不必频繁操作。")
    return cautions


# 超跌 / 跟跌 / 抗跌 的分档（相对指数涨跌幅的百分点差）
VS_INDEX_BAND_PP = 2.0

# 日线落后多少天算「不新鲜」，与 stock_analysis.STALE_DATA_DAYS 同口径
STALE_DATA_DAYS = 10

# 单一板块市值权重到这个比例算「板块集中」
SECTOR_CONCENTRATED_PCT = 40.0


def build_portfolio_sectors(results, sector_map, sector_quotes) -> Dict[str, Any]:
    """持仓的板块归属、集中度、各板块今日强弱。

    要答的问题是「这堆亏损是板块踩雷还是全市场」——
    12 只分散在 10 个板块还同跌，那就是 β；集中在 2 个板块同跌，才要查板块。

    - sector_map:    {code: [板块名, ...]}，来源 stock_sector_detail 反查
    - sector_quotes: {板块名: {"change": 今日涨跌%}}，来源 stock_sector_spot
    板块名用**新浪口径**（不要混同花顺 —— 两套分类法对不齐，2026-10-12 实测
    49 个板块去后缀后只对得上 7 个，混用会对错板块）。
    """
    sector_map = sector_map or {}
    sector_quotes = sector_quotes or {}
    by_sector: Dict[str, Dict[str, Any]] = {}
    unclassified = []
    total_weight = 0.0

    for result in results or []:
        code = result.get("code", "")
        name = result.get("name") or code
        # 权重用市值；调用方没给 market_value 时退回 数量×现价
        weight = _safe_float(result.get("market_value"), 0.0)
        if weight <= 0:
            weight = _safe_float(result.get("quantity"), 0.0) * _safe_float(result.get("price"), 0.0)
        total_weight += weight
        sectors = sector_map.get(code) or []
        if not sectors:
            unclassified.append(name)
            continue
        # 文档口径：多归属只计第一个板块。若全额累加到每个归属板块，
        # 分母却只按股累加一次，板块权重加总会超过 100%，集中度被误报
        primary_sector, extra_sectors = sectors[0], sectors[1:]
        sector = primary_sector
        bucket = by_sector.setdefault(sector, {
            "name": sector, "stocks": [], "count": 0,
            "weight": 0.0, "change": None,
        })
        bucket["stocks"].append(name)
        bucket["count"] += 1
        bucket["weight"] += weight
        if extra_sectors:
            existing = bucket.get("also_belongs") or []
            bucket["also_belongs"] = existing + list(extra_sectors)
        quote = sector_quotes.get(sector) or {}
        if quote.get("change") is not None:
            bucket["change"] = _safe_float(quote.get("change"))

    for bucket in by_sector.values():
        if total_weight > 0:
            bucket["weight_pct"] = bucket["weight"] / total_weight * 100
        else:
            bucket["weight_pct"] = None

    ordered = sorted(
        by_sector.values(),
        key=lambda b: (-(b["weight_pct"] or 0), b["name"]),
    )
    top_pct = ordered[0]["weight_pct"] if ordered else None
    falling = sum(1 for b in ordered if b["change"] is not None and b["change"] < -0.15)
    rising = sum(1 for b in ordered if b["change"] is not None and b["change"] > 0.15)

    return {
        "by_sector": ordered,
        "n_sectors": len(ordered),
        "top_sector": ordered[0] if ordered else None,
        "top_sector_pct": top_pct,
        "concentrated": top_pct is not None and top_pct >= SECTOR_CONCENTRATED_PCT,
        "falling": falling,
        "rising": rising,
        "unclassified": unclassified,
    }


def sector_lines(sectors) -> List[str]:
    """板块维度三行：分布 / 集中度 / 板块今日强弱。"""
    if not sectors or not sectors.get("by_sector"):
        if sectors and sectors.get("unclassified"):
            return [f"  板块：{len(sectors['unclassified'])} 只未能归类（缺板块成分数据）"]
        return ["  板块：暂无板块归属数据"]

    def _chg(value):
        return _fmt_pct(value) if value is not None else "--"

    lines = []
    n = sectors.get("n_sectors", 0)
    lines.append(f"  板块分布：{n} 个板块"
                 + ("｜⚠ 板块集中" if sectors.get("concentrated") else "｜板块分散"))
    top = sectors.get("top_sector") or {}
    if top:
        pct = top.get("weight_pct")
        pct_text = f"（占市值 {pct:.0f}%）" if pct is not None else ""
        lines.append(
            f"  最重板块：{top.get('name')}{pct_text}，"
            f"{top.get('count')} 只 · 今日{_chg(top.get('change'))}"
        )
    names = "／".join(
        f"{b['name']}{_chg(b['change'])}"
        for b in (sectors.get("by_sector") or [])[:5]
    )
    if names:
        lines.append(f"  板块今日：{names}")
    if sectors.get("unclassified"):
        lines.append(f"  未归类 {len(sectors['unclassified'])} 只")
    return lines


def build_attribution(results, pnl, index_pct, total_market_value) -> Dict[str, Any]:
    """今日归因：这堆亏损是不是同一件事。

    数分布（跌了几只）答不了「为什么亏」。要答的是：
    - **同涨同跌**：全跌 = 系统性 β；有涨有跌 = 个股 α
    - **相对大盘**：跟跌大盘 vs 超跌于大盘 vs 抗跌 —— 分开「β 拖累」和「个股更弱」
    - **仓位集中度**：亏损是个股集中还是结构分散
    """
    rows = [r for r in (pnl or {}).get("rows", []) if r.get("today") is not None]
    ups = [r for r in rows if _safe_float(r.get("pct"), 0.0) > 0.15]
    downs = [r for r in rows if _safe_float(r.get("pct"), 0.0) < -0.15]
    flats = [r for r in rows if r not in ups and r not in downs]

    # 相对大盘分档：超跌（跑输 >2pp）/ 跟跌（±2pp 内）/ 抗跌（跑赢 >2pp）
    buckets = {"lag": [], "inline": [], "lead": []}
    if index_pct is not None:
        for row in rows:
            pct = _safe_float(row.get("pct"), 0.0)
            diff = pct - _safe_float(index_pct)
            item = {
                "code": row.get("code"), "name": row.get("name"),
                "pct": pct, "vs": diff,
            }
            if diff < -VS_INDEX_BAND_PP:
                buckets["lag"].append(item)
            elif diff > VS_INDEX_BAND_PP:
                buckets["lead"].append(item)
            else:
                buckets["inline"].append(item)
        for key in buckets:
            buckets[key].sort(key=lambda it: it["vs"])

    # 仓位集中度：按市值权重，total_capital=0 也照算
    weights = sorted(
        (_safe_float(r.get("market_value"), 0.0) for r in rows),
        reverse=True,
    )
    top3_pct = None
    if total_market_value and _safe_float(total_market_value) > 0 and weights:
        top3_pct = sum(weights[:3]) / _safe_float(total_market_value) * 100

    return {
        "up": len(ups), "down": len(downs), "flat": len(flats),
        "all_down": bool(rows) and len(downs) == len(rows),
        "all_up": bool(rows) and len(ups) == len(rows),
        # 11/12 收跌也该读作「系统性走弱、一只抗跌」，不是「个股分化」——
        # 纯字面的 all_down 会把这种日子讲反（2026-10-12 冒烟抓到）。
        # 阈值「至少 n-1 只且 n≥3」：2 只里跌 1 只是对半，不算系统性。
        "mostly_down": bool(rows) and len(rows) >= 3 and len(downs) >= len(rows) - 1,
        "mostly_up": bool(rows) and len(rows) >= 3 and len(ups) >= len(rows) - 1,
        "up_names": [r.get("name") for r in ups],
        "down_names": [r.get("name") for r in downs],
        "vs_index": buckets,
        "concentration_top3_pct": top3_pct,
    }


def build_conclusion(overview) -> str:
    """组合判断依据：解释为什么给出当前整体操作方向。

    前面偏重事实归因，这里把这些事实收敛成组合级判断。
    """
    n = int(overview.get("n_holdings") or 0)
    if n <= 0:
        return "尚未配置实际持仓。"
    attr = overview.get("attribution") or {}
    t = overview.get("trend") or {}
    parts = []

    if attr.get("all_down"):
        parts.append(
            f"{n} 只今日全部收跌，属系统性 β 而非个股 α，"
            f"不建议今日逐只动手"
        )
    elif attr.get("mostly_down"):
        survivors = "、".join(attr.get("up_names") or [])
        tail = f"，仅{survivors}抗跌，那只优先关注" if survivors else ""
        parts.append(
            f"{attr.get('down')}/{n} 收跌，属系统性走弱而非个股分化{tail}，"
            f"不建议今日逐只动手"
        )
    elif attr.get("all_up"):
        parts.append(f"{n} 只今日全部收涨，注意是否同步过热")
    elif attr.get("mostly_up"):
        parts.append(f"{attr.get('up')}/{n} 收涨，整体偏强")
    else:
        parts.append(
            f"今日涨跌分化（涨 {attr.get('up', 0)} 跌 {attr.get('down', 0)}），属个股行情，"
            f"按风险优先处理清单逐只处理"
        )

    # 板块维度：分散同跌 = 全市场 β；集中同跌 = 先查板块
    sectors = overview.get("sectors") or {}
    n_sectors = int(sectors.get("n_sectors") or 0)
    systemic = attr.get("all_down") or attr.get("mostly_down")
    if n_sectors and systemic:
        if n_sectors >= 6:
            parts.append(f"且分散在 {n_sectors} 个板块，非板块踩雷，是全市场走弱")
        elif n_sectors <= 3:
            parts.append(f"且集中在 {n_sectors} 个板块，优先查板块是否集体走坏")
    elif n_sectors and sectors.get("concentrated"):
        top = sectors.get("top_sector") or {}
        parts.append(
            f"板块集中于「{top.get('name')}」"
            f"{(top.get('weight_pct') or 0):.0f}%，板块风险会放大成组合风险"
        )

    buckets = attr.get("vs_index") or {}
    lag = buckets.get("lag") or []
    if lag:
        worst = "、".join(
            f"{it['name']}{it['vs']:+.1f}pp" for it in lag[:3]
        )
        parts.append(f"超跌于大盘 {len(lag)} 只（{worst}）需分清是超跌还是基本面")

    # 板块技术面把「β 还是 α」再切一刀：跟自己板块一起弱 = 板块带的；
    # 连自己板块都跑输 = 个股自身问题，那才该单独盯。
    vs_own = overview.get("vs_own_sector") or {}
    lag_own = vs_own.get("lag") or []
    if lag_own:
        names = "、".join(f"{it['name']}{it['vs']:+.1f}pp" for it in lag_own[:3])
        parts.append(
            f"其中 {len(lag_own)} 只连自己板块都跑输（{names}），"
            f"这部分是个股自身问题而非板块拖累"
        )
    elif vs_own.get("inline"):
        parts.append(
            f"{len(vs_own.get('inline') or [])} 只都跟着自己板块走，弱势属板块 β 而非个股 α"
        )

    top3 = attr.get("concentration_top3_pct")
    if top3 is not None:
        if top3 >= 50:
            parts.append(f"仓位集中（前 3 只占 {top3:.0f}%），个股风险会放大成组合风险")
        else:
            parts.append(f"仓位分散（前 3 只占 {top3:.0f}%）")

    if int(t.get("risk_break") or 0) and int(t.get("deep_loss") or 0):
        parts.append("已有破位与深套叠加，优先按两套剧本处理最急的那几只")
    return "；".join(parts) + "。"


def build_overview(results, pnl, market) -> Dict[str, Any]:
    """把 12 只的单股结果聚合成组合级判断。

    聚合与呈现分离：报告和菜单都从这个 dict 渲染，口径只在这里定义一次。
    """
    results = list(results or [])
    # 观察股（quantity=0）不是持仓：技术面/风险/板块统计必须排除，
    # 否则 risk_break 可能大于 n_holdings，报告出现“2/1 跌破M20”。
    holding_results = [
        item for item in results
        if _safe_float(item.get("quantity"), 0.0) > 0
    ]
    pnl = pnl or {}
    rows = pnl.get("rows", [])
    row_by_code = _row_by_code(pnl)

    # 数据覆盖
    n_holdings = len(rows)
    n_watched = int(pnl.get("watched_only") or 0)
    n_missing = int(pnl.get("missing") or 0)
    n_with_quote = n_holdings - n_missing

    # 市值权重（total_capital=0 时 position_pct 全是 None，但市值权重永远可算）
    total_market_value = sum(_safe_float(r.get("market_value"), 0.0) for r in rows)

    def _with_weight(row):
        item = {
            "code": row.get("code"), "name": row.get("name"),
            "today": row.get("today"), "floating": row.get("floating"),
            "pct": row.get("pct"),
            "floating_pct": floating_pct_of({"cost": row.get("cost"), "price": row.get("price")}),
            "weight": None,
        }
        mv = _safe_float(row.get("market_value"), 0.0)
        if total_market_value > 0 and mv > 0:
            item["weight"] = mv / total_market_value * 100
        return item

    today_values = [_safe_float(r.get("today"), 0.0) for r in rows if r.get("today") is not None]
    sum_abs_today = sum(abs(v) for v in today_values)

    def _share(row):
        if sum_abs_today <= 0 or row.get("today") is None:
            return None
        return abs(_safe_float(row.get("today"))) / sum_abs_today * 100

    def _top(rows_, key, sign, limit=3):
        out = []
        for row in _top_by(rows_, key, reverse=True, limit=limit, require_sign=sign):
            item = _with_weight(row)
            item["share"] = _share(row)
            out.append(item)
        return out

    top_drag = _top(rows, "today", "neg")
    top_boost = _top(rows, "today", "pos")
    top_float_loss = _top(rows, "floating", "neg")

    winners = sum(1 for v in today_values if v > 0)
    losers = sum(1 for v in today_values if v < 0)
    flat = sum(1 for v in today_values if v == 0)

    portfolio_pct = day_return_pct(pnl)
    index_pct = (market or {}).get("index_pct")
    if index_pct is not None:
        index_pct = _safe_float(index_pct)

    # ── 技术面（只从已分析的 results 聚合，缺行情的不在里面）──
    below_ma20 = above_ma20 = ma20_unknown = 0
    trend_weak = 0
    deep_loss = 0
    risk_break = 0
    deep_and_break = 0
    score_sum = 0.0
    score_count = 0
    score_neg = 0
    worst = None
    rs_strong = rs_weak = 0
    benchmark_filtered = 0
    vp_risk_tags = 0
    pos_low = pos_mid = pos_high = 0
    gap_down_or_fade = 0
    entry = {"BREAKOUT": 0, "PULLBACK_M20": 0, "NO_STRUCTURE": 0}

    for result in holding_results:
        deep = is_deep(result)
        broken = is_broken(result)
        if deep:
            deep_loss += 1
        if broken:
            risk_break += 1
        if deep and broken:
            deep_and_break += 1

        ma20 = _safe_float(result.get("ma20"), 0.0)
        price = _safe_float(result.get("price"), 0.0)
        if ma20 <= 0 or price <= 0:
            ma20_unknown += 1
        elif price < ma20:
            below_ma20 += 1
        else:
            above_ma20 += 1

        if result.get("trend_weak") or result.get("signal") == SIGNAL_TREND_WEAK:
            trend_weak += 1

        score = _safe_float(result.get("score"), 0.0)
        score_sum += score
        score_count += 1
        if score < 0:
            score_neg += 1
        if worst is None or score < worst[1]:
            worst = (result.get("name") or result.get("code", ""), score)

        rs = result.get("relative_strength")
        if rs is not None:
            rs = _safe_float(rs)
            if rs >= RS_STRONG_PP:
                rs_strong += 1
            elif rs <= RS_WEAK_PP:
                rs_weak += 1

        if result.get("benchmark_ok") is False:
            benchmark_filtered += 1

        tag = str(result.get("volume_price_tag") or "")
        if ("跌" in tag) or ("滞涨" in tag):
            vp_risk_tags += 1

        loc = ((result.get("price_position") or {}).get("location_key") or "").upper()
        if loc == "LOW":
            pos_low += 1
        elif loc == "HIGH":
            pos_high += 1
        elif loc == "MID":
            pos_mid += 1

        opening = result.get("opening") or {}
        structure = str(opening.get("structure") or "")
        gap_pct = _safe_float(opening.get("gap_pct"), 0.0)
        if "低开低走" in structure or "高开低走" in structure or abs(gap_pct) >= 1.0:
            gap_down_or_fade += 1

        state = result.get("entry_state") or "NO_STRUCTURE"
        entry[state] = entry.get(state, 0) + 1

    # 板块维度：归属/集中度（来自成分股映射）+ 技术面（来自等权代理指数）
    sectors = build_portfolio_sectors(
        holding_results,
        (market or {}).get("sector_map"),
        (market or {}).get("sector_quotes"),
    )
    sector_tech_map = (market or {}).get("sector_tech") or {}
    sector_tech_agg = build_sector_technicals(sectors, sector_tech_map)
    vs_own_sector = split_vs_own_sector(
        _stocks_with_sector_rs(holding_results, (market or {}).get("sector_map") or {}),
        sector_tech_map,
    )

    market = market or {}
    market_quality = market.get("market_environment") or market.get("quality")
    market_evidence = dict(market)
    if market_quality is not None:
        for field in (
            "status", "predicted_turnover_yi", "persistence_days",
            "persistence_average_yi", "industry_breadth", "concept_breadth",
            "market_change_pct", "index_near_high", "activity_label",
        ):
            if not hasattr(market_quality, field):
                continue
            value = getattr(market_quality, field)
            if field == "status" and hasattr(value, "value"):
                value = value.value
            market_evidence.setdefault(field, value)

    overview = {
        "n_holdings": n_holdings,
        "n_watched": n_watched,
        "n_missing": n_missing,
        "n_with_quote": n_with_quote,
        "total_market_value": total_market_value,
        "pnl": {
            "today_total": pnl.get("today_total"),
            "float_total": pnl.get("float_total"),
            "day_base": pnl.get("day_base"),
            "today_pct": portfolio_pct,
            "missing": pnl.get("missing"),
            "winners": winners, "losers": losers, "flat": flat,
            "sum_abs_today": sum_abs_today,
            "top_drag": top_drag, "top_boost": top_boost,
            "top_float_loss": top_float_loss,
            "account": pnl.get("account") or {},
            "holdings_today_total": pnl.get("holdings_today_total"),
        },
        "vs_index": compare_to_index(portfolio_pct, index_pct),
        "trend": {
            "below_ma20": below_ma20, "above_ma20": above_ma20,
            "ma20_unknown": ma20_unknown, "trend_weak": trend_weak,
            "deep_loss": deep_loss, "risk_break": risk_break,
            "deep_and_break": deep_and_break,
            "score_mean": (score_sum / score_count) if score_count else None,
            "score_neg": score_neg,
            "worst": ({"name": worst[0], "score": worst[1]} if worst else None),
            "rs_strong": rs_strong, "rs_weak": rs_weak,
            "benchmark_filtered": benchmark_filtered,
            "vp_risk_tags": vp_risk_tags,
            "pos_low": pos_low, "pos_mid": pos_mid, "pos_high": pos_high,
            "gap_down_or_fade": gap_down_or_fade,
            "entry": entry,
        },
        "attribution": build_attribution(holding_results, pnl, index_pct, total_market_value),
        "sectors": sectors,
        "sector_tech": sector_tech_agg,
        "vs_own_sector": vs_own_sector,
        "market_timing": (market or {}).get("market_timing") or "",
        "capital_flow": (market or {}).get("capital_flow") or "",
        "market_flow": (market or {}).get("market_flow") or "",
        "t_filter_events": (market or {}).get("t_filter_events") or [],
        "evidence_cards": build_evidence_cards(market_evidence),
        "decision_review": build_decision_review(market_evidence, {
            "trend": {
                "risk_break": risk_break,
            },
        }),
        "actions": build_actions(holding_results, pnl),
        "cautions": [],
    }
    overview["highest_priority_action"] = highest_priority_action(holding_results)
    overview["cautions"] = build_cautions(overview)
    overview["conclusion"] = build_conclusion(overview)
    return overview


# ── 渲染：完整报告 ──────────────────────────────────────

def _share_text(item) -> str:
    """今日盈亏占全部|今日盈亏|的份额。只用于今日榜，不用于浮亏榜。"""
    share = item.get("share")
    return f"（{share:.0f}%）" if share is not None else ""


def _today_name_list(items, limit=3) -> str:
    """今日榜：金额 + 占|今日盈亏|份额。"""
    parts = []
    for item in (items or [])[:limit]:
        parts.append(f"{item.get('name')} {_fmt_pnl_amount(item.get('today'))}{_share_text(item)}")
    return "／".join(parts) if parts else "无"


def _float_name_list(items, limit=3) -> str:
    """浮亏榜：金额 + 相对成本的浮亏幅度（**不是**今日份额，两者口径不同）。"""
    parts = []
    for item in (items or [])[:limit]:
        pct = item.get("floating_pct")
        pct_text = f"（{pct:+.1f}%）" if pct is not None else ""
        parts.append(f"{item.get('name')} {_fmt_pnl_amount(item.get('floating'))}{pct_text}")
    return "／".join(parts) if parts else "无"


def _attribution_lines(attr) -> List[str]:
    """归因三行：同涨同跌 / 相对大盘 / 仓位集中度。"""
    lines = []
    if not attr:
        return lines
    if attr.get("all_down"):
        lines.append(f"  同涨同跌：{attr.get('down', 0)} 只今日全部收跌 → 系统性β 而非个股α")
    elif attr.get("mostly_down"):
        survivors = "、".join(attr.get("up_names") or [])
        tail = f"，仅{survivors}抗跌" if survivors else ""
        lines.append(
            f"  同涨同跌：跌 {attr.get('down', 0)} / {attr.get('down', 0) + attr.get('up', 0) + attr.get('flat', 0)}"
            f" → 系统性走弱{tail}"
        )
    elif attr.get("all_up"):
        lines.append(f"  同涨同跌：{attr.get('up', 0)} 只今日全部收涨")
    elif attr.get("mostly_up"):
        lines.append(f"  同涨同跌：涨 {attr.get('up', 0)} 只，整体偏强")
    else:
        lines.append(
            f"  同涨同跌：涨 {attr.get('up', 0)} / 跌 {attr.get('down', 0)}"
            f" / 平 {attr.get('flat', 0)} → 个股分化，非系统性"
        )

    buckets = attr.get("vs_index") or {}
    if buckets:
        lag = buckets.get("lag") or []
        inline = buckets.get("inline") or []
        lead = buckets.get("lead") or []
        lag_text = ""
        if lag:
            lag_text = "（" + "／".join(
                f"{it['name']}{it['vs']:+.1f}pp" for it in lag[:3]
            ) + "）"
        lines.append(
            f"  相对大盘：跟跌 {len(inline)}｜超跌 {len(lag)}{lag_text}｜抗跌 {len(lead)}"
        )

    top3 = attr.get("concentration_top3_pct")
    if top3 is not None:
        lines.append(f"  仓位集中度：前 3 只占 {top3:.0f}%")
    return lines


def sector_tech_lines(tech, vs_own) -> List[str]:
    """板块技术面两行：板块自己的趋势 + 个股相对自己板块。

    后者才是板块技术面的产出 —— 只比「个股 vs 沪指」答不了「是个股问题还是板块问题」。
    """
    lines = []
    tech = tech or {}
    covered = int(tech.get("covered") or 0)
    if not covered:
        missing = tech.get("missing") or []
        if missing:
            lines.append(f"  板块技术面：{len(missing)} 个板块缺代理指数（成分股日线不足），暂不判板块趋势")
        return lines

    mean_rs = tech.get("rs_mean")
    mean_text = f"｜平均相对强弱 {mean_rs:+.1f}pp" if mean_rs is not None else ""
    lines.append(
        f"  板块技术面：跌破M20 {tech.get('below_ma20', 0)}/{covered}"
        f"｜转弱 {tech.get('trend_weak', 0)}"
        f"｜弱于大盘 {tech.get('rs_weak', 0)} / 强于 {tech.get('rs_strong', 0)}"
        f"{mean_text}"
    )

    vs_own = vs_own or {}
    lag = vs_own.get("lag") or []
    inline = vs_own.get("inline") or []
    lead = vs_own.get("lead") or []
    if lag or lead:
        lag_text = ""
        if lag:
            lag_text = "（" + "／".join(
                f"{it['name']}{it['vs']:+.1f}pp" for it in lag[:3]
            ) + "）"
        lines.append(
            f"  相对自己板块：跑输 {len(lag)}{lag_text}"
            f"｜跟住 {len(inline)}｜强于 {len(lead)}"
            f"    ← 跑输的才是个股自身问题"
        )
    elif inline:
        lines.append(
            f"  相对自己板块：{len(inline)} 只都跟着自己板块走，"
            f"今日弱势属板块 β，不是个股 α"
        )
    return lines


def _probe_lines(recommendation, evaluations) -> List[str]:
    """筑底阶段轻仓试错的独立展示行。

    筑底试错不进入正常加仓排名（selected 恒 False）、不包装成普通买入/加仓，
    但 probe 股数与“不超过初始仓位金额25%”的上限口径要出现在报告里，
    否则下游只看 selected 时这段信息永远不可见。probe 判断用 recommendation
    上新增的 probe 布尔字段；`is True` 严格比较，避免 Mock 之类的替身误命中。
    """
    candidates = list(evaluations or [])
    if recommendation is not None and not isinstance(recommendation, dict):
        candidates.append(recommendation)
    lines = []
    for item in candidates:
        if getattr(item, "probe", False) is not True:
            continue
        shares = int(_safe_float(getattr(item, "shares", 0), 0.0))
        if shares <= 0:
            continue
        amount = _safe_float(getattr(item, "amount"), 0.0)
        cap_amount = getattr(item, "probe_cap_amount", None)
        cap_text = (
            f"（{cap_amount:,.0f}元）" if _safe_float(cap_amount, 0.0) > 0 else ""
        )
        stop_price = _safe_float(getattr(item, "stop_price", 0.0), 0.0)
        stop_text = f"{stop_price:.2f}" if stop_price > 0 else "失效位"
        lines.append(
            f"  筑底轻仓试错（非普通买入/加仓，不进加仓排名）：{item.name}（{item.code}）｜"
            f"试错参考 {shares}股／{amount:,.0f}元｜"
            f"上限：不超过初始仓位金额25%{cap_text}｜"
            f"失效：筑底结构破坏或跌破{stop_text}即取消试错"
        )
    return lines


def _addition_diagnostic_lines(recommendation, evaluations, meta) -> List[str]:
    by_code = {
        str(item.code): item for item in evaluations
        if getattr(item, "code", None)
    }
    if getattr(recommendation, "code", None):
        by_code.setdefault(str(recommendation.code), recommendation)
    if "addition_holdings" in meta:
        holdings = {
            str(item.get("code")): item.get("name") or item.get("code")
            for item in meta["addition_holdings"] or []
            if item.get("code") and _safe_float(item.get("quantity")) > 0
        }
    else:
        holdings = {code: item.name for code, item in by_code.items()}
    if not holdings:
        return ["  逐股加仓评估：暂无持仓评估记录"]
    lines = ["  逐股加仓评估（条件说明，不是额外买入指令）："]
    for code, name in holdings.items():
        item = by_code.get(code)
        if item is None:
            lines.append(f"  {name}（{code}）｜未评估：本轮未取得评估结果，请刷新或检查数据")
            continue
        if getattr(item, "assessment_error", False):
            lines.append(f"  {name}（{code}）｜评估失败：本轮数据处理异常，请刷新或检查日志")
            continue
        if getattr(item, "selected", False):
            if code == getattr(recommendation, "code", None):
                status = "符合个股条件，本轮优先候选"
            else:
                status = "符合个股条件，非本轮优先候选"
        elif getattr(item, "probe", False) and getattr(item, "shares", 0) > 0:
            status = "仅试错评估，不进入普通加仓排名"
        elif getattr(item, "data_issues", ()) or getattr(item, "missing", ()):
            status = "数据待补齐，未形成普通加仓候选"
        else:
            status = "未形成普通加仓候选"
        if meta.get("addition_paused"):
            status += "；组合暂停新增"
        lines.append(f"  {name}（{code}）｜{status}")
        groups = (
            ("已通过", getattr(item, "passed_checks", ())),
            ("未通过", getattr(item, "signal_blockers", ())),
            ("数据问题", getattr(item, "data_issues", ()) or getattr(item, "missing", ())),
            ("资金/仓位", getattr(item, "capital_issues", ())),
        )
        for label, values in groups:
            if values:
                lines.append(f"    {label}：" + "；".join(values))
        if not getattr(item, "diagnostics_available", False) and not any(
            getattr(item, field, ()) for field in ("passed_checks", "signal_blockers", "data_issues", "capital_issues")
        ):
            reasons = getattr(item, "reasons", ()) or ("未提供结构化检查结果，请刷新评估",)
            lines.append("    原评估说明（未分类）：" + "；".join(reasons))
    return lines


def format_addition_section(recommendation, evaluations=None, meta=None) -> List[str]:
    """生成独立的持仓加仓机会章节，不重新计算或强制产生候选。"""
    meta = meta or {}
    lines = ["四、加仓机会"]
    data_date = str(
        meta.get("addition_data_date")
        or meta.get("fundamental_date")
        or meta.get("quote_date")
        or "—"
    )
    evaluations = list(evaluations or [])
    diagnostics = _addition_diagnostic_lines(recommendation, evaluations, meta)
    failed = isinstance(recommendation, dict) and recommendation.get("error")
    if meta.get("addition_paused"):
        lines.append("  组合暂停：先处理未解决风险或缺失数据，暂不新增；个股评估仍列示")
        if failed:
            lines.append("  加仓评估暂不可用，不影响原风险结论")
        lines.append(f"  数据日期：{data_date}")
        lines.extend(diagnostics)
        return lines
    if failed:
        lines.append("  加仓评估暂不可用，不影响原风险结论")
        lines.extend(diagnostics)
        return lines
    if meta.get('addition_execution_pending'):
        lines.append('  基础评估不是即时买点；等待重点名单及盘中价格确认，不依据本节直接买入')
        lines.append(f'  数据日期：{data_date}')
        lines.extend(diagnostics)
        return lines
    if (
        recommendation is None
        or not getattr(recommendation, "selected", False)
        or getattr(recommendation, "shares", 0) <= 0
    ):
        lines.append("  当前不建议加仓")
        lines.append(f"  数据日期：{data_date}")
        lines.extend(_probe_lines(recommendation, evaluations))
        lines.extend(diagnostics)
        return lines

    shares = int(getattr(recommendation, "shares", 0))
    amount = _safe_float(getattr(recommendation, "amount"), 0.0)
    price = 0.0
    if shares > 0:
        price = amount / shares
    lines.append(
        f"  {recommendation.name}（{recommendation.code}）｜综合"
        f"{recommendation.composite_score:.1f}｜技术{recommendation.technical_score:.1f}"
        f"｜基本面{recommendation.fundamental_score:.1f}"
    )
    lines.append(
        f"  参考买入：{shares}股／{_fmt_amount(amount)}元｜现价{price:.2f}"
        f"｜止损{recommendation.stop_price:.2f}"
    )
    lines.append(
        f"  仓位：{recommendation.position_pct_before:.1f}% → "
        f"{recommendation.position_pct_after:.1f}%"
    )
    lines.append(
        f"  周期分：年K{recommendation.yearly_score:.1f}｜"
        f"月K{recommendation.monthly_score:.1f}｜周K{recommendation.weekly_score:.1f}"
    )
    lines.append("  支持证据：" + "；".join(recommendation.reasons or ("暂无",)))
    if recommendation.missing:
        lines.append("  待补数据：" + "；".join(recommendation.missing[:3]))
    lines.append(f"  数据日期：{data_date}")
    lines.append(
        "  失效条件：跌破可信止损位、日线转弱、基本面转为 ALERT，"
        "或关键数据超过30天未更新"
    )
    lines.extend(_probe_lines(recommendation, evaluations))
    lines.extend(diagnostics)
    return lines


def _compact_fundamental_reason(reason: Any) -> str:
    text = re.sub(r"^公告提示：", "", str(reason or "").strip())
    for keyword, label in (
        ("保留意见", "审计保留意见"),
        ("监管措施", "监管/处罚"),
        ("处罚", "监管/处罚"),
        ("解除冻结", "股份冻结"),
        ("冻结", "股份冻结"),
        ("经营现金流", "现金流弱"),
        ("扣非", "扣非占比低"),
        ("收现比", "收现比低"),
        ("ROE", "ROE为负"),
        ("其他应收款", "资金占用"),
        ("有息负债", "偿债压力"),
        ("偿债", "偿债压力"),
        ("评分", "财务评分低"),
    ):
        if keyword in text:
            return label
    first = re.split(r"[；;。]", text, maxsplit=1)[0].strip()
    return first[:28] + "…" if len(first) > 28 else first


def _compact_fundamental_review(results) -> str:
    items = []
    for result in results or []:
        if _safe_float(result.get("quantity"), 0.0) <= 0:
            continue
        if result.get("fundamental_level") != "ALERT":
            continue
        reasons = list(result.get("fundamental_reasons") or [])
        reason = _compact_fundamental_reason(reasons[0]) if reasons else "待核实"
        items.append(f"{result.get('name') or result.get('code') or '未知'}（{reason}）")
    if not items:
        return "暂无已识别的基本面红灯；未识别不代表无风险"
    if len(items) > 6:
        items = items[:6] + [f"等{len(items)}只"]
    return "；".join(items) + "；仅核实，不据此卖出"


def _compact_market_timing(text: Any) -> str:
    parts = []
    for line in str(text or "").splitlines():
        for raw in re.split(r"[；;]", line):
            part = re.split(r"天数仅作", raw, maxsplit=1)[0].strip("。； ")
            if not part or part.startswith(("数据口径：", "边界：")):
                continue
            parts.append(part)
    return "；".join(parts)


def _compact_capital_flow(text: Any) -> str:
    parts = []
    for line in str(text or "").splitlines():
        for raw in re.split(r"[；;]", line):
            part = raw.strip()
            if not part or part.startswith("口径："):
                continue
            parts.append(part)
    return "；".join(parts)


def _compact_market_flow(text: Any) -> str:
    parts = []
    for line in str(text or "").splitlines():
        for raw in re.split(r"[；;]", line):
            part = raw.strip()
            if not part or part.startswith("口径："):
                continue
            parts.append(part)
    return "；".join(parts)


def _short_action(reason: Any) -> str:
    text = str(reason or "").strip()
    if text.startswith("行情或技术数据缺失/日期不一致"):
        return "数据日期未对齐，先刷新，不生成动作"
    return text


def _compact_priority_headline(text: Any) -> str:
    return str(text or "").replace(
        "行情或技术数据缺失/日期不一致，先刷新核实，不据此生成买卖动作",
        "数据日期待刷新，暂不动作",
    )


def _action_group_lines(actions) -> List[str]:
    groups = {}
    for item in actions or []:
        key = (item.get("tier_label") or "", _short_action(item.get("action")))
        groups.setdefault(key, []).append(item)
    if not groups:
        return ["  暂无可排序持仓；缺行情不代表无风险。"]

    lines = []
    for (label, reason), items in groups.items():
        if len(items) == 1:
            lines.append(f"  [{label}] {items[0].get('name')}｜{reason}")
            continue
        names = "、".join(str(item.get("name") or "") for item in items[:8])
        if len(items) > 8:
            names += f" 等{len(items)}只"
        lines.append(f"  [{label}] {len(items)}只｜{reason}")
        lines.append(f"    优先：{names}")
    return lines


def _common_action(results, decisions, minimum_ratio=0.5) -> Optional[str]:
    counts = {}
    for item in results or []:
        reason = str((decisions.get(id(item)) or {}).get("reason") or "").strip()
        if reason:
            counts[reason] = counts.get(reason, 0) + 1
    if not counts:
        return None
    reason, count = max(counts.items(), key=lambda pair: pair[1])
    if count >= 2 and count >= len(results or []) * minimum_ratio:
        return reason
    return None


def _common_text(values, minimum_count=2, minimum_ratio=0.5) -> Optional[str]:
    counts = {}
    for value in values or []:
        text = str(value or "").strip()
        if text:
            counts[text] = counts.get(text, 0) + 1
    if not counts:
        return None
    value, count = max(counts.items(), key=lambda pair: pair[1])
    if count >= minimum_count and count >= len(values or []) * minimum_ratio:
        return value
    return None


def format_market_context_section(overview) -> List[str]:
    """把市场时点、资金流和缺口合并为紧凑的市场背景。

    证据卡与判断复核中的数字已在市场/归因章节出现；完整报告不再重复一遍。
    """
    overview = overview or {}
    parts = []

    timing = _compact_market_timing(overview.get("market_timing"))
    if timing:
        parts.append(("市场", timing))

    capital_flow = _compact_capital_flow(overview.get("capital_flow"))
    if capital_flow:
        parts.append(("资金", capital_flow))

    market_flow = _compact_market_flow(overview.get("market_flow"))
    if market_flow:
        parts.append(("大盘资金", market_flow))

    review = overview.get("decision_review") or {}
    review_bits = []
    missing = review.get("missing") or []
    if missing:
        review_bits.append(f"缺失：{'；'.join(missing)}")
    if review_bits:
        parts.append(("复核", "；".join(review_bits)))

    t_filter = format_t_filter_events(overview.get("t_filter_events"))
    outcome = summarize_t_filter_outcomes(overview.get("t_filter_events"))
    t_bits = [line.strip() for line in t_filter.splitlines() if line.strip()] if t_filter else []
    if outcome:
        t_bits.append(outcome + "；仅记录事实")
    if t_bits:
        parts.append(("做T", "；".join(t_bits)))

    if not parts:
        return []
    return ["市场背景"] + [f"  {label}：{value}" for label, value in parts]


def format_news_impact_section(impacts) -> List[str]:
    """「七、近两日利好/利空」：只显示有真利好/真利空的个股。

    impacts 来自 news_impact.NewsImpactService（含「无」条目），这里过滤。
    全部为「无」时保留单行说明——让用户知道这一节跑过，而不是悄悄缺席。
    """
    lines = ["七、近两日利好/利空"]
    qualifying = [
        item for item in (impacts or [])
        if str(item.get("direction") or "") in ("利好", "利空")
    ]
    if not qualifying:
        lines.append("  近两日无明确利好/利空事项。")
    # 风险优先：利空排前面，先看要躲什么再看机会。
    qualifying.sort(key=lambda item: 0 if item.get("direction") == "利空" else 1)
    for item in qualifying:
        name = item.get("name") or item.get("code") or ""
        note = str(item.get("note") or "").strip()
        head = f"  {item.get('direction')} {name}"
        lines.append(f"{head}：{note}" if note else head)
        evidence_bits = []
        for evidence in (item.get("evidence") or [])[:2]:
            title = str(evidence.get("title") or "").strip()
            if not title:
                continue
            source = str(evidence.get("source") or "")
            date = str(evidence.get("date") or "")
            evidence_bits.append(f"{source} {date}「{title}」")
        if evidence_bits:
            lines.append("    证据：" + "｜".join(evidence_bits))
    # 口径行：AI 判定 or 降级的关键词口径，用户得知道这一节是谁下的结论。
    if qualifying and any(item.get("ai") for item in qualifying):
        lines.append("  （来源：公司公告 + 东财新闻，DeepSeek 判定真伪；仅汇总公开信息，不构成投资建议）")
    elif qualifying:
        lines.append("  （口径：公司公告关键词判定——AI 判定不可用，新闻未纳入）")
    return lines


def format_wallstreetcn_important_section(leads) -> List[str]:
    """独立展示本地匹配的 score=2 媒体线索，不对快讯做方向性判断。"""
    lines = ["华尔街见闻重要快讯（本地关键词匹配，score=2，非交易所公告）"]
    if not isinstance(leads, Mapping) or not leads.get("available"):
        lines.append("  暂缺")
        return lines
    by_code = leads.get("by_code") or {}
    names = leads.get("names") or {}
    matched = [
        (str(code), rows) for code, rows in by_code.items()
        if isinstance(rows, list) and rows
    ]
    if not matched:
        lines.append("  未匹配到，不代表没有相关事件")
        return lines
    for code, rows in sorted(matched):
        lines.append(f"  {names.get(code) or code}（{code}）")
        for row in rows[:2]:
            title = str(row.get("title") or "").strip()
            if not title:
                continue
            line = f"    {row.get('published_at') or '时间暂缺'}｜{title}"
            channels = [str(item).strip() for item in row.get("channels") or [] if str(item).strip()]
            if channels:
                line += f"｜频道：{'、'.join(channels)}"
            line += f"｜{row.get('url') or '链接暂缺'}"
            lines.append(line)
    lines.append("  （媒体线索仅供核查，不自动定性为利好或利空）")
    return lines


def format_daily_report(
    overview,
    results,
    pnl,
    meta,
    addition=None,
    evaluations=None,
    news_impact=None,
    wallstreetcn_leads=None,
) -> str:
    """拼装完整报告：盈亏归因、技术整体、整体建议、加仓、优先处理、逐股明细、
    近两日利好/利空（news_impact=None 时整节跳过——判定服务不可用，与「全部无
    利好利空」的单行说明是两回事）。华尔街见闻媒体线索单独渲染，绝不参与方向判定。"""
    overview = overview or {}
    results = results or []
    pnl = pnl or {}
    meta = meta or {}
    p = overview.get("pnl") or {}
    t = overview.get("trend") or {}
    vs = overview.get("vs_index") or {}
    # 优先复用 overview 里 build_overview 已算好的 actions；没有才本地重算。
    actions = overview.get("actions")
    if actions is None:
        actions = build_actions(results, pnl)
    row_by_code = _row_by_code(pnl)
    n = int(overview.get("n_holdings") or 0)

    # 廉价收敛：同一份报告对同一只股的 decision 只求值一次，
    # 供加仓降级判断、优先级排序与逐股明细复用（不改对外签名/输出）。
    decision_cache: Dict[int, dict] = {}

    def cached_decision(item) -> dict:
        key = id(item)
        decision = decision_cache.get(key)
        if decision is None:
            decision = decision_for_result(item)
            decision_cache[key] = decision
        return decision

    mode = meta.get("mode") or "intraday"
    mode_text = "收盘定稿" if mode == "final" else "盘中，数字会变"
    lines = [
        f"持仓信息 {meta.get('generated_at', '')}（{mode_text}）",
        f"数据日期 {meta.get('quote_date') or '—'}｜"
        f"持仓 {n} 只｜观察 {overview.get('n_watched', 0)} 只｜"
        f"缺行情 {overview.get('n_missing', 0)} 只",
    ]
    priority_lines = summary_for_results(results)
    highest = priority_lines[0]
    if highest:
        lines.extend(["", "今日要点", f"  {_compact_priority_headline(highest)}"])
        lines.append(f"  风险核实：{_compact_fundamental_review(results)}")
        buy_line = next(
            (line for line in priority_lines if line.startswith("买入机会：")),
            None,
        )
        if buy_line:
            lines.append(f"  {buy_line}")

    market_context = format_market_context_section(overview)
    if market_context:
        lines.extend([""])
        lines.extend(market_context)

    lines.extend(["", "一、今日盈亏归因"])

    if n == 0:
        lines.append("尚未配置实际持仓" + (
            f"（观察股 {overview.get('n_watched', 0)} 只不计盈亏）"
            if overview.get("n_watched") else ""
        ))
    else:
        today_total_raw = p.get("today_total")
        today_total = _safe_float(today_total_raw, 0.0)
        today_pct = p.get("today_pct")
        pct_text = f"（{today_pct:+.2f}%）" if today_pct is not None else "（口径不足，不给涨跌幅）"
        today_text = (
            f"今日 {_fmt_pnl_amount(today_total)} 元{pct_text}"
            if today_total_raw is not None else
            "今日盈亏口径不足（缺行情或账本数据）"
        )
        base_text = (
            f"｜昨收持仓市值基数 {_safe_float(p.get('day_base')):,.0f} 元"
            if _safe_float(p.get("day_base"), 0.0) > 0 else ""
        )
        # 浮动盈亏口径不足要按真实原因区分：缺行情（today/float_total 被置
        # None）和成本未填（float_ready=False）都会让 float_total 为 None，
        # 统一说“成本未填”会把缺行情讲错。
        rows = pnl.get("rows") or []
        has_cost = any(_safe_float(r.get("cost"), 0.0) > 0 for r in rows)
        missing_quotes = (
            int(p.get("missing") or 0) > 0 or int(pnl.get("missing") or 0) > 0
        )
        if p.get("float_total") is not None:
            suffix = (
                "（仅已填成本部分，部分持仓成本未填）"
                if p.get("float_complete") is False else "（相对成本）"
            )
            float_text = f"{_fmt_pnl_amount(p.get('float_total'))} 元{suffix}"
        elif missing_quotes and not has_cost:
            float_text = "口径不足（缺行情或成本未填）"
        elif missing_quotes:
            float_text = "口径不足（缺行情）"
        else:
            float_text = "口径不足（成本未填）"
        account = p.get("account") or {}
        account_status = account.get("status")
        if account_status == "complete":
            headline = "账户"
        elif account_status == "incomplete":
            headline = "当前持仓"
        else:
            headline = "组合"
        lines.append(
            f"  {headline}：{today_text}｜"
            f"涨{p.get('winners', 0)} 跌{p.get('losers', 0)} 平{p.get('flat', 0)}"
            f"｜浮动盈亏 {float_text}{base_text}"
        )
        if account_status == "complete":
            lines.append(
                f"  当日交易：已实现 {_fmt_pnl_amount(account.get('realized_total'))} 元｜"
                f"费用 {_safe_float(account.get('fees')):,.2f} 元｜"
                f"当前持仓贡献 {_fmt_pnl_amount(account.get('holdings_today_total'))} 元"
            )
        elif account_status == "incomplete":
            reasons = "；".join(str(item) for item in account.get("reasons") or [])
            lines.append(f"  账户今日盈亏：数据不足（{reasons}）")

        if vs.get("excess_pp") is not None:
            lines.append(
                f"  相对指数：沪指 {_safe_float(vs.get('index_pct')):+.2f}%｜超额 "
                f"{_safe_float(vs.get('excess_pp')):+.2f}pp（{vs.get('verdict')}）"
            )
        elif vs:
            lines.append(f"  相对指数：{vs.get('verdict')}")
        else:
            lines.append("  相对指数：无法比较（缺组合涨跌幅）")

        lines.append(
            f"  贡献：拖累前{min(3, n)} {_today_name_list(p.get('top_drag'), 3)}"
            f"｜扛住的 {_today_name_list(p.get('top_boost'), 3)}"
            f"｜浮亏金额前{min(3, n)} {_float_name_list(p.get('top_float_loss'), 3)}"
        )
        attribution = [
            line.strip() for line in _attribution_lines(overview.get("attribution") or {})
        ]
        if attribution:
            lines.append("  结构：" + "｜".join(attribution))
        sector_bits = [
            line.strip() for line in sector_lines(overview.get("sectors") or {})
        ]
        if sector_bits:
            lines.append("  板块：" + "｜".join(sector_bits))
        sector_tech = [
            line.strip() for line in sector_tech_lines(
                overview.get("sector_tech"), overview.get("vs_own_sector"),
            )
        ]
        if sector_tech:
            lines.append("  板块技术：" + "｜".join(sector_tech))

    lines.extend(["", "二、技术面整体判断"])
    if not results:
        lines.append("  暂无已分析的持仓（等待行情或分析槽位）。")
    else:
        nr = len(results)
        cross = t.get("deep_and_break", 0)
        e = t.get("entry") or {}
        lines.append(
            f"  趋势：跌破 M20/转弱 {t.get('below_ma20', 0)}｜站上 M20 {t.get('above_ma20', 0)}"
            + (f"｜未知 {t.get('ma20_unknown')}" if t.get("ma20_unknown") else "")
            + f"｜入场突破 {e.get('BREAKOUT', 0)}/回踩 {e.get('PULLBACK_M20', 0)}"
            f"/无结构 {e.get('NO_STRUCTURE', 0)}"
        )
        lines.append(
            f"  风险：深套 {t.get('deep_loss', 0)}｜破位 {t.get('risk_break', 0)}"
            f"｜深套且破位 {cross}｜量价风险 {t.get('vp_risk_tags', 0)}"
            f"｜位置 低{t.get('pos_low', 0)}/中{t.get('pos_mid', 0)}/高{t.get('pos_high', 0)}"
        )
        detail_bits = []
        if t.get("score_mean") is not None:
            worst = t.get("worst") or {}
            worst_text = (
                f"｜最低 {worst.get('name')} {_safe_float(worst.get('score')):+.0f}"
                if worst else ""
            )
            detail_bits.append(
                f"评分均值 {_safe_float(t.get('score_mean')):+.1f}"
                f"｜负分 {t.get('score_neg', 0)} 只{worst_text}"
            )
        detail_bits.append(
            f"近20日弱/强 {t.get('rs_weak', 0)}/{t.get('rs_strong', 0)}"
            f"｜大盘过滤降级 {t.get('benchmark_filtered', 0)} 只"
        )
        detail_bits.append(f"低开/冲高回落 {t.get('gap_down_or_fade', 0)} 只")
        if nr and t.get("deep_loss", 0) == 0 and t.get("risk_break", 0) == 0:
            detail_bits.append("今日无破位/深套风险")
        lines.append("  其他：" + "｜".join(detail_bits))

    cautions = overview.get("cautions") or []
    if cautions:
        lines.append("  ⚠ 风险提示：" + "；".join(cautions))

    unresolved_priority = bool(meta.get("addition_paused")) or any(
        cached_decision(item)["order"] <= 3
        for item in results if _safe_float(item.get("quantity")) > 0
    )
    lines.extend([""])
    lines.append("三、持仓整体操作建议")
    if unresolved_priority:
        lines.append("  只处理已确认风险；深套不自动升级或豁免，也不补仓或做T。")
    else:
        lines.append("  未触发风险处置条件；新增仓位只从加仓章节的已确认候选中复核。")
    lines.extend([""])
    addition_meta = dict(meta, addition_paused=unresolved_priority)
    if "addition_holdings" not in addition_meta and results:
        addition_meta["addition_holdings"] = results
    lines.extend(format_addition_section(addition, evaluations, addition_meta))
    if meta.get('opportunity_lines'):
        lines.extend(['', '重点持仓与盘中机会（以标注时间为准）'])
        lines.extend('  ' + line for line in meta['opportunity_lines'])
    lines.extend(["", "五、优先处理"])
    lines.extend(_action_group_lines(actions))

    lines.extend(["", "六、逐股明细（按优先级）"])
    if not results:
        lines.append("  暂无已分析的持仓。")
    else:
        for item in results:
            cached_decision(item)
        common_action = _common_action(results, decision_cache)
        common_trend = _common_text([
            (item.get("entry_structure") or {}).get("trend_assessment", {}).get("short_trend")
            for item in results
        ])
        common_hold = _common_text([
            (item.get("entry_structure") or {}).get("continuation_hold", {}).get("state_label")
            or (item.get("continuation_hold") or {}).get("state_label")
            for item in results
        ])
        quote_dates = [str(item.get("trade_date") or "—") for item in results]
        tech_dates = [str(item.get("data_as_of") or "—") for item in results]
        quote_date = max(sorted(set(quote_dates)), key=quote_dates.count)
        tech_date = max(sorted(set(tech_dates)), key=tech_dates.count)
        stale_count = sum(1 for item in results if not cached_decision(item).get("fresh"))
        if stale_count:
            lines.append(
                f"  数据：行情{quote_date}／技术{tech_date}；"
                f"{stale_count}/{len(results)} 只日期未对齐，统一只做风险观察"
            )
        else:
            lines.append(f"  数据：行情{quote_date}／技术{tech_date}")
        lines.append("  主力意图：按近20日量价、OBV、相对强弱推断，非真实机构持仓")
        if common_action:
            lines.append(f"  共同判断：{_short_action(common_action)}")
        if common_trend:
            lines.append(f"  共同趋势：{common_trend}")
        if common_hold:
            lines.append(f"  共同持有策略：{common_hold}（技术标签，非交易指令）")
        # 共同限制提升到节首：多数持仓的限制组合完全相同时，逐股重复 19 遍
        # 只会产生噪音；逐股只展示与共同组合不同的限制
        blocker_counts = {}
        for item in results:
            perms = (
                item.get("trade_permissions")
                or (item.get("entry_structure") or {}).get("trade_permissions")
                or {}
            )
            key = tuple(perms.get("blockers") or [])
            blocker_counts[key] = blocker_counts.get(key, 0) + 1
        common_blockers = ()
        common_count = 0
        if blocker_counts:
            common_blockers, common_count = max(
                blocker_counts.items(), key=lambda kv: kv[1]
            )
            if common_count < 2 or common_count < max(1, len(results) // 2):
                common_blockers, common_count = (), 0
        if common_blockers:
            lines.append(
                f"  共同限制（{common_count}/{len(results)} 只相同，逐股不再重复）："
                + "；".join(common_blockers)
            )
        ordered = sorted(
            results,
            key=lambda r: sort_key(cached_decision(r)),
        )
        for result in ordered:
            lines.extend(
                _format_one_position(
                    result,
                    row_by_code.get(result.get("code", "")) or {},
                    decision=cached_decision(result),
                    common_blockers=common_blockers,
                    common_action=common_action,
                    common_trend=common_trend,
                    common_hold=common_hold,
                )
            )
            lines.append("")

    if news_impact is not None:
        lines.extend([""])
        lines.extend(format_news_impact_section(news_impact))
    if wallstreetcn_leads is not None:
        lines.extend([""])
        lines.extend(format_wallstreetcn_important_section(wallstreetcn_leads))

    lines.extend([
        "口径：今日盈亏=数量×(现价−昨收)；组合涨跌幅按昨日持仓市值；评分不是上涨概率。",
        "今日榜括号份额=占当日持仓盈亏绝对额合计；浮亏榜括号为相对成本浮亏幅度。",
        "排序口径：portfolio-priority-v1｜风险类别→严重程度→数据确认→持仓市值降序→代码。",
        "主力意图是量价行为推断，不是真实机构账户交易；不独立构成买卖信号。",
        "研究观察标签（放量加速/高位分歧）来自历史事件研究，未实盘验证，不参与评分与动作。",
        "除权日当日盈亏含除权影响。⚠️ 市场有风险，投资需谨慎，不构成投资建议。",
    ])
    return "\n".join(lines)


def _format_one_position(
    result, row, decision=None, common_blockers=(), common_action=None,
    common_trend=None, common_hold=None,
) -> List[str]:
    """逐股三行：持仓盈亏、主力意图与趋势、风险/动作。

    decision 可由调用方传入（format_daily_report 的缓存复用），缺省时自算。
    与节首相同的限制和动作不再逐股重复，避免 20 只持仓复制 20 遍同一句话。
    """
    code = result.get("code", "")
    name = result.get("name") or code
    quantity = _safe_float(result.get("quantity"), 0.0)
    cost = _safe_float(result.get("cost"), 0.0)
    position_text = f"{name}（{code}） 持仓{quantity:.0f}股"
    if cost > 0:
        position_text += f"｜成本{cost:.2f}"

    today = row.get("today")
    today_text = (
        f"今日 {_fmt_pnl_amount(today)}"
        + (f"（{_safe_float(row.get('pct')):+.2f}%）" if row.get("pct") is not None else "")
        if today is not None else "今日 --（等待行情）"
    )
    floating = row.get("floating")
    floating_label = "浮盈" if _safe_float(floating) >= 0 else "浮亏"
    floating_text = (
        f"｜{floating_label} {_fmt_pnl_amount(floating)}"
        + (f"（{_safe_float(floating_pct_of(result)):+.1f}%）"
           if floating_pct_of(result) is not None else "")
        if floating is not None else ""
    )
    weight = row.get("weight")
    weight_text = f"｜市值权重 {weight:.0f}%" if weight else ""
    decision = decision or decision_for_result(result)
    out = [f"{position_text}｜{today_text}{floating_text}{weight_text}"]

    entry_info = result.get("entry_structure") or {}
    trend = entry_info.get("trend_assessment") or {}
    high = entry_info.get("high_position") or {}
    strong = entry_info.get("strong_continuation") or result.get("strong_continuation") or {}
    hold = entry_info.get("continuation_hold") or result.get("continuation_hold") or {}
    permissions = result.get("trade_permissions") or entry_info.get("trade_permissions") or {}
    blockers = list(permissions.get("blockers") or [])

    intent = result.get("capital_intent")
    if not hasattr(intent, "label"):
        intent = infer_capital_intent(result)
    context = [format_capital_intent(intent)]
    short_trend = str(trend.get("short_trend") or "").strip()
    major_trend = str(trend.get("major_trend") or "").strip()
    if short_trend and short_trend != "数据不足" and short_trend != common_trend:
        context.append(f"趋势：{short_trend}")
    if major_trend and "数据不足" not in major_trend and major_trend != short_trend:
        context.append(f"大趋势：{major_trend}")
    high_state = str(high.get("state") or "").strip()
    if high_state and high_state not in {"非高位", "数据不足"}:
        context.append(f"高位结构：{high_state}")
    risk_line = str(strong.get("risk_line") or "").strip()
    risk_price = _positive_float(strong.get("risk_price"))
    if risk_line or risk_price is not None:
        context.append(
            f"风险线：{risk_line or '短线'}"
            + (f" {risk_price:.2f}" if risk_price is not None else "")
        )
    hold_label = hold.get("state_label") or hold.get("state") if hold else None
    if hold_label and hold_label != common_hold:
        context.append(f"持有策略：{hold_label}")
    if entry_info.get("can_enter") or result.get("can_enter"):
        context.append("日线就绪（非交易执行）")
    if blockers and tuple(blockers) != tuple(common_blockers):
        context.append("差异限制：" + "；".join(blockers))
    watch_tag = acceleration_watch_tag(result)
    if watch_tag:
        context.append(watch_tag)
    chip_line = result.get("chip_line")
    if chip_line:
        context.append(f"{chip_line}（估算）")
    out.append("｜".join(context))

    state_parts = [
        f"状态 {decision['label']}",
        f"{_safe_float(result.get('score')):+.0f}分",
        f"现价 {_safe_float(result.get('price')):.2f}",
    ]
    support = _safe_float(result.get("support"), 0.0)
    resistance = _safe_float(result.get("resistance"), 0.0)
    if support > 0:
        state_parts.append(f"{'破支撑' if is_broken(result) else '支撑'} {support:.2f}")
    else:
        state_parts.append("支撑 —")
    state_parts.append(f"压力 {resistance:.2f}" if resistance > 0 else "压力 —")
    anchor_line = format_anchor_line(result.get("pullback_anchor"))
    if anchor_line:
        state_parts.append(anchor_line)

    tags = []
    age = result.get("data_age_days")
    if age is not None and _safe_float(age) > STALE_DATA_DAYS:
        tags.append(
            f"日线停在{result.get('data_as_of') or '未知'}（落后{float(age):.0f}天）"
        )
    if is_deep(result):
        tags.append(f"深套(阈值{_safe_float(deep_loss_threshold_of(result)):.0f}%)")
    closes_below = _safe_float(result.get("closes_below_ma20"), 0.0)
    if result.get("trend_weak"):
        tags.append("跌破M20" + (f"(连{closes_below:.0f}日)" if closes_below >= 2 else ""))
    opening = result.get("opening") or {}
    structure = str(opening.get("structure") or "")
    gap_pct = _safe_float(opening.get("gap_pct"), 0.0)
    if "低开低走" in structure:
        tags.append("低开低走")
    elif "高开低走" in structure:
        tags.append("高开低走")
    elif abs(gap_pct) >= 1.0:
        tags.append(f"跳空{gap_pct:+.2f}%")
    intraday = result.get("intraday_signal") or {}
    if intraday.get("title"):
        tags.append(f"盘中曾触发：{intraday.get('title')}")
    fundamental_text = str(result.get("action_core") or result.get("action") or "")
    if result.get("fundamental_level") == "ALERT" or "基本面亮红灯" in fundamental_text:
        tags.append("基本面亮红灯")
    if tags:
        state_parts.append("风险 " + "｜".join(tags))

    action_summary = str(decision.get("reason") or "").strip()
    if action_summary and action_summary != common_action:
        state_parts.append(f"动作：{action_summary}")
    stop = result.get("entry_stop_price")
    if stop:
        state_parts.append(f"失效 {_safe_float(stop):.2f}")
    elif support > 0:
        state_parts.append(f"无入场结构｜参考支撑 {support:.2f}")
    else:
        state_parts.append("无入场结构")
    out.append("｜".join(state_parts))
    return out


# ── 渲染：菜单摘要 ──────────────────────────────────────

def menu_title(overview, meta) -> str:
    """父项标题：全菜单最重要的 20 个字符 = 今天亏了多少、涨跌幅多少。"""
    overview = overview or {}
    p = overview.get("pnl") or {}
    n = int(overview.get("n_holdings") or 0)
    if n <= 0:
        return "📦 持仓  （未配置持仓）"
    today_pct = p.get("today_pct")
    if p.get("today_total") is None:
        return "📦 持仓  行情不足"
    account = p.get("account") or {}
    total = _fmt_pnl_amount(p.get("today_total"))
    pct_text = f"｜{today_pct:+.2f}%" if today_pct is not None else ""
    if account.get("status") == "incomplete":
        return f"📦 持仓  {total}{pct_text}｜账户待补成交"
    return f"📦 持仓  {total}{pct_text}"


def format_menu_summary(overview, meta) -> List[str]:
    """菜单信息行（不含「打开完整报告」与宽度填充）。

    原则：菜单行只回答「今天亏了多少 / 比大盘如何 / 最危险的是谁」；
    点开才看得懂的分布统计一律不进菜单。
    """
    overview = overview or {}
    meta = meta or {}
    p = overview.get("pnl") or {}
    t = overview.get("trend") or {}
    vs = overview.get("vs_index") or {}
    actions = overview.get("actions") or []
    n = int(overview.get("n_holdings") or 0)

    if n <= 0:
        return ["尚未配置实际持仓"]

    lines = []
    mode = "收盘定稿" if (meta.get("mode") == "final") else "盘中"
    stamp = meta.get("quote_date") or meta.get("generated_at") or ""
    if vs.get("excess_pp") is not None:
        lines.append(
            f"{mode}｜沪指{_safe_float(vs.get('index_pct')):+.2f}%"
            f"｜超额{_safe_float(vs.get('excess_pp')):+.2f}pp"
        )
    else:
        lines.append(f"{mode}｜{stamp}")

    account = p.get("account") or {}
    if account.get("status") == "incomplete":
        lines.append("⚠ 账户盈亏待补成交价/费用")

    risk_break = int(t.get("risk_break") or 0)
    deep_loss = int(t.get("deep_loss") or 0)
    cross = int(t.get("deep_and_break") or 0)
    missing = int(p.get("missing") or 0)
    if risk_break == 0 and deep_loss == 0:
        lines.append("无破位/深套风险，维持观察")
    else:
        lines.append(
            f"⚠ 破位 {risk_break}｜深套 {deep_loss}"
            + (f"（交叉 {cross}）" if cross else "")
            + (
                f"｜浮亏 {_fmt_pnl_amount(p.get('float_total'))}"
                if p.get("float_total") is not None
                else "｜浮亏 数据不足"
            )
        )
    if missing:
        lines.append(f"⚠ 缺行情或行情过期 {missing} 只，盈亏未按旧数显示")

    for index, item in enumerate(actions[:2]):
        prefix = "先处理" if index == 0 else "其次"
        floating = item.get("floating")
        loss_text = f"·浮亏{_fmt_pnl_amount(floating)}" if floating is not None else ""
        lines.append(f"{prefix}：{item.get('name')} {item.get('tier_label')}{loss_text}")

    drag = p.get("top_drag") or []
    if drag:
        parts = [
            f"{(it.get('name') or '')[:4]}{_fmt_pnl_amount(it.get('today'))}"
            for it in drag[:3]
        ]
        lines.append("拖累：" + "/".join(parts))

    below = int(t.get("below_ma20") or 0)
    if below and below == n:
        filtered = int(t.get("benchmark_filtered") or 0)
        tail = f"｜大盘过滤降级 {filtered} 只" if filtered else ""
        lines.append(f"{below}/{n} 跌破M20{tail}")

    return lines[:MENU_SUMMARY_MAX_LINES]


# ── 收盘定稿 guard ──────────────────────────────────────

def portfolio_fingerprint(positions, extra=None) -> str:
    """持仓指纹：数量/成本变了就算持仓变更；extra 可纳入成交/资金配置。

    必须 round 浮点 —— json 读写微差会让指纹永远对不上，
    于是每天重复定稿（2026-10-12 设计评审时点名的坑）。
    账户盈亏依赖当日成交与费用，报告加仓结论依赖资金配置；这些变化
    也必须能解锁已定稿报告。
    """
    items = []
    for position in positions or []:
        items.append((
            str(position.get("code", "") or ""),
            round(_safe_float(position.get("quantity"), 0.0), 0),
            round(_safe_float(position.get("cost"), 0.0), 2),
        ))
    items.sort()
    payload_object = {"positions": items}
    if extra is not None:
        payload_object["extra"] = extra
    payload = json.dumps(
        payload_object, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"),
    )
    return "sha1:" + hashlib.sha1(payload.encode("utf-8")).hexdigest()


def decide_report_mode(now, quote_date_str, state, fingerprint, complete=True) -> str:
    """该跳过 / 出盘中版 / 出定稿版。返回 "skip" | "intraday" | "finalize"。

    交易日判据是**行情日期**而不是 weekday：_is_trading_hours 与
    _intraday_indicator_slot 只判 weekday()，节假日照样返回槽位，
    拿上一交易日的价去「定稿今天」是错的。
    """
    today = now.strftime("%Y-%m-%d")
    if not quote_date_str or quote_date_str != today:
        return "skip"                     # 节假日 / 旧数据，不许定稿
    if now.hour * 60 + now.minute < FINALIZE_MINUTE:
        return "intraday"
    if complete is False:
        # 缺行情/账本未完整时不能锁定“收盘定稿”，否则当日数据补齐后也不会重出。
        # 仍生成盘中版，等下一轮完整后再定稿。
        return "intraday"
    state = state or {}
    if (state.get("finalized_date") == today
            and state.get("portfolio_fingerprint") == fingerprint):
        return "skip"                     # 定稿已锁，不再更新
    return "finalize"                     # 当日首次，或持仓变更
