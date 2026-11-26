import unittest

from intraday_bars import TimeframeEvidence
from intraday_trade_policy import (
    DecisionAction,
    PositionEligibility,
    evaluate_trade_action,
)
from trade_action_guard import guard_actionable_copy
from t_round_trip import estimate_t_round_trip


def evidence(
    *, m15=2, aligned=True, risk=False, complete=True, risk_complete=True,
    risk_confirmations=2, risk_level="ELEVATED",
):
    return TimeframeEvidence(
        m15_confirmations=m15,
        m30_aligned=aligned,
        risk_confirmed=risk,
        complete=complete,
        risk_complete=risk_complete,
        risk_confirmations=risk_confirmations,
        risk_level=risk_level,
        last_completed_15m="2026-10-20 10:15:00",
        last_completed_30m="2026-10-20 10:00:00",
        m15_distance_pct=0.004,
        m30_distance_pct=0.004,
        clearance_confirmed=True,
    )


class IntradayTradePolicyTest(unittest.TestCase):
    def test_buy_requires_two_15m_and_30m_alignment(self):
        decision = evaluate_trade_action(
            "buy",
            evidence(),
            PositionEligibility(total_quantity=500, sellable_quantity=500, buy_capacity_quantity=100),
            invalidation_price=12.0,
            volume_context={
                "stock_volume_confirming": True,
                "market_expanding": True,
            },
        )

        self.assertEqual(decision.action, DecisionAction.BUY_SMALL)
        self.assertIn("15/30分钟", decision.message)

    def test_buy_during_market_decline_requires_bottoming_confirmation(self):
        decision = evaluate_trade_action(
            "buy",
            evidence(),
            PositionEligibility(total_quantity=500, sellable_quantity=500, buy_capacity_quantity=100),
            invalidation_price=12.0,
            volume_context={
                "stock_volume_confirming": True,
                "market_expanding": True,
                "market_change_pct": -0.4,
                "market_bottom_confirmed": False,
            },
        )

        self.assertEqual(decision.action, DecisionAction.WAIT)
        self.assertIn("下跌动能", decision.message)

    def test_missing_volume_context_blocks_buy(self):
        decision = evaluate_trade_action(
            "buy",
            evidence(),
            PositionEligibility(total_quantity=500, sellable_quantity=500, buy_capacity_quantity=100),
            invalidation_price=12.0,
        )

        self.assertEqual(decision.action, DecisionAction.WAIT)
        self.assertIn("量能证据不足", decision.message)

    def test_unconfirmed_buy_is_observation_only(self):
        decision = evaluate_trade_action(
            "buy",
            evidence(m15=1),
            PositionEligibility(total_quantity=500, sellable_quantity=500, buy_capacity_quantity=100),
            invalidation_price=12.0,
        )

        self.assertEqual(decision.action, DecisionAction.WAIT)
        self.assertIn("仅观察", decision.message)

    def test_risk_exit_ignores_30m_filter_but_respects_t1(self):
        decision = evaluate_trade_action(
            "risk_exit",
            evidence(m15=1, aligned=False, risk=True),
            PositionEligibility(total_quantity=100, sellable_quantity=0, today_locked_quantity=100),
            invalidation_price=12.0,
        )

        self.assertEqual(decision.action, DecisionAction.NEXT_DAY_REVIEW)
        self.assertIn("T+1", decision.message)
        self.assertIn("下一交易日", decision.message)

    def test_t_sell_is_capped_by_sellable_quantity(self):
        decision = evaluate_trade_action(
            "t_sell",
            evidence(),
            PositionEligibility(total_quantity=600, sellable_quantity=500, today_locked_quantity=100, rolling_quantity=300),
            invalidation_price=12.0,
            t_round_trip=estimate_t_round_trip('sh600111', 32.31, 30., 100),
        )

        self.assertEqual(decision.action, DecisionAction.T_SELL)
        self.assertLessEqual(decision.max_sell_quantity, 500)
        self.assertIn("原有可卖", decision.message)

    def test_t_sell_passes_when_permission_snapshot_allows_t(self):
        """权限快照放行做T时，策略层不得再因快照阻断改写成等待。"""
        decision = evaluate_trade_action(
            "t_sell",
            evidence(),
            PositionEligibility(total_quantity=600, sellable_quantity=500, today_locked_quantity=100, rolling_quantity=300),
            invalidation_price=12.0,
            t_round_trip=estimate_t_round_trip('sh600111', 32.31, 30., 100),
            permissions={"allow_t": True, "blockers": [], "gate_blockers": []},
        )

        self.assertEqual(decision.action, DecisionAction.T_SELL)

    def test_t_sell_small_position_does_not_fall_back_to_full_sellable(self):
        """持仓不足三手时按1/3取整为0，不得回退成全部可卖——做T是减1/3不是清仓。"""
        decision = evaluate_trade_action(
            "t_sell",
            evidence(),
            PositionEligibility(total_quantity=200, sellable_quantity=200),
            invalidation_price=12.0,
        )

        self.assertEqual(decision.action, DecisionAction.WAIT)
        self.assertIn("不足一手", decision.message)

    def test_missing_invalidation_price_does_not_issue_buy(self):
        decision = evaluate_trade_action(
            "buy",
            evidence(),
            PositionEligibility(total_quantity=500, sellable_quantity=500, buy_capacity_quantity=100),
            invalidation_price=0,
        )

        self.assertEqual(decision.action, DecisionAction.WAIT)
        self.assertIn("失效价", decision.message)

    def test_volume_absorption_reduces_only_one_lot(self):
        decision = evaluate_trade_action(
            "risk_exit",
            evidence(risk=True, risk_confirmations=2),
            PositionEligibility(total_quantity=300, sellable_quantity=300),
            invalidation_price=12.0,
            volume_context={"absorption_confirmed": True},
        )

        self.assertEqual(decision.action, DecisionAction.RISK_REDUCE)
        self.assertEqual(decision.max_sell_quantity, 100)

    def test_insufficient_stock_volume_blocks_buy(self):
        decision = evaluate_trade_action(
            "buy",
            evidence(),
            PositionEligibility(total_quantity=500, sellable_quantity=500, buy_capacity_quantity=100),
            invalidation_price=12.0,
            volume_context={"stock_volume_confirming": False},
        )

        self.assertEqual(decision.action, DecisionAction.WAIT)
        self.assertIn("量能", decision.message)
        guarded = guard_actionable_copy(
            "buy", decision.message,
            eligibility=PositionEligibility(
                total_quantity=500,
                sellable_quantity=500,
                buy_capacity_quantity=100,
            ),
            evidence=evidence(),
            trade_date="2026-10-20",
            invalidation_price=12.0,
        )
        self.assertEqual(guarded.level, "observation")

    def test_missing_volume_evidence_blocks_buy(self):
        decision = evaluate_trade_action(
            "buy",
            evidence(),
            PositionEligibility(total_quantity=500, sellable_quantity=500, buy_capacity_quantity=100),
            invalidation_price=12.0,
            volume_context={},
        )

        self.assertEqual(decision.action, DecisionAction.WAIT)
        self.assertIn("量能证据不足", decision.message)

    def test_guard_blocks_actionable_buy_without_volume_context(self):
        guarded = guard_actionable_copy(
            "buy",
            "小仓买入",
            eligibility=PositionEligibility(
                total_quantity=500,
                sellable_quantity=500,
                buy_capacity_quantity=100,
            ),
            evidence=evidence(),
            trade_date="2026-10-20",
            invalidation_price=12.0,
        )

        self.assertEqual(guarded.level, "observation")

    def test_guard_blocks_buy_during_market_decline_without_bottoming_confirmation(self):
        guarded = guard_actionable_copy(
            "buy",
            "小仓买入",
            eligibility=PositionEligibility(buy_capacity_quantity=100),
            evidence=evidence(),
            trade_date="2026-10-20",
            invalidation_price=12.0,
            volume_context={
                "stock_volume_confirming": True,
                "market_expanding": True,
                "market_change_pct": -0.4,
                "market_bottom_confirmed": False,
            },
        )

        self.assertEqual(guarded.level, "observation")
        self.assertIn("下跌动能", guarded.text)
        self.assertIn("成交额", guarded.text)

    def test_guard_blocks_normal_risk_reduction_before_third_bar(self):
        guarded = guard_actionable_copy(
            "risk_reduce",
            "首批减仓",
            eligibility=PositionEligibility(total_quantity=500, sellable_quantity=500),
            evidence=evidence(
                risk=True,
                risk_confirmations=2,
                risk_level="NORMAL",
            ),
            trade_date="2026-10-20",
        )

        self.assertEqual(guarded.level, "risk_fact")


if __name__ == "__main__":
    unittest.main()
