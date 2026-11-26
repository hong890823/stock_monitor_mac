from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase
from unittest.mock import Mock, patch

import pandas as pd

from observation_pool import ObservationPool
from stock_menubar import StockMenuBar
from tests.test_first_board_reclaim import candidate, live_quote
from tests.test_observation_pool import _bars


class SelectionTimingIntegrationTests(TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = datetime(2026, 11, 19, 10)
        self.app = StockMenuBar.__new__(StockMenuBar)
        self.app.log = Mock()
        self.app.observation_pool = ObservationPool(Path(self.temp.name) / 'pool.json')
        record = ObservationPool._new_record(dict(code='sh600001', name='样本', source='limit'), '2026-11-18')
        record.update(candidate())
        self.app.observation_pool.records[record['code']] = record
        self.app._observation_refresh_lock = threading.Lock()
        self.app._init_selection_timing()
        self.app._notify = Mock(return_value=True)
        self.app._entry_review_call = Mock()
        self.app.get_stock_analysis_history = Mock(return_value=pd.DataFrame(_bars('2026-11-18')))

    def round(self, minute, **changes):
        now = self.now + timedelta(minutes=minute)
        def quote(code):
            if code == 'sh000001':
                return live_quote(now, prev_close=11.28)
            return live_quote(now, **changes)
        self.app.get_stock_data = Mock(side_effect=quote)
        self.app._check_first_board_reclaim_alerts(now)

    def test_observation_only_delivery_and_persisted_receipt(self):
        before = deepcopy(self.app.observation_pool.records['sh600001'])
        for minute in range(7):
            self.round(minute)
        self.app._notify.assert_called_once()
        self.app._entry_review_call.assert_not_called()
        after = deepcopy(self.app.observation_pool.records['sh600001'])
        receipt = after.pop('last_first_board_alert')
        self.assertEqual(after, before)
        self.assertEqual(receipt['delivery_status'], 'sent')
        metadata = self.app._notify.call_args.kwargs['history']
        self.assertEqual(metadata['kind'], 'FIRST_BOARD_RECLAIM_OBSERVATION')
        self.assertNotIn('advice', metadata)
        self.app.observation_pool = ObservationPool(self.app.observation_pool.state_path)
        self.app._init_selection_timing()
        for minute in range(7, 14):
            self.round(minute)
        self.app._notify.assert_called_once()

    def test_disabled_and_shared_budget_stop_both_kinds(self):
        pool = self.app.observation_pool
        pool.config['candidate_alerts_enabled'] = False
        for minute in range(7):
            self.round(minute)
        self.app._notify.assert_not_called()
        self.assertFalse(pool.candidate_alerts_allowed(self.now))
        pool.config.update(candidate_alerts_enabled=True, candidate_alerts_per_minute=1)
        pool.records['sh600001']['last_entry_alert'] = dict(
            date='2026-11-19', at=self.now.isoformat(), delivery_status='sent')
        self.assertFalse(pool.candidate_alerts_allowed(self.now + timedelta(seconds=30)))
        self.assertTrue(pool.candidate_alerts_allowed(self.now + timedelta(seconds=60)))
        pool.records['sh600001']['last_first_board_alert'] = dict(
            date='2026-11-19', at=(self.now + timedelta(seconds=60)).isoformat(), delivery_status='sent')
        self.assertFalse(pool.candidate_alerts_allowed(self.now + timedelta(seconds=90)))
        pool._save(pool.records)
        loaded = ObservationPool(pool.state_path)
        self.assertEqual(loaded.config['candidate_alerts_per_minute'], 1)
        self.assertFalse(loaded.candidate_alerts_allowed(self.now + timedelta(seconds=90)))

    def test_budget_blocks_regular_buy_before_popup_and_review(self):
        self.app.observation_pool.config['candidate_alerts_per_minute'] = 0
        self.app._deliver_observation_entry_popup = Mock()
        self.app._check_observation_entry_alerts(self.now)
        self.app._deliver_observation_entry_popup.assert_not_called()
        self.app._entry_review_call.assert_not_called()
        self.app._notify.assert_not_called()

    def test_clock_is_rechecked_after_waiting_for_pool_lock(self):
        self.now = self.now.replace(hour=11, minute=24)
        for minute in range(5):
            self.round(minute)
        clock_time = [self.now + timedelta(minutes=5)]
        quote_time = clock_time[0]
        self.app.get_stock_data = Mock(side_effect=lambda code: live_quote(
            quote_time, prev_close=11.28 if code == 'sh000001' else 10))

        class DelayedLock:
            def __init__(self):
                self.entries = 0

            def __enter__(self):
                self.entries += 1
                if self.entries == 2:
                    clock_time[0] += timedelta(minutes=3)

            def __exit__(self, *args):
                return False

        self.app._observation_refresh_lock = DelayedLock()
        with patch('selection_timing_service.datetime') as clock:
            clock.now.side_effect = lambda: clock_time[0]
            self.app._check_first_board_reclaim_alerts()
        self.app._notify.assert_not_called()

    def test_stale_index_history_cannot_turn_day_four_into_day_three(self):
        self.app.observation_pool.records['sh600001']['first_board_date'] = '2026-11-13'
        self.app.get_stock_analysis_history.return_value = pd.DataFrame(_bars('2026-11-17'))
        for minute in range(7):
            self.round(minute)
        self.app._notify.assert_not_called()

    def test_receipt_write_failure_is_retried_without_resending(self):
        pool = self.app.observation_pool
        pool._save(pool.records)
        for minute in range(5):
            self.round(minute)
        with patch.object(pool, '_save', side_effect=OSError('disk unavailable')):
            self.round(5)
        self.app._notify.assert_called_once()
        with patch.object(pool, '_save', wraps=pool._save) as save:
            self.round(6)
            save.assert_called_once()
        self.app._notify.assert_called_once()
        loaded = ObservationPool(pool.state_path)
        self.assertEqual(loaded.records['sh600001']['last_first_board_alert']['delivery_status'], 'sent')

    def test_scheduler_retries_failed_limit_scan_only_when_next_slot_is_due(self):
        self.app.get_limit_stocks = Mock(side_effect=RuntimeError('offline'))
        def immediate_thread(*, target, args=(), **kwargs):
            return Mock(start=lambda: target(*args))
        with patch('selection_timing_service.threading.Thread', side_effect=immediate_thread):
            self.app._maybe_refresh_limit_pool(self.now)
            self.app._maybe_refresh_limit_pool(self.now + timedelta(seconds=15))
            self.app._maybe_refresh_limit_pool(self.now + timedelta(minutes=5))
        self.assertEqual(self.app.get_limit_stocks.call_count, 2)
        self.assertFalse(self.app._limit_pool_lock.locked())

    def test_budget_exhaustion_and_failed_delivery_are_retryable(self):
        pool = self.app.observation_pool
        pool.config['candidate_alerts_per_minute'] = 1
        for minute in range(5):
            self.round(minute)
        pool.records['sh600001']['last_entry_alert'] = dict(
            at=(self.now + timedelta(minutes=5)).isoformat(), delivery_status='sent')
        self.round(5)
        self.app._notify.assert_not_called()
        self.app._notify.return_value = False
        self.round(6)
        self.assertNotIn('last_first_board_alert', pool.records['sh600001'])
        self.app._notify.return_value = True
        self.round(7)
        self.assertEqual(self.app._notify.call_count, 2)
        self.assertIn('last_first_board_alert', pool.records['sh600001'])

    def test_expired_quote_and_eliminated_candidate_do_not_notify(self):
        for minute in range(5):
            self.round(minute)
        self.round(5, date='2026-11-18')
        self.app.observation_pool.records['sh600001']['state'] = 'ELIMINATED'
        for minute in range(6, 13):
            self.round(minute)
        self.app._notify.assert_not_called()

    def test_observation_notification_does_not_create_holding_plan(self):
        self.app.portfolio = {'positions': [dict(code='sh600001', name='样本', quantity=100)]}
        self.app._daily_advice_store = Mock()
        self.app._deliver_notification = Mock(return_value=True)
        self.app._record_alert_history = Mock()
        sent = StockMenuBar._notify(
            self.app, '样本｜首板分歧转强观察', body='不等同买入确认', at=self.now,
            history=dict(kind='FIRST_BOARD_RECLAIM_OBSERVATION', code='sh600001'))
        # 首板观察按投递分类只留痕：不推送、不进当日建议库
        self.assertEqual(sent, 'record_only')
        self.app._deliver_notification.assert_not_called()
        self.app._record_alert_history.assert_called_once()
        self.assertEqual(
            'record_only',
            self.app._record_alert_history.call_args.kwargs.get('delivery_status'))
        self.assertEqual(self.app._daily_advice_store.mock_calls, [])

    def test_independent_five_minute_schedule_even_if_sector_hidden(self):
        self.app.show_sector = False
        self.app.concept_update_count = 0
        self.app.get_limit_stocks = Mock()
        def immediate_thread(*, target, args=(), **kwargs):
            return Mock(start=lambda: target(*args))
        with patch('selection_timing_service.threading.Thread', side_effect=immediate_thread):
            for minutes in (0, 1, 4, 5, 6, 10):
                self.app._maybe_refresh_limit_pool(self.now + timedelta(minutes=minutes))
            self.app._maybe_refresh_limit_pool(self.now.replace(hour=12))
        self.assertEqual(self.app.get_limit_stocks.call_count, 3)
        self.assertEqual(self.app.concept_update_count, 0)

    def test_stale_limit_cache_not_reintroduced_as_today_hit(self):
        self.app._limit_stocks = dict(up=[dict(code='sh600001', name='样本', price=10, limit_streak=1)],
                                     down=[], quote_date='2026-11-18')
        self.app._limit_stocks_at = self.now - timedelta(days=1)
        self.assertEqual(self.app._limit_observation_hits(self.now), [])

    def test_first_board_anchor_is_pool_date_not_review_date(self):
        hits = StockMenuBar._observation_hits([], [], [], [], [dict(
            code='sh600001', name='样本', price=10, limit_streak=1, quote_date='2026-11-19')])
        pool = ObservationPool()
        pool.review(hits, self.now, histories={'sh600001': _bars('2026-11-18')},
                    benchmark=_bars('2026-11-18'))
        self.assertEqual(pool.records['sh600001']['first_board_date'], '2026-11-19')

    def test_limit_failure_retains_timestamp_and_throttles_fallback(self):
        self.app._limit_stocks = {'up': [], 'down': []}
        self.app._limit_stocks_at = self.now - timedelta(days=1)
        self.app._sina_batch_quote = Mock(return_value=[])
        self.app._SINA_CODE_RANGES = [('sh', 600000, 600001)]
        with patch('stock_menubar.fetch_pools', side_effect=RuntimeError('rate limited')):
            self.app.get_limit_stocks(self.now)
            self.app.get_limit_stocks(self.now + timedelta(minutes=5))
        self.app._sina_batch_quote.assert_called_once()
        self.assertEqual(self.app._limit_stocks_at, self.now - timedelta(days=1))
