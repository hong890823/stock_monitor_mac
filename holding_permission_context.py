"""Rebuild holding permissions from supplied evidence without reassessing price risk."""

from collections.abc import Mapping
from copy import deepcopy
from dataclasses import asdict
import math
from types import SimpleNamespace

from high_position_policy import HighPositionState
from trend_assessment import MajorTrend, ShortTrend, build_trade_permissions


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _enum_value(enum_type, value):
    if isinstance(value, enum_type):
        return value
    for member in enum_type:
        if value == member.name or value == member.value:
            return member
    return enum_type.MISSING


def _timeframe_context(timeframe):
    def value(key):
        return timeframe.get(key) if isinstance(timeframe, Mapping) else getattr(timeframe, key, None)
    confirmations = value('m15_confirmations')
    if (isinstance(confirmations, bool) or not isinstance(confirmations, (int, float))
            or not math.isfinite(confirmations)):
        confirmations = 0
    return SimpleNamespace(
        complete=value('complete') is True,
        m15_confirmations=confirmations,
        m30_aligned=value('m30_aligned') is True,
        clearance_confirmed=value('clearance_confirmed') is True,
    )


def enrich_holding_permissions(technical, *, timeframe, market_ok, sector_ok,
                               total_capital, initial_entry_pct) -> dict:
    """Return detached canonical and nested permissions for ordinary holding additions.

    Top-level evidence takes precedence, including explicit invalid/missing values.
    Nested analysis fields are projected only when their canonical keys are absent.
    Enum names, serialized labels and enum objects are accepted; unknown states
    remain MISSING. Supplied timeframes/environment must be verified by the caller.
    This adapter never reclassifies a high-position state or changes sizing rules.
    """
    enriched = deepcopy(dict(_mapping(technical)))
    entry = deepcopy(dict(_mapping(enriched.get('entry_structure'))))
    for field in ('trend_assessment', 'high_position'):
        if field not in enriched and field in entry:
            enriched[field] = deepcopy(entry[field])
    for canonical, nested in (('entry_can_buy', 'can_buy'), ('entry_stop_price', 'stop_price'),
                              ('trend_weak', 'trend_weak')):
        if canonical not in enriched and nested in entry:
            enriched[canonical] = deepcopy(entry[nested])
    trend_info = _mapping(enriched.get('trend_assessment'))
    trend = SimpleNamespace(
        major_trend=_enum_value(MajorTrend, trend_info.get('major_trend')),
        short_trend=_enum_value(ShortTrend, trend_info.get('short_trend')),
    )
    high = _enum_value(HighPositionState, _mapping(enriched.get('high_position')).get('state'))
    permissions = asdict(build_trade_permissions(
        trend, enriched.get('entry_can_buy') is True, high,
        market_ok, sector_ok, _timeframe_context(timeframe),
        'buy', total_capital, initial_entry_pct,
    ))
    permissions['blockers'] = list(permissions['blockers'])
    enriched['trade_permissions'] = permissions
    entry['trade_permissions'] = deepcopy(permissions)
    enriched['entry_structure'] = entry
    return enriched
