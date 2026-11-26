#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""持仓信息报告（菜单入口「📦 持仓信息」）的口径测试。

这份报告的毛病不会是崩，而是**数字对、判断错**——所以锁的是口径不是语法：
1. 组合涨跌幅的分母必须是「昨收持仓市值」，不是 total_capital
2. 优先级是分档元组排序，深套不单独造最高档
3. 交易日判据是行情日期，不是 weekday
4. 缺行情 / 观察股 / 成本未填 都不许被静默算成 0
"""

import unittest
from collections import Counter
from datetime import datetime

from portfolio_daily_report import (
    EXCESS_NEUTRAL_PP,
    MENU_SUMMARY_MAX_LINES,
    acceleration_watch_tag,
    build_actions,
    build_overview,
    _format_one_position,
    compare_to_index,
    compute_account_pnl,
    apply_account_pnl,
    compute_pnl,
    day_return_pct,
    decide_report_mode,
    format_daily_report,
    format_t_filter_events,
    format_menu_summary,
    format_news_impact_section,
    format_wallstreetcn_important_section,
    is_deep,
    menu_title,
    portfolio_fingerprint,
    priority_sort_key,
    priority_tier,
)
from trade_ledger import LedgerAdjustment, Trade


# ── 造数据的小工具 ──────────────────────────────────────

def pos(code="sh600118", name="中国卫星", quantity=1100, cost=88.38):
    return {"code": code, "name": name, "quantity": quantity, "cost": cost}


def quote(price=52.32, prev_close=54.66):
    return {"price": price, "prev_close": prev_close,
            "change_pct": (price - prev_close) / prev_close * 100}


def result(code="sh600118", name="中国卫星", quantity=1100, cost=88.38,
           price=52.32, signal="减仓风险", score=-6, trend_weak=True,
           ma20=52.86, atr_pct=4.21, relative_strength=-2.34,
           entry_state="NO_STRUCTURE", benchmark_ok=None, action="应对…",
           data_as_of="2026-10-12", data_age_days=0):
    """evaluate_position 结果的最小可用替身。"""
    return {
        "code": code, "name": name, "quantity": quantity, "cost": cost,
        "price": price, "signal": signal, "score": score, "trend_weak": trend_weak,
        "ma20": ma20, "support": 52.86, "resistance": 60.12,
        "entry_stop_price": 49.16, "volume_ratio": 0.80,
        "volatility": {"atr": 2.21, "atr_pct": atr_pct},
        "relative_strength": relative_strength,
        "price_position": {"location": "低位", "location_key": "LOW"},
        "volume_price_tag": "缩量阴跌",
        "opening": {"gap_pct": -0.84, "structure": "低开低走（现价较开盘-3.47%）"},
        "entry_state": entry_state,
        "benchmark_ok": benchmark_ok,
        "data_as_of": data_as_of,
        "data_age_days": data_age_days,
        "data_as_of": data_as_of,
        "data_age_days": data_age_days,
        "closes_below_ma20": 3,
        "action": action,
    }


# ── 盈亏 ──────────────────────────────────────────────

class ComputePnlTests(unittest.TestCase):
    def test_today_and_floating(self):
        pnl = compute_pnl(
            [pos(quantity=100, cost=10.0)],
            {"sh600118": quote(price=11.0, prev_close=10.5)},
        )
        self.assertAlmostEqual(pnl["today_total"], 50.0)
        self.assertAlmostEqual(pnl["float_total"], 100.0)

    def test_day_base_is_sum_of_qty_times_prev_close(self):
        """组合涨跌幅的分母：与 today_total 必须是同一集合。"""
        pnl = compute_pnl(
            [pos(code="a", quantity=100, cost=10.0),
             pos(code="b", quantity=200, cost=5.0)],
            {"a": quote(price=11.0, prev_close=10.0),
             "b": quote(price=4.5, prev_close=5.0)},
        )
        # 100*10 + 200*5 = 2000
        self.assertAlmostEqual(pnl["day_base"], 2000.0)
        # today_total = 100*(11-10) + 200*(4.5-5) = +100 -100 = 0
        self.assertAlmostEqual(pnl["today_total"], 0.0)
        # floating = 100*(11-10) + 200*(4.5-5) = +100 -100 = 0
        self.assertAlmostEqual(pnl["float_total"], 0.0)

    def test_same_day_buy_uses_prev_close_for_today_pnl(self):
        pnl = compute_pnl(
            [pos(quantity=6000, cost=3.517)],
            {"sh600118": quote(price=3.39, prev_close=3.43)},
        )

        self.assertAlmostEqual(pnl["today_total"], -240.0)
        self.assertEqual(pnl["day_base"], 20580.0)


class AccountDailyPnlTests(unittest.TestCase):
    def test_includes_realized_sell_and_fees(self):
        positions = [pos(code="a", name="甲", quantity=60, cost=8.0)]
        quotes = {"a": {"price": 11.0, "prev_close": 10.0,
                        "date": "2026-10-27", "time": "15:00:00"}}
        trades = [Trade(
            trade_id="sell-a", side="sell", code="a", name="甲",
            trade_date="2026-10-27", quantity=40, price=12.0, fee=1.0,
        )]

        account = compute_account_pnl(
            positions, quotes, trades, [], datetime(2026, 10, 27, 15, 1)
        )

        self.assertEqual(account["status"], "complete")
        self.assertAlmostEqual(account["holdings_today_total"], 60.0)
        self.assertAlmostEqual(account["realized_total"], 80.0)
        self.assertAlmostEqual(account["fees"], 1.0)
        self.assertAlmostEqual(account["today_total"], 139.0)
        merged = apply_account_pnl(compute_pnl(positions, quotes), account)
        self.assertAlmostEqual(merged["today_total"], 139.0)
        report = format_daily_report(
            build_overview([], merged, {}), [], merged,
            {"generated_at": "2026-10-27 15:01"},
        )
        self.assertIn("账户：今日 +139.00 元", report)
        self.assertIn("已实现 +80.00 元", report)
        self.assertIn("费用 1.00 元", report)

    def test_same_day_buy_cost_enters_return_base(self):
        """当日买入的盈亏进分子时，买入成本也必须进分母。"""
        positions = [pos(quantity=200, cost=10.0)]
        quotes = {"sh600118": {"price": 11.0, "prev_close": 10.0,
                               "date": "2026-10-27", "time": "15:00:00"}}
        trades = [Trade(
            trade_id="buy-a", side="buy", code="sh600118", name="中国卫星",
            trade_date="2026-10-27", quantity=100, price=10.0, fee=0.0,
        )]
        account = compute_account_pnl(
            positions, quotes, trades, [], datetime(2026, 10, 27, 15, 1)
        )
        # 昨收 100 股 + 当日买入 100 股，各赚 100 元；基数 = 1000 + 1000
        self.assertAlmostEqual(account["today_total"], 200.0)
        self.assertAlmostEqual(account["day_base"], 2000.0)
        self.assertAlmostEqual(account["today_total"] / account["day_base"] * 100, 10.0)

    def test_partial_cost_marks_floating_incomplete(self):
        pnl = compute_pnl(
            [pos(quantity=100, cost=10.0),
             pos(code="b", name="乙", quantity=100, cost=0)],
            {"sh600118": quote(price=11.0, prev_close=10.0),
             "b": {"price": 9.0, "prev_close": 10.0}},
        )
        self.assertFalse(pnl["float_complete"])
        self.assertIsNotNone(pnl["float_total"])

    def test_manual_quantity_adjustment_marks_account_total_incomplete(self):
        adjustment = LedgerAdjustment(
            adjustment_id="adjust-a", code="a", name="甲",
            effective_date="2026-10-27", quantity_delta=-100,
            cost=10.0, reason="manual_edit",
        )
        account = compute_account_pnl(
            [], {}, [], [adjustment], datetime(2026, 10, 27, 15, 1)
        )

        self.assertEqual(account["status"], "incomplete")
        self.assertIsNone(account["today_total"])
        self.assertIn("未记录成交价/费用", account["reasons"][0])


class TFilterReportTests(unittest.TestCase):
    def test_deferred_t_event_reports_trigger_and_current_outcome(self):
        text = format_t_filter_events([
            {
                "name": "中国卫星",
                "trigger_price": 100.0,
                "current_price": 104.0,
                "predicted_turnover": 22000.0,
                "market_change_pct": 1.1,
                "sector_change_pct": 2.0,
                "environment_status": "高成交额待确认",
                "environment_reasons": ["连续高量天数不足", "概念板块上涨占比68%"],
            }
        ])
        self.assertIn("中国卫星", text)
        self.assertIn("触发价100.00", text)
        self.assertIn("当前104.00", text)
        self.assertIn("+4.00%", text)
        self.assertIn("高成交额待确认", text)
        self.assertIn("概念板块上涨占比68%", text)

    def test_no_deferred_t_events_is_silent(self):
        self.assertEqual(format_t_filter_events([]), "")

    def test_leader_hold_event_reports_leader_evidence(self):
        """龙头类暂缓：环境栏写龙头证据，报告只描述事实、不写策略结论。"""
        text = format_t_filter_events([
            {
                "name": "中天科技",
                "trigger_price": 28.30,
                "current_price": 27.94,
                "predicted_turnover": 16607.0,
                "market_change_pct": 0.38,
                "sector_change_pct": -1.35,
                "environment_status": "龙头封板暂缓",
                "environment_reasons": ["龙头亨通光电封板暂缓"],
            }
        ])
        self.assertIn("中天科技", text)
        self.assertIn("触发价28.30", text)
        self.assertIn("龙头封板暂缓", text)
        self.assertIn("龙头亨通光电封板暂缓", text)

    def test_totals_sum_across_positions(self):
        pnl = compute_pnl(
            [pos(code="a", quantity=100, cost=10.0),
             pos(code="b", quantity=100, cost=10.0)],
            {"a": quote(price=11.0, prev_close=10.0),
             "b": quote(price=9.0, prev_close=10.0)},
        )
        self.assertAlmostEqual(pnl["today_total"], 0.0)    # +100 -100
        self.assertAlmostEqual(pnl["float_total"], 0.0)

    def test_all_missing_quote_reports_missing_not_a_zero_total(self):
        pnl = compute_pnl([pos(quantity=100, cost=10)], {})
        self.assertEqual(pnl["missing"], 1)
        self.assertIsNone(day_return_pct(pnl))
        self.assertIsNone(pnl["float_total"])

    def test_missing_quote_not_counted_into_day_base(self):
        """缺行情若混进分母，组合涨跌幅会被稀释成假的『跑赢』。"""
        pnl = compute_pnl(
            [pos(code="a", quantity=100, cost=10.0),
             pos(code="b", quantity=100, cost=10.0)],
            {"a": quote(price=11.0, prev_close=10.0)},
        )
        self.assertAlmostEqual(pnl["day_base"], 1000.0)   # 只有 a
        self.assertEqual(pnl["missing"], 1)
        self.assertIsNone(pnl["rows"][1]["today"])

    def test_rows_carry_code_for_joining(self):
        """归因列表要和 evaluate_position 结果按 code join，别靠 name 硬凑。"""
        pnl = compute_pnl([pos(code="sz000001", name="平安银行", quantity=100, cost=10)],
                          {"sz000001": quote(price=11, prev_close=10)})
        self.assertEqual(pnl["rows"][0]["code"], "sz000001")
        self.assertEqual(pnl["rows"][0]["quantity"], 100)
        self.assertAlmostEqual(pnl["rows"][0]["market_value"], 1100.0)

    def test_zero_cost_gives_no_floating(self):
        pnl = compute_pnl([pos(quantity=100, cost=0)], {"sh600118": quote(11, 10)})
        self.assertIsNone(pnl["float_total"])
        self.assertIsNone(pnl["rows"][0]["floating"])

    def test_watched_only_excluded(self):
        pnl = compute_pnl(
            [pos(code="a", quantity=100, cost=10), pos(code="b", quantity=0, cost=0)],
            {"a": quote(11, 10), "b": quote(99, 1)},
        )
        self.assertEqual(len(pnl["rows"]), 1)
        self.assertEqual(pnl["watched_only"], 1)

    def test_negative_pnl_is_preserved_not_clamped(self):
        pnl = compute_pnl([pos(quantity=100, cost=10)], {"sh600118": quote(9, 10)})
        self.assertAlmostEqual(pnl["rows"][0]["today"], -100.0)
        self.assertAlmostEqual(pnl["rows"][0]["floating"], -100.0)
        self.assertAlmostEqual(pnl["rows"][0]["pct"], -10.0)

    def test_garbage_fields_do_not_raise(self):
        """行情/配置字段随时段给 None、空串、字符串，不得打断整次报告生成。"""
        pnl = compute_pnl(
            [{"code": "a", "name": "甲", "quantity": "100", "cost": "abc"}],
            {"a": {"price": None, "prev_close": ""}},
        )
        self.assertEqual(pnl["missing"], 1)
        self.assertIsNone(pnl["float_total"])

    def test_empty_portfolio(self):
        pnl = compute_pnl([], {})
        self.assertEqual(pnl["rows"], [])
        self.assertAlmostEqual(pnl["today_total"], 0.0)
        self.assertIsNone(pnl["float_total"])


class DayReturnTests(unittest.TestCase):
    def test_return_is_amount_over_prev_market_value(self):
        pnl = compute_pnl([pos(quantity=100, cost=10)], {"sh600118": quote(price=11, prev_close=10)})
        # today=100, day_base=1000 → 10%
        self.assertAlmostEqual(day_return_pct(pnl), 10.0)

    def test_zero_base_returns_none_not_a_crash(self):
        pnl = compute_pnl([pos(quantity=100, cost=10)], {})   # 全缺行情
        self.assertIsNone(day_return_pct(pnl))

    def test_independent_of_total_capital(self):
        """total_capital=0 时也算得出来——这正是这个口径存在的理由。"""
        pnl = compute_pnl([pos(quantity=100, cost=10)], {"sh600118": quote(price=9, prev_close=10)})
        self.assertAlmostEqual(day_return_pct(pnl), -10.0)

    def test_partial_missing_quotes_return_none_not_fake_zero(self):
        """部分缺行情时 today_total=None（口径不足），涨跌幅必须是 None。

        若吞成 0.0，缺行情的组合会被当成「今日 0%」，与 -2% 的指数比较
        得出虚假的「跑赢大盘 +2pp」结论。"""
        pnl = compute_pnl(
            [pos(code="a", quantity=100, cost=10.0),
             pos(code="b", quantity=100, cost=10.0)],
            {"a": quote(price=11.0, prev_close=10.0)},
        )
        self.assertEqual(pnl["missing"], 1)
        self.assertIsNone(pnl["today_total"])
        self.assertIsNone(day_return_pct(pnl))
        self.assertIsNone(compare_to_index(day_return_pct(pnl), -2.0))


class CompareToIndexTests(unittest.TestCase):
    def test_excess_and_verdict(self):
        got = compare_to_index(-4.8, 0.12)
        self.assertAlmostEqual(got["excess_pp"], -4.92)
        self.assertEqual(got["verdict"], "跑输")

    def test_neutral_band_is_not_called_a_win(self):
        """0.01pp 的噪声不能被讲成跑赢。"""
        got = compare_to_index(1.00, 1.00 + EXCESS_NEUTRAL_PP / 2)
        self.assertEqual(got["verdict"], "基本同步")
        got = compare_to_index(1.00, 1.00 - EXCESS_NEUTRAL_PP * 2)
        self.assertEqual(got["verdict"], "跑赢")

    def test_missing_index_is_uncomparable_not_zero(self):
        got = compare_to_index(-1.0, None)
        self.assertIsNone(got["excess_pp"])
        self.assertIn("无法比较", got["verdict"])

    def test_missing_portfolio_returns_none(self):
        self.assertIsNone(compare_to_index(None, 1.0))


# ── 优先级 ────────────────────────────────────────────

class PriorityTierTests(unittest.TestCase):
    def test_cost_does_not_change_decision_tier(self):
        from portfolio_priority import today
        deep = result(price=50, cost=100)
        shallow = result(price=50, cost=51)
        for item in (deep, shallow):
            item.update(trade_date=today(), data_as_of=today())
        self.assertEqual(priority_tier(deep), 2)
        self.assertEqual(priority_tier(shallow), 2)

    def test_confirmed_risk_and_financial_review_are_separate(self):
        from portfolio_priority import today
        item = result(price=50)
        item.update(trade_date=today(), data_as_of=today(), fundamental_level="ALERT",
                    priority_evidence={"risk_confirmed": True})
        self.assertEqual(priority_tier(item), 1)
        item["priority_evidence"]["exit_triggered"] = True
        self.assertEqual(priority_tier(item), 0)
        item.update(price=100, ma20=95, priority_evidence={})
        self.assertEqual(priority_tier(item), 3)

    def test_t_sell_signal_does_not_manufacture_action(self):
        from portfolio_priority import today
        item = result(price=100, ma20=95, signal="冲高做T")
        item.update(trade_date=today(), data_as_of=today())
        self.assertEqual(priority_tier(item), 5)

    def test_missing_date_is_risk_to_verify_not_safe_hold(self):
        self.assertEqual(priority_tier(result(price=100, ma20=95)), 2)

    def test_no_cost_is_never_deep(self):
        self.assertFalse(is_deep(result(cost=0, price=50, atr_pct=4.2)))


class PrioritySortTests(unittest.TestCase):
    def test_daily_profit_loss_does_not_change_priority(self):
        item = result(price=50)
        self.assertEqual(priority_sort_key(item, {"today": -9999, "floating": -99999}),
                         priority_sort_key(item, {"today": 9999, "floating": 0}))

    def test_same_risk_uses_larger_market_exposure(self):
        small = result(code="b", price=50, quantity=100)
        large = result(code="a", price=50, quantity=1000)
        self.assertLess(priority_sort_key(large), priority_sort_key(small))

    def test_code_not_name_breaks_ties(self):
        self.assertLess(priority_sort_key(result(code="a", name="乙")),
                        priority_sort_key(result(code="b", name="甲")))

    def test_confirmed_risk_beats_large_unconfirmed_loss(self):
        from portfolio_priority import today
        confirmed = result(price=50, quantity=100)
        confirmed.update(trade_date=today(), data_as_of=today(), priority_evidence={"risk_confirmed": True})
        unconfirmed = result(price=40, quantity=10000)
        unconfirmed.update(trade_date=today(), data_as_of=today())
        self.assertLess(priority_sort_key(confirmed), priority_sort_key(unconfirmed))


# ── 聚合 ──────────────────────────────────────────────

class OverviewTests(unittest.TestCase):
    def _overview(self, results, positions, quotes, index_pct=None):
        pnl = compute_pnl(positions, quotes)
        return build_overview(results, pnl, {"index_pct": index_pct, "index_name": "沪指"})

    def test_watch_only_stock_not_counted_in_risk_stats(self):
        """观察股（quantity=0）不能进入技术面/风险统计。"""
        results = [
            result(code="a", quantity=100, price=40),
            result(code="b", name="观察股", quantity=0, price=40),
        ]
        pnl = compute_pnl(
            [pos(code="a", quantity=100, cost=45),
             pos(code="b", name="观察股", quantity=0, cost=0)],
            {"a": {"price": 40, "prev_close": 45},
             "b": {"price": 40, "prev_close": 45}},
        )
        overview = build_overview(results, pnl, {})
        self.assertEqual(overview["n_holdings"], 1)
        self.assertLessEqual(
            overview["trend"]["risk_break"], overview["n_holdings"]
        )

    def test_deep_and_break_cross_count(self):
        """只报『深套 5、破位 2』用户不知道有没有重叠；重叠才是最急的。"""
        ov = self._overview(
            [result(code="a", name="深套破位", cost=100, price=40, atr_pct=4.2, signal="减仓风险"),
             dict(result(code="b", name="浅亏破位", cost=100, price=95, atr_pct=4.2, signal="减仓风险"), support=96),
             dict(result(code="c", name="深套未破", cost=100, price=40, atr_pct=4.2, signal="持有观察"), support=39)],
            [pos(code="a", name="深套破位", cost=100), pos(code="b", name="浅亏破位", cost=100),
             pos(code="c", name="深套未破", cost=100)],
            {"a": quote(40, 41), "b": quote(95, 96), "c": quote(40, 41)},
        )
        t = ov["trend"]
        self.assertEqual(t["deep_loss"], 2)
        self.assertEqual(t["risk_break"], 2)
        self.assertEqual(t["deep_and_break"], 1)

    def test_float_loss_top_is_by_amount_not_count(self):
        """19000 股浮亏 -6.4万 比 400 股浮亏 -1万 重要得多。"""
        ov = self._overview(
            [result(code="a", name="大盘子", quantity=19000, cost=5.59, price=2.23, atr_pct=3.7),
             result(code="b", name="小盘子", quantity=400, cost=46.85, price=41.61, atr_pct=3.0)],
            [pos(code="a", name="大盘子", quantity=19000, cost=5.59),
             pos(code="b", name="小盘子", quantity=400, cost=46.85)],
            {"a": quote(2.23, 2.27), "b": quote(41.61, 42.0)},
        )
        top = ov["pnl"]["top_float_loss"]
        self.assertEqual(top[0]["name"], "大盘子")
        self.assertLess(top[0]["floating"], top[1]["floating"])

    def test_market_weight_uses_market_value_not_total_capital(self):
        """total_capital=0 时 position_pct 全是 None，但市值权重永远可算。"""
        ov = self._overview(
            [result(code="a", name="大", quantity=100, cost=10, price=29),
             result(code="b", name="小", quantity=100, cost=10, price=9)],
            [pos(code="a", name="大", quantity=100, cost=10),
             pos(code="b", name="小", quantity=100, cost=10)],
            {"a": quote(price=29, prev_close=30),   # 市值 2900
             "b": quote(price=9, prev_close=10)},    # 市值 900
        )
        by_name = {it["name"]: it for it in ov["pnl"]["top_drag"]}
        self.assertAlmostEqual(by_name["大"]["weight"], 2900 / 3800 * 100, places=1)
        self.assertAlmostEqual(by_name["小"]["weight"], 900 / 3800 * 100, places=1)

    def test_share_is_of_abs_today_not_signed_total(self):
        """混用正负号时『占比』会算出 130% 这种东西。"""
        pnl = compute_pnl(
            [pos(code="a", name="亏", quantity=100, cost=10),
             pos(code="b", name="赚", quantity=100, cost=10)],
            {"a": quote(price=5, prev_close=10), "b": quote(price=11, prev_close=10)},
        )
        ov = build_overview(
            [result(code="a", name="亏", quantity=100, cost=10, price=5),
             result(code="b", name="赚", quantity=100, cost=10, price=11)],
            pnl, {"index_pct": 0.0},
        )
        shares = [it["share"] for it in ov["pnl"]["top_drag"] + ov["pnl"]["top_boost"]]
        self.assertTrue(all(s is not None and 0 <= s <= 100 for s in shares))

    def test_benchmark_ok_only_counts_explicit_false(self):
        """None 是『没判』，不是『被降级』——混算会夸大过滤影响面。"""
        ov = self._overview(
            [result(code="a", benchmark_ok=False), result(code="b", benchmark_ok=None)],
            [pos(code="a"), pos(code="b")],
            {"a": quote(10, 10), "b": quote(10, 10)},
        )
        self.assertEqual(ov["trend"]["benchmark_filtered"], 1)

    def test_empty_portfolio(self):
        ov = self._overview([], [], {})
        self.assertEqual(ov["n_holdings"], 0)
        self.assertIsNone(ov["pnl"]["today_pct"])
        self.assertEqual(ov["actions"], [])
        self.assertEqual(ov["cautions"], [])

    def test_market_timing_evidence_is_preserved_and_rendered(self):
        evidence = (
            "行情日期：2026-10-12｜时点标签：周五\n"
            "成交额：19000亿｜较前一交易日 +12.0%\n"
            "北向净流向：未取到"
        )
        pnl = compute_pnl([], {})
        overview = build_overview([], pnl, {
            "index_pct": -0.4,
            "market_timing": evidence,
        })

        self.assertEqual(overview["market_timing"], evidence)
        text = format_daily_report(
            overview, [], pnl,
            {"generated_at": "15:02", "quote_date": "2026-10-12"},
        )
        self.assertIn("市场背景", text)
        self.assertIn("市场：行情日期：2026-10-12", text)
        self.assertIn("成交额：19000亿", text)
        self.assertIn("北向净流向：未取到", text)

    def test_decision_review_is_rendered_as_dynamic_evidence(self):
        pnl = compute_pnl([], {})
        overview = build_overview([], pnl, {
            "market_environment": {
                "status": "强势延续",
                "predicted_turnover_yi": 22000,
                "market_change_pct": 1.1,
                "industry_breadth": 0.72,
                "concept_breadth": 0.68,
                "index_near_high": True,
                "persistence_days": 3,
                "persistence_average_yi": 18500,
            },
            "quote_date": "2026-10-14",
        })
        text = format_daily_report(
            overview, [], pnl,
            {"generated_at": "10:02", "quote_date": "2026-10-14"},
        )
        # 完整报告不再重复证据卡和复核明细；市场结论只保留一次。
        self.assertNotIn("复核：支持：", text)
        self.assertNotIn("证据：", text)
        self.assertNotIn("来源 TurnoverTracker", text)

    def test_empty_decision_review_does_not_print_empty_headings(self):
        pnl = compute_pnl([], {})
        overview = build_overview([], pnl, {})
        text = format_daily_report(
            overview, [], pnl,
            {"generated_at": "10:02", "quote_date": "2026-10-14"},
        )
        self.assertNotIn("复核：支持：", text)

    def test_capital_flow_evidence_is_preserved_and_rendered(self):
        evidence = "个股：中国卫星｜平台口径主力净流出 -1.2亿｜数据时间 2026-10-12 10:01"
        pnl = compute_pnl([], {})
        overview = build_overview([], pnl, {"capital_flow": evidence})

        self.assertEqual(evidence, overview["capital_flow"])
        text = format_daily_report(
            overview, [], pnl,
            {"generated_at": "10:02", "quote_date": "2026-10-12"},
        )

        self.assertIn("市场背景", text)
        self.assertIn("资金：个股：中国卫星", text)
        self.assertIn("平台口径主力净流出", text)

    def test_market_flow_evidence_is_preserved_and_rendered(self):
        evidence = (
            "大盘资金：平台口径主力净流出 85.2亿（-1.30%）；"
            "近15分钟净流出 12.4亿｜数据时间 2026-10-12 10:01"
        )
        pnl = compute_pnl([], {})
        overview = build_overview([], pnl, {"market_flow": evidence})

        self.assertEqual(evidence, overview["market_flow"])
        text = format_daily_report(
            overview, [], pnl,
            {"generated_at": "10:02", "quote_date": "2026-10-12"},
        )

        self.assertIn("市场背景", text)
        self.assertIn("大盘资金：平台口径主力净流出", text)


class NewsImpactSectionTests(unittest.TestCase):
    """「七、近两日利好/利空」：只显示有真利好/真利空的个股。"""

    @staticmethod
    def _impact(**kwargs):
        base = {
            "code": "sh600522", "name": "中天科技",
            "direction": "无", "note": "", "evidence": [], "ai": True,
        }
        base.update(kwargs)
        return base

    def test_wallstreetcn_section_keeps_media_leads_separate(self):
        lines = format_wallstreetcn_important_section({
            "available": True,
            "names": {"sh600522": "中天科技"},
            "by_code": {"sh600522": [{
                "published_at": "2026-10-22 10:00", "title": "重要动态",
                "url": "https://wallstreetcn.com/livenews/1", "channels": ["A股"],
            }]},
        })
        text = "\n".join(lines)
        self.assertIn("华尔街见闻重要快讯（本地关键词匹配，score=2，非交易所公告）", text)
        self.assertIn("中天科技（sh600522）", text)
        self.assertIn("2026-10-22 10:00｜重要动态", text)
        self.assertIn("https://wallstreetcn.com/livenews/1", text)
        self.assertIn("不自动定性为利好或利空", text)

    def test_wallstreetcn_section_reports_failure_and_no_match(self):
        self.assertIn("暂缺", "\n".join(format_wallstreetcn_important_section({"available": False})))
        self.assertIn(
            "未匹配到，不代表没有相关事件",
            "\n".join(format_wallstreetcn_important_section({"available": True, "by_code": {}})),
        )

    def test_only_qualifying_stocks_are_listed(self):
        lines = format_news_impact_section([
            self._impact(),
            self._impact(
                code="sh600999", name="招商证券", direction="利空",
                note="股东减持，短期供给增加",
                evidence=[{"source": "公告", "date": "2026-10-21", "title": "减持计划公告"}],
            ),
        ])
        text = "\n".join(lines)
        self.assertIn("七、近两日利好/利空", text)
        self.assertIn("利空 招商证券：股东减持，短期供给增加", text)
        self.assertNotIn("中天科技", text)
        self.assertIn("公告 2026-10-21「减持计划公告」", text)
        self.assertIn("DeepSeek 判定", text)

    def test_all_none_reports_a_single_line(self):
        lines = format_news_impact_section([self._impact(), self._impact(code="x")])
        text = "\n".join(lines)
        self.assertIn("近两日无明确利好/利空事项。", text)
        self.assertNotIn("中天科技", text)

    def test_degraded_fallback_marks_keyword_scope(self):
        lines = format_news_impact_section([
            self._impact(direction="利空", ai=False, note="公告口径判定为利空"),
        ])
        self.assertIn("公司公告关键词判定", "\n".join(lines))

    def test_negative_sorts_before_positive(self):
        lines = format_news_impact_section([
            self._impact(code="a", name="甲", direction="利好"),
            self._impact(code="b", name="乙", direction="利空"),
        ])
        self.assertLess(
            "\n".join(lines).index("利空 乙"),
            "\n".join(lines).index("利好 甲"),
        )

    def test_report_without_impact_omits_section(self):
        pnl = compute_pnl([], {})
        overview = build_overview([], pnl, {})
        text = format_daily_report(overview, [], pnl, {"generated_at": "10:02"})
        self.assertNotIn("七、近两日利好/利空", text)

    def test_report_with_impact_appends_section_after_detail(self):
        pnl = compute_pnl([], {})
        overview = build_overview([], pnl, {})
        text = format_daily_report(
            overview, [], pnl, {"generated_at": "10:02"},
            news_impact=[self._impact(direction="利好", note="回购护盘")],
        )
        self.assertIn("七、近两日利好/利空", text)
        self.assertIn("利好 中天科技：回购护盘", text)
        # 章节在逐股明细之后、口径脚注之前
        self.assertLess(text.index("六、逐股明细"), text.index("七、近两日利好/利空"))
        self.assertLess(text.index("七、近两日利好/利空"), text.index("口径：今日盈亏"))


class ActionListTests(unittest.TestCase):
    def test_missing_quote_and_watched_do_not_enter_actions(self):
        pnl = compute_pnl(
            [pos(code="a", name="有行情", quantity=100, cost=10),
             pos(code="b", name="缺行情", quantity=100, cost=10),
             pos(code="c", name="观察股", quantity=0, cost=0)],
            {"a": quote(11, 10)},
        )
        actions = build_actions(
            [result(code="a", name="有行情", quantity=100, cost=10, price=11),
             result(code="c", name="观察股", quantity=0, cost=0)],
            pnl,
        )
        self.assertEqual([it["name"] for it in actions], ["有行情"])

    def test_all_break_says_systemic(self):
        """N 只同时破位是系统性信号，不是 N 个独立事件。"""
        results, positions, quotes = [], [], []
        for i in range(4):
            code = f"c{i}"
            results.append(result(code=code, name=f"股{i}", cost=100, price=50, atr_pct=4.2,
                                  signal="减仓风险"))
            positions.append(pos(code=code, name=f"股{i}", cost=100))
            quotes.append((code, quote(50, 51)))
        pnl = compute_pnl(positions, dict(quotes))
        ov = build_overview(results, pnl, {"index_pct": -2.0})
        self.assertEqual(ov["trend"]["risk_break"], 4)
        self.assertTrue(any("系统性" in c for c in ov["cautions"]))


# ── 定稿 guard ────────────────────────────────────────

class PortfolioFingerprintTests(unittest.TestCase):
    def test_stable_across_key_order_and_float_noise(self):
        a = [pos(code="a", quantity=100.0000001, cost=10.0000004)]
        b = [{"cost": 10.0, "quantity": 100.0, "code": "a", "name": "换了名字"}]
        self.assertEqual(portfolio_fingerprint(a), portfolio_fingerprint(b))

    def test_quantity_change_changes_fingerprint(self):
        self.assertNotEqual(
            portfolio_fingerprint([pos(quantity=100)]),
            portfolio_fingerprint([pos(quantity=200)]),
        )

    def test_cost_change_changes_fingerprint(self):
        self.assertNotEqual(
            portfolio_fingerprint([pos(cost=10)]),
            portfolio_fingerprint([pos(cost=10.5)]),
        )


class DecideReportModeTests(unittest.TestCase):
    def _at(self, hour, minute, day="2026-10-12"):
        return datetime.strptime(f"{day} {hour:02d}:{minute:02d}", "%Y-%m-%d %H:%M")

    def test_before_close_is_intraday(self):
        self.assertEqual(
            decide_report_mode(self._at(14, 30), "2026-10-12", {}, "fp"), "intraday")

    def test_after_close_first_time_finalizes(self):
        self.assertEqual(
            decide_report_mode(self._at(15, 2), "2026-10-12", {}, "fp"), "finalize")

    def test_incomplete_pnl_cannot_lock_final_report(self):
        """缺行情/账本不完整时只出盘中版，不能把不完整数字锁成收盘定稿。"""
        self.assertEqual(
            decide_report_mode(
                self._at(15, 2), "2026-10-12", {}, "fp", complete=False
            ),
            "intraday",
        )

    def test_already_finalized_with_same_portfolio_skips(self):
        state = {"finalized_date": "2026-10-12", "portfolio_fingerprint": "fp"}
        self.assertEqual(
            decide_report_mode(self._at(16, 0), "2026-10-12", state, "fp"), "skip")

    def test_portfolio_change_after_finalize_reopens(self):
        state = {"finalized_date": "2026-10-12", "portfolio_fingerprint": "old"}
        self.assertEqual(
            decide_report_mode(self._at(16, 0), "2026-10-12", state, "new"), "finalize")

    def test_holiday_quote_date_blocks_finalize(self):
        """节假日时新浪返回上一交易日价格，weekday 仍是工作日。
        拿它去『定稿今天』是错的 —— 唯一可靠判据是行情日期。"""
        self.assertEqual(
            decide_report_mode(self._at(15, 2), "2026-10-09", {}, "fp"), "skip")
        self.assertEqual(
            decide_report_mode(self._at(15, 2), None, {}, "fp"), "skip")

    def test_weekend_rolls_quote_date_back_to_friday(self):
        """周日新浪行情的 date 停在周五，于是 quote_date != today → skip。
        这正是我们想要的；不存在「quote_date 等于周日」的行情。"""
        self.assertEqual(
            decide_report_mode(self._at(15, 2, day="2026-10-11"), "2026-10-09", {}, "fp"),
            "skip")

    def test_quote_date_is_the_sole_trading_day_authority(self):
        """weekday 说工作日、行情说今天 —— 以行情为准，照常定稿。"""
        self.assertEqual(
            decide_report_mode(self._at(15, 2), "2026-10-12", {}, "fp"), "finalize")


# ── 渲染不抛异常 ──────────────────────────────────────

class FormatterRobustnessTests(unittest.TestCase):
    def _render(self, results, positions, quotes, index_pct=None, meta=None):
        pnl = compute_pnl(positions, quotes)
        ov = build_overview(results, pnl, {"index_pct": index_pct})
        return format_daily_report(ov, results, pnl, meta or {"generated_at": "15:02"})

    def test_empty_portfolio_renders(self):
        text = self._render([], [], {})
        self.assertIn("尚未配置实际持仓", text)
        self.assertIn("不构成投资建议", text)

    def test_watched_only_renders(self):
        text = self._render([], [pos(quantity=0, cost=0)], {})
        self.assertIn("观察股", text)

    def test_single_holding_does_not_say_top_three(self):
        text = self._render(
            [result(quantity=100, cost=10)],
            [pos(quantity=100, cost=10)],
            {"sh600118": quote(11, 10)},
        )
        self.assertIn("拖累前1", text)
        self.assertNotIn("拖累前3", text)

    def test_all_break_renders_without_divide_by_zero(self):
        results = [result(code=f"c{i}", name=f"股{i}", cost=100, price=50, atr_pct=4.2,
                          signal="减仓风险") for i in range(3)]
        positions = [pos(code=f"c{i}", name=f"股{i}", cost=100) for i in range(3)]
        quotes = {f"c{i}": quote(50, 51) for i in range(3)}
        text = self._render(results, positions, quotes, index_pct=-2.0)
        self.assertIn("破位", text)
        self.assertIn("系统性", text)

    def test_garbage_fields_do_not_raise(self):
        bad = result()
        bad.update({
            "score": None, "quantity": "abc", "cost": "", "price": None,
            "ma20": "x", "relative_strength": None, "volume_ratio": None,
            "volatility": None, "opening": None, "price_position": None,
            "action": None, "entry_stop_price": None,
        })
        self._render([bad], [pos()], {"sh600118": quote(11, 10)})

    def test_no_action_text_is_fine(self):
        text = self._render(
            [result(action="")], [pos(quantity=100, cost=10)], {"sh600118": quote(11, 10)})
        self.assertNotIn("应对：", text)

    def test_disclaimer_mentions_ex_rights(self):
        text = self._render([], [], {})
        self.assertIn("除权", text)


class CompactPositionDetailTests(unittest.TestCase):
    def test_position_detail_shows_hold_continuation_strategy(self):
        res = result()
        res["continuation_hold"] = {
            "state": "HOLD_CONTINUATION",
            "state_label": "持有延续",
            "keep_observation_position": True,
        }
        res["entry_structure"] = {
            "trend_assessment": {
                "short_trend": "近期向上",
                "major_trend": "大趋势向上",
                "conflict": "长短趋势同步向上",
            },
            "high_position": {"state": "非高位"},
        }
        text = "\n".join(_format_one_position(res, {"today": -120, "pct": -3.0}))
        self.assertIn("持有策略：持有延续", text)

    def test_hold_strategy_exit_copy_follows_exit_directive_flag(self):
        # 2026-10-22 招商证券：持有策略行原样输出「不保留确定观察仓」劝退。
        # exit_directive_ok=False（基本面非红灯+价低+仓小）时必须降级为风险事实。
        res = result()
        res["exit_directive_ok"] = False
        res["continuation_hold"] = {
            "state": "DISTRIBUTION_RISK",
            "state_label": "派发风险",
            "keep_observation_position": False,
        }
        res["entry_structure"] = {
            "trend_assessment": {
                "short_trend": "近期向下",
                "major_trend": "大趋势向下",
                "conflict": "长短趋势同步向下",
            },
            "high_position": {"state": "非高位"},
        }
        text = "\n".join(_format_one_position(res, {"today": -120, "pct": -3.0}))
        self.assertNotIn("不保留确定观察仓", text)
        self.assertIn("风险待确认", text)

    def test_strong_risk_shows_daily_ready_without_trade_execution(self):
        res = result()
        res["entry_structure"] = {
            "can_enter": True,
            "strong_continuation": {
                "state": "M5_BREAK_RISK",
                "risk_line": "MA5",
                "risk_price": 11.0,
                "confirmed": True,
            },
            "trend_assessment": {
                "short_trend": "近期向上",
                "major_trend": "大趋势向上",
                "conflict": "长短趋势同步向上",
            },
            "high_position": {"state": "非高位"},
        }

        text = "\n".join(_format_one_position(res, {"today": -120, "pct": -3.0}))
        self.assertIn("日线就绪（非交易执行）", text)
        self.assertIn("风险线：MA5 11.00", text)
        self.assertNotIn("自动卖出", text)

    def test_trend_and_high_position_precede_action(self):
        res = result()
        res["entry_structure"] = {
            "trend_assessment": {
                "short_trend": "近期向上",
                "major_trend": "大趋势向上",
                "conflict": "长短趋势同步向上",
                "evidence": {
                    "box_upper": 11.2,
                    "box_lower": 9.8,
                    "box_width_pct": 14.3,
                },
            },
            "high_position": {"state": "非高位"},
            "trade_permissions": {"allow_normal_buy": True},
        }

        lines = _format_one_position(res, {"today": -120, "pct": -3.0})

        text = "\n".join(lines)
        self.assertIn("趋势：近期向上", text)
        self.assertIn("大趋势：大趋势向上", text)
        self.assertLess(text.index("大趋势"), text.index("动作："))
        self.assertNotIn("箱体上沿", text)
        self.assertNotIn("高位结构：非高位", text)

    def test_details_use_three_lines_and_add_capital_intent(self):
        res = result(
            signal="减仓风险",
            action=(
                "已有效跌破 M20、趋势转弱，不加仓、不摊平。浮亏较深，"
                "基本面亮红灯（经营现金流偏弱）：倾向剧本①；"
                "①逻辑破坏：反弹压力分批离场；②逻辑还在：站回支撑小仓补。"
                " 今日情境：近20日跑输大盘8.0pp。"
            ),
        )
        res["situation_notes"] = ["近20日跑输大盘8.0pp"]
        row = {
            "today": -120, "pct": -3.0, "floating": -420, "weight": 12.5,
        }

        lines = _format_one_position(res, row)

        self.assertEqual(len(lines), 3)
        self.assertIn("主力意图（近20日）", lines[1])
        self.assertIn("基本面亮红灯", lines[2])
        self.assertIn("动作：", lines[2])
        self.assertIn("数据", lines[2])
        self.assertIn("不据此生成买卖动作", lines[2])
        self.assertIn("20日跑输大盘2.3pp", lines[1])
        self.assertNotIn("不加仓、不摊平", "\n".join(lines))


class CompactMarketContextTests(unittest.TestCase):
    def test_market_timing_capital_and_review_share_one_section(self):
        pnl = compute_pnl([], {})
        overview = build_overview([], pnl, {
            "market_timing": (
                "行情日期：2026-10-15｜时点标签：无明确窗口标签\n"
                "沪指今日 -1.59%\n成交额：16330亿｜较前一交易日 +15.5%"
            ),
            "capital_flow": "个股：中国卫星｜主力净流出 -1.2亿",
            "market_environment": {
                "status": "弱势延续",
                "predicted_turnover_yi": 16330,
                "market_change_pct": -1.59,
                "industry_breadth": 0.03,
            },
            "quote_date": "2026-10-15",
        })

        text = format_daily_report(
            overview, [], pnl,
            {"generated_at": "15:02", "quote_date": "2026-10-15"},
        )

        self.assertIn("市场背景", text)
        self.assertIn("市场：行情日期：2026-10-15", text)
        self.assertIn("资金：个股：中国卫星", text)
        self.assertIn("复核：", text)
        self.assertNotIn("市场时点与资金证据", text)
        self.assertNotIn("盘中资金流辅助证据", text)
        self.assertNotIn("市场判断复核", text)
        self.assertNotIn("市场证据卡", text)


class CompactFullReportTests(unittest.TestCase):
    def test_twelve_holdings_stay_complete_but_fit_compact_line_budget(self):
        results, positions, quotes = [], [], {}
        for index in range(12):
            code = f"c{index:02d}"
            name = f"持仓{index + 1}"
            res = result(
                code=code, name=name, quantity=100, cost=100, price=50,
                atr_pct=4.2, signal="减仓风险",
                action=(
                    "已有效跌破 M20、趋势转弱，不加仓、不摊平。"
                    "基本面中性：按风险承受能力选择剧本；"
                    "①逻辑破坏：反弹压力分批离场；②逻辑还在：站回支撑小仓补。"
                ),
            )
            res["situation_notes"] = [f"{name}近20日跑输大盘{index + 1}.0pp"]
            results.append(res)
            positions.append(pos(code=code, name=name, quantity=100, cost=100))
            quotes[code] = quote(50, 51)

        pnl = compute_pnl(positions, quotes)
        overview = build_overview(results, pnl, {"index_pct": -2.0})
        text = format_daily_report(
            overview, results, pnl, {"generated_at": "15:02", "quote_date": "2026-10-15"},
        )

        self.assertLessEqual(len(text.splitlines()), 110)
        for index in range(1, 13):
            self.assertIn(f"持仓{index}", text)
        self.assertLessEqual(text.count("不加仓、不摊平"), 1)
        priority = text.split("五、优先处理", 1)[1].split("六、逐股明细", 1)[0]
        self.assertNotIn("     今日：", priority)

    def test_twenty_holdings_keep_common_context_once_and_intent_per_stock(self):
        results, positions, quotes = [], [], {}
        blockers = ["数据日期未对齐", "入场结构未成立"]
        for index in range(20):
            code = f"c{index:02d}"
            name = f"持仓{index + 1}"
            res = result(
                code=code, name=name, quantity=100, cost=100, price=50,
                atr_pct=4.2, signal="减仓风险",
                action="已有效跌破 M20、趋势转弱，不加仓、不摊平。",
            )
            res["situation_notes"] = [f"{name}近20日跑输大盘{index + 1}.0pp"]
            res["entry_structure"] = {
                "trend_assessment": {"short_trend": "近期偏弱"},
                "continuation_hold": {"state_label": "破位防守"},
            }
            res["trade_permissions"] = {"blockers": list(blockers)}
            results.append(res)
            positions.append(pos(code=code, name=name, quantity=100, cost=100))
            quotes[code] = quote(50, 51)

        pnl = compute_pnl(positions, quotes)
        text = format_daily_report(
            build_overview(results, pnl, {"index_pct": -2.0}), results, pnl,
            {"generated_at": "15:02", "quote_date": "2026-10-15"},
        )

        addition_section = text.split("四、加仓机会", 1)[1].split("五、优先处理", 1)[0]
        self.assertEqual(addition_section.count("｜未评估"), 20)
        other_sections = text.replace(addition_section, "")
        self.assertLessEqual(len(other_sections.splitlines()), 135)
        self.assertLessEqual(len(other_sections), 6000)
        self.assertEqual(text.count("主力意图（近20日）"), 20)
        self.assertEqual(text.count("趋势：近期偏弱"), 1)
        self.assertEqual(text.count("持有策略：破位防守"), 1)
        self.assertEqual(text.count("数据日期未对齐；入场结构未成立"), 1)
        for index in range(1, 21):
            self.assertIn(f"持仓{index}", text)


class AttributionTests(unittest.TestCase):
    """今日归因：这堆亏损是不是同一件事。数分布答不了「为什么亏」。"""

    def _attr(self, results, positions, quotes, index_pct=None):
        pnl = compute_pnl(positions, quotes)
        ov = build_overview(results, pnl, {"index_pct": index_pct})
        return ov, ov["attribution"]

    def test_all_down_is_flagged_as_systemic_beta(self):
        results, positions, quotes = [], [], {}
        for i in range(4):
            code = f"c{i}"
            results.append(result(code=code, name=f"股{i}", cost=100, price=50, atr_pct=4.2))
            positions.append(pos(code=code, name=f"股{i}", cost=100))
            quotes[code] = quote(50, 51)
        _, attr = self._attr(results, positions, quotes, index_pct=-1.0)
        self.assertTrue(attr["all_down"])
        self.assertEqual(attr["down"], 4)

    def test_mixed_is_not_called_systemic(self):
        _, attr = self._attr(
            [result(code="a", name="涨", cost=10, price=11, atr_pct=4.2),
             result(code="b", name="跌", cost=10, price=9, atr_pct=4.2)],
            [pos(code="a", name="涨", cost=10), pos(code="b", name="跌", cost=10)],
            {"a": quote(11, 10), "b": quote(9, 10)},
            index_pct=0.0,
        )
        self.assertFalse(attr["all_down"])
        self.assertFalse(attr["mostly_down"])   # 5/5 对半不算系统性
        self.assertEqual(attr["up"], 1)
        self.assertEqual(attr["down"], 1)

    def test_eleven_of_twelve_down_is_systemic_not_divergent(self):
        """11/12 收跌说「个股分化」是把日子讲反了 —— 冒烟抓到的判断错误。"""
        results, positions, quotes = [], [], {}
        for i in range(12):
            code = f"c{i}"
            up = (i == 0)   # 只有第 0 只抗跌
            price = 11 if up else 9
            results.append(result(code=code, name=f"股{i}", cost=10,
                                  price=price, atr_pct=4.2))
            positions.append(pos(code=code, name=f"股{i}", cost=10))
            quotes[code] = quote(price, 10)
        ov, attr = self._attr(results, positions, quotes, index_pct=-1.0)
        self.assertFalse(attr["all_down"])
        self.assertTrue(attr["mostly_down"])
        self.assertEqual(attr["up_names"], ["股0"])
        text = ov["conclusion"]
        self.assertIn("系统性走弱", text)
        self.assertIn("股0", text)
        # 不许把这种日子归成「个股行情」（文案里的「而非个股分化」是反证，不算）
        self.assertNotIn("属个股行情", text)

    def test_beta_alpha_split_uses_two_point_band(self):
        """超跌/跟跌/抗跌按 ±2pp 分档 —— 混进「跌了」就分不开 β 和 α。"""
        _, attr = self._attr(
            [result(code="a", name="超跌", cost=10, price=8, atr_pct=4.2),
             result(code="b", name="跟跌", cost=10, price=9.8, atr_pct=4.2),
             result(code="c", name="抗跌", cost=10, price=11, atr_pct=4.2)],
            [pos(code="a", name="超跌", cost=10), pos(code="b", name="跟跌", cost=10),
             pos(code="c", name="抗跌", cost=10)],
            {"a": quote(8, 10), "b": quote(9.8, 10), "c": quote(11, 10)},
            index_pct=-2.0,
        )
        buckets = attr["vs_index"]
        # 超跌 -20% vs 指数 -2% → -18pp（<-2，lag）
        self.assertEqual([i["name"] for i in buckets["lag"]], ["超跌"])
        # 跟跌 -2% vs 指数 -2% → 0pp（±2 内，inline）
        self.assertEqual([i["name"] for i in buckets["inline"]], ["跟跌"])
        # 抗跌 +10% vs 指数 -2% → +12pp（>+2，lead）
        self.assertEqual([i["name"] for i in buckets["lead"]], ["抗跌"])

    def test_concentration_uses_market_value_not_total_capital(self):
        ov, attr = self._attr(
            [result(code="a", name="大", quantity=100, cost=10, price=30, atr_pct=4.2),
             result(code="b", name="小", quantity=100, cost=10, price=10, atr_pct=4.2)],
            [pos(code="a", name="大", quantity=100, cost=10),
             pos(code="b", name="小", quantity=100, cost=10)],
            {"a": quote(29, 30), "b": quote(9, 10)},
            index_pct=-1.0,
        )
        self.assertAlmostEqual(attr["concentration_top3_pct"], 100.0)  # 只有两只

    def test_conclusion_names_systemic_and_sector_spread(self):
        results, positions, quotes, smap, sq = [], [], {}, {}, {}
        for i in range(8):
            code = f"c{i}"
            results.append(result(code=code, name=f"股{i}", cost=100, price=50, atr_pct=4.2))
            positions.append(pos(code=code, name=f"股{i}", cost=100))
            quotes[code] = quote(50, 51)
            smap[code] = [f"板块{i}"]
            sq[f"板块{i}"] = {"change": -1.0}
        pnl = compute_pnl(positions, quotes)
        ov = build_overview(results, pnl, {
            "index_pct": -1.0, "sector_map": smap, "sector_quotes": sq,
        })
        self.assertTrue(ov["attribution"]["all_down"])
        self.assertEqual(ov["sectors"]["n_sectors"], 8)
        self.assertIn("系统性", ov["conclusion"])
        self.assertIn("分散在 8 个板块", ov["conclusion"])


class SectorContextTests(unittest.TestCase):
    """板块维度：要答「板块踩雷」还是「全市场」。"""

    def test_stocks_group_into_sectors_with_weight(self):
        from portfolio_daily_report import build_portfolio_sectors

        results = [
            result(code="a", name="甲", quantity=100, cost=10, price=30, atr_pct=4.2),
            result(code="b", name="乙", quantity=100, cost=10, price=10, atr_pct=4.2),
            result(code="c", name="丙", quantity=100, cost=10, price=10, atr_pct=4.2),
        ]
        sectors = build_portfolio_sectors(
            results,
            {"a": ["汽车制造"], "b": ["汽车制造"], "c": ["玻璃行业"]},
            {"汽车制造": {"change": -2.0}, "玻璃行业": {"change": 1.0}},
        )
        self.assertEqual(sectors["n_sectors"], 2)
        top = sectors["top_sector"]
        self.assertEqual(top["name"], "汽车制造")
        self.assertEqual(top["count"], 2)
        self.assertAlmostEqual(top["change"], -2.0)
        # 汽车制造 市值 3000+1000=4000 vs 玻璃 1000 → 80%
        self.assertAlmostEqual(top["weight_pct"], 80.0, places=0)
        self.assertTrue(sectors["concentrated"])

    def test_dispersed_portfolio_is_not_concentrated(self):
        from portfolio_daily_report import build_portfolio_sectors

        results = [result(code=f"c{i}", name=f"股{i}", cost=10, price=10, atr_pct=4.2)
                   for i in range(10)]
        sectors = build_portfolio_sectors(
            results, {f"c{i}": [f"板块{i}"] for i in range(10)},
            {f"板块{i}": {"change": -1.0} for i in range(10)},
        )
        self.assertEqual(sectors["n_sectors"], 10)
        self.assertFalse(sectors["concentrated"])

    def test_unclassified_stocks_are_reported_not_dropped(self):
        from portfolio_daily_report import build_portfolio_sectors

        results = [result(code="a", name="甲", cost=10, price=10, atr_pct=4.2)]
        sectors = build_portfolio_sectors(results, {}, {})
        self.assertEqual(sectors["unclassified"], ["甲"])
        self.assertEqual(sectors["n_sectors"], 0)

    def test_multi_membership_stock_counts_weight_once(self):
        """多归属个股只计第一个板块：全额累加到每个板块会让权重加总超过
        100%，集中度阈值被误触发。"""
        from portfolio_daily_report import build_portfolio_sectors

        results = [
            result(code="a", name="甲", cost=10, price=10, atr_pct=4.2),
            result(code="b", name="乙", cost=10, price=10, atr_pct=4.2),
        ]
        sectors = build_portfolio_sectors(
            results,
            {"a": ["白酒", "消费"], "b": ["食品"]},
            {},
        )
        total_weight = sum(
            b["weight_pct"] for b in sectors["by_sector"]
        )
        self.assertAlmostEqual(total_weight, 100.0, places=6)
        baijiu = next(b for b in sectors["by_sector"] if b["name"] == "白酒")
        self.assertAlmostEqual(baijiu["weight_pct"], 50.0, places=6)
        # 次归属“消费”不重复计入权重
        self.assertNotIn("消费", {b["name"] for b in sectors["by_sector"]})
        self.assertEqual(sectors["n_sectors"], 2)

    def test_missing_sector_quote_does_not_print_none(self):
        from portfolio_daily_report import build_portfolio_sectors, sector_lines

        results = [result(code="a", name="甲", cost=10, price=10, atr_pct=4.2)]
        sectors = build_portfolio_sectors(results, {"a": ["玻璃行业"]}, {})
        text = "\n".join(sector_lines(sectors))
        self.assertNotIn("None", text)
        self.assertIn("--", text)

    def test_two_taxonomies_must_not_be_mixed(self):
        """新浪/同花顺分类法对不齐（49 个去后缀后只对上 7 个）。
        这里锁的是「板块名由调用方给定」——不许内部做模糊匹配。"""
        from portfolio_daily_report import build_portfolio_sectors

        results = [result(code="a", name="甲", cost=10, price=10, atr_pct=4.2)]
        sectors = build_portfolio_sectors(
            results, {"a": ["玻璃行业"]}, {"玻璃": {"change": -3.0}},
        )
        self.assertIsNone(sectors["top_sector"]["change"])  # 名字不同就是没数据


class FormatAmountTests(unittest.TestCase):
    """金额格式化：带正负号与千分位。报告里所有金额都走它。"""

    def test_positive_and_thousands(self):
        from portfolio_daily_report import _fmt_amount

        self.assertEqual(_fmt_amount(1234.4), "+1,234")
        self.assertEqual(_fmt_amount(168.0), "+168")

    def test_negative(self):
        from portfolio_daily_report import _fmt_amount

        self.assertEqual(_fmt_amount(-770.0), "-770")

    def test_zero(self):
        from portfolio_daily_report import _fmt_amount

        self.assertEqual(_fmt_amount(0.0), "+0")


class TradeCalculatorReportTests(unittest.TestCase):
    def test_report_includes_pre_trade_holding_and_input_price(self):
        from trade_calculator import calculate_trade, format_trade_report

        result = calculate_trade(
            1000, 18.2, "买入", 500, 17.8,
            fees=5.0, current_price=18.0,
        )
        report = format_trade_report(result, "特变电工（sh600089）")

        self.assertIn("操作前持仓：1000股｜平均成本：18.2000元", report)
        self.assertIn("本次输入价格：17.80元", report)
        self.assertIn("操作：买入 500股 @ 17.80", report)


class LabelAccuracyTests(unittest.TestCase):
    """标签必须和事实一致 —— 报告的毛病通常是数字对、话说错。"""

    def _text(self, **kw):
        base = dict(signal="趋势转弱观察", cost=100, price=52.32, atr_pct=4.2,
                    trend_weak=True, ma20=53.0)
        base.update(kw)
        res = result(**base)
        pnl = compute_pnl([pos(quantity=100, cost=100)], {"sh600118": quote(52.32, 54.0)})
        ov = build_overview([res], pnl, {"index_pct": -1.0})
        return format_daily_report(ov, [res], pnl, {"generated_at": "15:02"}), ov

    def test_stale_kline_is_flagged_not_sold_as_today(self):
        """日线停在远古（停牌/退市/数据源给错）时，技术位全是旧的，报告必须说出来。

        2026-10-12 实测 sh600093 的日线停在 2022-06-16（落后 1579 天），
        而报告当成今天的行情分析。
        """
        res = result(data_as_of="2022-06-16", data_age_days=1579)
        pnl = compute_pnl([pos(quantity=100, cost=100)], {"sh600118": quote(52.32, 54.0)})
        ov = build_overview([res], pnl, {"index_pct": -1.0})
        text = format_daily_report(ov, [res], pnl, {"generated_at": "15:02"})
        self.assertIn("日线停在2022-06-16", text)
        self.assertIn("落后1579天", text)

    def test_fresh_kline_is_not_flagged(self):
        res = result(data_as_of="2026-10-12", data_age_days=0)
        pnl = compute_pnl([pos(quantity=100, cost=100)], {"sh600118": quote(52.32, 54.0)})
        ov = build_overview([res], pnl, {"index_pct": -1.0})
        text = format_daily_report(ov, [res], pnl, {"generated_at": "15:02"})
        self.assertNotIn("日线停在", text)

    def test_support_is_not_called_broken_unless_it_actually_broke(self):
        """有支撑位 ≠ 已破位。曾经每行都打「破支撑」，和菜单的「破位 0」自相矛盾。"""
        text, ov = self._text(price=53.0)
        self.assertEqual(ov["trend"]["risk_break"], 0)
        self.assertIn("支撑 52.86", text)
        self.assertNotIn("破支撑", text)

    def test_break_says_broken(self):
        text, ov = self._text(signal="减仓风险")
        self.assertEqual(ov["trend"]["risk_break"], 1)
        self.assertIn("破支撑", text)


class MenuSummaryTests(unittest.TestCase):
    def _summary(self, results, positions, quotes, index_pct=None, meta=None):
        pnl = compute_pnl(positions, quotes)
        ov = build_overview(results, pnl, {"index_pct": index_pct})
        return ov, format_menu_summary(ov, meta or {"mode": "final", "quote_date": "2026-10-12"})

    def test_title_carries_total_and_pct(self):
        ov, _ = self._summary(
            [result(quantity=100, cost=10)], [pos(quantity=100, cost=10)],
            {"sh600118": quote(11, 10)},
        )
        title = menu_title(ov, {})
        self.assertTrue(title.startswith("📦 持仓"))
        self.assertIn("+100.00", title)
        self.assertIn("+10.00%", title)

    def test_line_budget_is_respected(self):
        results = [result(code=f"c{i}", name=f"股{i}", cost=100, price=50, atr_pct=4.2,
                          signal="减仓风险") for i in range(8)]
        positions = [pos(code=f"c{i}", name=f"股{i}", cost=100) for i in range(8)]
        quotes = {f"c{i}": quote(50, 51) for i in range(8)}
        _, lines = self._summary(results, positions, quotes, index_pct=-2.0)
        self.assertLessEqual(len(lines), MENU_SUMMARY_MAX_LINES)

    def test_large_floating_pnl_keeps_exact_amount(self):
        overview = {
            "n_holdings": 1,
            "pnl": {
                "today_total": -12345.67,
                "today_pct": -1.25,
                "float_total": -12345.67,
                "missing": 0,
                "top_drag": [{"name": "甲", "today": -12345.67}],
            },
            "trend": {"risk_break": 0, "deep_loss": 1},
            "vs_index": {},
            "actions": [],
        }
        lines = format_menu_summary(overview, {"mode": "final", "quote_date": "2026-10-26"})
        self.assertTrue(any("浮亏 -12,345.67" in line for line in lines))

    def test_no_risk_line_says_so(self):
        _, lines = self._summary(
            [result(signal="持有观察", cost=100, price=100, atr_pct=4.2,
                    trend_weak=False, ma20=95)],
            [pos(quantity=100, cost=100)],
            {"sh600118": quote(100, 100)},
        )
        self.assertTrue(any("无破位/深套风险" in line for line in lines))

    def test_empty_portfolio(self):
        _, lines = self._summary([], [], {})
        self.assertEqual(len(lines), 1)
        self.assertIn("未配置", menu_title({}, {}) + lines[0])


class FloatTotalReasonTests(unittest.TestCase):
    """浮动盈亏口径不足时按真实原因区分：缺行情≠成本未填（2026-10 修复）。"""

    def _text(self, positions, quotes):
        pnl = compute_pnl(positions, quotes)
        ov = build_overview([], pnl, {})
        return format_daily_report(ov, [], pnl, {"generated_at": "15:02"})

    def test_missing_quote_is_reported_as_missing_quote(self):
        text = self._text(
            [pos(code="a", name="甲", quantity=100, cost=10.0)], {}
        )
        self.assertIn("口径不足（缺行情）", text)
        self.assertNotIn("口径不足（成本未填）", text)

    def test_cost_unfilled_is_reported_as_cost_unfilled(self):
        text = self._text(
            [pos(code="a", name="甲", quantity=100, cost=0.0)],
            {"a": quote(11, 10)},
        )
        self.assertIn("口径不足（成本未填）", text)
        self.assertNotIn("口径不足（缺行情）", text)

    def test_both_missing_is_reported_as_either_reason(self):
        text = self._text(
            [pos(code="a", name="甲", quantity=100, cost=0.0)], {}
        )
        self.assertIn("口径不足（缺行情或成本未填）", text)


class DecisionConvergenceTests(unittest.TestCase):
    """format_daily_report 的廉价收敛（2026-10）：
    1. 同一只股的 decision_for_result 每份报告只求值一次（缓存复用）；
    2. overview 传入 actions 时优先用 overview 的，不重复计算。"""

    def test_decision_for_result_evaluated_once_per_position(self):
        from unittest.mock import patch
        import portfolio_daily_report as module

        results = [
            result(code=f"c{i}", name=f"股{i}", cost=100, price=50,
                   atr_pct=4.2, signal="减仓风险")
            for i in range(4)
        ]
        positions = [pos(code=f"c{i}", name=f"股{i}", cost=100) for i in range(4)]
        quotes = {f"c{i}": quote(50, 51) for i in range(4)}
        pnl = compute_pnl(positions, quotes)
        overview = build_overview(results, pnl, {"index_pct": -2.0})

        real = module.decision_for_result
        calls = []

        def counting(item, as_of=None):
            calls.append(item.get("code"))
            return real(item, as_of)

        with patch.object(module, "decision_for_result", side_effect=counting):
            text = module.format_daily_report(
                overview, results, pnl, {"generated_at": "15:02"}
            )

        self.assertTrue(all(count <= 1 for count in Counter(calls).values()), calls)
        self.assertIn("五、优先处理", text)
        self.assertIn("六、逐股明细", text)

    def test_overview_actions_take_precedence_over_recomputation(self):
        res = result(code="a", name="甲", quantity=100, cost=10, price=11)
        pnl = compute_pnl([pos(code="a", quantity=100, cost=10)],
                          {"a": quote(11, 10)})
        overview = build_overview([res], pnl, {})
        overview["actions"] = []  # 调用方明确给了空清单，报告不得自行重算补齐
        text = format_daily_report(overview, [res], pnl, {"generated_at": "15:02"})
        self.assertIn("暂无可排序持仓", text)


def accel_result(**changes):
    res = result()
    res.update({
        "price": 100.0,
        "price_change": 3.0,
        "unified_volume_ratio": 1.8,
        "price_position": {"location": "高位", "location_key": "HIGH", "range_high": 101.0},
        "entry_structure": {"trend_assessment": {"change_5d_pct": 12.0}},
    })
    res.update(changes)
    return res


class AccelerationWatchTagTests(unittest.TestCase):
    """研究观察标签只做展示，不放宽任何风险判断。"""

    def test_near_high_acceleration_is_tagged(self):
        self.assertIn("放量加速", acceleration_watch_tag(accel_result()) or "")

    def test_stall_variant_does_not_claim_acceleration(self):
        tag = acceleration_watch_tag(accel_result(price_change=0.5)) or ""
        self.assertIn("高位放量分歧", tag)
        self.assertNotIn("加速", tag)

    def test_missing_run5_or_volume_returns_none(self):
        self.assertIsNone(acceleration_watch_tag(accel_result(
            entry_structure={"trend_assessment": {"change_5d_pct": 6.0}})))
        self.assertIsNone(acceleration_watch_tag(accel_result(unified_volume_ratio=1.0)))

    def test_none_unified_ratio_falls_back_to_volume_ratio(self):
        res = accel_result(unified_volume_ratio=None, volume_ratio=1.8)
        self.assertIn("放量加速", acceleration_watch_tag(res) or "")

    def test_far_from_high_returns_none(self):
        self.assertIsNone(acceleration_watch_tag(accel_result(price=90.0)))

    def test_missing_range_high_returns_none(self):
        self.assertIsNone(acceleration_watch_tag(result()))

    def test_tag_is_display_only_not_risk_tag(self):
        res = accel_result()
        text = "\n".join(_format_one_position(res, {"today": 120, "pct": 1.2}))
        self.assertIn("研究观察", text)
        self.assertNotIn("风险 放量", text)

    def test_report_footer_marks_tag_as_unverified(self):
        results = [accel_result()]
        positions = [{"code": "sh600118", "name": "中国卫星", "quantity": 1100, "cost": 88.38}]
        quotes = {"sh600118": quote(price=100.0, prev_close=99.0)}
        pnl = compute_pnl(positions, quotes)
        text = format_daily_report(
            build_overview(results, pnl, {}), results, pnl, {"generated_at": "15:02"}
        )
        self.assertIn("研究观察标签（放量加速/高位分歧）来自历史事件研究", text)
        self.assertIn("未实盘验证，不参与评分与动作", text)


if __name__ == "__main__":
    unittest.main()


class ReportRenderingOptimizationTests(unittest.TestCase):
    """2026-10-26 渲染优化：共同限制提升、风险与持有策略合并、失效参考兜底、口径标注。"""

    def _result_with_blockers(self, code, blockers):
        res = result(code=code, name=f"股{code[-1]}")
        res["trade_permissions"] = {"blockers": list(blockers)}
        return res

    def test_common_blockers_are_hoisted_not_repeated(self):
        blockers = (
            "长短趋势未同步向上", "个股入场结构未成立",
            "高位结构不允许普通机会", "市场或板块条件缺失/偏弱",
        )
        results = [self._result_with_blockers(f"sh60000{i}", blockers) for i in (1, 2, 3)]
        positions = [{"code": r["code"], "name": r["name"], "quantity": 100, "cost": 10}
                     for r in results]
        quotes = {r["code"]: quote(price=10.0, prev_close=10.0) for r in results}
        pnl = compute_pnl(positions, quotes)
        text = format_daily_report(
            build_overview(results, pnl, {}), results, pnl, {"generated_at": "15:02"}
        )

        self.assertIn("共同限制（3/3 只相同，逐股不再重复）：", text)
        self.assertIn("；".join(blockers), text)
        # 逐股行不再各自重复完整限制串
        self.assertEqual(text.count("长短趋势未同步向上"), 1)

    def test_common_trend_and_hold_strategy_are_hoisted(self):
        results = []
        for index in range(3):
            res = result(code=f"sh60000{index}", name=f"股{index}")
            res["entry_structure"] = {
                "trend_assessment": {"short_trend": "近期偏弱"},
                "continuation_hold": {"state_label": "破位防守"},
            }
            results.append(res)
        positions = [{"code": r["code"], "name": r["name"], "quantity": 100, "cost": 10}
                     for r in results]
        quotes = {r["code"]: quote(price=10.0, prev_close=10.0) for r in results}
        pnl = compute_pnl(positions, quotes)
        text = format_daily_report(
            build_overview(results, pnl, {}), results, pnl, {"generated_at": "15:02"}
        )

        self.assertIn("共同趋势：近期偏弱", text)
        self.assertIn("共同持有策略：破位防守（技术标签，非交易指令）", text)
        self.assertEqual(text.count("趋势：近期偏弱"), 1)
        self.assertEqual(text.count("持有策略：破位防守"), 1)
        self.assertIn("主力意图（近20日）", text)

    def test_strong_risk_and_hold_strategy_merge_into_one_segment(self):
        res = result()
        res["entry_structure"] = {
            "strong_continuation": {
                "state": "M20_BREAK_RISK",
                "risk_line": "MA20",
                "risk_price": 50.0,
                "risk_confirmed": True,
            },
            "continuation_hold": {"state": "BREAK_DEFENSE", "state_label": "破位防守"},
        }
        text = "\n".join(_format_one_position(res, {"today": -120, "pct": -3.0}))
        # 合并为一行：破位风险行内带持有策略，不再单独成行
        self.assertIn("持有策略：破位防守", text)
        self.assertNotIn("持有策略：破位防守｜原始技术标签", text)

    def test_missing_stop_price_falls_back_to_support_reference(self):
        res = result()
        res.pop("entry_stop_price", None)
        text = "\n".join(_format_one_position(res, {"today": -120, "pct": -3.0}))
        self.assertIn("无入场结构｜参考支撑 52.86", text)
        self.assertNotIn("失效 —", text)

    def test_combined_line_header_and_updown_labels(self):
        res = result()
        text = "\n".join(_format_one_position(res, {"today": -120, "pct": -3.0, "day_base": 1000.0}))
        # 逐股第二行不再以裸分隔符结尾
        for line in text.splitlines():
            self.assertFalse(line.endswith("｜"), line)

    def test_section_one_uses_labeled_updown_counts_and_unsigned_base(self):
        results = [result()]
        positions = [{"code": "sh600118", "name": "中国卫星", "quantity": 1100, "cost": 88.38}]
        quotes = {"sh600118": quote(price=52.0, prev_close=52.5)}
        pnl = compute_pnl(positions, quotes)
        text = format_daily_report(
            build_overview(results, pnl, {}), results, pnl, {"generated_at": "15:02"}
        )
        self.assertIn("涨0 跌1 平0", text)
        self.assertIn("昨收持仓市值基数 57,750 元", text)
        self.assertNotIn("昨收持仓市值基数 +", text)
        self.assertIn("今日榜括号份额=占当日持仓盈亏绝对额合计", text)


class ChipLineTests(unittest.TestCase):
    def test_format_one_position_includes_chip_line(self):
        row_result = result()
        row_result["chip_line"] = "筹码：获利盘30%｜压力位60.12（距+14.9%）｜近20日浮盈+5.0%"
        lines = _format_one_position(row_result, {})
        joined = "\n".join(lines)
        self.assertIn("获利盘30%", joined)
        self.assertIn("（估算）", joined)

    def test_format_one_position_without_chip_line(self):
        lines = _format_one_position(result(), {})
        self.assertNotIn("获利盘", "\n".join(lines))
