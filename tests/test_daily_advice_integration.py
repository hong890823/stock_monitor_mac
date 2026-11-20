import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from daily_advice import DailyAdviceStore
from portfolio_focus import portfolio_opportunity_fingerprint
from intraday_tactics import IntradaySignal, IntradaySignalType
from stock_menubar import StockMenuBar
from trade_ledger import TradeLedger


class DailyAdviceIntegrationTests(unittest.TestCase):
    def configure_holding_opportunity(self):
        self.app._opportunity_feature_enabled = True
        self.app.portfolio.update(total_capital=100000, available_capital=20000, max_position_pct=50)
        fingerprint = portfolio_opportunity_fingerprint(self.app.portfolio)
        self.app._last_addition_assessment = {'generated_at': self.now.isoformat(), 'fingerprint': fingerprint}
        self.app._holding_focus_plan = {'paused': False, 'focus_codes': ['sh600875']}
        self.app.stock_data['sh600875'].update(time='14:15:16', prev_close=21)
        return {'code': 'sh600875', 'price': 21.09, 'quote_date': '2026-11-16', 'advice': {
            'side': 'buy', 'kind': 'holding_add', 'quantity': 400, 'confirmed': True,
            'confirmed_at': '2026-11-16 14:15:00', 'buy_context': {
                'fingerprint': fingerprint, 'quoted_at': '2026-11-16 14:15:16',
                'assessment_at': self.now.isoformat(),
                'window': {'lower': 20, 'upper': 21.2, 'stop': 19},
                'portfolio': {'total_capital': 100000, 'available_capital': 20000, 'max_position_pct': 50},
            },
        }}

    def test_enabled_holding_add_retains_price_details_through_real_gateway(self):
        history = self.configure_holding_opportunity()
        self.assertTrue(self.notify(title='东方电气｜重点补仓', history=history))
        self.assertIn('最高接受价21.20', self.body())
        self.assertIn('补后参考均价', self.body())
        self.assertFalse(self.notify(title='东方电气｜重点补仓', history=history))
        self.assertEqual(self.app._notify_via_usernotifications.call_count, 1)

    def test_holding_add_rechecks_actual_clock_after_waiting_for_plan_lock(self):
        history = self.configure_holding_opportunity()
        with patch('stock_menubar.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 16, 14, 18, 16)
            self.assertFalse(self.notify(history=history))
        self.app._notify_via_usernotifications.assert_not_called()

    def test_pending_holding_add_blocks_watchlist_buy_through_gateway(self):
        history = self.configure_holding_opportunity()
        self.assertTrue(self.notify(history=history))
        self.app.portfolio['positions'].append(dict(code='sh600002', name='观察股', quantity=0, cost=10))
        self.app.stock_data['sh600002'] = {'price': 10, 'date': '2026-11-16'}
        self.assertTrue(self.notify(history={
            'code': 'sh600002', 'price': 10, 'quote_date': '2026-11-16',
            'advice': {'side': 'buy', 'kind': 'buy_small', 'quantity': 2000, 'confirmed': True},
        }))
        self.assertIn('暂停本次操作指令', self.body())
        self.assertEqual(len(self.app._daily_advice_store.plans_for_date('2026-11-16')), 1)

    def test_holding_add_rechecks_market_open_at_delivery(self):
        history = self.configure_holding_opportunity()
        self.app._is_market_open.return_value = False
        self.assertFalse(self.notify(history=history))
        self.app._notify_via_usernotifications.assert_not_called()

    def test_enabled_gateway_rejects_stale_holdings_and_other_buy_paths(self):
        history = self.configure_holding_opportunity()
        self.app.portfolio['positions'][0]['quantity'] = 1300
        self.assertFalse(self.notify(history=history))
        self.app._notify_via_usernotifications.assert_not_called()
        history = self.configure_holding_opportunity()
        history['advice']['kind'] = 'buy_small'
        self.assertFalse(self.notify(history=history))
        self.app._notify_via_usernotifications.assert_not_called()

    def test_enabled_gateway_keeps_risk_alerts_for_nonfocus_stock(self):
        self.configure_holding_opportunity()
        self.app._holding_focus_plan['focus_codes'] = []
        self.assertTrue(self.notify())
        self.assertIn('最多减400股', self.body())

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = object.__new__(StockMenuBar)
        self.app._daily_advice_store = DailyAdviceStore(Path(self.directory.name) / 'advice.json')
        self.app.portfolio = {'positions': [dict(code='sh600875', name='东方电气', quantity=1200, cost=30.595)]}
        self.app.stock_data = {'sh600875': {'date': '2026-11-16', 'price': 21.09}}
        self.app._is_market_open = Mock(return_value=True)
        self.app._request_dock_attention = Mock()
        self.app._notify_via_usernotifications = Mock(return_value=(True, 'test'))
        self.app._record_alert_history = Mock()
        self.app.log = Mock()
        self.app._trade_ledger = TradeLedger()
        self.app._trade_ledger.sync_legacy_positions(self.app.portfolio['positions'])
        self.app._save_portfolio = Mock(return_value=True)
        self.app._refresh_portfolio_update_menu = Mock()
        self.app._maybe_refresh_portfolio_analysis = Mock()
        self.now = datetime(2026, 11, 16, 14, 15, 16)
        clock_patch = patch('stock_menubar.datetime', wraps=datetime)
        self.clock = clock_patch.start()
        self.clock.now.return_value = self.now
        self.addCleanup(clock_patch.stop)

    def notify(self, **changes):
        values = dict(
            title='东方电气 分批减仓', subtitle='现价 21.09',
            body='连续15分钟风险已确认，首批最多减400股。', at=self.now,
            history={'code': 'sh600875', 'name': '东方电气', 'price': 21.09,
                     'quote_date': '2026-11-16', 'advice': {
                         'side': 'sell', 'kind': 'risk_reduce', 'quantity': 400, 'confirmed': True,
                     }},
        )
        values.update(changes)
        return self.app._notify(**values)

    def body(self):
        return self.app._notify_via_usernotifications.call_args.args[2]

    def test_shared_gateway_adds_estimate_and_suppresses_duplicate(self):
        self.assertTrue(self.notify())
        self.assertIn('预计实现亏损3,802.00元', self.body())
        self.assertFalse(self.notify())
        self.assertEqual(self.app._notify_via_usernotifications.call_count, 1)
        history = self.app._record_alert_history.call_args.args[-1]
        self.assertEqual(history['advice_plan']['target_quantity'], 400)

    def test_observation_from_other_source_cannot_say_now_do_not_sell(self):
        self.notify()
        self.notify(title='东方电气 持有观察', body='现在不卖。', history=None)
        self.assertNotIn('现在不卖', self.body())
        self.assertIn('执行未确认', self.body())
        self.assertIn('不构成买回建议', self.body())

    def test_position_edit_marks_partial_execution(self):
        self.notify()
        self.app._apply_portfolio_quantity_change('sh600875', 1000, 30.595, '2026-11-16', 'manual_edit')
        self.notify()
        self.assertIn('已减200股', self.body())
        self.assertIn('本次最多减200股', self.body())
        self.assertIn('1,901.00元', self.body())

    def test_full_execution_does_not_sell_same_quantity_again(self):
        self.notify()
        self.app._apply_portfolio_quantity_change('sh600875', 800, 30.595, '2026-11-16', 'manual_edit')
        self.notify()
        self.assertIn('已减400股', self.body())
        self.assertNotIn('最多减400股', self.body())

    def test_failed_position_save_does_not_confirm_execution(self):
        self.notify()
        self.app._save_portfolio.return_value = False
        with self.assertRaisesRegex(ValueError, '保存失败'):
            self.app._apply_portfolio_quantity_change('sh600875', 800, 30.595, '2026-11-16', 'manual_edit')
        self.notify(title='东方电气 持有观察', body='现在不卖。', history=None)
        self.assertIn('执行未确认', self.body())
        self.assertNotIn('已减400股', self.body())

    def test_failed_delivery_does_not_commit_advice(self):
        with patch.object(self.app, '_deliver_notification', return_value=False):
            self.assertFalse(self.notify())
        self.assertEqual(self.app._daily_advice_store._load(), {})

    def test_zero_position_does_not_fall_back_to_raw_sell_instruction(self):
        self.app.portfolio['positions'][0]['quantity'] = 0
        self.assertFalse(self.notify())
        self.app._notify_via_usernotifications.assert_not_called()

    def test_removed_position_does_not_receive_inflight_trade_instruction(self):
        self.app.portfolio['positions'] = []
        self.assertFalse(self.notify())
        self.app._notify_via_usernotifications.assert_not_called()

    def test_reservation_failure_never_sends_action(self):
        with patch.object(self.app._daily_advice_store, 'reserve', side_effect=OSError('disk full')):
            self.notify()
        self.assertNotIn('最多减400股', self.body())
        self.assertIn('记录不可用', self.body())

    def test_stale_quote_cannot_create_executable_plan(self):
        self.notify(at=datetime(2026, 11, 17, 10, 0))
        self.assertNotIn('最多减400股', self.body())
        self.assertFalse(self.app._daily_advice_store.path.exists())

    def test_invalid_quote_suppresses_original_action_copy(self):
        self.notify(history={'code': 'sh600875', 'quote_date': '2026-11-16', 'price': float('nan'),
                             'advice': {'side': 'sell', 'kind': 'risk_reduce', 'quantity': 400, 'confirmed': True}})
        self.assertNotIn('最多减400股', self.body())
        self.assertFalse(self.app._daily_advice_store.path.exists())

    def test_unmonitor_does_not_report_a_sale(self):
        self.notify()
        saved_position = dict(self.app.portfolio['positions'][0])
        dialogs = [SimpleNamespace(run=lambda: SimpleNamespace(clicked=True, text='东方电气')),
                   SimpleNamespace(run=lambda: SimpleNamespace(clicked=True, text='确认'))]
        self.app._window = Mock(side_effect=dialogs)
        self.app._resolve_portfolio_stock = Mock(return_value=('sh600875', '东方电气'))
        self.app._alert = Mock()
        self.app.show_portfolio_unmonitor(None)
        self.assertEqual(self.app._trade_ledger.position_summary('sh600875', '2026-11-16')['quantity'], 1200)
        self.app.portfolio['positions'] = [saved_position]
        self.notify(title='东方电气 持有观察', body='现在不卖。', history=None)
        self.assertIn('执行未确认', self.body())

    def test_unrelated_market_notification_is_unchanged(self):
        self.notify()
        self.notify(title='上证指数 风险', body='指数下跌1%。', history=None)
        self.assertEqual(self.body(), '指数下跌1%。')

    def test_cost_only_update_does_not_claim_execution(self):
        self.notify()
        self.app._apply_portfolio_quantity_change('sh600875', 1200, 30.1, '2026-11-16', 'manual_edit')
        self.notify(title='东方电气 持有观察', body='现在不卖。', history=None)
        self.assertIn('执行未确认', self.body())

    def test_trade_ledger_sync_updates_plan(self):
        self.notify()
        self.app._trade_ledger.record_trade('sell', 'sh600875', '东方电气', '2026-11-16', 400, 21.10)
        self.app._sync_portfolio_from_trade_ledger()
        self.notify()
        self.assertIn('已减400股', self.body())

    def test_batch_edit_updates_plan_after_save(self):
        self.notify()
        self.app._window = Mock(return_value=SimpleNamespace(run=lambda: SimpleNamespace(
            clicked=True, text='东方电气,800,30.595,2026-11-16')))
        self.app._resolve_portfolio_stock = Mock(return_value=('sh600875', '东方电气'))
        self.app._alert = Mock()
        self.app.show_portfolio_update(None)
        self.notify()
        self.assertIn('已减400股', self.body())

    def test_failed_batch_edit_does_not_confirm_execution(self):
        self.notify()
        self.app._window = Mock(return_value=SimpleNamespace(run=lambda: SimpleNamespace(
            clicked=True, text='东方电气,800,30.595,2026-11-16')))
        self.app._resolve_portfolio_stock = Mock(return_value=('sh600875', '东方电气'))
        self.app._alert = Mock()
        self.app._save_portfolio.return_value = False
        self.app.show_portfolio_update(None)
        self.notify(title='东方电气 持有观察', body='现在不卖。', history=None)
        self.assertIn('执行未确认', self.body())

    def test_hold_observation_does_not_reopen_duplicate_notifications(self):
        self.notify()
        self.notify(title='东方电气 持有观察', body='现在不卖。', history=None)
        self.assertFalse(self.notify())

    def test_plan_save_failure_blocks_further_action_directives(self):
        with patch.object(self.app._daily_advice_store, 'commit', side_effect=OSError('disk full')):
            self.notify()
        self.notify()
        self.assertIn('记录不可用', self.body())
        self.assertNotIn('最多减400股', self.body())
        self.app._daily_advice_state_failed = False
        self.app._daily_advice_store = DailyAdviceStore(self.app._daily_advice_store.path)
        self.notify()
        self.assertIn('送达状态未确认', self.body())
        self.assertNotIn('最多减400股', self.body())

    def test_policy_produces_structured_quantity_for_notification(self):
        self.app._intraday_tactics = Mock()
        bars = [dict(timestamp=f'2026-11-16 {stamp}', open=21.12, high=21.19,
                     low=21.09, close=close, volume=800000)
                for stamp, close in [('14:00:00', 21.11), ('14:15:00', 21.10)]]
        self.app._intraday_bar_fetcher = Mock(return_value=bars)
        result = self.app._apply_intraday_trade_policy(
            IntradaySignal(IntradaySignalType.BREAK_SUPPORT, '东方电气 破位', '破位'),
            'sh600875', '东方电气', 21.09, 21.22, 23.55,
            now=self.now, trade_date='2026-11-16', historical_context={'range_low': 21.22},
        )
        self.assertEqual(result.advice['quantity'], 400)
        self.assertEqual(result.advice['side'], 'sell')
        self.assertTrue(result.advice['confirmed'])


if __name__ == '__main__':
    unittest.main()
