import unittest

from portfolio_priority import evaluate, rank, summary


class PortfolioPriorityPolicyTests(unittest.TestCase):
    today = "2026-10-26"

    def item(self, **changes):
        value = dict(code="sh600522", name="中天科技", quantity=1400, price=26.66,
                     support=26.01, ma20=30.18, quote_date=self.today, evidence_date=self.today)
        value.update(changes)
        return value

    def test_financial_review_is_not_a_sell_instruction(self):
        weak = self.item()
        financial = self.item(code="sz000625", name="长安汽车", quantity=1000, price=7.18,
                              support=6.90, ma20=7.07, fundamental_alert=True,
                              fundamental_reason="现金流需要核实")
        rows = rank([financial, weak], self.today)
        self.assertEqual(rows[0]["code"], "sh600522")
        self.assertEqual(rows[0]["state"], "WATCH")
        self.assertEqual(rows[1]["state"], "HOLD")
        lines = summary([financial, weak], self.today)
        self.assertIn("暂无已确认的买卖动作", lines[0])
        self.assertTrue(any(line.startswith("风险核实：") and "长安汽车" in line for line in lines))

    def test_confirmed_risk_beats_large_unconfirmed_position(self):
        confirmed = self.item(price=24, risk_confirmed=True, exit_triggered=True)
        unconfirmed = self.item(code="sz000625", price=20, quantity=100000, fundamental_alert=True)
        self.assertEqual(rank([unconfirmed, confirmed], self.today)[0]["state"], "EXIT")

    def test_tie_uses_larger_exposure_then_code(self):
        small = self.item(code="sz000625", quantity=100)
        large = self.item()
        self.assertEqual(rank([small, large], self.today)[0]["code"], "sh600522")
        self.assertEqual(rank([self.item(code="sz000001", name="AAA"), large], self.today)[0]["code"], "sh600522")

    def test_stale_unknown_or_future_date_does_not_authorize_trade(self):
        for date in ("", "2026-10-23", "2026-10-27"):
            decision = evaluate(self.item(price=24, risk_confirmed=True, exit_triggered=True,
                                          evidence_date=date), self.today)
            self.assertEqual(decision["state"], "WATCH")
            self.assertFalse(decision["fresh"])

    def test_invalid_positions_and_no_action(self):
        hold = self.item(ma20=25)
        self.assertEqual(summary([hold], self.today)[0], "当前优先事项：暂无已确认的买卖动作")
        self.assertEqual(len(rank([hold, self.item(quantity=float("nan"))], self.today)), 1)
        self.assertEqual(evaluate(self.item(price=float("nan")), self.today)["state"], "WATCH")

    def test_buy_requires_approval_and_no_unresolved_risk(self):
        buy = self.item(ma20=25, buy_approved=True)
        self.assertEqual(evaluate(buy, self.today)["state"], "BUY")
        self.assertEqual(evaluate(self.item(ma20=25), self.today)["state"], "HOLD")
        self.assertIn("买入机会：先处理未解决风险，暂不新增", summary([buy, self.item(code="risk")], self.today))

    def test_financial_alert_does_not_upgrade_confirmed_break_to_exit(self):
        self.assertEqual(evaluate(self.item(price=25, risk_confirmed=True,
                                            fundamental_alert=True), self.today)["state"], "REDUCE")

    def test_structural_break_defense_is_watch_not_hold(self):
        # 破位防守（M5/M20 破位、跌回突破参考位）：即使价格仍在均线/支撑上方，
        # 也不能被 HOLD 吞掉——与持仓分析的「减仓风险」结论对齐
        from portfolio_priority import from_result

        result = {
            "code": "sh600522", "name": "中天科技", "quantity": 1400, "price": 30.5,
            "support": 26.01, "ma20": 30.18,
            "trade_date": self.today, "data_as_of": self.today,
            "continuation_state": "BREAK_DEFENSE",
            "price_position": {"location_key": "MID"},
            "priority_evidence": {},
        }
        decision = evaluate(from_result(result), self.today)
        self.assertEqual(decision["state"], "WATCH")
        self.assertIn("结构失效", decision["reason"])

        # 确认后升级为 REDUCE
        result["priority_evidence"] = {"risk_confirmed": True}
        decision = evaluate(from_result(result), self.today)
        self.assertEqual(decision["state"], "REDUCE")

    def test_mid_position_distribution_risk_is_watch_not_hold(self):
        from portfolio_priority import from_result

        result = {
            "code": "sh600522", "name": "中天科技", "quantity": 1400, "price": 30.5,
            "support": 26.01, "ma20": 30.18,
            "trade_date": self.today, "data_as_of": self.today,
            "continuation_state": "DISTRIBUTION_RISK",
            "price_position": {"location_key": "MID"},
            "priority_evidence": {},
        }
        decision = evaluate(from_result(result), self.today)
        self.assertEqual(decision["state"], "WATCH")
        self.assertEqual(decision["severity"], 2)
