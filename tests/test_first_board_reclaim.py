from copy import deepcopy
from datetime import datetime, timedelta
from unittest import TestCase

from first_board_reclaim import FirstBoardReclaimTracker, first_board_observation_day


def candidate(**changes):
    record = dict(code='sh600001', name='样本', strategy='LEADER',
                  status='observing', state='OBSERVING', limit_streak=1,
                  first_observed_date='2026-11-18', first_board_date='2026-11-18',
                  risk_price=9.5, can_enter=False)
    record.update(changes)
    return record


def live_quote(now, **changes):
    quote = dict(name='样本', price=10.01, open=10, high=10.2, low=9.94,
                 prev_close=10, volume=100, date=now.date().isoformat(),
                 time=now.strftime('%H:%M:%S'))
    quote.update(changes)
    return quote


class FirstBoardReclaimTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 11, 19, 10)
        self.record = candidate()
        self.tracker = FirstBoardReclaimTracker()

    def sample(self, minute, *, record=None, observation_day=1, **changes):
        now = self.now + timedelta(minutes=minute)
        return self.tracker.evaluate(record=record or self.record,
                                     quote=live_quote(now, **changes), now=now,
                                     observation_day=observation_day)

    def test_five_minutes_at_threshold_emits_observation_without_mutation(self):
        before = deepcopy(self.record)
        for minute in range(5):
            self.assertIsNone(self.sample(minute, low=9.95, price=10))
        alert = self.sample(5, low=9.95, price=10)
        self.assertEqual(alert['kind'], 'FIRST_BOARD_RECLAIM_OBSERVATION')
        self.assertIn('不等同买入确认', alert['body'])
        self.assertEqual(alert['evidence']['stable_seconds'], 300)
        self.assertEqual(alert['evidence']['quote_at'], '2026-11-19T10:05:00')
        self.assertEqual(self.record, before)
        self.tracker.acknowledge(alert)
        self.assertIsNone(self.sample(6))

    def test_new_low_restarts_clock(self):
        for minute in range(5):
            self.sample(minute)
        self.assertIsNone(self.sample(5, low=9.9))
        for minute in range(6, 10):
            self.assertIsNone(self.sample(minute, low=9.9))
        self.assertIsNotNone(self.sample(10, low=9.9))

    def test_gap_open_uses_open_as_reference_and_previous_close_as_amplitude(self):
        for minute in range(5):
            self.assertIsNone(self.sample(minute, open=10.5, price=10.5, low=10.44, high=10.7))
        self.assertIsNotNone(self.sample(5, open=10.5, price=10.5, low=10.44, high=10.7))
        self.tracker = FirstBoardReclaimTracker()
        for minute in range(7):
            self.assertIsNone(self.sample(minute, open=9.5, price=9.5, low=9.46))

    def test_gap_restart_and_repeated_snapshot_do_not_count_as_stability(self):
        self.sample(0)
        self.assertIsNone(self.sample(5))
        for minute in range(6, 10):
            self.assertIsNone(self.sample(minute))
        self.assertIsNotNone(self.sample(10))
        self.tracker = FirstBoardReclaimTracker()
        for minute in range(7):
            self.assertIsNone(self.sample(minute, time='10:00:00'))

    def test_invalid_candidate_or_price_never_emits(self):
        variants = [dict(observation_day=0), dict(observation_day=4),
                    dict(low=9.96), dict(price=9.99), dict(price=11, high=11),
                    dict(prev_close=None), dict(low=float('nan')),
                    dict(date='2026-11-18'), dict(record=candidate(limit_streak=2)),
                    dict(record=candidate(state='ELIMINATED')),
                    dict(record=candidate(strategy='PRE_BREAKOUT')),
                    dict(record=candidate(risk_price=10.1))]
        for kwargs in variants:
            with self.subTest(kwargs=kwargs):
                self.tracker = FirstBoardReclaimTracker()
                for minute in range(7):
                    self.assertIsNone(self.sample(minute, **kwargs))

    def test_invalid_sample_resets_continuity(self):
        for minute in range(5):
            self.sample(minute)
        self.sample(5, prev_close=None)
        for minute in range(6, 11):
            self.assertIsNone(self.sample(minute))
        self.assertIsNotNone(self.sample(11))

    def test_restart_resets_timer_but_success_receipt_survives(self):
        for minute in range(5):
            self.sample(minute)
        self.tracker = FirstBoardReclaimTracker()
        self.assertIsNone(self.sample(5))
        for minute in range(6, 10):
            self.sample(minute)
        alert = self.sample(10)
        self.record['last_first_board_alert'] = dict(alert, delivery_status='sent')
        self.tracker = FirstBoardReclaimTracker()
        for minute in range(11, 18):
            self.assertIsNone(self.sample(minute))
        self.now += timedelta(days=1)
        for minute in range(5):
            self.assertIsNone(self.sample(minute, observation_day=2))
        self.assertIsNotNone(self.sample(5, observation_day=2))

    def test_record_only_receipt_also_suppresses_re_emission(self):
        """record_only 回执同样算已处理：否则降级记录会每轮重发一次。"""
        for minute in range(5):
            self.sample(minute)
        self.tracker = FirstBoardReclaimTracker()
        self.assertIsNone(self.sample(5))
        for minute in range(6, 10):
            self.sample(minute)
        alert = self.sample(10)
        self.record['last_first_board_alert'] = dict(alert, delivery_status='record_only')
        self.tracker = FirstBoardReclaimTracker()
        for minute in range(11, 18):
            self.assertIsNone(self.sample(minute))

    def test_lunch_and_out_of_session_reset(self):
        self.now = self.now.replace(hour=11, minute=26)
        for minute in range(4):
            self.sample(minute)
        self.assertIsNone(self.sample(5))
        self.now = self.now.replace(hour=13, minute=0)
        for minute in range(5):
            self.assertIsNone(self.sample(minute))
        self.assertIsNotNone(self.sample(5))

    def test_trading_day_age_uses_benchmark_sessions_not_candidate_review_days(self):
        record = candidate(first_board_date='2026-11-13', observation_days=99)
        sessions = ['2026-11-13', '2026-11-16', '2026-11-17', '2026-11-18']
        self.assertEqual(first_board_observation_day(record, sessions, '2026-11-16'), 1)
        self.assertEqual(first_board_observation_day(record, sessions, '2026-11-18'), 3)
        self.assertEqual(first_board_observation_day(record, sessions, '2026-11-19'), 4)
        self.assertIsNone(first_board_observation_day(candidate(), [], '2026-11-19'))
        self.assertIsNone(first_board_observation_day(candidate(first_board_date=None), sessions, '2026-11-19'))

    def test_missing_weekday_is_not_assumed_to_be_a_holiday(self):
        record = candidate(first_board_date='2026-11-13')
        for sessions in (['2026-11-13', '2026-11-16', '2026-11-17'],
                         ['2026-11-13', '2026-11-16', '2026-11-18']):
            self.assertIsNone(first_board_observation_day(record, sessions, '2026-11-19'))
