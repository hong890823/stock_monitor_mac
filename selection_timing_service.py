"""独立候选发现调度与首板观察通知编排。"""

from datetime import datetime, timedelta
import threading

from first_board_reclaim import FirstBoardReclaimTracker, first_board_observation_day
from observation_alerts import _fresh_quote, is_entry_session
from observation_pool import completed_bars


class SelectionTimingMixin:
    LIMIT_POOL_REFRESH_SECONDS = 300
    FIRST_BOARD_SAMPLE_SECONDS = 60

    def _init_selection_timing(self):
        self._limit_pool_lock = threading.Lock()
        self._limit_pool_next_at = None
        self._first_board_lock = threading.Lock()
        self._first_board_next_at = None
        self._first_board_tracker = FirstBoardReclaimTracker()
        self._first_board_context_date = None
        self._first_board_context_retry_date = None
        self._first_board_benchmark = []

    def _maybe_refresh_limit_pool(self, now=None):
        now = now or datetime.now()
        if not self._is_market_open(now) or not self._quotes_are_for_today(now):
            return
        if not hasattr(self, '_limit_pool_lock'):
            self._init_selection_timing()
        if self._limit_pool_next_at and now < self._limit_pool_next_at:
            return
        if not self._limit_pool_lock.acquire(blocking=False):
            return
        self._limit_pool_next_at = now + timedelta(seconds=self.LIMIT_POOL_REFRESH_SECONDS)
        try:
            threading.Thread(target=self._refresh_limit_pool, args=(now,), daemon=True).start()
        except Exception:
            self._limit_pool_lock.release()
            raise

    def _refresh_limit_pool(self, now):
        try:
            self.get_limit_stocks(at=now)
        except Exception as error:
            self.log(f'独立涨跌停池刷新失败，保留缓存：{error}', 'WARNING')
        finally:
            self._limit_pool_lock.release()

    def _maybe_check_first_board_reclaim(self, now=None):
        now = now or datetime.now()
        if not hasattr(self, '_first_board_lock'):
            self._init_selection_timing()
        if not is_entry_session(now):
            return
        if self._first_board_lock.locked():
            return
        if self._first_board_next_at and now < self._first_board_next_at:
            return
        self._first_board_next_at = now + timedelta(seconds=self.FIRST_BOARD_SAMPLE_SECONDS)
        threading.Thread(target=self._check_first_board_reclaim_alerts, daemon=True).start()

    def _check_first_board_reclaim_alerts(self, at=None):
        now = at or datetime.now()
        if not self._first_board_lock.acquire(blocking=False):
            return
        tracker = self._first_board_tracker
        try:
            pool = self.observation_pool
            with self._observation_refresh_lock:
                try:
                    pool.flush_first_board_receipts()
                except Exception as error:
                    # 回执落盘失败只影响去重持久化，不能连带停掉后续首板检测。
                    self.log(f'首板回执落盘失败，稍后重试：{error}', 'WARNING')
                codes = [record['code'] for record in pool.active_records()
                         if record.get('first_board_date') and record.get('limit_streak') == 1
                         and record.get('strategy') in {'LEADER', 'LIMIT_UP_CONTINUATION'}]
            if (not is_entry_session(now) or pool.load_error
                    or not pool.config.get('candidate_alerts_enabled', True)):
                tracker.reset()
                return
            if not codes:
                tracker.reset()
                return
            today = now.date().isoformat()
            if self._first_board_context_date != today:
                rows = self.get_stock_analysis_history('sh000001', data_length=400).to_dict('records')
                self._first_board_benchmark = completed_bars(rows, now)
                self._first_board_context_date = today
            benchmark = self._first_board_benchmark
            market, _ = _fresh_quote(self.get_stock_data('sh000001'), at or datetime.now())
            if not benchmark or abs(market['prev_close'] / benchmark[-1]['close'] - 1) > 0.01:
                context_day = (at or datetime.now()).date().isoformat()
                if self._first_board_context_retry_date != context_day:
                    self._first_board_context_retry_date = context_day
                    self._first_board_context_date = None
                raise ValueError('大盘日线与当前昨收不一致，无法确定首板观察交易日')
            sessions = [bar['date'] for bar in benchmark]
            for code in codes:
                try:
                    # 先用指数交易日算出观察天数，窗口外直接跳过，避免每分钟为
                    # 已经过期很久的首板候选逐只请求实时行情。
                    with self._observation_refresh_lock:
                        probe_at = at or datetime.now()
                        today = probe_at.date().isoformat()
                        record = pool.records.get(code)
                        if not record:
                            tracker.reset(code)
                            continue
                        age = first_board_observation_day(record, sessions, today)
                        if age not in (1, 2, 3):
                            tracker.reset(code)
                            # 节假日缺口无法通过重取历史补齐；同一天最多重取一次，
                            # 否则会每分钟请求一次 400 根指数日线。
                            if (age is None
                                    and record.get('first_board_date', '') < today
                                    and self._first_board_context_retry_date != today):
                                self._first_board_context_retry_date = today
                                self._first_board_context_date = None
                            continue
                    quote = self.get_stock_data(code)
                    with self._observation_refresh_lock:
                        # 等锁/取价可能跨过午休或收盘；拿到锁后必须重新读取时钟，
                        # 否则会把 11:24 的样本当成 11:29 的盘中信号。
                        checked_at = at or datetime.now()
                        record = pool.records.get(code)
                        if not record:
                            tracker.reset(code)
                            continue
                        alert = tracker.evaluate(
                            record=record, quote=quote, now=checked_at,
                            observation_day=age,
                        )
                        if not alert or not pool.candidate_alerts_allowed(checked_at):
                            continue
                        sent = self._notify(
                            alert['title'], alert['subtitle'], alert['body'], level='info', at=checked_at,
                            history=dict(kind=alert['kind'], code=code, quote_date=alert['date'],
                                         name=alert['name'], category='机会观察',
                                         price=alert['price'], evidence=alert['evidence']),
                        )
                        if sent:
                            delivery_status = "record_only" if sent == "record_only" else "sent"
                            tracker.acknowledge(alert)
                            pool.record_first_board_alert(alert, delivery_status=delivery_status)
                            verb = "仅记录" if delivery_status == "record_only" else "已发送"
                            self.log(f"首板观察{verb}：{code} {alert['evidence']}", 'INFO')
                except Exception as error:
                    tracker.reset(code)
                    self.log(f'首板观察暂缓 {code}：{error}', 'WARNING')
        except Exception as error:
            tracker.reset()
            self.log(f'首板观察检测失败：{error}', 'WARNING')
        finally:
            self._first_board_lock.release()
