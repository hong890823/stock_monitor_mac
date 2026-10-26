#!/usr/bin/env python3

import unittest

from portfolio_analysis import highest_priority_action
from portfolio_daily_report import format_daily_report


def result(name, quantity, signal, **extra):
    return {"name": name, "quantity": quantity, "signal": signal, **extra}


class HighestPriorityActionTests(unittest.TestCase):
    def test_only_positive_finite_holding_is_selected(self):
        self.assertEqual(highest_priority_action([
            result("甲", 0, "买入观察"),
            result("乙", 100, "持有/止盈观察"),
        ]), "最高优先级操作：乙｜持有/止盈观察")

    def test_risk_action_wins_and_same_priority_uses_name_order(self):
        text = highest_priority_action([
            result("乙", 1, "减仓风险"),
            result("甲", 1, "减仓风险"),
        ])
        self.assertEqual(text, "最高优先级操作：甲｜减仓风险")

    def test_report_shows_action_at_summary_and_review_start(self):
        text = format_daily_report(
            {"highest_priority_action": "最高优先级操作：甲｜减仓风险"},
            [], {}, {"generated_at": "2026-10-26"},
        )
        self.assertGreaterEqual(text.count("最高优先级操作：甲｜减仓风险"), 2)


if __name__ == "__main__":
    unittest.main()
