import unittest

from candidate_risk_evidence import (
    MA20_BREAK,
    MARKET_BELOW_MA20,
    MONTHLY_WEAK,
    blocking_facts,
    evidence_lines,
    fact,
    facts_level,
    is_deferral,
    is_market_gate,
    legacy_facts,
    merge_facts,
    promotion_blockers,
    summarize,
)


class CandidateRiskEvidenceTests(unittest.TestCase):
    def test_high_fact_makes_high_level_and_blocks_promotion(self):
        facts = [fact(MA20_BREAK, "有效跌破M20", "收盘9.8 < M20 10.2",
                      severity="high", blocks_promotion=True)]
        self.assertEqual(facts_level(facts), "high")
        self.assertEqual(promotion_blockers(facts), ["有效跌破M20"])

    def test_monthly_weak_is_context_not_a_hard_risk(self):
        facts = [fact(MONTHLY_WEAK, "月线偏弱", "月K仍弱",
                      severity="info", blocks_promotion=False)]
        self.assertEqual(facts_level(facts), "info")
        self.assertEqual(blocking_facts(facts), [])

    def test_market_gate_is_execution_veto_not_stock_deferral(self):
        facts = [fact(MARKET_BELOW_MA20, "大盘低于M20", "上证低于M20",
                      severity="watch", blocks_promotion=True)]
        self.assertFalse(is_deferral(facts))
        self.assertTrue(is_market_gate(facts))
        self.assertEqual(facts_level(facts), "watch")

    def test_merge_deduplicates_same_kind_and_keeps_high_first(self):
        low = fact(MONTHLY_WEAK, "月线偏弱", severity="info")
        high = fact(MA20_BREAK, "有效跌破M20", severity="high", blocks_promotion=True)
        merged = merge_facts([low], [high, dict(high)])
        self.assertEqual([item["kind"] for item in merged], [MA20_BREAK, MONTHLY_WEAK])
        self.assertEqual(len(merged), 2)

    def test_summary_and_evidence_are_human_readable(self):
        facts = [fact(MA20_BREAK, "有效跌破M20", "收盘9.80 < M20 10.20",
                      severity="high", blocks_promotion=True)]
        self.assertEqual(summarize(facts), "有效跌破M20（收盘9.80 < M20 10.20）")
        self.assertEqual(evidence_lines(facts), ["有效跌破M20：收盘9.80 < M20 10.20"])

    def test_legacy_record_derives_facts_without_inventing_new_risk(self):
        record = {
            "last_reviewed_date": "2026-10-27",
            "price": 9.8,
            "benchmark_ok": False,
            "technical_assessment": {"trend_weak": True, "level": "风险优先"},
            "trend_assessment": {
                "major_trend": "大趋势向下",
                "short_trend": "近期偏弱",
                "evidence": {"ma20": 10.2, "closes_below_ma20": 3},
            },
            "technical_trend_snapshot": {"weekly_trend": "WEAK", "monthly_trend": "WEAK"},
        }
        kinds = {item["kind"] for item in legacy_facts(record)}
        self.assertIn(MA20_BREAK, kinds)
        self.assertIn(MARKET_BELOW_MA20, kinds)
        self.assertIn("WEEKLY_WEAK", kinds)
        self.assertIn(MONTHLY_WEAK, kinds)
        self.assertNotIn("DISTRIBUTION_RISK", kinds)

    def test_legacy_overheated_detail_uses_concrete_trend_reason(self):
        record = {
            "last_reviewed_date": "2026-10-27",
            "price": 12.0,
            "technical_assessment": {
                "hot_risk": True,
                "level": "风险优先",
                "reason": "短线过热或高位风险偏高",
            },
            "trend_assessment": {
                "reasons": ["近5日上涨28.9%且上涨5天，达到连续拉升阈值"],
            },
        }
        overheated = next(
            item for item in legacy_facts(record) if item["kind"] == "OVERHEATED"
        )
        self.assertIn("近5日上涨28.9%", overheated["detail"])


if __name__ == "__main__":
    unittest.main()
