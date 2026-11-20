import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from daily_advice import DailyAdviceStore, sale_estimate


class DailyAdviceTests(unittest.TestCase):
    def test_concurrent_buy_reservations_accept_only_one(self):
        proposals = [self.proposal(code=code, advice={
            'side': 'buy', 'kind': 'buy_small', 'quantity': 100, 'confirmed': True,
        }) for code in ('sh600001', 'sh600002')]
        barrier = threading.Barrier(2)

        def reserve(proposal):
            barrier.wait(timeout=5)
            try:
                self.store.reserve(proposal)
                return True
            except ValueError:
                return False

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(reserve, proposals)), [False, True])
        self.assertEqual(len(self.store.plans_for_date('2026-11-16')), 1)

    def test_pending_holding_add_blocks_other_buy_in_both_reservation_orders(self):
        context = {'portfolio': {'total_capital': 100000, 'available_capital': 20000},
                   'window': {'lower': 20, 'upper': 22, 'stop': 19}, 'quoted_at': '2026-11-16 10:35:00'}
        holding = self.proposal(advice={'side': 'buy', 'kind': 'holding_add', 'quantity': 400,
                                       'confirmed': True, 'buy_context': context})
        other = self.proposal(code='sh600002', advice={'side': 'buy', 'kind': 'buy_small',
                                                      'quantity': 100, 'confirmed': True})
        for first, second in ((holding, other), (other, holding)):
            with self.subTest(first=first.plan['kind']):
                self.store.reserve(first)
                with self.assertRaises(ValueError):
                    self.store.reserve(second)
                self.store.rollback(first)
        self.store.commit(holding)
        self.assertIsNone(self.proposal(code='sh600002', advice={
            'side': 'buy', 'kind': 'buy_small', 'quantity': 100, 'confirmed': True}))

    def test_holding_add_preserves_price_ceiling_and_recalculates_remaining_cost(self):
        context = {
            'portfolio': {'total_capital': 100000, 'available_capital': 20000, 'max_position_pct': 50},
            'window': {'lower': 20, 'upper': 21.2, 'stop': 19},
            'quoted_at': '2026-11-16 10:35:00',
        }
        advice = {'side': 'buy', 'kind': 'holding_add', 'quantity': 400, 'confirmed': True,
                  'confirmed_at': '2026-11-16 10:30:00', 'buy_context': context}
        first = self.submit(advice=advice)
        self.assertIn('最高接受价21.20', first.body)
        self.assertIn('新增投入8,436.00', first.body)
        self.assertIn('补后参考均价', first.body)
        self.store.reconcile_position('sh600875', '2026-11-16', 1200, 1400)
        remainder = self.proposal(quantity=1400, advice=advice)
        self.assertIn('本次参考200股', remainder.body)
        self.assertIn('新增投入4,218.00', remainder.body)
        self.assertNotIn('本次参考400股', remainder.body)

    def test_holding_add_outside_price_window_is_not_executable(self):
        advice = {'side': 'buy', 'kind': 'holding_add', 'quantity': 400, 'confirmed': True,
                  'buy_context': {'window': {'lower': 20, 'upper': 21, 'stop': 19},
                                  'portfolio': {'total_capital': 100000, 'available_capital': 20000},
                                  'quoted_at': '2026-11-16 10:35:00'}}
        self.assertIsNone(self.proposal(advice=advice))

    def test_tightened_price_window_updates_notice_without_adding_quantity(self):
        context = {'portfolio': {'total_capital': 100000, 'available_capital': 20000},
                   'window': {'lower': 20, 'upper': 22, 'stop': 19}, 'quoted_at': '2026-11-16 10:35:00'}
        advice = {'side': 'buy', 'kind': 'holding_add', 'quantity': 400, 'confirmed': True,
                  'buy_context': context}
        self.submit(advice=advice)
        context['window']['upper'] = 21.2
        revised = self.proposal(advice=advice)
        self.assertTrue(revised.send)
        self.assertEqual(revised.plan['target_quantity'], 400)
        self.assertIn('最高接受价21.20', revised.body)

    def test_holding_add_cannot_reserve_over_other_kind_pending_buy(self):
        other = self.proposal(code='sh600002', advice={'side': 'buy', 'kind': 'buy_small',
                                                      'quantity': 100, 'confirmed': True})
        self.store.reserve(other)
        context = {'portfolio': {'total_capital': 100000, 'available_capital': 20000},
                   'window': {'lower': 20, 'upper': 22, 'stop': 19}, 'quoted_at': '2026-11-16 10:35:00'}
        proposed = self.proposal(advice={'side': 'buy', 'kind': 'holding_add', 'quantity': 400,
                                        'confirmed': True, 'buy_context': context})
        self.assertIsNone(proposed)

    def test_reservation_rechecks_other_buy_after_prepare(self):
        context = {'portfolio': {'total_capital': 100000, 'available_capital': 20000},
                   'window': {'lower': 20, 'upper': 22, 'stop': 19}, 'quoted_at': '2026-11-16 10:35:00'}
        proposal = self.proposal(advice={'side': 'buy', 'kind': 'holding_add', 'quantity': 400,
                                        'confirmed': True, 'buy_context': context})
        self.submit(code='sh600002', advice={'side': 'buy', 'kind': 'buy_small', 'quantity': 100, 'confirmed': True})
        with self.assertRaises(ValueError):
            self.store.reserve(proposal)
        self.assertNotIn('2026-11-16|sh600875', self.store._load())

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'advice.json'
        self.store = DailyAdviceStore(self.path)

    def proposal(self, **changes):
        values = dict(
            code='sh600875', name='东方电气', trade_date='2026-11-16',
            title='东方电气 分批减仓', body='连续15分钟风险已确认，首批最多减400股。',
            quantity=1200, cost=30.595, price=21.09,
            advice={'side': 'sell', 'kind': 'risk_reduce', 'quantity': 400, 'confirmed': True},
        )
        values.update(changes)
        return self.store.prepare(**values)

    def submit(self, **changes):
        proposal = self.proposal(**changes)
        self.store.commit(proposal)
        return proposal

    def test_sale_estimate_distinguishes_loss_from_cash(self):
        text = sale_estimate(400, 21.09, 30.595, 1200)
        self.assertIn('预计实现亏损3,802.00元', text)
        self.assertIn('回收资金8,436.00元', text)
        self.assertIn('剩余800股', text)
        self.assertIn('7,604.00元', text)
        self.assertIn('未扣卖出费用', text)

    def test_missing_cost_does_not_claim_profit(self):
        text = sale_estimate(400, 21.09, None, 1200)
        self.assertIn('盈亏暂缺', text)
        self.assertNotIn('收益', text)
        self.assertNotIn('亏损0.00', text)

    def test_profit_and_invalid_quote(self):
        self.assertIn('预计实现盈利400.00元', sale_estimate(400, 22, 21, 1200))
        for price in (0, None, float('nan'), float('inf')):
            self.assertIn('暂缺', sale_estimate(400, price, 21, 1200))

    def test_unsubmitted_proposal_does_not_create_a_plan(self):
        self.proposal()
        observation = self.proposal(advice=None, title='东方电气 持有观察', body='现在不卖。')
        self.assertIsNone(observation)

    def test_repeat_does_not_issue_another_400(self):
        first = self.submit()
        self.assertIn('3,802.00', first.body)
        repeated = self.proposal(price=21.11)
        self.assertFalse(repeated.send)
        self.assertEqual(repeated.plan['target_quantity'], 400)

    def test_observation_explicitly_pauses_original_plan_without_reversing(self):
        self.submit()
        observation = self.submit(advice={'side': 'sell', 'kind': 'wait', 'intent': 'risk_exit'},
                                  title='东方电气 持有观察', body='现在不卖。')
        self.assertIn('暂缓', observation.body)
        self.assertIn('执行未确认', observation.body)
        self.assertIn('不构成买回建议', observation.body)
        self.assertNotIn('现在不卖', observation.body)
        self.assertNotIn('持有观察', observation.title)
        resumed = self.proposal()
        self.assertIn('恢复', resumed.body)
        self.assertEqual(resumed.plan['target_quantity'], 400)

    def test_other_source_observation_does_not_downgrade_confirmed_plan(self):
        self.submit()
        observation = self.submit(advice=None, title='东方电气 持有观察', body='现在不卖。')
        self.assertEqual(observation.plan['status'], 'active')
        self.assertIn('不替代', observation.body)
        self.assertFalse(self.proposal().send)
        self.assertFalse(self.proposal(advice=None).send)

    def test_unconfirmed_opposite_signal_does_not_pause_sell_plan(self):
        self.submit()
        observation = self.proposal(advice={'side': 'buy', 'kind': 'wait', 'intent': 'reentry'})
        self.assertEqual(observation.plan['status'], 'active')
        self.assertNotIn('原计划暂缓', observation.body)

    def test_price_tick_cannot_resume_paused_plan_without_new_completed_bar(self):
        confirmed = {'side': 'sell', 'kind': 'risk_reduce', 'quantity': 400,
                     'confirmed': True, 'confirmed_at': '2026-11-16 14:15:00'}
        self.submit(advice=confirmed)
        self.submit(advice={'side': 'sell', 'kind': 'wait', 'intent': 'risk_exit',
                            'confirmed_at': '2026-11-16 14:15:00'})
        repeated = self.proposal(advice=confirmed)
        self.assertEqual(repeated.plan['status'], 'paused')
        self.assertFalse(repeated.send)
        fresh = self.proposal(advice={**confirmed, 'confirmed_at': '2026-11-16 14:30:00'})
        self.assertIn('恢复', fresh.body)

    def test_invalid_current_quote_does_not_produce_actionable_plan(self):
        self.assertIsNone(self.proposal(price=float('nan')))

    def test_overreported_execution_does_not_invent_an_execution_price(self):
        self.submit()
        self.store.reconcile_position('sh600875', '2026-11-16', 1200, 600)
        result = self.proposal(quantity=600)
        self.assertIn('已减600股', result.body)
        self.assertIn('实际成交价未知', result.body)
        self.assertNotIn('预计实现亏损', result.body)

    def test_corrupt_state_is_not_silently_replaced_with_new_plan(self):
        self.path.write_text('{invalid', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.proposal()

    def test_first_notice_uses_capped_quantity_not_original_body(self):
        result = self.proposal(quantity=200)
        self.assertNotIn('最多减400股', result.body)
        self.assertIn('最多减200股', result.body)

    def test_silent_wait_updates_pause_timestamp(self):
        self.submit()
        self.submit(advice={'side': 'sell', 'kind': 'wait', 'intent': 'risk_exit',
                            'confirmed_at': '2026-11-16 14:15:00'})
        later = self.submit(advice={'side': 'sell', 'kind': 'wait', 'intent': 'risk_exit',
                                   'confirmed_at': '2026-11-16 14:30:00'})
        self.assertFalse(later.send)
        self.store = DailyAdviceStore(self.path)
        resumed = self.proposal(advice={'side': 'sell', 'kind': 'risk_reduce', 'quantity': 400,
                                       'confirmed': True, 'confirmed_at': '2026-11-16 14:30:00'})
        self.assertEqual(resumed.plan['status'], 'paused')

    def test_partial_feedback_does_not_clear_market_pause(self):
        self.submit()
        self.submit(advice={'side': 'sell', 'kind': 'wait', 'intent': 'risk_exit',
                            'confirmed_at': '2026-11-16 14:15:00'})
        self.store.reconcile_position('sh600875', '2026-11-16', 1200, 1000)
        result = self.proposal(quantity=1000, advice={
            'side': 'sell', 'kind': 'risk_reduce', 'quantity': 400,
            'confirmed': True, 'confirmed_at': '2026-11-16 14:15:00',
        })
        self.assertEqual(result.plan['status'], 'paused')
        self.assertNotIn('恢复', result.body)

    def test_contiguous_feedback_resolves_temporary_quantity_mismatch(self):
        self.submit()
        self.submit(quantity=1000)
        self.store.reconcile_position('sh600875', '2026-11-16', 1200, 1000)
        result = self.proposal(quantity=1000)
        self.assertNotIn('持仓与建议记录不一致', result.body)
        self.assertIn('本次最多减200股', result.body)

    def test_interrupted_delivery_is_review_only_after_restart(self):
        proposal = self.proposal()
        self.store.reserve(proposal)
        self.store = DailyAdviceStore(self.path)
        result = self.proposal()
        self.assertIn('送达状态未确认', result.body)
        self.assertNotIn('最多减400股', result.body)

    def test_completed_quantity_is_not_recommended_again_even_after_restart(self):
        self.submit()
        self.store.reconcile_position('sh600875', '2026-11-16', 1200, 800)
        self.store = DailyAdviceStore(self.path)
        result = self.proposal(quantity=800)
        self.assertIn('已减400股', result.body)
        self.assertIn('不重复', result.body)
        self.assertEqual(result.plan['filled_quantity'], 400)
        self.assertNotIn('最多减400股', result.body)

    def test_partial_quantity_caps_remaining_and_recalculates_estimate(self):
        self.submit()
        self.store.reconcile_position('sh600875', '2026-11-16', 1200, 1000)
        result = self.proposal(quantity=1000, advice={
            'side': 'sell', 'kind': 'risk_reduce', 'quantity': 300, 'confirmed': True,
        })
        self.assertIn('已减200股', result.body)
        self.assertIn('本次最多减200股', result.body)
        self.assertIn('1,901.00元', result.body)
        self.assertEqual(result.plan['target_quantity'], 400)

    def test_cost_only_or_unchanged_quantity_remains_unknown(self):
        self.submit()
        self.store.reconcile_position('sh600875', '2026-11-16', 1200, 1200)
        result = self.proposal(advice=None)
        self.assertIn('执行未确认', result.body)
        self.assertEqual(result.plan['filled_quantity'], 0)

    def test_opposite_advice_requires_review_not_a_buy_instruction(self):
        self.submit()
        result = self.proposal(advice={
            'side': 'buy', 'kind': 'buy_small', 'quantity': 100, 'confirmed': True,
        }, title='东方电气 买入', body='可买入100股')
        self.assertIn('方向冲突', result.body)
        self.assertNotIn('可买入100股', result.body)
        self.assertEqual(result.plan['side'], 'sell')

    def test_reported_buy_during_sell_plan_requires_review(self):
        self.submit()
        self.store.reconcile_position('sh600875', '2026-11-16', 1200, 1300)
        result = self.proposal(quantity=1300)
        self.assertIn('持仓增加100股', result.body)
        self.assertIn('复核', result.body)
        self.assertEqual(result.plan['filled_quantity'], 0)

    def test_buy_plan_tracks_user_reported_increase(self):
        self.submit(advice={'side': 'buy', 'kind': 'buy_small', 'quantity': 200, 'confirmed': True},
                    title='东方电气 小仓买入', body='可小仓买入200股')
        self.store.reconcile_position('sh600875', '2026-11-16', 1200, 1400)
        result = self.proposal(quantity=1400, advice=None)
        self.assertIn('已增200股', result.body)
        self.assertNotIn('减400', result.body)

    def test_old_day_adjustment_and_new_day_do_not_reuse_plan(self):
        self.submit()
        self.store.reconcile_position('sh600875', '2026-11-13', 1200, 800)
        current = self.proposal(advice=None)
        self.assertIn('执行未确认', current.body)
        self.assertIsNone(self.proposal(trade_date='2026-11-17', advice=None))

    def test_explicit_risk_escalation_explains_additional_quantity(self):
        self.submit()
        self.store.reconcile_position('sh600875', '2026-11-16', 1200, 800)
        result = self.proposal(quantity=800, advice={
            'side': 'sell', 'kind': 'risk_exit', 'quantity': 800, 'confirmed': True,
        })
        self.assertIn('风险升级', result.body)
        self.assertIn('已减400股', result.body)
        self.assertIn('本次最多减800股', result.body)
        self.assertEqual(result.plan['target_quantity'], 1200)


if __name__ == '__main__':
    unittest.main()
