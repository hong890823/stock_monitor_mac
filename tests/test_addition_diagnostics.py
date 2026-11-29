from dataclasses import replace
from datetime import datetime
import unittest

import pandas as pd

from portfolio_addition import FundamentalSnapshot, HoldingAssessmentInput, assess_holding


class AdditionDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        dates = pd.bdate_range("2020-01-01", "2026-10-15")
        rows = []
        for index, date in enumerate(dates):
            offset = index - (len(dates) - 60)
            close = (10 + index * 0.012 if offset < 0 else
                     28.2 - min(offset, 30) * 0.04 + max(0, offset - 30) * 0.02)
            rows.append(dict(date=date, open=close - .05, high=close + .2,
                             low=close - .2, close=close, volume=1000))
        self.item = HoldingAssessmentInput(
            code="sh600001", name="甲", quantity=1000, cost=20, price=28,
            total_capital=200000, available_capital=50000, max_position_pct=20,
            daily_history=pd.DataFrame(rows),
            technical={"entry_can_buy": True, "entry_stop_price": 26.6,
                       # 显式钉死周线失效位：本 fixture 周K算出的 MA20×0.98≈28.02，
                       # 仅比 price=28 高 0.08%，公式微调就会让该值落进区间、
                       # 收紧止损距离并翻转「风险预算不足一手」类断言。
                       "weekly_stop_price": 26.4,
                       "technical_assessment": {"technical_score": 80,
                                                "allows_add_position": True}},
            fundamental=FundamentalSnapshot(
                analyzed_at="2026-10-15", score=90, health_level="SOUND",
                revenue_yoy=15, profit_yoy=20, deduct_ratio=.95,
                gross_margin=35, net_margin=18, ocf_to_profit=1.1, roe=15,
                current_pe=15, current_pb=2, pe_percentile=25, pb_percentile=25,
                fair_low=20, fair_high=35, quarter_trends=((10, 12), (15, 20))),
        )
        self.now = datetime(2026, 10, 15, 15)

    def assess(self, **changes):
        return assess_holding(replace(self.item, **changes), self.now)

    def test_zero_cash_preserves_passed_checks_and_explains_configuration(self):
        result = self.assess(available_capital=0)
        self.assertFalse(result.selected)
        self.assertEqual(result.shares, 0)
        self.assertIn("可用资金设置为0", "；".join(result.capital_issues))
        self.assertIn("日线入场结构通过", result.passed_checks)
        self.assertEqual(result.data_issues, ())

    def test_unknown_cash_not_reported_as_zero_or_sufficient(self):
        result = self.assess(available_capital=None)
        self.assertTrue(result.selected)
        self.assertGreater(result.shares, 0)
        self.assertIn("可用资金未填写", "；".join(result.capital_issues))
        self.assertNotIn("可用资金设置为0", "；".join(result.capital_issues))

    def test_missing_capital_and_missing_data_are_separate(self):
        result = self.assess(total_capital=0, fundamental=None)
        self.assertIn("总资金未设置或无效", "；".join(result.capital_issues))
        self.assertIn("基本面", "；".join(result.data_issues))
        self.assertNotIn("基本面数据缺失", result.signal_blockers)

    def test_position_cap_distinguished_from_technical_rejection(self):
        capped = self.assess(max_position_pct=10)
        self.assertIn("单股仓位已达上限", "；".join(capped.capital_issues))
        technical = dict(self.item.technical, trend_assessment={"major_trend": "DOWN"})
        blocked = self.assess(technical=technical)
        self.assertFalse(blocked.selected)
        self.assertEqual(blocked.shares, 0)
        self.assertEqual(blocked.capital_issues, ())
        self.assertIn("大趋势向下，禁止新增资金", blocked.signal_blockers)

    def test_failed_assessment_has_no_fabricated_passes(self):
        result = self.assess(technical=None)
        self.assertTrue(result.assessment_error)
        self.assertEqual(result.passed_checks, ())

    def test_small_cash_and_risk_budget_have_specific_explanations(self):
        cash_limited = self.assess(available_capital=100)
        self.assertIn("按可用资金配置不足买入一手", cash_limited.capital_issues)
        risk_limited = self.assess(total_capital=20000, quantity=0)
        self.assertTrue(any("风险预算不足一手" in item for item in risk_limited.capital_issues))

    def test_missing_valuation_is_data_issue_not_negative_fundamental_fact(self):
        result = self.assess(fundamental=replace(self.item.fundamental, fair_high=None))
        self.assertIn("基本面合理估值区间缺失", result.data_issues)
        self.assertNotIn("基本面合理估值区间缺失", result.signal_blockers)

    def test_unavailable_inputs_do_not_look_like_failed_score_checks(self):
        technical = dict(self.item.technical)
        technical.pop("technical_assessment")
        missing_technical = self.assess(technical=technical)
        self.assertFalse(missing_technical.selected)
        self.assertNotIn("技术分低于65", missing_technical.signal_blockers)
        self.assertNotIn("综合分低于70", missing_technical.signal_blockers)
        self.assertTrue(missing_technical.data_issues)
        missing_fundamental = self.assess(fundamental=None)
        self.assertNotIn("综合分低于70", missing_fundamental.signal_blockers)
        self.assertTrue(missing_fundamental.data_issues)
        high_missing = self.assess(technical=dict(self.item.technical, high_position={"state": "MISSING"}))
        self.assertFalse(high_missing.selected)
        self.assertTrue(any("高位结构" in issue for issue in high_missing.data_issues))
        self.assertFalse(any("高位结构" in issue for issue in high_missing.signal_blockers))


if __name__ == "__main__":
    unittest.main()
