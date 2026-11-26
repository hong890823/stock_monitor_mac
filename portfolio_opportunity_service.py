"""Focused holding opportunity orchestration, isolated from market-risk delivery."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
import math
import subprocess
import threading

from capital_flow import fetch_stock_flow_snapshot
from holding_opportunities import HoldingOpportunityTracker, build_price_window, fresh_quote, number, purchase_details
from intraday_bars import build_timeframe_evidence
from intraday_tactics import IntradaySignal, IntradaySignalType
from observation_alerts import is_entry_session
from portfolio_addition import assess_holding
from portfolio_focus import build_focus_plan, portfolio_opportunity_fingerprint
from portfolio_priority import decision_for_result
from stock_analysis import analyze_history


class PortfolioOpportunityMixin:
    def _ensure_opportunity_runtime(self):
        if not hasattr(self, '_opportunity_lock'):
            self._opportunity_lock = threading.Lock()
            self._opportunity_next_at = None
        if not hasattr(self, '_etf_support_lock'):
            self._etf_support_lock = threading.Lock()
            self._etf_support_next_at = None
        if not hasattr(self, '_holding_entry_tracker') and not getattr(self, '_holding_entry_tracker_error', None):
            try:
                self._holding_entry_tracker = HoldingOpportunityTracker(Path(self.log_dir) / 'holding_opportunity_state.json')
            except (OSError, ValueError) as error:
                self._holding_entry_tracker_error = str(error)

    def _opportunity_snapshot_error(self, now):
        snapshot = getattr(self, '_last_addition_assessment', {}) or {}
        if snapshot.get('fingerprint') != portfolio_opportunity_fingerprint(self.portfolio):
            return '持仓或资金配置已变化，等待重新评估；旧补仓区间不作为操作指令'
        try:
            stamp = datetime.fromisoformat(snapshot.get('generated_at', ''))
            if stamp.date() != now.date() or not 0 <= (now - stamp).total_seconds() <= 35 * 60:
                return '持仓加仓评估已过期，等待本轮完整复评'
        except (ValueError, TypeError):
            return '持仓加仓评估时间缺失，等待本轮完整复评'
        if snapshot.get('error'):
            return '持仓评估异常，暂停盘中补仓'
        if snapshot.get('paused'):
            return '最新组合评估暂停新增，等待风险处理或数据补齐'
        return ''

    def _refresh_holding_focus(self, now):
        snapshot = getattr(self, '_last_addition_assessment', {}) or {}
        self._holding_focus_plan = build_focus_plan(
            self.portfolio.get('positions', []), getattr(self, '_last_portfolio_results', []),
            snapshot.get('evaluations', ()), now,
        )
        return self._holding_focus_plan

    def _maybe_check_holding_opportunities(self, now=None):
        now = now or datetime.now()
        if not getattr(self, '_opportunity_feature_enabled', False) or not is_entry_session(now):
            return
        try:
            self._ensure_opportunity_runtime()
        except (OSError, ValueError) as error:
            self._holding_opportunity_lines = ['补仓状态不可用，暂停提醒；请检查日志并修复状态文件']
            self.log(f'补仓状态加载失败: {error}', 'WARNING')
            return
        if (not self._etf_support_lock.locked()
                and (not self._etf_support_next_at or now >= self._etf_support_next_at)):
            self._etf_support_next_at = now + timedelta(seconds=60)
            threading.Thread(target=self._check_etf_support, daemon=True).start()
        if self._opportunity_lock.locked() or (self._opportunity_next_at and now < self._opportunity_next_at):
            return
        self._opportunity_next_at = now + timedelta(seconds=60)
        threading.Thread(target=self._check_holding_opportunities, daemon=True).start()

    def _check_etf_support(self, at=None):
        now = at or datetime.now()
        if not is_entry_session(now):
            return
        self._ensure_opportunity_runtime()
        if not self._etf_support_lock.acquire(blocking=False):
            return
        try:
            self._refresh_etf_support(now, realtime=at is None)
            if (getattr(self, '_etf_support_snapshot', {}) or {}).get('alerts'):
                self._opportunity_next_at = now
        except Exception as error:
            current = getattr(self, '_etf_support_snapshot', {}) or {}
            if current.get('date') == now.date().isoformat():
                # observe 已成功、只是通知/回执失败：保留承接数据，不把它
                # 改写成“数据不可用”，否则真实信号会被吞掉。
                self._etf_support_snapshot = dict(
                    current,
                    lines=list(current.get('lines') or [])
                    + ['ETF告警未送达或回执失败，承接数据保留，下一轮重试'],
                )
            else:
                self._etf_support_snapshot = dict(
                    date=now.date().isoformat(), generated_at=now.isoformat(),
                    lines=['ETF监测数据/历史基准暂不可用，不判定承接'], alerts=[])
            self.log(f'ETF监测暂不可用: {error}', 'WARNING')
        finally:
            self._etf_support_lock.release()

    def _refresh_etf_support(self, now, realtime=True):
        from etf_support_monitor import DEFAULT_ETFS, EtfSupportMonitor
        if not hasattr(self, '_etf_support_monitor'):
            self._etf_support_monitor = EtfSupportMonitor(Path(self.log_dir) / 'etf_support_state.json')
        codes = list(dict.fromkeys([item['code'] for item in DEFAULT_ETFS] + [item['benchmark'] for item in DEFAULT_ETFS]))
        with ThreadPoolExecutor(max_workers=4) as executor:
            quotes = dict(zip(codes, executor.map(self.get_stock_data, codes)))
        now = datetime.now() if realtime else now
        snapshot = self._etf_support_monitor.observe(
            {item['code']: quotes.get(item['code']) for item in DEFAULT_ETFS},
            {item['benchmark']: quotes.get(item['benchmark']) for item in DEFAULT_ETFS}, now,
        )
        self._etf_support_snapshot = snapshot
        for alert in snapshot.get('alerts', []):
            body = alert.get('message') or alert.get('body') or '\n'.join(alert.get('lines') or snapshot.get('lines', []))
            try:
                delivered = self._notify(
                    '宽基ETF异常放量承接（资金身份未确认）', body=body,
                    history={'kind': 'ETF_SUPPORT_OBSERVATION', 'source': 'etf_support',
                             'quote_date': now.date().isoformat()}, at=now,
                )
                if delivered:
                    self._etf_support_monitor.acknowledge(alert)
            except Exception as error:
                # 通知失败不能回滚已观测到的承接数据；下一轮新鲜观测再重试。
                self.log(f'ETF承接通知失败，保留观测数据: {error}', 'WARNING')

    def _opportunity_advice_allowed(self, code, advice, now):
        if not getattr(self, '_opportunity_feature_enabled', False) or not advice.get('confirmed'):
            return True
        positions = [item for item in self.portfolio.get('positions', []) if item.get('code') == code and number(item.get('quantity')) > 0]
        if not positions:
            return advice.get('side') != 'buy'
        if advice.get('side') != 'buy' and advice.get('kind') != 't_sell':
            return True
        if self._opportunity_snapshot_error(now):
            return False
        focus = getattr(self, '_holding_focus_plan', {}) or {}
        if focus.get('paused') or code not in focus.get('focus_codes', []):
            return False
        if advice.get('side') == 'buy':
            if advice.get('kind') != 'holding_add':
                return False
            context = advice.get('buy_context') or {}
            if context.get('fingerprint') != portfolio_opportunity_fingerprint(self.portfolio):
                return False
            if context.get('assessment_at') != (self._last_addition_assessment or {}).get('generated_at'):
                return False
            live = self.stock_data.get(code) or {}
            window = context.get('window') or {}
            if (not fresh_quote(live, now) or not number(window.get('lower')) <= number(live.get('price')) <= number(window.get('upper'))):
                return False
        return True

    def _pause_holding_additions(self, now, reason, except_code=None):
        store = getattr(self, '_daily_advice_store', None)
        if store is None:
            return
        for plan in store.plans_for_date(now.date().isoformat()):
            if (plan.get('kind') != 'holding_add' or plan.get('status') != 'active'
                    or plan.get('code') == except_code):
                continue
            self._notify(f"{plan['name']}｜补仓条件暂缓", body=reason, at=now,
                         history={'kind': 'HOLDING_ADD_WAIT',
                                  'code': plan['code'], 'quote_date': now.date().isoformat(),
                                  'advice': {'side': 'buy', 'kind': 'wait', 'intent': 'holding_add',
                                             'confirmed': False, 'review_reason': reason,
                                             'confirmed_at': now.strftime('%Y-%m-%d %H:%M:%S')}})

    def _holding_policy_check(self, code, position, quote, window, technical, now):
        context = self._intraday_market_context(code)
        values = context.get('values') or {}
        turnover = getattr(self, 'turnover_tracker', None)
        entry = technical.get('entry_structure') or {}
        signal = IntradaySignal(IntradaySignalType.PULLBACK, f"{position['name']}补仓复核", '普通补仓条件复核')
        checked = self._apply_intraday_trade_policy(
            signal, code, position['name'], quote['price'], technical['support'], technical['resistance'],
            now=now, buy_capacity_quantity=window['shares'], trade_date=quote['date'],
            permissions=technical.get('trade_permissions') or entry.get('trade_permissions'),
            trend=technical.get('trend_assessment') or entry.get('trend_assessment'),
            high_position=technical.get('high_position') or entry.get('high_position'),
            volume_inputs={
                'market_turnover': values.get('predicted_market_turnover'),
                'recent_market_turnovers': turnover.recent_full_day_turnovers(quote['date'], limit=5) if turnover else [],
                'stock_volume_ratio': technical.get('volume_ratio'),
                'price_change_pct': quote.get('change_pct'),
                'market_change_pct': values.get('market_change_pct'),
                'sector_change_pct': values.get('sector_change_pct'),
            }, divergence_context={'ma5': technical.get('ma5'), 'ma20': technical.get('ma20'),
                                   'reference_support': technical.get('ma20')},
        )
        return bool(checked.advice.get('confirmed') and checked.advice.get('side') == 'buy')

    def _with_live_holding_permissions(self, code, technical, quote, portfolio, now):
        from holding_permission_context import enrich_holding_permissions
        timeframe = None
        market_ok = sector_ok = False
        try:
            if not is_entry_session(now) or not fresh_quote(quote, now):
                raise ValueError('非有效盘中新鲜报价')
            benchmark = self.get_stock_data('sh000001')
            if not fresh_quote(benchmark, now):
                raise ValueError('大盘报价暂缺')
            benchmark_history = self.get_stock_analysis_history('sh000001', data_length=320)
            dates = benchmark_history['date'].astype(str).str[:10]
            previous = benchmark_history[dates < now.date().isoformat()]
            closes = [number(value) for value in previous['close'].tail(19)]
            market_ok = len(closes) == 19 and all(value > 0 for value in closes) and benchmark['price'] >= (sum(closes) + benchmark['price']) / 20
            cached = getattr(self, '_opportunity_sector_snapshot', None)
            if not cached or not 0 <= (now - cached['at']).total_seconds() <= 90:
                sectors = self.get_sector_data()
                cached = {'at': now, 'rows': sectors.get('_all') or []}
                self._opportunity_sector_snapshot = cached
            names = set(self._sectors_of_holding(code))
            matched = [row for row in cached['rows'] if row.get('name') in names]
            sector_ok = bool(matched) and any(
                row.get('change') is not None and math.isfinite(float(row['change']))
                and float(row['change']) >= 0 for row in matched
            )
            self.stock_data['sh000001'] = benchmark
            timeframe = build_timeframe_evidence(
                self._intraday_bar_fetcher(code, 15, 80, now), self._intraday_bar_fetcher(code, 30, 80, now),
                price=quote['price'], support=number(technical.get('support')),
                resistance=number(technical.get('resistance')), now=now, quote_date=quote['date'],
                reference_support=number(technical.get('ma20')), ma5=technical.get('ma5'), ma20=technical.get('ma20'),
            )
        except Exception as error:
            self.log(f'实时交易权限证据待补齐 {code}: {error}', 'WARNING')
        return enrich_holding_permissions(
            technical, timeframe=timeframe, market_ok=market_ok, sector_ok=sector_ok,
            total_capital=number(portfolio.get('total_capital')), initial_entry_pct=number(portfolio.get('initial_entry_pct', 5)),
        )

    def _check_holding_opportunities(self, at=None):
        now = at or datetime.now()
        if not is_entry_session(now):
            return
        self._ensure_opportunity_runtime()
        if not self._opportunity_lock.acquire(blocking=False):
            return
        self._holding_opportunity_at = now.isoformat()
        try:
            now = at or datetime.now()
            if getattr(self, '_holding_entry_tracker_error', None):
                self._holding_opportunity_lines = ['补仓价格状态不可用，暂停补仓提醒；请修复状态文件后重启']
                self._pause_holding_additions(now, self._holding_opportunity_lines[0])
                return
            error = self._opportunity_snapshot_error(now)
            if error:
                self._holding_opportunity_lines = [error]
                self._holding_entry_tracker.reset()
                self._pause_holding_additions(now, error)
                return
            snapshot = self._last_addition_assessment
            portfolio = deepcopy(self.portfolio)
            fingerprint = portfolio_opportunity_fingerprint(portfolio)
            positions = {item['code']: item for item in portfolio.get('positions', []) if number(item.get('quantity')) > 0}
            codes = list(dict.fromkeys(list(positions) + ['sh000001']))
            with ThreadPoolExecutor(max_workers=4) as executor:
                quotes = dict(zip(codes, executor.map(self.get_stock_data, codes)))
            now = at or datetime.now()
            self._holding_entry_tracker.observe_prices(quotes, now)
            results = []
            source_results = {item.get('code'): item for item in getattr(self, '_last_portfolio_results', [])}
            for code in positions:
                quote = quotes.get(code)
                if fresh_quote(quote, now) and code in source_results:
                    results.append(dict(source_results[code], price=quote['price'], trade_date=quote['date']))
            focus = build_focus_plan(list(positions.values()), results, snapshot.get('evaluations', ()), now)
            self._holding_focus_plan = focus
            if snapshot.get('paused') or focus['paused'] or not fresh_quote(quotes.get('sh000001'), now):
                self._holding_opportunity_lines = ['组合风险或实时行情未完成核实，暂停新增；个股评估仅观察']
                self._holding_entry_tracker.reset()
                self._pause_holding_additions(now, self._holding_opportunity_lines[0])
                return
            self.stock_data.update({code: quote for code, quote in quotes.items() if quote})
            store = getattr(self, '_daily_advice_store', None)
            if store is None or getattr(self, '_daily_advice_state_failed', False):
                self._holding_opportunity_lines = ['同日计划状态不可用，不生成补仓指令']
                return
            plans = store.plans_for_date(now.date().isoformat())
            if any(plan.get('side') == 'buy' and plan.get('kind') != 'holding_add'
                   and (plan.get('delivery_pending') or plan.get('filled_quantity', 0) < plan.get('target_quantity', 0))
                   for plan in plans):
                self._holding_opportunity_lines = ['已有计划包含其他买入类型，先核对资金占用，不叠加补仓']
                self._holding_entry_tracker.reset()
                self._pause_holding_additions(now, self._holding_opportunity_lines[0])
                return
            outstanding = {plan['code'] for plan in plans if plan.get('side') == 'buy'
                           and (plan.get('delivery_pending') or plan.get('filled_quantity', 0) < plan.get('target_quantity', 0))}
            sell_codes = {plan['code'] for plan in plans if plan.get('side') == 'sell'}
            lines = []
            candidate = None
            benchmark_history = self.get_stock_analysis_history('sh000001', data_length=320) if focus['focus_codes'] else None
            for code in focus['focus_codes']:
                position = positions[code]
                if code in sell_codes or (outstanding and code not in outstanding):
                    lines.append(f"{position['name']}：先核对当日已有计划，不叠加或反向新增")
                    continue
                item = (snapshot.get('inputs') or {}).get(code)
                if item is None:
                    lines.append(f"{position['name']}：加仓输入暂缺")
                    continue
                try:
                    quote = quotes[code]
                    technical = analyze_history(item.daily_history, code, position['name'], live_data=quote,
                                                benchmark_history=benchmark_history)
                    technical = self._with_live_holding_permissions(code, technical, quote, portfolio, now)
                    entry = technical.get('entry_structure') or {}
                    for key in ('trend_assessment', 'high_position', 'trade_permissions'):
                        if key not in technical and key in entry:
                            technical[key] = entry[key]
                    current = replace(item, price=quote['price'], technical=technical)
                    recommendation = assess_holding(current, now)
                    funding = dict(portfolio, total_capital=current.total_capital,
                                   available_capital=current.available_capital, max_position_pct=current.max_position_pct)
                    window = build_price_window(position, funding, recommendation, technical)
                    if not window['ready']:
                        self._holding_entry_tracker.reset(code)
                        lines.append(f"{position['name']}：{window['reason']}")
                        continue
                    evidence = self._holding_entry_tracker.evaluate(
                        code=code, window=window, fingerprint=fingerprint, quote=quote,
                        benchmark_quote=quotes['sh000001'],
                        bars15=self._intraday_bar_fetcher(code, 15, 80, now),
                        bars30=self._intraday_bar_fetcher(code, 30, 80, now),
                        benchmark_bars=self._intraday_bar_fetcher('sh000001', 15, 80, now),
                        flow=fetch_stock_flow_snapshot(
                            code,
                            turnover_yi=(
                                float((quote or {}).get("turnover") or 0) / 1e8
                                if quote else None
                            ),
                        ),
                        now=at or datetime.now(),
                    )
                    window = evidence['window']
                    lines.append(f"{position['name']}：{evidence['reason']}｜观察区间{window['lower']:.2f}～{window['upper']:.2f}元；非操作指令")
                    if evidence['confirmed'] and candidate is None:
                        if self._holding_policy_check(code, position, quote, window, technical, at or datetime.now()):
                            candidate = (code, window, evidence['confirmed_at'], funding, quote['price'],
                                         technical.get('support_valid'))
                        else:
                            lines.append(f"{position['name']}：既有盘中交易门控未通过，不发送补仓指令")
                except Exception as error:
                    self._holding_entry_tracker.reset(code)
                    lines.append(f"{position['name']}：盘中证据不可用，等待复核")
                    self.log(f'补仓证据获取失败 {code}: {error}', 'WARNING')
            self._holding_opportunity_lines = lines or ['暂无通过严格检查的重点补仓候选']
            self._pause_holding_additions(now, '本轮价格或企稳条件未延续确认', except_code=candidate[0] if candidate else None)
            if candidate is None:
                return
            code, window, confirmed_at, funding, confirmed_price, support_valid = candidate
            quote = self.get_stock_data(code)
            checked_at = at or datetime.now()
            if (fingerprint != portfolio_opportunity_fingerprint(self.portfolio)
                    or snapshot is not self._last_addition_assessment
                    or self._opportunity_snapshot_error(checked_at)
                    or not all(fresh_quote(value, checked_at) for value in quotes.values())
                    or not fresh_quote(quote, checked_at)
                    or number(quote.get('price')) < confirmed_price
                    or not window['lower'] <= number(quote.get('price')) <= window['upper']):
                self._holding_entry_tracker.reset(code)
                self._pause_holding_additions(checked_at, '送达前价格、持仓或数据状态变化，暂停原机会')
                return
            self.stock_data[code] = quote
            context = dict(fingerprint=fingerprint, window=window, assessment_at=snapshot.get('generated_at'),
                           portfolio={key: funding.get(key) for key in ('total_capital', 'available_capital', 'max_position_pct')},
                           quoted_at=f"{quote['date']} {quote['time']}")
            advice = dict(side='buy', kind='holding_add', intent='add', quantity=window['shares'],
                          confirmed=True, confirmed_at=confirmed_at, buy_context=context)
            self._notify(f"{positions[code]['name']}｜重点持仓补仓机会", body=purchase_details(
                positions[code], funding, quote['price'], window['shares'], window, checked_at), at=checked_at,
                history={'kind': 'HOLDING_ADD', 'code': code, 'quote_date': quote['date'],
                         'price': quote['price'], 'advice': advice,
                         'support_valid': support_valid})
        except Exception as error:
            if getattr(self, '_holding_entry_tracker', None):
                self._holding_entry_tracker.reset()
            self._holding_opportunity_lines = ['盘中补仓复核异常，暂停新提醒；请检查日志']
            self.log(f'盘中重点持仓监测失败: {error}', 'WARNING')
            try:
                self._pause_holding_additions(at or datetime.now(), '本轮关键数据不可用，原补仓条件待复核')
            except Exception as pause_error:
                self.log(f'补仓计划暂缓记录失败: {pause_error}', 'WARNING')
        finally:
            self._opportunity_lock.release()

    def _opportunity_display_lines(self, now=None):
        now = now or datetime.now()
        lines = []
        error = self._opportunity_snapshot_error(now)
        if error:
            lines.append(error)
        else:
            focus = getattr(self, '_holding_focus_plan', {}) or self._refresh_holding_focus(now)
            lines.extend(focus.get('lines', []))
            try:
                stamp = datetime.fromisoformat(getattr(self, '_holding_opportunity_at', ''))
                current = stamp.date() == now.date() and 0 <= (now - stamp).total_seconds() <= 90
            except (ValueError, TypeError):
                current = False
            if current:
                lines.append(f'盘中确认截至{stamp:%H:%M:%S}（窗口是观察范围，不是挂单指令）')
                lines.extend(getattr(self, '_holding_opportunity_lines', []))
            else:
                lines.append('盘中确认状态已过期或尚未采集，等待新鲜证据；不沿用旧确认')
        snapshot = getattr(self, '_etf_support_snapshot', {}) or {}
        if snapshot.get('date') == now.date().isoformat():
            lines.append(f"ETF监测截至{snapshot.get('generated_at') or '时间待核实'}（非实时成交指令）")
            lines.extend(snapshot.get('lines', []))
        else:
            lines.append('ETF承接监测：等待盘中采集及历史同时间段基准')
        ledger = getattr(self, '_trade_ledger', None)
        if ledger and not getattr(self, '_trade_ledger_error', None):
            rows = ledger.transaction_log_entries()
            known = [row for row in rows if row.kind == '卖出' and row.pnl_status == '完整' and row.realized_pnl is not None]
            unknown = [row for row in rows if row.kind == '卖出' and row.pnl_status != '完整']
            if known:
                lines.append(f"账本可核算卖出累计已实现盈亏（含登记费用）{sum(row.realized_pnl for row in known):+,.2f}元；非全部认定为做T收益")
            if unknown or not known:
                lines.append('未登记完整成交/费用或有手工数量调整的部分，滚动已实现收益不可核实')
        return lines

    def show_opportunity_report(self, _=None):
        now = datetime.now()
        text = '\n'.join([f'重点持仓与盘中机会｜查看时间{now:%Y-%m-%d %H:%M:%S}',
                          '状态与报价有时效性；仅提醒，不自动下单。', *self._opportunity_display_lines(now)])
        path = Path(self.log_dir) / '_holding_opportunities.txt'
        try:
            path.write_text(text, encoding='utf-8')
            subprocess.Popen(['open', '-a', 'TextEdit', str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as error:
            self._alert('盘中机会报告', str(error))
