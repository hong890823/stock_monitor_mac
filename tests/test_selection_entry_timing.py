from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from observation_pool import ObservationPool
from selection_entry_policy import entry_timing_blocker, ma5_bias_pct
from tests.test_observation_pool import _bars
from tests.test_observation_alerts import observed_pool, quote, flow
from observation_alerts import ObservationEntryTracker
from entry_structure import EntryState
from strong_continuation_policy import StrongContinuationAssessment, StrongContinuationState


class EntryTimingTests(TestCase):
    def test_live_confirmation_rechecks_ma5_even_with_cached_buy_permission(self):
        record = observed_pool().records['sh600001']
        record.update(strategy='LEADER', strong_state='EXTENDED_CONTINUATION')
        history = _bars('2026-10-13')
        for row in history[-4:-1]:
            row.update(open=8, close=8, low=7.9, high=8.1)
        entry = SimpleNamespace(can_buy=True, trend_weak=False, state=EntryState.PULLBACK_M20,
                                stop_price=10.9)

        def run(tracker):
            alerts = []
            for minute in range(3):
                now = datetime(2026, 10, 14, 10) + timedelta(minutes=minute)
                alerts.append(tracker.evaluate(
                    record=record, bars=history, quote=quote(now),
                    benchmark_bars=_bars('2026-10-13'), benchmark_quote=quote(now, 11.3),
                    flow=flow(now), now=now, divergence_evidence=dict(
                        complete=True, divergence_state='NORMAL_DIVERGENCE',
                        divergence_support_kind='MA20', divergence_support_price=11)))
            return alerts[-1]

        with patch('observation_alerts.evaluate', return_value=entry):
            with patch('observation_alerts.entry_timing_blocker', return_value=None):
                self.assertIsNotNone(run(ObservationEntryTracker()))
            self.assertIsNone(run(ObservationEntryTracker()))

    def test_market_blocked_keeps_buy_state_and_rounds(self):
        """市场广度阻断只暂停执行，不能把 BUY 打回观察或清空确认轮次。"""
        pool = observed_pool()
        record = pool.records['sh600001']
        record.update(
            state='BUY_CANDIDATE', status='ready',
            highest_state='BUY_CANDIDATE', confirmation_rounds=2,
        )
        record['history'][-1]['market_risk'] = 'BLOCKED'
        pool._set_status(record, datetime(2026, 10, 14, 15))
        self.assertEqual(record['state'], 'BUY_CANDIDATE')
        self.assertGreaterEqual(record['confirmation_rounds'], 2)
        self.assertIn('MARKET_BLOCKED', {
            item['kind'] for item in record['risk_facts']
        })

    def test_support_break_excludes_current_bar(self):
        """当日 low 跌破前 19 日支撑时必须能判出 SUPPORT_BREAK。"""
        bars = _bars('2026-10-14')
        bars[-1].update(open=9.0, close=9.0, low=8.0, high=9.2)
        result = ObservationPool._assess(bars, bars)
        kinds = {item['kind'] for item in result['risk_facts']}
        self.assertIn('SUPPORT_BREAK', kinds)

    def test_percentage_boundary_and_missing_values(self):
        self.assertAlmostEqual(ma5_bias_pct(10.81, 10), 8.1)
        self.assertIn("MA5", entry_timing_blocker(10.81, 10))
        self.assertIsNone(entry_timing_blocker(10.8, 10))
        for missing in (None, 0, float('nan'), float('inf'), 'bad'):
            with self.subTest(missing=missing):
                self.assertIsNone(ma5_bias_pct(10.81, missing))
                self.assertIsNone(entry_timing_blocker(10.81, missing))

    def test_extension_is_not_a_trend_buy_but_independent_pullback_is_allowed(self):
        for state in ('EXTENDED', 'EXTENDED_CONTINUATION'):
            self.assertIsNotNone(entry_timing_blocker(10, 10, strong_state=state))
            self.assertIsNone(entry_timing_blocker(
                10, 10, strong_state=state, confirmed_pullback=True))
            self.assertIsNotNone(entry_timing_blocker(
                10.81, 10, strong_state=state, confirmed_pullback=True))

    def test_daily_extension_can_use_independently_confirmed_pullback(self):
        extended = StrongContinuationAssessment(
            state=StrongContinuationState.EXTENDED_CONTINUATION,
            risk_line=None, risk_price=None, breakout_reference=None,
            risk_warning=False, risk_confirmed=False, risk_released=False,
            eligible_candidate=False, reasons=(), blockers=(), missing_data=(), confidence='中')
        bars = _bars()
        with patch('observation_pool.assess_strong_continuation', return_value=extended):
            result = ObservationPool._assess(bars, bars, strong_candidate=True)
        self.assertEqual(result['strong_state'], 'EXTENDED_CONTINUATION')
        self.assertTrue(result['entry_can_buy'])
        record = ObservationPool._new_record(
            dict(code='sh600001', name='样本', source='strong'), '2026-10-12')
        record['history'] = [dict(result, date='2026-10-13'), result]
        ObservationPool()._set_status(record, datetime(2026, 10, 14, 15))
        self.assertNotIn('仅作延伸观察', record['reason'])

    def test_daily_final_gate_is_not_only_display_text(self):
        bars = _bars()
        for row in bars[-5:]:
            row.update(open=10, close=10, high=11, low=9.8)
        bars[-1].update(open=11.1, close=11.1, high=11.2)
        original = ObservationPool._assess(bars, bars)
        with patch('observation_pool.evaluate') as evaluate:
            from entry_structure import compute_entry_input, evaluate as real_evaluate
            entry = real_evaluate(compute_entry_input(
                [row['close'] for row in bars], [row['high'] for row in bars],
                [row['low'] for row in bars], [row['volume'] for row in bars]))
            entry.can_buy = True
            evaluate.return_value = entry
            result = ObservationPool._assess(bars, bars, leader_candidate=True)
        self.assertGreater(result['ma5_bias_pct'], 8)
        self.assertFalse(result['entry_can_buy'])
        self.assertFalse(result['can_enter'])
        self.assertFalse(result['trade_permissions']['allow_normal_buy'])
        self.assertIn('MA5', result['reason'])
        self.assertEqual(result['trend_weak'], original['trend_weak'])

