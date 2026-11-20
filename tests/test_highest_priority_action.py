#!/usr/bin/env python3

import unittest

from portfolio_analysis import highest_priority_action
from portfolio_daily_report import format_daily_report
from portfolio_priority import today


def result(name, quantity, signal, **extra):
    return {"code": name, "name": name, "quantity": quantity, "signal": signal,
            "price": 10.0, "support": 9.0, "ma20": 9.5,
            "trade_date": today(), "data_as_of": today(), **extra}


class HighestPriorityActionTests(unittest.TestCase):
    def test_only_positive_finite_holding_is_selected(self):
        self.assertEqual(highest_priority_action([
            result("甲", 0, "买入观察"),
            result("乙", 100, "持有/止盈观察"),
        ]), "当前优先事项：暂无已确认的买卖动作")

    def test_risk_action_wins_and_same_priority_uses_exposure(self):
        text = highest_priority_action([
            result("乙", 1, "减仓风险", ma20=11.0),
            result("甲", 10, "减仓风险", ma20=11.0),
        ])
        self.assertIn("优先观察甲", text)
        self.assertIn("暂无已确认的买卖动作", text)

    def test_report_shows_action_once_at_summary(self):
        text = format_daily_report(
            {"highest_priority_action": "最高优先级操作：甲｜减仓风险"},
            [], {}, {"generated_at": "2026-10-26"},
        )
        self.assertEqual(text.count("当前优先事项：暂无已确认的买卖动作"), 1)
        self.assertNotIn("最高优先级操作", text)


if __name__ == "__main__":
    unittest.main()
