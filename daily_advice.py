"""Same-day advice continuity based on user-reported net position changes."""

from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from t_round_trip import estimate_t_round_trip, approved_t_estimate


def _positive_decimal(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() and number > 0 else None
    except (InvalidOperation, TypeError, ValueError):
        return None


def sale_estimate(quantity, price, cost, total_quantity):
    quantity = int(quantity)
    remaining = max(0, int(total_quantity) - quantity)
    price_value = _positive_decimal(price)
    cost_value = _positive_decimal(cost)
    if quantity <= 0 or price_value is None:
        return '有效卖出价格或数量暂缺，预计回收资金及盈亏暂缺。'
    proceeds = price_value * quantity
    text = f'按参考价{price_value:.2f}元卖出，回收资金{proceeds:,.2f}元；预计剩余{remaining}股。'
    if cost_value is None:
        return text + '参考成本暂缺，预计实现盈亏暂缺；未扣卖出费用，非实际成交记录。'
    pnl = (price_value - cost_value) * quantity
    label = '亏损' if pnl < 0 else '盈利' if pnl > 0 else '盈亏'
    remaining_pnl = (price_value - cost_value) * remaining
    remaining_label = '浮亏' if remaining_pnl < 0 else '浮盈' if remaining_pnl > 0 else '浮动盈亏'
    return (
        f'参考成本{cost_value:.3f}元；预计实现{label}{abs(pnl):,.2f}元；'
        + text
        + f'剩余仓位按同价估算{remaining_label}{abs(remaining_pnl):,.2f}元。'
        + '按持仓参考成本估算，未扣卖出费用；非实际成交记录。'
    )


@dataclass
class AdviceProposal:
    title: str
    body: str
    plan: dict
    send: bool = True
    base_plan: dict = None
    reserved_plan: dict = None
    action_quantity: int = 0


class DailyAdviceStore:
    VERSION = 1
    _locks = {}
    _locks_guard = threading.Lock()

    def __init__(self, path):
        self.path = Path(path)
        with self._locks_guard:
            self.lock = self._locks.setdefault(str(self.path.resolve()), threading.RLock())

    @staticmethod
    def _key(code, trade_date):
        return f'{date.fromisoformat(trade_date).isoformat()}|{str(code).lower()}'

    def _load(self):
        if not self.path.exists():
            return {}
        payload = json.loads(self.path.read_text(encoding='utf-8'))
        if payload.get('version') != self.VERSION or not isinstance(payload.get('plans'), dict):
            raise ValueError('当日建议记录格式无效')
        plans = payload['plans']
        for key, plan in plans.items():
            if (
                not isinstance(plan, dict)
                or plan.get('side') not in {'buy', 'sell'}
                or plan.get('key') != key
                or any(not isinstance(plan.get(field), int) or plan[field] < 0 for field in (
                    'target_quantity', 'filled_quantity', 'last_quantity',
                ))
            ):
                raise ValueError('当日建议记录内容无效')
        return plans

    def plans_for_date(self, trade_date):
        with self.lock:
            return [copy.deepcopy(plan) for plan in self._load().values() if plan.get('date') == trade_date]

    @staticmethod
    def _pending_other_buy(plans, key, trade_date):
        return any(other_key != key and plan.get('date') == trade_date and plan.get('side') == 'buy'
                   and (plan.get('delivery_pending') or plan['filled_quantity'] < plan['target_quantity'])
                   for other_key, plan in plans.items())

    def _save(self, plans):
        dates = sorted({key.split('|')[0] for key in plans})[-10:]
        plans = {key: value for key, value in plans.items() if key.split('|')[0] in dates}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode='w', encoding='utf-8', dir=self.path.parent,
                prefix='.daily_advice.', suffix='.tmp', delete=False,
            ) as handle:
                temporary = handle.name
                json.dump({'version': self.VERSION, 'plans': plans}, handle,
                          ensure_ascii=False, allow_nan=False, indent=2)
                handle.write('\n')
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            temporary = None
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)

    def commit(self, proposal):
        if proposal is None:
            return
        with self.lock:
            plans = self._load()
            current = plans.get(proposal.plan['key'])
            expected = proposal.reserved_plan if proposal.reserved_plan is not None else proposal.base_plan
            if current != expected:
                raise ValueError('建议计划已经变化，不能提交过期通知状态')
            if plans.get(proposal.plan['key']) != proposal.plan:
                plans[proposal.plan['key']] = copy.deepcopy(proposal.plan)
                self._save(plans)

    def reserve(self, proposal):
        with self.lock:
            plans = self._load()
            if plans.get(proposal.plan['key']) != proposal.base_plan or not proposal.send:
                raise ValueError('建议计划已经变化或无需重复通知，请重新评估')
            if (proposal.plan.get('side') == 'buy'
                    and self._pending_other_buy(plans, proposal.plan['key'], proposal.plan['date'])):
                raise ValueError('另有买入计划占用预算，暂停新增买入，先核对已有计划')
            pending = copy.deepcopy(proposal.plan)
            pending['previous_plan'] = plans.get(pending['key'])
            pending['delivery_pending'] = True
            plans[pending['key']] = pending
            self._save(plans)
            proposal.reserved_plan = copy.deepcopy(pending)

    def rollback(self, proposal):
        with self.lock:
            plans = self._load()
            pending = plans.get(proposal.plan['key']) or {}
            if not pending.get('delivery_pending') or pending != proposal.reserved_plan:
                return
            previous = pending.get('previous_plan')
            if previous is None:
                plans.pop(proposal.plan['key'], None)
            else:
                plans[proposal.plan['key']] = previous
            self._save(plans)
            proposal.reserved_plan = None

    def reconcile_position(self, code, trade_date, before, after):
        before, after = int(before), int(after)
        if before == after:
            return
        with self.lock:
            key = self._key(code, trade_date)
            plans = self._load()
            plan = plans.get(key)
            if plan is None:
                return
            if plan['last_quantity'] == after:
                return
            delta = after - before
            if before != plan['last_quantity']:
                plan['position_conflict'] = '持仓变化与上次记录不连续，请复核数量；不推断成交。'
                plan['position_conflict_kind'] = 'non_contiguous'
            elif (delta < 0 and plan['side'] == 'sell') or (delta > 0 and plan['side'] == 'buy'):
                if plan.get('position_conflict_kind') == 'unconfirmed_position':
                    plan.pop('position_conflict', None)
                    plan.pop('position_conflict_kind', None)
                plan['filled_quantity'] += abs(delta)
                plan['status'] = (
                    'fulfilled' if plan['filled_quantity'] >= plan['target_quantity']
                    else 'paused' if plan.get('paused_at') else 'review'
                )
            else:
                direction = '增加' if delta > 0 else '减少'
                plan['position_conflict'] = f'持仓{direction}{abs(delta)}股，与原计划方向不同，需复核。'
                plan['position_conflict_kind'] = 'opposite'
                plan['status'] = 'review'
            plan['last_quantity'] = after
            self._save(plans)

    def prepare(self, *, code, name, trade_date, title, body, quantity, cost, price, advice=None):
        with self.lock:
            key = self._key(code, trade_date)
            plans = self._load()
            existing = plans.get(key)
            advice = advice or {}
            side = advice.get('side')
            offered = max(0, int(advice.get('quantity') or 0))
            confirmed = bool(advice.get('confirmed') and side in {'buy', 'sell'} and offered > 0
                             and _positive_decimal(price) is not None)
            if side == 'buy' and self._pending_other_buy(plans, key, trade_date):
                confirmed = False
            buy_details = None
            if advice.get('kind') == 'holding_add' and confirmed:
                from holding_opportunities import number, purchase_details
                context = advice.get('buy_context') or {}
                window = context.get('window') or {}
                funding = context.get('portfolio') or {}
                confirmed = bool(
                    number(window.get('stop')) > 0
                    and number(window.get('lower')) <= number(price) <= number(window.get('upper'))
                    and number(funding.get('total_capital')) > 0
                    and number(funding.get('available_capital')) > 0
                )
                if existing and existing.get('side') == 'buy' and existing.get('kind') != 'holding_add':
                    confirmed = False
                try:
                    quoted_at = datetime.fromisoformat(context.get('quoted_at', ''))
                    confirmed = confirmed and quoted_at.date().isoformat() == trade_date
                except (TypeError, ValueError):
                    confirmed = False
                if confirmed:
                    buy_details = (purchase_details, funding, window, quoted_at)
            risk_priority = {'risk_reduce': 1, 'risk_exit': 2}
            existing_priority = risk_priority.get((existing or {}).get('kind'), 0)
            if (
                existing and existing.get('paused_at')
                and risk_priority.get(advice.get('kind'), 0) <= existing_priority
                and str(advice.get('confirmed_at') or '') <= existing['paused_at']
            ):
                confirmed = False
            if existing is None and not confirmed:
                return None
            incoming_priority = risk_priority.get(advice.get('kind'), 0) if confirmed and side == 'sell' else 0
            superseded = None
            lower_priority = existing and confirmed and incoming_priority < existing_priority
            if existing and incoming_priority > existing_priority and not existing.get('delivery_pending'):
                superseded = copy.deepcopy(existing)
                if existing['side'] != 'sell':
                    existing = None
            elif lower_priority:
                confirmed = False
                advice = {**advice, 'kind': 'wait', 'intent': 'observation'}
                side = None
            quantity = max(0, int(quantity))
            if side == 'sell':
                offered = min(offered, quantity)
                confirmed = confirmed and offered > 0
            if existing is None and not confirmed:
                return None
            plan = copy.deepcopy(existing) if existing else {
                'key': key, 'code': code, 'date': trade_date, 'name': name,
                'side': side, 'kind': advice.get('kind'), 'target_quantity': offered,
                'filled_quantity': 0, 'last_quantity': quantity, 'status': 'active',
            }
            if quantity != plan['last_quantity']:
                if not plan.get('position_conflict'):
                    plan['position_conflict'] = '持仓与建议记录不一致，请先核对持仓；不推断成交。'
                    plan['position_conflict_kind'] = 'unconfirmed_position'
            elif superseded and plan.get('position_conflict_kind') == 'advice_conflict':
                plan.pop('position_conflict', None)
                plan.pop('position_conflict_kind', None)
            verb = '减' if plan['side'] == 'sell' else '增'
            filled = plan['filled_quantity']
            execution = (
                f'按持仓反馈已{verb}{filled}股（仅确认净数量，实际成交价未知）。'
                if filled else '执行未确认，请操作后更新持仓设置。'
            )
            heading = f'{name}｜当日计划复核'
            reversal_note = '不构成买回建议。' if plan['side'] == 'sell' else '不构成卖出建议。'
            escalated = superseded is not None
            notice_field = 'last_notice_signature'
            action_quantity = 0
            if plan.get('delivery_pending'):
                plan['status'] = 'review'
                text = f'上次建议送达状态未确认，暂停操作指令，请核对通知和持仓后复核。{execution}'
            elif confirmed and not escalated and (side != plan['side'] or advice.get('kind') != plan['kind']):
                plan['status'] = 'review'
                plan['position_conflict'] = '同日建议方向或类型变化，需人工复核，不能自动恢复旧指令。'
                plan['position_conflict_kind'] = 'advice_conflict'
                text = f'新信号与此前计划方向或类型冲突，原计划暂缓，需复核，不自动反向操作。{execution}'
            elif plan.get('position_conflict'):
                plan['status'] = 'review'
                text = f"{plan['position_conflict']}原计划暂缓。{execution}"
            else:
                outstanding = max(0, plan['target_quantity'] - filled)
                if (
                    escalated and confirmed and side == 'sell'
                ):
                    plan['target_quantity'] = filled + offered
                    plan['kind'] = advice['kind']
                    outstanding = offered
                    escalated = True
                if outstanding == 0:
                    plan['status'] = 'fulfilled'
                    text = f'原计划数量已完成，不重复建议这部分数量。{execution}{reversal_note}'
                elif not confirmed:
                    matching_review = side == plan['side'] and (
                        plan['kind'] not in {'risk_reduce', 'risk_exit'}
                        or advice.get('intent') in {'risk_exit', 'stop', 'break_support'}
                        or advice.get('kind') in {'risk_reduce', 'risk_exit'}
                    )
                    if matching_review:
                        plan['status'] = 'paused'
                        if advice.get('confirmed_at'):
                            plan['paused_at'] = advice['confirmed_at']
                        text = (
                            f'此前计划首批{verb}{plan["target_quantity"]}股；当前条件未延续确认，'
                            f'未执行部分暂缓，等待重新评估；不代表风险已解除。{execution}{reversal_note}'
                        )
                        if plan['kind'] == 'holding_add' and advice.get('review_reason'):
                            text += '\n复核原因：' + str(advice['review_reason'])
                    else:
                        notice_field = 'last_observation_signature'
                        text = (
                            f'此前计划首批{verb}{plan["target_quantity"]}股。{execution}'
                            '本次仅为观察信息，不替代或撤销此前计划，不新增操作数量；'
                            f'未执行部分仍须按最新交易条件复核。{reversal_note}'
                        )
                        if lower_priority:
                            text = '方向冲突或风险级别较低，不执行新指令。' + text
                else:
                    remaining = min(offered, outstanding)
                    if plan['kind'] not in risk_priority:
                        remaining = remaining // 100 * 100
                    if side == 'sell':
                        remaining = min(remaining, quantity)
                    if existing:
                        prefix = '风险升级，调整原计划；' if escalated else (
                            '当前条件重新确认，恢复原计划；' if existing['status'] != 'active'
                            else '当前条件确认，沿用原计划；'
                        )
                        text = f'{prefix}{execution}本次最多{verb}{remaining}股，不是额外叠加原建议。'
                    else:
                        reason = '历史结构风险已确认，' if plan['kind'] == 'risk_exit' else '交易条件已确认，'
                        text = (
                            f'{reason}首批最多{verb}{remaining}股。\n{execution}'
                            '本次仅使用当日可卖数量；今日新增仓位不纳入卖出。'
                            if side == 'sell' else f'{reason}首批最多增{remaining}股。\n{execution}'
                        )
                    plan['status'] = 'active'
                    plan.pop('paused_at', None)
                    heading = f'{name}｜' + ('风险升级减仓' if escalated else '减仓计划' if side == 'sell' else '买入计划')
                    if side == 'sell':
                        text += '\n' + sale_estimate(remaining, price, cost, quantity)
                    else:
                        text += '今日新增仓位受A股T+1限制。'
                        if buy_details:
                            formatter, funding, window, quoted_at = buy_details
                            plan['buy_window'] = {key: window[key] for key in ('lower', 'upper', 'stop')}
                            text += '\n' + formatter(
                                {'code': code, 'quantity': quantity, 'cost': cost},
                                funding, float(price), remaining, window, quoted_at,
                            )
                    plan['last_max_quantity'] = remaining
                    if plan['kind'] == 't_sell':
                        estimate = estimate_t_round_trip(code, price, advice.get('rebuy_anchor'), remaining)
                        if not approved_t_estimate(estimate, remaining):
                            plan['status'] = 'paused'
                            plan['last_max_quantity'] = 0
                            heading = f'{name}｜做T暂缓'
                            text = f'按当前计划剩余股数重算，预计净收益未通过双边费用、滑点及最低收益门槛；仅观察。{execution}'
                        else:
                            text += (f'\n按本次{remaining}股测算：预计接回价{estimate.rebuy_fill_price:.2f}元，'
                                     f'双边费用及滑点后预计净收益{estimate.expected_net_pnl:.2f}元；'
                                     '不保证实际盈利，未成交不生成接回额度。')
                    elif remaining < 100 and plan['kind'] not in risk_priority:
                        plan['status'] = 'paused'
                        plan['last_max_quantity'] = 0
                        text = f'同日计划剩余数量不足一手，暂缓操作，不扩大数量凑整。{execution}'
                    if plan['status'] == 'active':
                        action_quantity = remaining
                        if plan['kind'] == 't_sell':
                            heading = f'{name}｜滚动仓做T计划'
                        elif plan['kind'] in risk_priority:
                            text += '\n这是风控处置，可涉及底仓，不以做T盈利为前提。'
            if superseded is not None:
                plan['superseded_plan'] = {field: superseded.get(field) for field in (
                    'side', 'kind', 'target_quantity', 'filled_quantity', 'status',
                )}
                heading = f'{name}｜风险升级'
                text = (f'风险升级：替代原{("买入" if superseded["side"] == "buy" else "卖出")}计划'
                        f'{superseded["target_quantity"]}股（数量反馈{superseded["filled_quantity"]}股）；'
                        '旧计划未执行部分不再沿用，不与本次股数叠加；风控可涉及底仓，不受做T盈利门槛阻挡。\n' + text)
            signature_values = [
                plan['status'], plan['side'], plan['kind'], plan['target_quantity'], filled,
                plan.get('last_max_quantity'), plan.get('position_conflict'),
                bool(confirmed and side != plan['side']),
            ]
            if plan['kind'] == 'holding_add':
                signature_values.append(plan.get('buy_window'))
            signature = json.dumps(signature_values, ensure_ascii=False)
            send = not existing or existing.get(notice_field) != signature
            plan[notice_field] = signature
            return AdviceProposal(heading, text, plan, send, copy.deepcopy(plans.get(key)), action_quantity=action_quantity)
