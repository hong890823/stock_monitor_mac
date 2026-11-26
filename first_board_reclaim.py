"""首板候选的连续行情采样观察；低点计时仅存内存，成功回执由观察池保存。"""

from decimal import Decimal, ROUND_HALF_UP
from datetime import date, timedelta
import math

from intraday_tactics import limit_pct_for_board
from observation_alerts import _fresh_quote, is_entry_session


def first_board_observation_day(record, session_dates, today):
    anchor = record.get('first_board_date')
    dates = {str(day)[:10] for day in session_dates if str(day)[:10] < today}
    if not anchor or anchor not in dates:
        return None
    try:
        day = date.fromisoformat(anchor) + timedelta(days=1)
        end = date.fromisoformat(today)
    except (TypeError, ValueError):
        return None
    while day < end:
        if day.weekday() < 5 and day.isoformat() not in dates:
            return None
        day += timedelta(days=1)
    return 1 + sum(anchor < day < today for day in dates)


class FirstBoardReclaimTracker:
    MIN_STABLE_SECONDS = 300
    MAX_SAMPLE_GAP_SECONDS = 90

    def __init__(self):
        self._samples = {}
        self._sent = set()
        self._date = None

    def reset(self, code=None):
        if code is None:
            self._samples.clear()
        else:
            self._samples.pop(code, None)

    def acknowledge(self, alert):
        self._sent.add((alert['date'], alert['code']))

    def evaluate(self, *, record, quote, now, observation_day):
        code = record['code']
        today = now.date().isoformat()
        if self._date != today:
            self.reset()
            self._sent.clear()
            self._date = today
        receipt = record.get('last_first_board_alert') or {}
        # record_only 回执同样抑制重复评估，否则降级记录会每轮重发一次。
        if ((today, code) in self._sent or (
                receipt.get('date') == today
                and receipt.get('delivery_status') in {'sent', 'record_only'})):
            return None
        if (not is_entry_session(now)
                or record.get('strategy') not in {'LEADER', 'LIMIT_UP_CONTINUATION'}
                or record.get('status') not in {'observing', 'ready'}
                or record.get('state') == 'ELIMINATED'
                or record.get('limit_streak') != 1
                or observation_day not in (1, 2, 3)):
            self.reset(code)
            return None
        try:
            live, stamp = _fresh_quote(quote, now)
            if 'ST' in str(quote.get('name') or record.get('name')).upper() or '退' in str(quote.get('name') or record.get('name')):
                raise ValueError('风险标记')
            limit_price = (Decimal(str(live['prev_close'])) * (
                1 + Decimal(str(limit_pct_for_board(code))) / 100
            )).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            if Decimal(str(live['price'])) >= limit_price:
                raise ValueError('涨停不追')
            risk_price = record.get('risk_price')
            if risk_price is not None:
                risk_price = float(risk_price)
                if not math.isfinite(risk_price) or risk_price <= 0 or live['price'] < risk_price:
                    raise ValueError('风险线未守住或无效')
            if (record.get('strong_risk_confirmed') or record.get('risk_level') == 'high'
                    or record.get('strong_state') in {
                        'M5_BREAK_RISK', 'M20_BREAK_RISK', 'DISTRIBUTION_RISK', 'REJECTED_BREAKOUT'}):
                raise ValueError('风险状态优先')
        except (ValueError, TypeError, KeyError, OverflowError):
            self.reset(code)
            return None
        identity = (record.get('first_observed_date'), record.get('first_board_date'))
        sample = self._samples.get(code)
        if sample and sample['identity'] == identity:
            gap = (stamp - sample['at']).total_seconds()
            if gap <= 0:
                return None
            if (gap > self.MAX_SAMPLE_GAP_SECONDS or live['low'] != sample['low']
                    or live['open'] != sample['open'] or live['prev_close'] != sample['prev_close']):
                sample = None
        else:
            sample = None
        if sample is None:
            sample = dict(identity=identity, since=stamp, low=live['low'],
                          open=live['open'], prev_close=live['prev_close'])
        sample['at'] = stamp
        self._samples[code] = sample
        stable_seconds = (stamp - sample['since']).total_seconds()
        threshold = Decimal(str(live['open'])) - Decimal(str(live['prev_close'])) * Decimal('0.005')
        if (Decimal(str(live['low'])) > threshold or stable_seconds < self.MIN_STABLE_SECONDS
                or live['price'] < live['open']):
            return None
        evidence = dict(quote_at=stamp.isoformat(timespec='seconds'),
                        previous_close=live['prev_close'], open=live['open'], low=live['low'],
                        price=live['price'], stable_seconds=stable_seconds,
                        low_stable_since=sample['since'].isoformat(timespec='seconds'),
                        observation_day=observation_day, first_board_date=record['first_board_date'])
        return dict(kind='FIRST_BOARD_RECLAIM_OBSERVATION', code=code, name=record['name'],
                    date=today, at=now.isoformat(timespec='seconds'), price=live['price'],
                    first_observed_date=record['first_observed_date'], evidence=evidence,
                    title=f"{record['name']}｜首板分歧转强观察",
                    subtitle=f"首板后第{observation_day}个交易日 · 现价{live['price']:.2f}",
                    body=f"已收复开盘价{live['open']:.2f}，日内低点{live['low']:.2f}连续采样稳定"
                         f"{stable_seconds / 60:.0f}分钟。继续观察量价承接与失效位；"
                         "不等同买入确认，不在涨停价追入。")
