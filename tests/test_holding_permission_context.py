from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest

import pandas as pd

from high_position_policy import HighPositionState
from holding_permission_context import enrich_holding_permissions
from intraday_bars import build_timeframe_evidence
from portfolio_addition import FundamentalSnapshot, HoldingAssessmentInput, assess_holding
from stock_analysis import analyze_history
from trend_assessment import MajorTrend, ShortTrend, build_trade_permissions


NOW = datetime(2026, 11, 16, 10, 31)


def timeframe_evidence(price=10.05, support=10, resistance=12, now=NOW):
    def bars(scale):
        end = now.replace(minute=30)
        return [dict(timestamp=(end - timedelta(minutes=scale * offset)).strftime('%Y-%m-%d %H:%M:%S'),
                     open=price - .02, close=price, high=price + .02,
                     low=price - .03, volume=1000) for offset in (1, 0)]
    return build_timeframe_evidence(
        bars(15), bars(30), price=price, support=support, resistance=resistance,
        now=now, quote_date=now.date().isoformat(),
    )


def technical_context():
    return {'entry_structure': {
        'can_buy': True, 'stop_price': 9.5, 'trend_weak': False,
        'trend_assessment': {'major_trend': '大趋势向上', 'short_trend': '近期向上'},
        'high_position': {'state': '非高位', 'missing_data': []},
        'trade_permissions': {'allow_add': False, 'blockers': ['旧上下文不完整']},
    }}


class HoldingPermissionContextTests(unittest.TestCase):
    def enrich(self, technical=None, **changes):
        values = dict(timeframe=timeframe_evidence(), market_ok=True, sector_ok=True,
                      total_capital=100000, initial_entry_pct=5)
        values.update(changes)
        return enrich_holding_permissions(technical if technical is not None else technical_context(), **values)

    def test_rebuilds_original_permissions_with_completed_timeframes(self):
        evidence = timeframe_evidence()
        self.assertTrue(evidence.complete)
        self.assertTrue(evidence.clearance_confirmed)
        expected = asdict(build_trade_permissions(
            SimpleNamespace(major_trend=MajorTrend.UP, short_trend=ShortTrend.UP),
            True, HighPositionState.NOT_HIGH, True, True, evidence, 'buy', 100000, 5,
        ))
        result = self.enrich()
        expected['blockers'] = list(expected['blockers'])
        self.assertEqual(result['trade_permissions'], expected)
        self.assertTrue(result['trade_permissions']['allow_add'])
        self.assertTrue(result['trade_permissions']['allow_normal_buy'])
        self.assertEqual(result['trade_permissions'], result['entry_structure']['trade_permissions'])

    def test_accepts_enum_values_and_names_at_either_level(self):
        for major, short, high in (
            (MajorTrend.UP, ShortTrend.EXTENDED, HighPositionState.SECOND_WAVE_CONFIRMED),
            ('UP', 'UP', 'NOT_HIGH'), ('大趋势向上', '近期向上', '非高位'),
        ):
            for top_level in (True, False):
                technical = technical_context()
                target = technical if top_level else technical['entry_structure']
                target['trend_assessment'] = {'major_trend': major, 'short_trend': short}
                target['high_position'] = {'state': high}
                with self.subTest(major=major, top_level=top_level):
                    self.assertTrue(self.enrich(technical)['trade_permissions']['allow_add'])

    def test_missing_unsafe_environment_keeps_original_blockers(self):
        for field in ('market_ok', 'sector_ok'):
            for value in (None, False, 'True', 1):
                with self.subTest(field=field, value=value):
                    permissions = self.enrich(**{field: value})['trade_permissions']
                    self.assertFalse(permissions['allow_add'])
                    self.assertIn('市场或板块条件缺失/偏弱', permissions['blockers'])

    def test_missing_incomplete_or_stale_timeframes_never_unlock(self):
        for evidence in (None, {}, replace(timeframe_evidence(), complete=False),
                         replace(timeframe_evidence(), clearance_confirmed=False),
                         replace(timeframe_evidence(), m15_confirmations=1),
                         replace(timeframe_evidence(), m30_aligned=False),
                         SimpleNamespace(complete=True, m15_confirmations=2, m30_aligned=True)):
            with self.subTest(evidence=evidence):
                permissions = self.enrich(timeframe=evidence)['trade_permissions']
                self.assertFalse(permissions['allow_add'])
                self.assertIn('15/30分钟执行条件未完整确认', permissions['blockers'])
        self.assertTrue(self.enrich(timeframe=asdict(timeframe_evidence()))['trade_permissions']['allow_add'])

    def test_high_state_is_decoded_but_never_reassessed_or_promoted(self):
        for state in HighPositionState:
            if state in {HighPositionState.NOT_HIGH, HighPositionState.SECOND_WAVE_CONFIRMED}:
                continue
            for value in (state, state.name, state.value):
                technical = technical_context()
                technical['entry_structure']['high_position'] = {'state': value, 'missing_data': ['待复评']}
                result = self.enrich(technical)
                self.assertFalse(result['trade_permissions']['allow_add'])
                self.assertIn('高位结构不允许普通机会', result['trade_permissions']['blockers'])
                self.assertEqual(result['entry_structure']['high_position'], technical['entry_structure']['high_position'])

    def test_invalid_top_level_evidence_does_not_fall_back_to_safe_nested_values(self):
        for field, value in (('trend_assessment', None), ('trend_assessment', {}),
                             ('high_position', None), ('high_position', {'state': 'unknown'}),
                             ('entry_can_buy', False), ('entry_can_buy', 'True')):
            technical = technical_context()
            technical[field] = value
            with self.subTest(field=field, value=value):
                self.assertFalse(self.enrich(technical)['trade_permissions']['allow_add'])

    def test_missing_input_and_downtrend_do_not_reuse_old_permissions(self):
        for technical in ({}, {'trade_permissions': {'allow_add': True}},
                          dict(technical_context(), trend_assessment={'major_trend': 'DOWN', 'short_trend': 'UP'})):
            result = self.enrich(technical)
            self.assertFalse(result['trade_permissions']['allow_add'])
            self.assertIn('长短趋势未同步向上', result['trade_permissions']['blockers'])

    def test_returns_detached_copies_and_projects_existing_assessment_fields(self):
        technical = technical_context()
        before = deepcopy(technical)
        result = self.enrich(technical)
        self.assertEqual(technical, before)
        self.assertEqual(result['trend_assessment'], before['entry_structure']['trend_assessment'])
        self.assertEqual(result['high_position'], before['entry_structure']['high_position'])
        self.assertTrue(result['entry_can_buy'])
        self.assertEqual(result['entry_stop_price'], 9.5)
        result['trade_permissions']['blockers'].append('changed')
        self.assertNotIn('changed', result['entry_structure']['trade_permissions']['blockers'])
        result['entry_structure']['high_position']['missing_data'].append('changed')
        self.assertEqual(technical, before)

    def test_explicit_top_level_stop_and_entry_are_not_overwritten(self):
        result = self.enrich(dict(technical_context(), entry_stop_price=None, entry_can_buy=False))
        self.assertIsNone(result['entry_stop_price'])
        self.assertFalse(result['entry_can_buy'])
        self.assertIn('个股入场结构未成立', result['trade_permissions']['blockers'])

    def test_invalid_confirmation_count_never_unlocks(self):
        for count in (None, '2', True, float('nan'), float('inf')):
            with self.subTest(count=count):
                evidence = replace(timeframe_evidence(), m15_confirmations=count)
                self.assertFalse(self.enrich(timeframe=evidence)['trade_permissions']['allow_add'])


class HoldingPermissionPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        business_day = pd.offsets.BDay().rollback(pd.Timestamp(datetime.now().date()))
        cls.now = business_day.to_pydatetime().replace(hour=10, minute=31)
        last_completed_day = business_day - pd.offsets.BDay()
        days = pd.bdate_range(last_completed_day - pd.DateOffset(years=6), last_completed_day)
        rows = []
        for index, day in enumerate(days):
            close = 10 + index * .01
            rows.append(dict(date=day.date().isoformat(), open=close - .02,
                             close=close, high=close + .1, low=close - .1, volume=100000))
        rows[-1]['volume'] = 50000
        rows[-30]['high'] += 1
        cls.history = pd.DataFrame(rows)
        cls.technical = analyze_history(cls.history, 'sh600001', '模拟持仓', benchmark_history=cls.history)
        cls.evidence = timeframe_evidence(cls.technical['price'], cls.technical['support'],
                                          cls.technical['resistance'], cls.now)
        cls.fundamental = FundamentalSnapshot(
            analyzed_at=cls.now.isoformat(), score=95, health_level='SOUND',
            revenue_yoy=15, profit_yoy=20, deduct_ratio=.95, gross_margin=35,
            net_margin=18, ocf_to_profit=1.1, roe=15, current_pe=15, current_pb=2,
            pe_percentile=25, pb_percentile=25,
            fair_low=cls.technical['price'] * .8, fair_high=cls.technical['price'] * 1.5,
        )

    def enrich(self, **changes):
        arguments = dict(timeframe=self.evidence, market_ok=True, sector_ok=True,
                         total_capital=100000, initial_entry_pct=5)
        arguments.update(changes)
        return enrich_holding_permissions(self.technical, **arguments)

    def assess(self, technical):
        item = HoldingAssessmentInput(
            code='sh600001', name='模拟持仓', quantity=100, cost=30,
            price=technical['price'], total_capital=100000, available_capital=50000,
            max_position_pct=20, daily_history=self.history, technical=technical,
            fundamental=self.fundamental,
        )
        return assess_holding(item, self.now)

    def test_real_analysis_permissions_timeframes_and_assessment_produce_candidate(self):
        original = deepcopy(self.technical)
        self.assertFalse(original['entry_structure']['trade_permissions']['allow_add'])
        enriched = self.enrich()
        self.assertTrue(self.evidence.complete)
        self.assertTrue(self.evidence.clearance_confirmed)
        self.assertTrue(enriched['trade_permissions']['allow_add'])
        before = self.assess(dict(enriched, trade_permissions=original['entry_structure']['trade_permissions']))
        self.assertFalse(before.selected)
        self.assertIn('统一交易门控不允许新增资金', before.signal_blockers)
        after = self.assess(enriched)
        self.assertTrue(after.selected, after)
        self.assertGreaterEqual(after.shares, 100)
        for field in ('missing', 'signal_blockers', 'data_issues', 'capital_issues'):
            self.assertFalse(getattr(after, field), field)
        self.assertFalse(after.assessment_error)
        self.assertEqual(self.technical, original)

    def test_same_real_pipeline_remains_blocked_by_missing_or_unsafe_evidence(self):
        for changes in ({'market_ok': None}, {'sector_ok': False}, {'timeframe': None},
                        {'timeframe': replace(self.evidence, complete=False)}):
            with self.subTest(changes=changes):
                result = self.assess(self.enrich(**changes))
                self.assertFalse(result.selected)
                self.assertEqual(result.shares, 0)
                self.assertIn('统一交易门控不允许新增资金', result.signal_blockers)

    def test_high_missing_cannot_be_upgraded_by_supplying_timeframes(self):
        technical = deepcopy(self.technical)
        technical['entry_structure']['high_position'] = {
            'state': HighPositionState.MISSING.value, 'missing_data': ['15/30分钟证据缺失'],
        }
        enriched = enrich_holding_permissions(
            technical, timeframe=self.evidence, market_ok=True, sector_ok=True,
            total_capital=100000, initial_entry_pct=5,
        )
        result = self.assess(enriched)
        self.assertFalse(result.selected)
        self.assertEqual(result.shares, 0)
        self.assertIn('高位结构数据不足，新增资金门控待确认', result.data_issues)
        self.assertEqual(enriched['high_position']['state'], HighPositionState.MISSING.value)
