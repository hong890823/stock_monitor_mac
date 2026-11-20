from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from holding_opportunities import HoldingOpportunityTracker, build_price_window, purchase_details


class CompletedPairTests(unittest.TestCase):
    def test_lunch_gap_between_1130_and_1315_is_consecutive(self):
        from holding_opportunities import _completed_pair
        bars = [
            dict(timestamp='2026-11-16 11:30:00', open=10, close=10.01,
                 low=9.99, high=10.02, volume=1000),
            dict(timestamp='2026-11-16 13:15:00', open=10, close=10.01,
                 low=9.99, high=10.02, volume=1000),
        ]
        pair = _completed_pair(bars, 15, datetime(2026, 11, 16, 13, 20))
        self.assertIsNotNone(pair)


class HoldingOpportunityTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'opportunities.json'
        self.now = datetime(2026, 11, 16, 10, 31)
        self.position = dict(code='sh600001', name='甲', quantity=1000, cost=12)
        self.portfolio = dict(total_capital=100000, available_capital=10000, max_position_pct=20)
        self.rec = SimpleNamespace(selected=True, probe=False, shares=300, stop_price=9.5,
                                   missing=(), assessment_error=False)
        self.technical = dict(support=10, resistance=12)
        self.window = build_price_window(self.position, self.portfolio, self.rec, self.technical)

    def quote(self, now, price=10.05):
        return dict(date=now.strftime('%Y-%m-%d'), time=now.strftime('%H:%M:%S'),
                    price=price, prev_close=10, open=10, low=9.99, high=10.1, volume=1000)

    def bars(self, minutes, now):
        end = now.replace(minute=30, second=0)
        return [dict(timestamp=(end - timedelta(minutes=minutes * offset)).strftime('%Y-%m-%d %H:%M:%S'),
                     open=10, close=10.01, low=9.99, high=10.02, volume=1000)
                for offset in (1, 0)]

    def evaluate(self, tracker, now, **changes):
        values = dict(code='sh600001', window=self.window, fingerprint='same',
                      quote=self.quote(now), benchmark_quote=self.quote(now),
                      bars15=self.bars(15, now), bars30=self.bars(30, now),
                      benchmark_bars=self.bars(15, now), flow=SimpleNamespace(
                          key='sh600001', kind='stock', session='intraday',
                          quote_date=now.strftime('%Y-%m-%d'), as_of=now, net_yi=.3, stale=False),
                      now=now)
        values.update(changes)
        return tracker.evaluate(**values)

    def test_window_is_not_cost_based_and_requires_funding_and_resistance(self):
        self.assertTrue(self.window['ready'])
        self.assertLessEqual(self.window['upper'], 10.15)
        for cash in (None, 0, float('nan')):
            portfolio = dict(self.portfolio, available_capital=cash)
            self.assertFalse(build_price_window(self.position, portfolio, self.rec, self.technical)['ready'])
        self.assertFalse(build_price_window(self.position, self.portfolio, self.rec, {'support': 10})['ready'])
        expensive = dict(self.position, cost=100)
        self.assertEqual(self.window, build_price_window(expensive, self.portfolio, self.rec, self.technical))

    def test_highest_price_respects_original_risk_budget(self):
        rec = SimpleNamespace(**vars(self.rec))
        rec.shares = 1000
        window = build_price_window(self.position, dict(self.portfolio, available_capital=50000, max_position_pct=50), rec, self.technical)
        self.assertTrue(window['ready'])
        self.assertLessEqual((window['upper'] - window['stop']) * window['shares'], 500)

    def test_requires_three_distinct_samples_and_two_minutes(self):
        tracker = HoldingOpportunityTracker(self.path)
        self.assertFalse(self.evaluate(tracker, self.now)['confirmed'])
        self.assertFalse(self.evaluate(tracker, self.now)['confirmed'])
        self.assertFalse(self.evaluate(tracker, self.now + timedelta(minutes=1))['confirmed'])
        self.assertTrue(self.evaluate(tracker, self.now + timedelta(minutes=2))['confirmed'])

    def test_price_ceiling_cannot_rise_after_restart_or_position_change(self):
        tracker = HoldingOpportunityTracker(self.path)
        self.evaluate(tracker, self.now)
        tracker = HoldingOpportunityTracker(self.path)
        raised = dict(self.window, upper=11)
        result = self.evaluate(tracker, self.now + timedelta(minutes=1), window=raised,
                               fingerprint='changed', quote=self.quote(self.now + timedelta(minutes=1), 10.5))
        self.assertFalse(result['confirmed'])
        self.assertLessEqual(result['window']['upper'], self.window['upper'])

    def test_missing_stale_or_incomplete_evidence_resets_confirmation(self):
        for changes in ({'flow': None}, {'bars30': []}, {'benchmark_bars': []},
                        {'quote': self.quote(self.now - timedelta(minutes=5))}):
            tracker = HoldingOpportunityTracker(self.path)
            self.evaluate(tracker, self.now)
            self.evaluate(tracker, self.now + timedelta(minutes=1))
            result = self.evaluate(tracker, self.now + timedelta(minutes=2), **changes)
            self.assertFalse(result['confirmed'])
            self.assertFalse(self.evaluate(tracker, self.now + timedelta(minutes=3))['confirmed'])

    def test_invalid_structure_latches_for_the_day(self):
        tracker = HoldingOpportunityTracker(self.path)
        self.evaluate(tracker, self.now, quote=self.quote(self.now, 9.4))
        for offset in (1, 2, 3):
            self.assertFalse(self.evaluate(tracker, self.now + timedelta(minutes=offset))['confirmed'])

    def test_stop_breach_is_retained_even_when_portfolio_gate_skips_evaluation(self):
        tracker = HoldingOpportunityTracker(self.path)
        self.evaluate(tracker, self.now)
        tracker.observe_prices({'sh600001': self.quote(self.now + timedelta(minutes=1), 9.4)},
                               self.now + timedelta(minutes=1))
        restored = HoldingOpportunityTracker(self.path)
        self.assertFalse(self.evaluate(restored, self.now + timedelta(minutes=2))['confirmed'])
        self.assertTrue(restored.state['windows']['sh600001']['invalid'])

    def test_purchase_details_show_added_capital_not_just_lower_cost(self):
        text = purchase_details(self.position, self.portfolio, 10, 300, self.window, self.now)
        for value in ('3,000', '补后参考均价', '补后仓位', '费用', '最高接受价', '实际成交'):
            self.assertIn(value, text)

    def test_corrupt_state_is_not_overwritten(self):
        self.path.write_text('{broken')
        with self.assertRaises(ValueError):
            HoldingOpportunityTracker(self.path)
        self.assertEqual(self.path.read_text(), '{broken')

    def test_semantically_invalid_state_is_not_reset_silently(self):
        for content in ('{"windows": {}}', '{"date": "not-a-date", "windows": {}}',
                        '{"date": "2026-11-16", "windows": {"sh600001": {"upper": 10}}}'):
            self.path.write_text(content)
            with self.assertRaises(ValueError):
                HoldingOpportunityTracker(self.path)
            self.assertEqual(self.path.read_text(), content)


if __name__ == '__main__':
    unittest.main()
