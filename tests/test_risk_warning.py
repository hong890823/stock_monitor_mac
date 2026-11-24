"""重大风险预警：ST/风险警示、历史立案、结案与撤销。"""

import unittest

from fundamentals import (
    Announcement,
    FinancialPeriod,
    FundamentalPayload,
    Fundamentals,
    FundamentalsReport,
    RiskLevel,
)
from risk_warning_policy import RiskWarningPolicy, st_kind


def _period(date="2026-06-30", revenue=100.0, net=10.0, deduct=9.0):
    return FinancialPeriod(
        date=date,
        revenue=revenue,
        operate_cost=revenue * 0.8,
        net_profit=net,
        deduct_net_profit=deduct,
        operating_cash_flow=net,
        sales_cash=revenue,
        capex=1.0,
    )


def _payload(name="测试股", quote_name=None, announcements=None):
    return FundamentalPayload(
        code="sz000892",
        name=name,
        price=4.2,
        total_shares=100.0,
        periods=[_period()],
        balance=None,
        valuations=[],
        peers=None,
        main_business=[],
        announcements=announcements or [],
        quote_name=quote_name,
    )


class RiskWarningPolicyTests(unittest.TestCase):
    def test_st_name_is_alert_even_without_announcements(self):
        assessment = RiskWarningPolicy.assess("ST欢瑞", [], "2026-11-24")
        self.assertTrue(assessment.has_warning)
        self.assertEqual("ST_OTHER", assessment.warnings[0].kind)
        self.assertEqual("其他风险警示（ST）", assessment.warnings[0].label)

    def test_star_st_is_delisting_risk(self):
        assessment = RiskWarningPolicy.assess("*ST欢瑞", [], "2026-11-24")
        self.assertEqual("ST_DELISTING", assessment.warnings[0].kind)
        self.assertIn("终止上市", assessment.warnings[0].note)

    def test_risk_warning_announcement_is_captured(self):
        assessment = RiskWarningPolicy.assess("欢瑞世纪", [
            Announcement("2026-11-22", "关于公司股票被实施其他风险警示暨停牌的公告"),
        ], "2026-11-24")
        self.assertTrue(assessment.has_warning)
        self.assertEqual("其他风险警示（ST）", assessment.warnings[0].label)

    def test_investigation_older_than_180_days_is_still_visible(self):
        assessment = RiskWarningPolicy.assess("ST欢瑞", [
            Announcement("2026-04-30", "关于收到中国证监会立案告知书的公告"),
            Announcement("2026-11-22", "关于公司股票被实施其他风险警示暨停牌的公告"),
        ], "2026-11-24")
        kinds = [warning.kind for warning in assessment.warnings]
        self.assertIn("INVESTIGATION", kinds)
        self.assertTrue(assessment.unresolved_investigation)
        self.assertTrue(assessment.investigation_and_st_linked)
        investigation = next(w for w in assessment.warnings if w.kind == "INVESTIGATION")
        self.assertIn("未看到结案/撤销", investigation.note)

    def test_closed_investigation_is_not_kept_as_open_risk(self):
        assessment = RiskWarningPolicy.assess("测试股", [
            Announcement("2026-04-30", "关于收到中国证监会立案告知书的公告"),
            Announcement("2026-09-20", "关于收到中国证监会结案通知书的公告"),
        ], "2026-11-24")
        self.assertFalse(any(w.kind == "INVESTIGATION" for w in assessment.warnings))
        self.assertFalse(assessment.unresolved_investigation)

    def test_revoked_risk_warning_is_not_kept(self):
        assessment = RiskWarningPolicy.assess("测试股", [
            Announcement("2026-08-20", "关于公司股票被实施其他风险警示的公告"),
            Announcement("2026-10-20", "关于撤销其他风险警示暨停牌的公告"),
        ], "2026-11-24")
        self.assertFalse(any(w.kind == "ST_OTHER" for w in assessment.warnings))

    def test_name_prefix_only_avoids_false_positive(self):
        self.assertIsNone(st_kind("华ST科技"))
        self.assertEqual("ST_OTHER", st_kind("ST华瑞"))

    def test_banner_puts_st_and_history_together(self):
        assessment = RiskWarningPolicy.assess("ST欢瑞", [
            Announcement("2026-04-30", "关于收到中国证监会立案告知书的公告"),
            Announcement("2026-11-22", "关于公司股票被实施其他风险警示暨停牌的公告"),
        ], "2026-11-24")
        text = "\n".join(RiskWarningPolicy.banner_lines(assessment))
        self.assertIn("风险预警（优先看）", text)
        self.assertIn("ST欢瑞", text)
        self.assertIn("立案调查", text)
        self.assertIn("不用低估值或超跌作为买入理由", text)

    def test_no_warning_for_normal_stock(self):
        assessment = RiskWarningPolicy.assess("贵州茅台", [
            Announcement("2026-10-30", "2026年第三季度报告"),
        ], "2026-11-24")
        self.assertFalse(assessment.has_warning)
        self.assertEqual([], RiskWarningPolicy.banner_lines(assessment))


class RiskWarningIntegrationTests(unittest.TestCase):
    def test_report_shows_banner_and_risk_item_without_duplicate(self):
        result = Fundamentals.analyze(_payload(
            name="欢瑞世纪",
            quote_name="ST欢瑞",
            announcements=[
                Announcement("2026-04-30", "关于收到中国证监会立案告知书的公告"),
                Announcement("2026-11-22", "关于公司股票被实施其他风险警示暨停牌的公告"),
            ],
        ))
        report = FundamentalsReport.format("欢瑞世纪", "sz000892", 4.2, "2026-11-24", result)
        self.assertLess(report.index("风险预警（优先看）"), report.index("一、快速概览"))
        self.assertIn("ST欢瑞", report)
        alarm_texts = [r.text for r in result.risks if r.level == RiskLevel.ALERT]
        self.assertEqual(1, sum("立案" in text for text in alarm_texts))
        self.assertTrue(any("风险警示" in text for text in alarm_texts))

    def test_normal_report_has_no_warning_banner(self):
        result = Fundamentals.analyze(_payload(
            name="贵州茅台",
            quote_name="贵州茅台",
            announcements=[Announcement("2026-10-30", "2026年第三季度报告")],
        ))
        report = FundamentalsReport.format("贵州茅台", "sh600519", 1500.0, "2026-11-24", result)
        self.assertNotIn("风险预警（优先看）", report)


if __name__ == "__main__":
    unittest.main()
