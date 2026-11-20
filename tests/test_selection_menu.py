#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import unittest
from datetime import datetime

from selection_menu import (
    build_near_buy_rows,
    build_selection_page,
    build_selection_sections,
)


NOW = datetime(2026, 10, 23, 15)


def record(code, state, **overrides):
    value = {
        "code": code,
        "name": f"股票{code[-1]}",
        "status": "ready" if state == "BUY_CANDIDATE" else "observing",
        "data_status": "已复核",
        "state": state,
        "price": 10.0 + int(code[-1]),
        "strategy": "PRE_BREAKOUT",
        "first_observed_date": "2026-10-20",
        "observation_days": 2,
        "confirmation_rounds": 1,
        "last_reviewed_date": "2026-10-23",
    }
    value.update(overrides)
    return value


class SelectionMenuTests(unittest.TestCase):
    def test_empty_top_level_page_explains_market_gate_without_lower_tiers(self):
        records = {
            f"sh60000{index}": record(
                f"sh60000{index}",
                "OBSERVING",
                benchmark_ok=False,
                risk_facts=[{
                    "kind": "MARKET_BELOW_MA20",
                    "label": "大盘低于M20",
                    "severity": "watch",
                    "blocks_promotion": True,
                }],
                promotion_blockers=["大盘低于M20"],
            )
            for index in range(1, 4)
        }

        page = build_selection_page(records)

        self.assertEqual(page.actionable_count, 0)
        self.assertEqual(page.pool_count, 3)
        self.assertEqual(page.deferred_count, 0)
        self.assertEqual(page.market_gate_count, 3)
        self.assertEqual(page.rows, ["暂无最高档候选（市场门控暂停）"])

    def test_buy_candidate_is_shown_even_when_execution_is_market_paused(self):
        records = {
            "sh600002": record(
                "sh600002", "BUY_CANDIDATE",
                confirmation_rounds=2,
                benchmark_ok=False,
                risk_facts=[{
                    "kind": "MARKET_BELOW_MA20",
                    "label": "大盘低于M20",
                    "severity": "watch",
                    "blocks_promotion": True,
                }],
            ),
            "sh600001": record(
                "sh600001", "NEAR_ENTRY", confirmation_rounds=2,
            ),
        }

        page = build_selection_page(records)

        self.assertEqual(page.actionable_count, 1)
        self.assertEqual(page.rows, ["• 股票2(sh600002)｜¥12.00｜可择机（市场暂停）"])
        self.assertNotIn("股票1", "\n".join(page.rows))

    def test_market_blocked_is_not_misclassified_as_stock_risk(self):
        records = {
            "sh600009": record(
                "sh600009", "BUY_CANDIDATE",
                market_risk="BLOCKED",
                risk_facts=[{
                    "kind": "MARKET_BLOCKED",
                    "label": "市场风险阻断",
                    "severity": "high",
                    "blocks_promotion": True,
                }],
                risk_level="high",
            ),
        }
        page = build_selection_page(records)
        self.assertEqual(page.rows, ["• 股票9(sh600009)｜¥19.00｜可择机（市场暂停）"])
        self.assertEqual(page.risk_count, 0)

    def test_selection_rows_only_keep_top_two_sections(self):
        records = {
            "sh600001": record("sh600001", "OBSERVING"),
            "sh600002": record("sh600002", "NEAR_ENTRY", confirmation_rounds=2),
            "sh600003": record(
                "sh600003", "BUY_CANDIDATE",
                entry_confirmed_at="2026-10-23T10:30:00",
            ),
            "sh600004": record("sh600004", "NEAR_ENTRY", data_status="待复核：日线缺失"),
            "sh600005": record(
                "sh600005", "NEAR_ENTRY",
                risk_facts=[{"severity": "high", "label": "有效跌破M20"}],
            ),
            "sh600006": record(
                "sh600006", "NEAR_ENTRY",
                highest_state="BUY_CANDIDATE",
                structure_quality="M20_PULLBACK_CONFIRMED",
            ),
            "sh600007": record(
                "sh600007", "OBSERVING",
                last_entry_alert={
                    "date": "2026-10-23", "at": "2026-10-23T10:32:00", "price": 17.0,
                    "delivery_status": "sent", "code": "sh600007",
                    "first_observed_date": "2026-10-20",
                },
            ),
        }

        rows = build_near_buy_rows(records)

        self.assertEqual(len(rows), 2)
        self.assertIn("• 股票3(sh600003)｜¥13.00｜可择机", rows)
        self.assertIn("• 股票6(sh600006)｜¥16.00｜优先复评", rows)
        self.assertNotIn("股票2", "\n".join(rows))
        self.assertNotIn("股票1", "\n".join(rows))
        self.assertNotIn("股票4", "\n".join(rows))
        self.assertNotIn("股票5", "\n".join(rows))
        self.assertNotIn("股票7", "\n".join(rows))

    def test_high_quality_structure_can_enter_priority_review_without_history(self):
        rows = build_near_buy_rows({
            "sh600008": record(
                "sh600008", "NEAR_ENTRY",
                structure_quality="SETUP_WATCH",
                technical_assessment={"level": "较强待确认"},
                strong_state="NOT_STRONG",
            ),
        })
        self.assertEqual(rows, ["• 股票8(sh600008)｜¥18.00｜优先复评"])

    def test_near_buy_rows_do_not_show_reasons_tiers_or_scores(self):
        rows = build_near_buy_rows({
            "sh600003": record(
                "sh600003", "BUY_CANDIDATE",
                reason="买点已确认，仅代表观察状态升级，不代表自动下单",
                candidate_composite_score=88,
            ),
        })

        self.assertEqual(rows, ["• 股票3(sh600003)｜¥13.00｜可择机"])
        self.assertNotIn("候选概览", rows[0])
        self.assertNotIn("88", rows[0])
        self.assertNotIn("自动下单", rows[0])

    def test_sections_order_current_promotion_above_historical_alerts(self):
        records = {
            "sh600001": record("sh600001", "OBSERVING"),
            "sh600002": record("sh600002", "NEAR_ENTRY", confirmation_rounds=2),
            "sh600003": record(
                "sh600003", "BUY_CANDIDATE",
                entry_confirmed_at="2026-10-23T10:30:00",
            ),
            "sh600004": record(
                "sh600004", "OBSERVING",
                last_entry_alert={
                    "date": "2026-10-23", "at": "2026-10-23T10:32:00", "price": 11.0,
                    "delivery_status": "sent", "code": "sh600004", "first_observed_date": "2026-10-20",
                },
            ),
        }
        sections = build_selection_sections(records, NOW, per_group=8)
        self.assertEqual(sections.promoted_count, 1)
        self.assertEqual(sections.near_entry_count, 1)
        self.assertEqual(sections.observing_count, 2)
        self.assertEqual(sections.today_alert_count, 1)
        self.assertIn("🎯 股票3", sections.promoted[0])
        self.assertIn("🟡 股票2", sections.near_entry[0])
        self.assertIn("⚪ 股票1", sections.observing[0])
        self.assertIn("📋 股票4", sections.today_alerts[0])

    def test_each_visible_group_is_limited_without_hiding_counts(self):
        records = {
            f"sh60000{index}": record(f"sh60000{index}", "NEAR_ENTRY")
            for index in range(1, 5)
        }
        sections = build_selection_sections(records, NOW, per_group=2)
        self.assertEqual(len(sections.near_entry), 2)
        self.assertEqual(sections.near_entry_count, 4)

    def test_invalid_and_eliminated_records_are_not_listed(self):
        records = {
            "sh600001": record("sh600001", "ELIMINATED", status="eliminated"),
            "sh600002": record("sh600002", "OBSERVING", data_status="待复核"),
            "sh600003": record("sh600003", "OBSERVING", status="expired"),
        }
        sections = build_selection_sections(records, NOW, per_group=8)
        self.assertEqual(sections.promoted + sections.near_entry + sections.observing, [])


if __name__ == "__main__":
    unittest.main()
