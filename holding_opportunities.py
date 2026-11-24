"""持仓补仓的保守价格窗口与盘中确认；不放宽上游加仓资格。

价格上限为支撑上方1.5%及毛收益风险比2倍约束的较小值，另检查
既有双边费用/滑点估算后的风险收益比。三次独立样本跨越至少120秒，
结合最新完成15/30分钟K线与新鲜资金数据。阈值为保守规则，非回测收益承诺。
"""

from datetime import date, datetime
import json
import math
import os
from pathlib import Path
import tempfile

from capital_flow import is_fresh
from intraday_bars import _session_slots, latest_completed_slot
from observation_alerts import is_entry_session
from portfolio_addition import suggest_add_quantity
from t_round_trip import _fee, estimate_t_round_trip
from trade_calculator import calculate_trade


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else 0.0
    except (ValueError, TypeError):
        return 0.0


def fresh_quote(quote, now):
    try:
        stamp = datetime.fromisoformat(f"{quote['date']}T{quote['time']}")
        return (stamp.date() == now.date() and 0 <= (now - stamp).total_seconds() <= 90
                and all(number(quote.get(key)) > 0 for key in ('price', 'prev_close')))
    except (KeyError, ValueError, TypeError):
        return False


def build_price_window(position, portfolio, recommendation, technical):
    failed = lambda reason: {'ready': False, 'reason': reason}
    if (not getattr(recommendation, 'selected', False) or getattr(recommendation, 'probe', False)
            or getattr(recommendation, 'missing', ()) or getattr(recommendation, 'assessment_error', False)):
        return failed('未通过普通加仓资格，不能由价格触发买入')
    cash = number(portfolio.get('available_capital'))
    total = number(portfolio.get('total_capital'))
    cap = number(portfolio.get('max_position_pct'))
    quantity = number(position.get('quantity'))
    if cash <= 0 or total <= 0 or cap <= 0 or quantity <= 0:
        return failed('资金/仓位配置未明确或不可用，不生成盘中补仓数量')
    support = number(technical.get('support'))
    resistance = number(technical.get('resistance'))
    stop = number(getattr(recommendation, 'stop_price', None))
    # 回踩锚点分层（docs/strategies/分层回踩与分批进场执行策略.md）：
    # S 强势态锚上移（上行 M20/前高平台取较高者，band ±2.5%），N 震荡态维持
    # 现行 20 日低锚（±1.5%）。W 弱势态 pullback_anchor.price=0，不生成补仓窗口。
    # support 仍是风险口径（跌破判定），不因锚点上移而改变。
    anchor = technical.get('pullback_anchor') or {}
    anchor_price = number(anchor.get('price'))
    anchor_band = number(anchor.get('band_pct')) / 100
    anchor_label = str(anchor.get('label') or '20日低')
    if str(anchor.get('state') or '') == 'W':
        return failed('趋势转弱/大趋势向下，不提供回踩加仓锚点')
    if anchor_price > 0 and anchor_band > 0 and str(anchor.get('state') or '') == 'S':
        # 深度失效线（max(止损价, 20日低)）= 早失效、偏保守；窗口/盘中判定/通知
        # 三处共用同一个 stop，避免文案失效线和实际失效判定打架。
        anchor_invalidation = number(anchor.get('invalidation')) or 0.0
        if anchor_invalidation > stop:
            stop = anchor_invalidation
        if not 0 < stop < anchor_price:
            return failed('可信支撑、压力或止损结构不足，价格区间待确认')
        if resistance <= 0:
            return failed('可信支撑、压力或止损结构不足，价格区间待确认')
        lower = math.ceil(max(anchor_price * (1 - anchor_band), stop + .01) * 100) / 100
        upper = math.floor(min(anchor_price * (1 + anchor_band), (resistance + 2 * stop) / 3) * 100) / 100
    else:
        # N 震荡态/无锚点数据：维持现行口径（下沿 -0.5%、上沿 +1.5%）
        if not 0 < stop < support < resistance:
            return failed('可信支撑、压力或止损结构不足，价格区间待确认')
        lower = math.ceil(max(support * .995, stop + .01) * 100) / 100
        upper = math.floor(min(support * 1.015, (resistance + 2 * stop) / 3) * 100) / 100
    if lower > upper or (upper - stop) / upper > .10:
        return failed('支撑至压力的空间不足或止损距离过大')
    shares = min(int(getattr(recommendation, 'shares', 0)),
                 suggest_add_quantity(price=upper, stop_price=stop, total_capital=total,
                                      available_capital=cash, current_value=quantity * upper,
                                      max_position_pct=cap),
                 int(cash / upper // 100) * 100,
                 int(max(0, total * cap / 100 - quantity * upper) / upper // 100) * 100)
    while shares >= 100 and shares * upper + _fee(shares * upper, 'buy', position['code']) > cash:
        shares -= 100
    if shares < 100:
        return failed('计入买入费用后，资金或仓位不足一手')
    estimate = estimate_t_round_trip(position['code'], resistance, upper, shares)
    risk = (upper - stop) * shares + estimate.buy_fee + estimate.sell_fee
    if not estimate.confirmed or risk <= 0 or estimate.expected_net_pnl < 2 * risk:
        return failed('扣除双边费用和滑点后的空间不足，不生成补仓机会')
    return dict(ready=True, lower=lower, upper=upper, stop=stop, resistance=resistance,
                shares=shares, expected_net_space=round(estimate.expected_net_pnl, 2),
                anchor_price=anchor_price or support, anchor_label=anchor_label,
                anchor_invalidation=number(anchor.get('invalidation')) or stop,
                anchor_deep_reference=number(anchor.get('deep_reference')) or 0.0,
                reason='价格须在区间内且盘中企稳确认；上方压力不是保证卖出价')


def purchase_details(position, portfolio, price, shares, window, now):
    fee = _fee(price * shares, 'buy', position['code'])
    cost = number(position.get('cost'))
    estimated = calculate_trade(position['quantity'], cost, 'buy', shares, price, fees=fee)
    average = f"{estimated['after_average_cost']:.3f}元" if cost > 0 else '暂缺（参考成本未填写）'
    after_pct = (number(position['quantity']) + shares) * price / number(portfolio['total_capital']) * 100
    anchor_price = number(window.get('anchor_price'))
    anchor_note = (
        f"锚点：{window.get('anchor_label') or '锚'} {anchor_price:.2f}"
        f"（第1/2批，第2批等缩量回踩企稳）\n"
        if anchor_price > 0 else ''
    )
    return (
        f"报价时间{now:%Y-%m-%d %H:%M:%S}｜现价{price:.2f}元；"
        f"可补区间{window['lower']:.2f}～{window['upper']:.2f}元，最高接受价{window['upper']:.2f}元，超过不追。\n"
        f"{anchor_note}"
        f"本次参考{shares}股，新增投入{price * shares:,.2f}元＋估算买入费用{fee:.2f}元；"
        f"补后参考均价{average}，补后仓位{after_pct:.1f}%。\n"
        f"失效：跌破{window['stop']:.2f}元、结构/资金/组合风险条件变化，或报价失效时暂停；当日失效不自动恢复。"
        '费用沿用程序默认假设，实际成交与费用以券商记录为准；均价下降不等于盈利。'
    )


def _completed_pair(bars, scale, now):
    latest = latest_completed_slot(now, scale, now.date().isoformat())
    valid = [item for item in bars or [] if str(item.get('timestamp', '')) <= str(latest or '')]
    if len(valid) < 2 or valid[-1].get('timestamp') != latest:
        return None
    pair = valid[-2:]
    try:
        stamps = [datetime.fromisoformat(item['timestamp']) for item in pair]
        slots = _session_slots(now.date().isoformat(), scale)
        if any(stamp.date() != now.date() for stamp in stamps):
            return None
        # 中午 11:30→13:15/13:30 是相邻交易槽位，但秒差远大于周期；
        # 用会话槽位索引判断相邻，不能用原始秒差。
        try:
            first_index = slots.index(stamps[0])
            second_index = slots.index(stamps[1])
        except ValueError:
            return None
        if second_index != first_index + 1:
            return None
        if not all(all(number(item.get(key)) > 0 for key in ('open', 'close', 'high', 'low', 'volume'))
                   and item['low'] <= min(item['open'], item['close']) <= max(item['open'], item['close']) <= item['high']
                   for item in pair):
            return None
    except (ValueError, TypeError, KeyError):
        return None
    return pair


class HoldingOpportunityTracker:
    def __init__(self, path):
        self.path = Path(path)
        self.samples = {}
        self.state = {'date': '', 'windows': {}}
        if self.path.exists():
            try:
                state = json.loads(self.path.read_text())
                if not isinstance(state, dict) or not isinstance(state.get('windows'), dict):
                    raise ValueError('价格窗口状态格式无效')
                date.fromisoformat(state.get('date', ''))
                for entry in state['windows'].values():
                    if (not isinstance(entry, dict) or number(entry.get('upper')) <= 0
                            or number(entry.get('stop')) <= 0
                            or not isinstance(entry.get('fingerprint'), str)
                            or not isinstance(entry.get('invalid', False), bool)):
                        raise ValueError('价格上限状态无效')
                self.state = state
            except (ValueError, TypeError) as error:
                raise ValueError('补仓价格窗口记录损坏，暂停提醒，需修复后重启') from error

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent,
                                             prefix='.holding-opportunity.', delete=False) as handle:
                temporary = handle.name
                json.dump(self.state, handle, ensure_ascii=False, allow_nan=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

    def reset(self, code=None):
        if code is None:
            self.samples.clear()
        else:
            self.samples.pop(code, None)

    def observe_prices(self, quotes, now):
        if self.state.get('date') != now.date().isoformat():
            return
        changed = False
        for code, entry in self.state['windows'].items():
            quote = quotes.get(code)
            if fresh_quote(quote, now) and number(quote.get('price')) <= number(entry.get('stop')):
                entry['invalid'] = True
                self.reset(code)
                changed = True
        if changed:
            self._save()

    def evaluate(self, *, code, window, fingerprint, quote, benchmark_quote, bars15,
                 bars30, benchmark_bars, flow, now):
        window = dict(window)
        outcome = dict(confirmed=False, reason='等待盘中证据', window=window)
        def reject(reason):
            self.reset(code)
            return dict(outcome, reason=reason)
        if not is_entry_session(now) or not window.get('ready'):
            return reject(window.get('reason') or '非盘中确认时段')
        date = now.date().isoformat()
        if self.state.get('date') != date:
            self.state = {'date': date, 'windows': {}}
            self.reset()
        entry = self.state['windows'].get(code)
        if entry:
            window['upper'] = min(window['upper'], entry['upper'])
            window['stop'] = max(window['stop'], number(entry.get('stop')))
            if entry.get('fingerprint') != fingerprint:
                self.reset(code)
        entry = dict(entry or {}, upper=window['upper'], stop=window['stop'], fingerprint=fingerprint)
        self.state['windows'][code] = entry
        self._save()
        if entry.get('invalid'):
            return reject('今日价格结构已失效，不自动恢复补仓')
        if not fresh_quote(quote, now) or not fresh_quote(benchmark_quote, now):
            return reject('个股或大盘报价过期/缺失')
        price = number(quote.get('price'))
        if price <= window['stop']:
            entry['invalid'] = True
            self._save()
            return reject('跌破止损，今日价格结构失效')
        if not window['lower'] <= price <= window['upper']:
            return reject('价格不在可补区间，超过最高接受价不追')
        pairs = [_completed_pair(bars15, 15, now), _completed_pair(bars30, 30, now),
                 _completed_pair(benchmark_bars, 15, now)]
        if not all(pairs):
            return reject('最新完成15/30分钟K线不足，等待确认')
        if any(pair[-1]['low'] < pair[-2]['low'] or pair[-1]['close'] < pair[-1]['open']
               or pair[-1]['close'] < pair[-2]['close'] for pair in pairs):
            return reject('个股或大盘尚未停止创新低并企稳')
        if any(pair[-1]['close'] < window['lower'] for pair in pairs[:2]):
            return reject('完成K线尚未收复有效支撑')
        if (not is_fresh(flow, now, max_age_seconds=90) or flow.key != code
                or flow.kind != 'stock' or flow.session != 'intraday' or number(flow.net_yi) <= 0):
            return reject('缺少新鲜个股资金承接证据')
        stamp = datetime.fromisoformat(f"{quote['date']}T{quote['time']}")
        samples = self.samples.setdefault(code, [])
        if samples:
            previous = samples[-1]
            if stamp <= previous['stamp'] or flow.as_of <= previous['flow_stamp']:
                return dict(outcome, reason='行情或资金样本未更新，不累计确认')
            if (stamp - previous['stamp']).total_seconds() > 90 or price < previous['price']:
                samples.clear()
        samples.append(dict(stamp=stamp, flow_stamp=flow.as_of, price=price))
        del samples[:-3]
        confirmed = (len(samples) == 3 and (stamp - samples[0]['stamp']).total_seconds() >= 120
                     and (flow.as_of - samples[0]['flow_stamp']).total_seconds() >= 120)
        return dict(outcome, confirmed=confirmed,
                    reason='盘中价格与企稳证据已确认' if confirmed else '等待三次独立确认且跨越两分钟',
                    confirmed_at=pairs[0][-1]['timestamp'])
