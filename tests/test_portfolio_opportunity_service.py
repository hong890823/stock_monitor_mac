from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest
import pandas as pd

from portfolio_addition import AdditionRecommendation, HoldingAssessmentInput
from daily_advice import DailyAdviceStore
from portfolio_focus import portfolio_opportunity_fingerprint
from portfolio_opportunity_service import PortfolioOpportunityMixin
from tests.test_holding_permission_context import technical_context


class FakeApp(PortfolioOpportunityMixin):
    def __init__(self, directory, now):
        self.log_dir = directory
        self.portfolio = {'positions': [{'code': 'sh600001', 'name': '甲', 'quantity': 1000, 'cost': 12}],
                          'total_capital': 100000, 'available_capital': 10000, 'max_position_pct': 20}
        self.stock_data = {}
        self._opportunity_feature_enabled = True
        self._notify = Mock(return_value=True)
        self._daily_advice_store = DailyAdviceStore(Path(directory) / 'advice.json')
        self.get_stock_analysis_history = Mock(return_value=[])
        self._holding_policy_check = Mock(return_value=True)
        self._with_live_holding_permissions = Mock(side_effect=lambda code, technical, quote, portfolio, now: technical)
        self.log = Mock()
        self._refresh_etf_support = Mock()
        self._last_portfolio_results = [dict(code='sh600001', name='甲', quantity=1000,
            price=10.05, support=10, ma20=9.9, trade_date=now.date().isoformat(),
            data_as_of=now.date().isoformat(), fundamental_level='OK')]
        self.rec = AdditionRecommendation('sh600001', '甲', True, 85, 85, 85, 80, 80, 80,
            300, 3015, 9.5, 10, 13, (), (), diagnostics_available=True)
        self.input = HoldingAssessmentInput('sh600001', '甲', 1000, 12, 10.05,
            100000, 10000, 20, [], {}, None)
        self._last_addition_assessment = dict(evaluations=(self.rec,), inputs={'sh600001': self.input},
            paused=False, generated_at=now.isoformat(), fingerprint=portfolio_opportunity_fingerprint(self.portfolio))
        self.get_stock_data = Mock(return_value=dict(price=10.05, prev_close=10,
            date=now.date().isoformat(), time=now.strftime('%H:%M:%S')))
        self._intraday_bar_fetcher = Mock(return_value=[])


class OpportunityServiceTests(unittest.TestCase):
    def test_monitor_state_is_explicitly_timestamped_and_old_confirmation_is_hidden(self):
        self.app._holding_opportunity_lines = ['某股盘中价格与企稳证据已确认']
        self.app._holding_opportunity_at = (self.now - timedelta(minutes=4)).isoformat()
        text = '\n'.join(self.app._opportunity_display_lines(self.now))
        self.assertNotIn('某股盘中价格与企稳证据已确认', text)
        self.assertIn('盘中确认状态已过期', text)

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.now = datetime(2026, 11, 16, 10, 33)
        self.app = FakeApp(self.directory.name, self.now)

    def test_changed_portfolio_invalidates_snapshot_before_fetching_or_notifying(self):
        self.app.portfolio['positions'][0]['quantity'] = 1100
        self.app._check_holding_opportunities(at=self.now)
        self.app._notify.assert_not_called()
        self.app.get_stock_data.assert_not_called()
        self.assertIn('持仓或资金', '\n'.join(self.app._holding_opportunity_lines))

    def test_corrupt_holding_state_does_not_disable_etf_observation(self):
        path = Path(self.directory.name) / 'holding_opportunity_state.json'
        path.write_text('{bad')
        self.app._check_etf_support(at=self.now)
        self.app._check_holding_opportunities(at=self.now)
        self.app._refresh_etf_support.assert_called_once()
        self.app._notify.assert_not_called()
        self.assertEqual(path.read_text(), '{bad')

    @patch('portfolio_opportunity_service.threading.Thread')
    def test_slow_holding_cycle_does_not_block_etf_schedule(self, thread):
        self.app._ensure_opportunity_runtime()
        self.app._opportunity_lock.acquire()
        try:
            self.app._maybe_check_holding_opportunities(self.now)
        finally:
            self.app._opportunity_lock.release()
        self.assertEqual(thread.call_count, 1)
        self.assertEqual(thread.call_args.kwargs['target'], self.app._check_etf_support)

    def test_etf_receipt_is_acknowledged_only_after_delivery(self):
        alert = {'message': '仅承接观察，资金身份未确认'}
        self.app._etf_support_monitor = Mock()
        self.app._etf_support_monitor.observe.return_value = {'lines': [], 'alerts': [alert]}
        self.app._notify.return_value = False
        PortfolioOpportunityMixin._refresh_etf_support(self.app, self.now, realtime=False)
        self.app._etf_support_monitor.acknowledge.assert_not_called()
        self.app._notify.return_value = True
        PortfolioOpportunityMixin._refresh_etf_support(self.app, self.now, realtime=False)
        self.app._etf_support_monitor.acknowledge.assert_called_once_with(alert)
        self.assertEqual(self.app._notify.call_args.kwargs['body'], alert['message'])

    def test_realized_display_does_not_present_legacy_estimates_as_audited_profit(self):
        self.app._trade_ledger = Mock()
        self.app._trade_ledger.transaction_log_entries.return_value = [
            SimpleNamespace(kind='卖出', realized_pnl=123, pnl_status='完整'),
            SimpleNamespace(kind='卖出', realized_pnl=999, pnl_status='参考估算'),
        ]
        text = '\n'.join(self.app._opportunity_display_lines(self.now))
        self.assertIn('+123.00', text)
        self.assertNotIn('+1,122.00', text)
        self.assertIn('滚动已实现收益不可核实', text)

    def test_stale_assessment_is_not_a_buy_permission(self):
        self.app._check_holding_opportunities(at=self.now + timedelta(minutes=40))
        self.app._notify.assert_not_called()
        self.assertIn('过期', '\n'.join(self.app._holding_opportunity_lines))

    @patch('portfolio_opportunity_service.analyze_history', return_value={'support': 10, 'resistance': 12})
    @patch('portfolio_opportunity_service.assess_holding')
    @patch('portfolio_opportunity_service.fetch_stock_flow_snapshot')
    def test_concurrent_risk_refresh_prevents_delivery(self, flow, assess, analyze):
        assess.return_value = self.app.rec
        self.app._ensure_opportunity_runtime()
        self.app._holding_entry_tracker.evaluate = Mock(return_value=dict(confirmed=True,
            window=dict(ready=True, lower=9.95, upper=10.15, stop=9.5, shares=300),
            reason='确认', confirmed_at='2026-11-16 10:30:00'))
        quote = self.app.get_stock_data.return_value
        def fetch(code):
            if self.app.get_stock_data.call_count == 3:
                self.app._last_addition_assessment = dict(self.app._last_addition_assessment, paused=True)
            return quote
        self.app.get_stock_data.side_effect = fetch
        self.app._check_holding_opportunities(at=self.now)
        self.app._notify.assert_not_called()

    def test_other_kind_of_pending_buy_plan_blocks_new_holding_add(self):
        store = self.app._daily_advice_store
        proposal = store.prepare(code='sh600002', name='乙', trade_date='2026-11-16', title='买入', body='',
            quantity=100, cost=10, price=10, advice={'side': 'buy', 'kind': 'buy_small', 'quantity': 1000, 'confirmed': True})
        store.commit(proposal)
        self.app._check_holding_opportunities(at=self.now)
        self.app._notify.assert_not_called()
        self.assertIn('已有计划', '\n'.join(self.app._holding_opportunity_lines))

    def test_fresh_live_breakdown_pauses_previously_safe_portfolio(self):
        self.app.get_stock_data.return_value['price'] = 9
        self.app._check_holding_opportunities(at=self.now)
        self.app._notify.assert_not_called()
        self.assertIn('组合', '\n'.join(self.app._holding_opportunity_lines))

    def test_permission_adapter_receives_real_completed_bars_and_fresh_environment(self):
        technical = technical_context()
        technical.update(support=10, resistance=12, ma20=10)
        self.app.get_stock_analysis_history.return_value = pd.DataFrame({
            'date': pd.bdate_range('2026-10-01', '2026-11-13'), 'close': 10,
        })
        self.app.get_sector_data = Mock(return_value={'_all': [{'name': '行业甲', 'change': 1}]})
        self.app._sectors_of_holding = Mock(return_value=['行业甲'])
        def bars(code, scale, count, now):
            return [dict(timestamp=f'2026-11-16 {stamp}', open=10.1, close=10.11,
                         low=10.09, high=10.12, volume=1000)
                    for stamp in (('10:15:00', '10:30:00') if scale == 15 else ('10:00:00', '10:30:00'))]
        self.app._intraday_bar_fetcher.side_effect = bars
        enriched = PortfolioOpportunityMixin._with_live_holding_permissions(
            self.app, 'sh600001', technical, self.app.get_stock_data.return_value,
            self.app.portfolio, self.now)
        self.assertTrue(enriched['trade_permissions']['allow_add'])
        self.app.get_stock_data.return_value['time'] = '09:00:00'
        refused = PortfolioOpportunityMixin._with_live_holding_permissions(
            self.app, 'sh600001', technical, self.app.get_stock_data.return_value,
            self.app.portfolio, self.now)
        self.assertFalse(refused['trade_permissions']['allow_add'])

    @patch('portfolio_opportunity_service.analyze_history')
    @patch('portfolio_opportunity_service.assess_holding')
    @patch('portfolio_opportunity_service.fetch_stock_flow_snapshot')
    def test_confirmed_opportunity_uses_same_day_gateway_and_price_context(self, flow, assess, analyze):
        assess.return_value = self.app.rec
        analyze.return_value = {'support': 10, 'resistance': 12}
        self.app._ensure_opportunity_runtime()
        self.app._holding_entry_tracker.evaluate = Mock(return_value=dict(confirmed=True,
            window=dict(ready=True, lower=9.95, upper=10.15, stop=9.5, shares=300),
            reason='确认', confirmed_at='2026-11-16 10:30:00'))
        self.app._check_holding_opportunities(at=self.now)
        self.app._notify.assert_called_once()
        kwargs = self.app._notify.call_args.kwargs
        advice = kwargs['history']['advice']
        self.assertEqual(advice['kind'], 'holding_add')
        self.assertEqual(advice['quantity'], 300)
        self.assertIn('buy_context', advice)
        self.assertEqual(kwargs['history']['quote_date'], '2026-11-16')

    def test_non_focus_normal_trades_blocked_but_risk_actions_remain(self):
        self.assertFalse(self.app._opportunity_advice_allowed('sh600002', {'confirmed': True, 'side': 'buy'}, self.now))
        self.assertTrue(self.app._opportunity_advice_allowed('sh600002', {'confirmed': True, 'side': 'sell', 'kind': 'risk_exit'}, self.now))

    @patch('portfolio_opportunity_service.analyze_history', return_value={'support': 10, 'resistance': 12})
    @patch('portfolio_opportunity_service.assess_holding')
    @patch('portfolio_opportunity_service.fetch_stock_flow_snapshot')
    def test_existing_trade_gate_cannot_be_bypassed(self, flow, assess, analyze):
        assess.return_value = self.app.rec
        self.app._ensure_opportunity_runtime()
        self.app._holding_entry_tracker.evaluate = Mock(return_value=dict(confirmed=True,
            window=dict(ready=True, lower=9.95, upper=10.15, stop=9.5, shares=300),
            reason='确认', confirmed_at='2026-11-16 10:30:00'))
        self.app._holding_policy_check.return_value = False
        self.app._check_holding_opportunities(at=self.now)
        self.app._notify.assert_not_called()
        self.app._holding_policy_check.assert_called_once()


if __name__ == '__main__':
    unittest.main()
