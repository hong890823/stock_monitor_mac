import copy
from dataclasses import asdict
from datetime import datetime
import unittest

from portfolio_addition import AdditionRecommendation, rank_addition_candidates
from portfolio_focus import build_focus_plan, portfolio_opportunity_fingerprint


NOW = datetime(2026, 11, 16, 10, 30)


def position(code="sh600001", **changes):
    return dict(code=code, name=code, quantity=1000, cost=15, **changes)


def result(code="sh600001", **changes):
    values = dict(
        code=code, name=code, quantity=1000, price=12, support=11,
        ma20=10, trade_date="2026-11-16", data_as_of="2026-11-16",
        fundamental_level="OK",
    )
    values.update(changes)
    return values


def recommendation(code="sh600001", **changes):
    values = dict(
        code=code, name=code, selected=True, composite_score=85,
        technical_score=80, fundamental_score=90, yearly_score=80,
        monthly_score=80, weekly_score=80, shares=300, amount=3600,
        stop_price=11, position_pct_before=10, position_pct_after=12,
        reasons=("支持证据",), missing=(), diagnostics_available=True,
        passed_checks=("数据及入场检查通过",),
    )
    values.update(changes)
    return AdditionRecommendation(**values)


class FocusPlanTests(unittest.TestCase):
    def plan(self, rec=None, **result_changes):
        return build_focus_plan(
            [position()], [result(**result_changes)],
            [rec if rec is not None else recommendation()], NOW,
        )

    def test_contract_and_watch_exclusion(self):
        positions = [position(), dict(position("watch"), quantity=0),
                     dict(position("short"), quantity=-100)]
        plan = build_focus_plan(positions, [result()], [recommendation()], NOW)
        self.assertEqual(set(plan), {"date", "generated_at", "focus_codes", "paused", "items", "lines"})
        self.assertEqual(plan["date"], "2026-11-16")
        self.assertEqual(plan["generated_at"], NOW.isoformat())
        self.assertEqual(plan["focus_codes"], ["sh600001"])
        self.assertFalse(plan["paused"])
        self.assertEqual(len(plan["items"]), 1)
        self.assertEqual(set(plan["items"][0]), {"code", "name", "group", "reason"})

    def test_risks_pause_and_never_enter_focus(self):
        for changes in (
            {"price": 9}, {"continuation_state": "BREAK_DEFENSE"},
            {"continuation_state": "DISTRIBUTION_RISK"},
            {"fundamental_level": "ALERT"},
            {"price": 9, "priority_evidence": {"risk_confirmed": True, "exit_triggered": True}},
        ):
            with self.subTest(changes=changes):
                plan = self.plan(**changes)
                self.assertTrue(plan["paused"])
                self.assertEqual(plan["focus_codes"], [])
                self.assertEqual(plan["items"][0]["group"], "risk")

    def test_missing_and_old_result_evidence_pause(self):
        for changes in ({"data_as_of": "2026-11-15"}, {"trade_date": "2026-11-15"},
                        {"trade_date": "2026-11-17"}, {"ma20": None}, {"support": 0}):
            with self.subTest(changes=changes):
                plan = self.plan(**changes)
                self.assertTrue(plan["paused"])
                self.assertFalse(plan["focus_codes"])
                self.assertIn("数据", plan["items"][0]["reason"])
        plan = build_focus_plan([position()], [], [recommendation()], NOW)
        self.assertTrue(plan["paused"])
        self.assertFalse(plan["focus_codes"])
        self.assertIn("持仓分析缺失", plan["items"][0]["reason"])

    def test_paused_portfolio_keeps_eligible_names_as_observation_only(self):
        plan = build_focus_plan(
            [position(), position("risk")], [result(), result("risk", price=9)],
            [recommendation(), recommendation("risk", composite_score=99)], NOW,
        )
        self.assertTrue(plan["paused"])
        self.assertEqual(plan["focus_codes"], ["sh600001"])
        focus = next(item for item in plan["items"] if item["group"] == "focus")
        self.assertIn("不新增配置", focus["reason"])
        self.assertIn("仅观察", focus["reason"])
        self.assertEqual(plan["items"][0]["group"], "risk")

    def test_top_three_use_existing_score_order_not_loss(self):
        recs = [recommendation("a", fundamental_score=88),
                recommendation("b", yearly_score=85),
                recommendation("c", monthly_score=90),
                recommendation("d", weekly_score=90),
                recommendation("e", position_pct_before=9)]
        remaining = list(recs)
        ranked = []
        while remaining:
            winner = rank_addition_candidates(remaining)
            ranked.append(winner.code)
            remaining.remove(winner)
        positions = [dict(position(rec.code), cost=1000 if rec.code == "a" else 15) for rec in recs]
        results = [result(rec.code) for rec in recs]
        plan = build_focus_plan(positions, results, recs, NOW, limit=20)
        reverse = build_focus_plan(positions[::-1], results[::-1], recs[::-1], NOW, limit=20)
        self.assertEqual(plan, reverse)
        self.assertEqual(plan["focus_codes"], ranked[:3])
        self.assertEqual(len(plan["items"]), 5)
        for index, item in enumerate(plan["items"][:3], 1):
            self.assertIn(f"第{index}位", item["reason"])
        self.assertTrue(all(item["reason"] for item in plan["items"]))
        self.assertTrue(all(item["group"] == "observe" for item in plan["items"][3:]))

    def test_ties_are_code_ordered_and_limit_can_disable_focus(self):
        positions = [position("b"), position("a")]
        results = [result("b"), result("a")]
        recs = [recommendation("b"), recommendation("a")]
        self.assertEqual(build_focus_plan(positions, results, recs, NOW, 1)["focus_codes"], ["a"])
        self.assertEqual(build_focus_plan(positions, results, recs, NOW, 0)["focus_codes"], [])

    def test_all_diagnostics_gate_focus_even_when_selected(self):
        cases = (
            {"selected": False}, {"probe": True}, {"shares": 99},
            {"missing": ("基本面缺失",)}, {"signal_blockers": ("趋势不满足",)},
            {"data_issues": ("数据过期",)}, {"capital_issues": ("可用资金未填写",)},
            {"assessment_error": True}, {"diagnostics_available": False},
            {"composite_score": 69}, {"technical_score": 64},
            {"fundamental_score": float("nan")},
        )
        for changes in cases:
            with self.subTest(changes=changes):
                plan = self.plan(recommendation(**changes))
                self.assertFalse(plan["focus_codes"])
                self.assertEqual(plan["items"][0]["group"], "observe")
                self.assertTrue(plan["items"][0]["reason"])

    def test_partial_diagnostics_and_warnings_are_not_silent_passes(self):
        for field in ("missing", "signal_blockers", "data_issues", "capital_issues", "assessment_error"):
            rec = asdict(recommendation())
            del rec[field]
            with self.subTest(field=field):
                self.assertFalse(self.plan(rec)["focus_codes"])
        for warning in ("资金来源未知", ("资金需核实",)):
            rec = dict(asdict(recommendation()), warnings=warning)
            self.assertFalse(self.plan(rec)["focus_codes"])
        rec = dict(asdict(recommendation()), capital_issues=None)
        self.assertFalse(self.plan(rec)["focus_codes"])

    def test_numeric_reference_quantity_is_normalized_before_ranking(self):
        self.assertEqual(self.plan(recommendation(shares="300"))["focus_codes"], ["sh600001"])

    def test_fundamental_alert_does_not_claim_no_disposition_condition(self):
        plan = self.plan(fundamental_level="ALERT")
        self.assertIn("基本面红灯", plan["items"][0]["reason"])
        self.assertNotIn("未触发处置条件", plan["items"][0]["reason"])

    def test_no_candidates_and_missing_evaluation_have_explicit_reasons(self):
        plan = build_focus_plan([position()], [result()], [], NOW)
        self.assertEqual(plan["focus_codes"], [])
        self.assertIn("未评估", plan["items"][0]["reason"])
        self.assertIn("暂无", "\n".join(plan["lines"]))
        empty = build_focus_plan([], [], [], NOW)
        self.assertEqual(empty["items"], [])
        self.assertFalse(empty["paused"])

    def test_mapping_inputs_and_input_immutability(self):
        inputs = ({"positions": [position()]}, {"sh600001": result()},
                  {"sh600001": asdict(recommendation())})
        before = copy.deepcopy(inputs)
        plan = build_focus_plan(*inputs, now=NOW)
        self.assertEqual(plan["focus_codes"], ["sh600001"])
        self.assertEqual(inputs, before)

    def test_report_has_all_groups_without_executable_quantities(self):
        plan = self.plan()
        text = "\n".join(plan["lines"])
        for expected in ("重点持仓管理", "风险", "重点", "观察"):
            self.assertIn(expected, text)
        for forbidden in ("300股", "3600", "参考买入", "立即买入"):
            self.assertNotIn(forbidden, text)


class OpportunityFingerprintTests(unittest.TestCase):
    def setUp(self):
        self.portfolio = dict(
            positions=[position(), position("sh600002")], total_capital=100000,
            available_capital=50000, max_position_pct=20, initial_entry_pct=5,
        )

    def test_fingerprint_stable_private_and_ignores_unrelated_fields(self):
        before = copy.deepcopy(self.portfolio)
        digest = portfolio_opportunity_fingerprint(self.portfolio)
        changed = copy.deepcopy(self.portfolio)
        changed["positions"].reverse()
        changed["positions"][0]["name"] = "private name"
        changed["positions"][0]["cost"] = "15.00"
        changed["positions"].append(dict(position("watch"), quantity=0))
        changed["secret"] = "not-for-output"
        self.assertEqual(digest, portfolio_opportunity_fingerprint(changed))
        self.assertRegex(digest, r"^[a-f0-9]{64}$")
        self.assertEqual(self.portfolio, before)

    def test_holding_quantity_cost_removal_and_funding_changes_invalidate(self):
        original = portfolio_opportunity_fingerprint(self.portfolio)
        for field in ("quantity", "cost", "code"):
            changed = copy.deepcopy(self.portfolio)
            changed["positions"][0][field] = "other" if field == "code" else 2000
            with self.subTest(field=field):
                self.assertNotEqual(original, portfolio_opportunity_fingerprint(changed))
        for field in ("total_capital", "available_capital", "max_position_pct", "initial_entry_pct"):
            for per_holding in (False, True):
                changed = copy.deepcopy(self.portfolio)
                target = changed["positions"][0] if per_holding else changed
                target[field] = 1
                with self.subTest(field=field, per_holding=per_holding):
                    self.assertNotEqual(original, portfolio_opportunity_fingerprint(changed))
        changed = copy.deepcopy(self.portfolio)
        changed["positions"][0]["quantity"] = 0
        self.assertNotEqual(original, portfolio_opportunity_fingerprint(changed))

    def test_unknown_cash_differs_from_zero(self):
        unknown = dict(self.portfolio, available_capital=None)
        zero = dict(self.portfolio, available_capital=0)
        self.assertNotEqual(portfolio_opportunity_fingerprint(unknown), portfolio_opportunity_fingerprint(zero))
