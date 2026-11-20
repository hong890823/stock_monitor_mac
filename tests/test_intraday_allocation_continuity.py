import tempfile
import unittest
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from daily_advice import DailyAdviceStore
from intraday_trade_policy import DecisionAction, PositionEligibility, evaluate_trade_action
from t_round_trip import estimate_t_round_trip
from tests.test_intraday_trade_policy import evidence
from trade_action_guard import guard_actionable_copy
from stock_menubar import StockMenuBar
from intraday_tactics import IntradaySignal, IntradaySignalType, IntradayTactics
from tests.test_intraday_trade_integration import subject, FakeLedger


class AllocationContinuityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = DailyAdviceStore(Path(directory.name) / 'plans.json')

    def propose(self, kind, shares, holding=1200, price=10., anchor=9.8):
        return self.store.prepare(code='sh600111', name='测试', trade_date='2026-11-17',
                                  title='测试', body='', price=price, cost=12., quantity=holding,
                                  advice=dict(kind=kind, side='buy' if kind == 'buy_small' else 'sell',
                                              confirmed=True, quantity=shares, rebuy_anchor=anchor))

    def test_core_and_sellable_both_limit_approved_shares(self):
        for rolling, sellable, expected in [(200, 1200, 200), (800, 950, 300), (50, 1200, 0), (0, 1200, 0)]:
            with self.subTest(rolling=rolling, sellable=sellable):
                eligibility = PositionEligibility(total_quantity=1200, sellable_quantity=sellable, rolling_quantity=rolling)
                estimate = estimate_t_round_trip('sh600111', 32.31, 30., expected)
                decision = evaluate_trade_action('t_sell', evidence(), eligibility, 30., t_round_trip=estimate)
                self.assertEqual(decision.max_sell_quantity, expected)

    def test_missing_allocation_and_stale_approval_are_not_executable(self):
        estimate = estimate_t_round_trip('sh600111', 32.31, 30., 400)
        for eligibility in [PositionEligibility(1200, 1200), PositionEligibility(1200, 1200, rolling_quantity=200)]:
            self.assertEqual(evaluate_trade_action('t_sell', evidence(), eligibility, 30., t_round_trip=estimate).action, DecisionAction.WAIT)
            self.assertNotEqual(guard_actionable_copy('t_sell', '可减400股', eligibility, evidence(), '2026-11-17',
                                                     max_quantity=400, t_round_trip=estimate).level, 'actionable')

    def test_remaining_lot_fails_minimum_even_when_original_passed(self):
        self.assertTrue(estimate_t_round_trip('sh600111', 10, 9.8, 400).confirmed)
        self.assertFalse(estimate_t_round_trip('sh600111', 10, 9.8, 100).confirmed)
        self.store.commit(self.propose('t_sell', 400))
        self.store.reconcile_position('sh600111', '2026-11-17', 1200, 900)
        proposal = self.propose('t_sell', 400, holding=900)
        self.assertNotEqual(proposal.plan['status'], 'active')
        self.assertNotIn('最多减100股', proposal.body)
        self.assertIn('净收益', proposal.body)

    def test_risk_replaces_buy_without_creating_a_sell_fill(self):
        self.store.commit(self.propose('buy_small', 200))
        proposal = self.propose('risk_reduce', 100)
        self.assertEqual((proposal.plan['side'], proposal.plan['kind'], proposal.plan['filled_quantity']), ('sell', 'risk_reduce', 0))
        self.assertIn('风险升级', proposal.body)
        self.store.commit(proposal)
        rebound = self.propose('buy_small', 300)
        self.assertEqual(rebound.plan['status'], 'active')
        self.assertNotIn('最多增', rebound.body)

    def test_stale_proposal_cannot_overwrite_position_feedback(self):
        self.store.commit(self.propose('risk_reduce', 400))
        earlier = self.propose('risk_exit', 1200)
        self.store.reconcile_position('sh600111', '2026-11-17', 1200, 1000)
        with self.assertRaises(ValueError):
            self.store.reserve(earlier)
        self.assertEqual(self.store.plans_for_date('2026-11-17')[0]['filled_quantity'], 200)

    def test_same_path_instances_share_lock_and_stale_commit_cannot_erase_feedback(self):
        self.assertIs(self.store.lock, DailyAdviceStore(self.store.path).lock)
        proposal = self.propose('risk_reduce', 400)
        self.store.reserve(proposal)
        with self.assertRaises(ValueError):
            self.store.reserve(proposal)
        self.store.reconcile_position('sh600111', '2026-11-17', 1200, 1000)
        with self.assertRaises(ValueError):
            self.store.commit(proposal)
        self.store.rollback(proposal)
        self.assertEqual(self.store.plans_for_date('2026-11-17')[0]['filled_quantity'], 200)

    def test_profit_text_recomputed_and_repeat_does_not_add_shares(self):
        proposal = self.propose('t_sell', 400, price=32.31, anchor=30.)
        self.store.commit(proposal)
        self.assertFalse(self.propose('t_sell', 800, price=32.31, anchor=30.).send)
        self.store.reconcile_position('sh600111', '2026-11-17', 1200, 900)
        remaining = self.propose('t_sell', 400, holding=900, price=32.31, anchor=30.)
        expected = estimate_t_round_trip('sh600111', 32.31, 30., 100)
        self.assertEqual(remaining.plan['last_max_quantity'], 100)
        self.assertIn(f'{expected.expected_net_pnl:.2f}元', remaining.body)
        self.assertIn('不是额外叠加', remaining.body)
        self.assertIn('不保证实际盈利', remaining.body)

    def test_risk_keeps_original_confirmation_threshold_and_ignores_allocation(self):
        eligible = PositionEligibility(total_quantity=1200, sellable_quantity=1200, rolling_quantity=0)
        pending = evaluate_trade_action('risk_exit', evidence(risk=True, risk_confirmations=2, risk_level='NORMAL'), eligible, 0.)
        self.assertEqual(pending.action, DecisionAction.WAIT)
        confirmed = evaluate_trade_action('risk_exit', evidence(risk=True, risk_confirmations=3, risk_level='CRITICAL'), eligible, 0.)
        self.assertEqual(confirmed.max_sell_quantity, 1200)

    def test_runtime_policy_reads_allocation_and_uses_final_quantity(self):
        app = subject([], [], FakeLedger(total=1200, sellable=1200, locked=0))
        app._position_allocation_store = SimpleNamespace(load_error='', get_policy=lambda code: dict(mode='core_rolling', core_target=1000))
        signal = IntradaySignal(IntradaySignalType.T_SELL, '冲高做T', '', t_rebuy_anchor=30.)
        with patch('stock_menubar.build_timeframe_evidence', return_value=evidence()):
            result = app._apply_intraday_trade_policy(signal, 'sh600111', '测试', 32.31, 30., 33.,
                                                     now=datetime(2026, 11, 17, 11, 13), trade_date='2026-11-17', volume_inputs={'atr_pct': 3.})
        self.assertEqual(result.advice['quantity'], 200)
        self.assertTrue(result.advice['confirmed'])
        self.assertIn('最多减200股', result.notification_body)
        self.assertGreater(result.advice['rebuy_anchor'], 30.)

    def test_allocation_load_failure_and_risk_mode_return_zero(self):
        app = object.__new__(StockMenuBar)
        for store in [None, SimpleNamespace(load_error='损坏'),
                      SimpleNamespace(load_error='', get_policy=lambda code: dict(mode='risk', core_target=0)),
                      SimpleNamespace(load_error='', get_policy=lambda code: None)]:
            app._position_allocation_store = store
            self.assertEqual(app._rolling_quantity('sh600111', 1200), 0)

    def test_gateway_recomputes_profit_after_live_allocation_and_plan_limits(self):
        app = object.__new__(StockMenuBar)
        app._daily_advice_store = self.store
        app._position_allocation_store = SimpleNamespace(load_error='', get_policy=lambda code: dict(mode='core_rolling', core_target=1100))
        app._trade_ledger = FakeLedger(total=1200, sellable=1200, locked=0)
        app.portfolio = {'positions': [dict(code='sh600111', name='测试', quantity=1200, cost=12.)]}
        app.stock_data = {'sh600111': dict(date='2026-11-17', price=10.)}
        app._is_market_open = Mock(return_value=True)
        app._deliver_notification = Mock(return_value=True)
        app.log = Mock()
        app._notify('冲高做T', body='旧计划卖400股', at=datetime(2026, 11, 17, 11, 13),
                    history={'code': 'sh600111', 'quote_date': '2026-11-17', 'price': 10.,
                             'advice': dict(side='sell', kind='t_sell', quantity=400, confirmed=True, rebuy_anchor=9.8)})
        delivery = app._deliver_notification.call_args.kwargs
        self.assertIn('净收益', delivery['body'])
        self.assertNotIn('最多减', delivery['body'])
        self.assertNotIn('400股', delivery['body'])
        self.assertFalse(delivery['history']['advice']['confirmed'])

    def test_unallocated_raw_t_candidate_does_not_instruct_sell_or_rebuy(self):
        tactics = IntradayTactics()
        inputs = dict(code='sh600519', name='测试', price=1850., change_pct=3.5, volume_ratio=1.,
                      limit_pct=10., support=1750., resistance=1850., score=3, quantity=300)
        tactics.check_signal(**inputs)
        signal = tactics.check_signal(**inputs)
        self.assertEqual(signal.signal_type, IntradaySignalType.T_SELL)
        self.assertNotIn('100股', signal.body)
        self.assertNotIn('后再接回', signal.body)
        self.assertIn('分仓', signal.notification_body)

    def test_ordinary_type_conflict_stays_in_review_until_explicit_resolution(self):
        self.store.commit(self.propose('t_sell', 400, price=32.31, anchor=30.))
        self.store.commit(self.propose('normal_exit', 200, price=32.31))
        proposal = self.propose('t_sell', 400, price=32.31, anchor=30.)
        self.assertEqual(proposal.action_quantity, 0)
        self.assertEqual(proposal.plan['status'], 'review')

    def test_confirmed_risk_escalation_overrides_ordinary_advice_conflict(self):
        self.store.commit(self.propose('t_sell', 400, price=32.31, anchor=30.))
        self.store.commit(self.propose('normal_exit', 200, price=32.31))
        proposal = self.propose('risk_exit', 1200, price=32.31)
        self.assertTrue(proposal.send)
        self.assertEqual(proposal.plan['kind'], 'risk_exit')
        self.assertEqual(proposal.action_quantity, 1200)
        self.assertIn('风险升级', proposal.body)

    def test_confirmed_risk_exit_preserves_authorized_residual_shares(self):
        proposal = self.propose('risk_exit', 150, holding=150)
        self.assertEqual(proposal.action_quantity, 150)
        self.store.commit(proposal)
        self.store.reconcile_position('sh600111', '2026-11-17', 150, 50)
        self.assertEqual(self.propose('risk_exit', 50, holding=50).action_quantity, 50)

    def test_risk_gateway_rechecks_ledger_after_a_sale(self):
        app = object.__new__(StockMenuBar)
        app._daily_advice_store = self.store
        app._trade_ledger = FakeLedger(total=600, sellable=200, locked=400)
        app.portfolio = {'positions': [dict(code='sh600111', name='测试', quantity=600, cost=12.)]}
        app.stock_data = {'sh600111': dict(date='2026-11-17', price=10.)}
        app._is_market_open = Mock(return_value=True)
        app._deliver_notification = Mock(return_value=True)
        app.log = Mock()
        app._notify('风险退出', at=datetime(2026, 11, 17, 11, 13),
                    history={'code': 'sh600111', 'quote_date': '2026-11-17', 'price': 10.,
                             'advice': dict(side='sell', kind='risk_exit', quantity=800, confirmed=True)})
        delivery = app._deliver_notification.call_args.kwargs
        self.assertEqual(delivery['history']['advice']['quantity'], 200)
        self.assertIn('最多减200股', delivery['body'])
