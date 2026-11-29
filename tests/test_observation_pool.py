from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from observation_pool import ObservationPool


def _hit(source="strict", name="测试股份"):
    return {"code": "sh600001", "name": name, "price": 10.0, "source": source}


def _bars(end="2026-10-14", kind="pullback"):
    end_date = datetime.fromisoformat(end)
    dates = []
    while len(dates) < 65:
        if end_date.weekday() < 5:
            dates.append(end_date.strftime("%Y-%m-%d"))
        end_date -= timedelta(days=1)
    dates.reverse()
    bars = []
    for index, date in enumerate(dates):
        close = 10 + index * 0.02 if kind == "pullback" else 10.0
        bars.append({"date": date, "open": close, "high": close + 0.3,
                     "low": close - 0.3, "close": close,
                     "volume": 60 if kind == "pullback" and index >= 60 else 100})
    if kind == "weak":
        for bar in bars[-3:]:
            bar.update(open=8, close=8, low=7.8, high=8.2)
    return bars


def _high_break_bars(end="2026-10-14"):
    bars = _bars(end, "neutral")
    for index in range(len(bars) - 6, len(bars)):
        progress = index - (len(bars) - 6)
        close = 18.4 + progress * 0.35
        bars[index].update(
            open=close - 0.1,
            high=close + 0.15,
            low=close - 0.15,
            close=close,
            volume=100 + progress * 10,
        )
    bars[-1].update(open=19.1, high=19.15, low=18.85, close=19.0, volume=260)
    return bars


def _declining_bars(end="2026-10-14"):
    """持续下行、从未站上80日突破参考位的普通候选。"""
    bars = _bars(end, "neutral")
    for index, bar in enumerate(bars):
        close = 12.0 - index * 0.03
        bar.update(
            open=close, high=close + 0.1, low=close - 0.1,
            close=close, volume=100,
        )
    return bars


class ObservationPoolTests(unittest.TestCase):
    def review(self, pool, date="2026-10-14", kind="pullback", hits=None, benchmark=True):
        bars = _bars(date, kind)
        return pool.review(hits or [], datetime.fromisoformat(date + "T18:00"),
                           histories={"sh600001": bars},
                           benchmark=_bars(date) if benchmark else [])

    def test_repeated_strict_hits_without_daily_data_never_promote(self):
        pool = ObservationPool()
        pool.review([_hit("strict")], datetime(2026, 10, 13, 18))
        pool.review([_hit("strict")], datetime(2026, 10, 14, 18))
        self.assertEqual(pool.records["sh600001"]["status"], "observing")
        self.assertEqual(pool.records["sh600001"]["observation_days"], 0)

    def test_breakout_failure_is_not_applied_to_plain_candidates(self):
        pool = ObservationPool()
        pool.review(
            [_hit("relaxed")], datetime(2026, 10, 14, 18),
            histories={"sh600001": _declining_bars()},
            benchmark=_bars("2026-10-14"),
        )
        record = pool.records["sh600001"]
        kinds = {item["kind"] for item in record["risk_facts"]}
        self.assertNotIn("BREAKOUT_FAILED", kinds)
        self.assertNotIn("突破失败", record["reason"])
        self.assertEqual(record["strong_state"], "NOT_STRONG")

    def test_breakout_failure_is_kept_for_strong_source(self):
        pool = ObservationPool()
        pool.review(
            [_hit("strong")], datetime(2026, 10, 14, 18),
            histories={"sh600001": _declining_bars()},
            benchmark=_bars("2026-10-14"),
        )
        record = pool.records["sh600001"]
        kinds = {item["kind"] for item in record["risk_facts"]}
        self.assertIn("BREAKOUT_FAILED", kinds)

    def test_ordinary_candidate_promotes_after_two_complete_days(self):
        # 文档《选股持续观察池》状态规则：日线候选 = 至少两个完整交易日 +
        # entry.can_buy + 大盘过滤；不得隐含要求强势延续来源（否则普通命中永不晋级）
        pool = ObservationPool()
        self.review(pool, "2026-10-13", hits=[_hit()])
        first_day = pool.records["sh600001"]
        self.assertEqual(first_day["observation_days"], 1)
        self.assertEqual(first_day["status"], "observing")
        self.assertIn("未满2个完整交易日", first_day["reason"])

        self.review(pool)
        record = pool.records["sh600001"]
        self.assertEqual(record["observation_days"], 2)
        self.assertEqual(record["status"], "ready")
        self.assertTrue(record["can_enter"])
        self.assertGreater(record["stop_price"], 0)

    def test_daily_ready_does_not_require_intraday_permissions(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-13", hits=[_hit("strong")])
        self.review(pool)
        record = pool.records["sh600001"]
        self.assertEqual(record["status"], "ready")
        self.assertTrue(record["can_enter"])
        self.assertFalse(record["trade_permissions"]["allow_normal_buy"])
        self.assertEqual(record["continuation_hold"]["state"], "HOLD_CONTINUATION")

    def test_dynamic_risk_removes_sticky_normal_buy_permission(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-13", hits=[_hit("strong")])
        pool.records["sh600001"]["trade_permissions"]["allow_normal_buy"] = True
        pool.review(
            [],
            datetime(2026, 10, 14, 18),
            histories={"sh600001": _high_break_bars()},
            benchmark=_bars("2026-10-14"),
        )
        self.assertFalse(
            pool.records["sh600001"]["trade_permissions"]["allow_normal_buy"]
        )

    def test_high_bias_ma5_break_risk_downgrades_candidate(self):
        pool = ObservationPool()
        bars = _high_break_bars()
        pool.review(
            [_hit("strong")],
            datetime(2026, 10, 14, 18),
            histories={"sh600001": bars},
            benchmark=_bars("2026-10-14"),
        )
        record = pool.records["sh600001"]
        self.assertFalse(record["can_enter"])
        self.assertEqual(record["strong_state"], "M5_BREAK_RISK")
        self.assertEqual(record["risk_line"], "MA5")
        self.assertGreater(record["risk_price"], record["price"])
        self.assertIn("风险", record["reason"])
        self.assertEqual(record["continuation_hold"]["state"], "BREAK_DEFENSE")

    def test_same_bar_on_weekend_and_same_day_does_not_count_twice(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-16", hits=[_hit()])
        for at in (datetime(2026, 10, 16, 23), datetime(2026, 10, 17, 18), datetime(2026, 10, 18, 18)):
            pool.review([], at, histories={"sh600001": _bars("2026-10-16")},
                        benchmark=_bars("2026-10-16"))
        record = pool.records["sh600001"]
        self.assertEqual(record["observation_days"], 1)
        self.assertEqual(len(record["history"]), 1)
        self.assertEqual(record["status"], "observing")

    def test_weekend_review_uses_latest_completed_trading_bar_date(self):
        pool = ObservationPool()
        bars = _bars("2026-10-23")

        pool.review(
            [_hit("limit", "周末涨停股")],
            datetime(2026, 10, 25, 20, 30),
            histories={"sh600001": bars},
            benchmark=_bars("2026-10-23"),
        )

        record = pool.records["sh600001"]
        self.assertEqual(record["first_observed_date"], "2026-10-23")
        self.assertEqual(record["last_reviewed_date"], "2026-10-23")
        self.assertEqual(record["data_status"], "已复核")
        self.assertEqual(record["history"][0]["date"], "2026-10-23")

    def test_intraday_limit_hit_is_observed_today_without_counting_incomplete_bar(self):
        pool = ObservationPool()
        bars = _bars("2026-10-14")

        pool.review(
            [_hit("limit", "盘中涨停股")],
            datetime(2026, 10, 14, 10, 30),
            histories={"sh600001": bars},
            benchmark=_bars("2026-10-14"),
        )

        record = pool.records["sh600001"]
        self.assertEqual(record["first_observed_date"], "2026-10-14")
        self.assertEqual(record["observation_days"], 0)
        self.assertEqual(record["history"], [])

    def test_incomplete_current_bar_cannot_promote(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-13", hits=[_hit()])
        pool.review([], datetime(2026, 10, 14, 11),
                    histories={"sh600001": _bars()}, benchmark=_bars())
        self.assertEqual(pool.records["sh600001"]["observation_days"], 1)
        self.assertEqual(pool.records["sh600001"]["status"], "observing")

    def test_fetch_failure_does_not_eliminate_or_age_records(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-13", hits=[_hit()])
        for day in (14, 15):
            pool.review([], datetime(2026, 10, day, 18), histories={})
        record = pool.records["sh600001"]
        self.assertEqual(record["observation_days"], 1)
        self.assertEqual(record["status"], "observing")
        self.assertIn("待复核", record["data_status"])

    def test_missing_benchmark_blocks_promotion(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-13", hits=[_hit()])
        self.review(pool, benchmark=False)
        record = pool.records["sh600001"]
        self.assertNotEqual(record["state"], "BUY_CANDIDATE")
        self.assertFalse(record["can_enter"])
        self.assertIn("待复核", record["data_status"])
        self.assertIn("大盘", record["reason"])

    def test_missing_benchmark_does_not_expire_a_valid_structure_on_day_five(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-12", hits=[_hit()])
        self.review(pool, "2026-10-16", benchmark=False)
        record = pool.records["sh600001"]
        self.assertNotEqual(record["state"], "BUY_CANDIDATE")
        self.assertNotEqual(record["state"], "ELIMINATED")
        self.assertFalse(record["can_enter"])
        self.assertIn("待复核", record["data_status"])

    def test_terminal_record_requires_five_new_bars_and_a_fresh_hit_to_reenter(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-12", "neutral", hits=[_hit()])
        record = pool.records["sh600001"]
        record.update(status="eliminated", state="ELIMINATED", closed_date="2026-10-13")
        self.review(pool, "2026-10-19", hits=[_hit("strict")])
        self.assertEqual(pool.records["sh600001"]["status"], "eliminated")
        self.review(pool, "2026-10-23", hits=[_hit("strict")])
        record = pool.records["sh600001"]
        self.assertEqual(record["status"], "observing")
        self.assertEqual(record["observation_days"], 1)
        self.assertEqual(record["previous_rounds"][0]["status"], "eliminated")

    def test_report_is_compact_and_contains_current_status(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-13", hits=[_hit()])
        self.review(pool)
        report = pool.report()
        self.assertIn("一、当前状态", report)
        self.assertIn("三、复核口径", report)
        self.assertIn("持续观察池", report)
        self.assertIn("确认", report)

    def test_three_complete_weak_days_eliminate_and_keep_reason(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-13", "weak", hits=[_hit()])
        self.review(pool, "2026-10-14", "weak")
        self.review(pool, "2026-10-15", "weak")
        record = pool.records["sh600001"]
        self.assertEqual(record["status"], "eliminated")
        self.assertIn("趋势", record["reason"])
        self.assertIn("淘汰", record["eliminated_reason"])

    def test_ten_unconfirmed_bars_eliminate_even_if_original_rule_still_hits(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-12", "neutral", hits=[_hit("strict")])
        self.review(pool, "2026-10-23", "neutral", hits=[_hit("strict")])
        record = pool.records["sh600001"]
        self.assertEqual(record["observation_days"], 10)
        self.assertEqual(record["status"], "eliminated")
        self.assertIn("10", record["reason"])

    def test_ready_record_is_downgraded_when_structure_disappears(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-13", hits=[_hit()])
        self.review(pool)
        self.review(pool, "2026-10-15", "neutral")
        self.assertEqual(pool.records["sh600001"]["state"], "NEAR_ENTRY")

    def test_watch_risk_pauses_promotion_without_resetting_rounds(self):
        # 周线转弱属于观察级证据：降一档待确认，但不清空已累计轮次。
        # 只有确定性破位（有效跌破M20等）才允许清零并重新等待。
        pool = ObservationPool()
        self.review(pool, "2026-10-13", hits=[_hit()])
        self.review(pool)
        self.assertEqual(pool.records["sh600001"]["state"], "BUY_CANDIDATE")

        weak_snapshot = {
            "code": "sh600001", "name": "测试股份", "as_of": "2026-10-15",
            "weekly_trend": "WEAK", "monthly_trend": "UP",
        }
        pool.review(
            [],
            datetime(2026, 10, 15, 18),
            histories={"sh600001": _bars("2026-10-15")},
            benchmark=_bars("2026-10-15"),
            candidate_evidence={
                "sh600001": {"technical_trend_snapshot": weak_snapshot},
            },
        )
        demoted = pool.records["sh600001"]
        self.assertEqual(demoted["state"], "NEAR_ENTRY")
        self.assertEqual(demoted["confirmation_rounds"], 2)
        self.assertIsNone(demoted.get("entry_confirmed_at"))
        self.assertIn("保留确认轮次", demoted["reason"])
        self.assertIn("周线转弱", demoted["reason"])

    def test_st_name_eliminates_without_waiting_for_history(self):
        pool = ObservationPool()
        self.review(pool, "2026-10-13", hits=[_hit()])
        pool.review([], datetime(2026, 10, 14, 18), names={"sh600001": "*ST测试"})
        self.assertEqual(pool.records["sh600001"]["status"], "eliminated")
        self.assertIn("ST", pool.records["sh600001"]["reason"])

    def test_st_elimination_survives_reload(self):
        # ST 淘汰必须同步写 state：_normalize_record 加载时按 state 反算 status，
        # 只改 status 不改 state 会让 ST 记录重启后“复活”回观察中
        with TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            pool = ObservationPool(state_path=path)
            self.review(pool, "2026-10-13", hits=[_hit()])
            pool.review(
                [], datetime(2026, 10, 14, 18),
                histories={"sh600001": _bars("2026-10-13")},
                benchmark=_bars("2026-10-13"),
                names={"sh600001": "*ST测试"},
            )
            self.assertEqual(pool.records["sh600001"]["status"], "eliminated")

            reloaded = ObservationPool(state_path=path)
            record = reloaded.records["sh600001"]
            self.assertEqual(record["status"], "eliminated")
            self.assertEqual(record["state"], "ELIMINATED")
            self.assertFalse(record["status"] in ObservationPool.ACTIVE_STATUSES)

    def test_breakout_reference_uses_scanner_window_not_full_history(self):
        # 入池扫描约用120个自然日（~80根）判定强势；复核端若用全部400根的
        # 历史最高收盘当参考位，正常回踩会被判 REJECTED_BREAKOUT 误淘汰
        from strong_continuation_policy import (
            BREAKOUT_REFERENCE_LOOKBACK,
            breakout_reference_from_closes,
        )
        closes = [10.0] * (BREAKOUT_REFERENCE_LOOKBACK + 10)
        closes[-6] = 4.27          # 窗口外的远期高点不应成为参考位
        closes[-(BREAKOUT_REFERENCE_LOOKBACK // 2)] = 12.0  # 窗口内的真实前高
        self.assertAlmostEqual(breakout_reference_from_closes(closes), 12.0)
        self.assertIsNone(breakout_reference_from_closes([10.0, 10.1, 10.2]))

    def test_nonfinite_or_invalid_bar_is_pending_not_a_signal(self):
        for bad_price in (float("inf"), float("nan"), -1):
            with self.subTest(price=bad_price):
                pool = ObservationPool()
                bars = _bars()
                bars[-1]["close"] = bad_price
                pool.review([_hit()], datetime(2026, 10, 14, 18),
                            histories={"sh600001": bars}, benchmark=_bars())
                self.assertEqual(pool.records["sh600001"]["observation_days"], 0)
                self.assertIn("待复核", pool.records["sh600001"]["data_status"])

    def test_state_roundtrip_keeps_sources_and_does_not_double_count(self):
        with TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "pool.json"
            pool = ObservationPool(path)
            self.review(pool, "2026-10-13", hits=[_hit("relaxed"), _hit("strict")])
            restored = ObservationPool(path)
            self.review(restored, "2026-10-13")
            record = restored.records["sh600001"]
            self.assertEqual(record["observation_days"], 1)
            self.assertEqual(set(record["sources"]), {"strict", "relaxed"})
            self.assertEqual(len(record["history"]), 1)

    def test_failed_atomic_write_preserves_previous_file_and_surfaces_error(self):
        with TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "pool.json"
            pool = ObservationPool(path)
            self.review(pool, "2026-10-13", hits=[_hit()])
            original = path.read_text()
            with patch("observation_pool.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    self.review(pool)
            self.assertEqual(path.read_text(), original)
            self.assertEqual(pool.records["sh600001"]["observation_days"], 1)

    def test_corrupt_state_is_reported_without_overwriting_it(self):
        with TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "pool.json"
            path.write_text('{"records":')
            pool = ObservationPool(path)
            self.assertTrue(pool.load_error)
            with self.assertRaises(ValueError):
                pool.review([_hit()], datetime(2026, 10, 14, 18))
            self.assertEqual(path.read_text(), '{"records":')


class EntryAlertReviewReceiptTests(unittest.TestCase):
    """买点回执尾盘复核字段（2026-11-30）：review_status 系列读写与幂等。"""

    def _pool_with_receipt(self, path=None):
        pool = ObservationPool(path)
        pool.review([_hit()], datetime(2026, 10, 12, 18),
                    histories={"sh600001": _bars("2026-10-12")},
                    benchmark=_bars("2026-10-12"))
        pool.review([], datetime(2026, 10, 13, 18),
                    histories={"sh600001": _bars("2026-10-13")},
                    benchmark=_bars("2026-10-13"))
        record = pool.records["sh600001"]
        pool.record_entry_alert({
            "code": "sh600001", "name": "测试股份",
            "first_observed_date": record["first_observed_date"],
            "date": "2026-10-14", "at": "2026-10-14T10:05:00",
            "stop_price": 10.5,
        })
        return pool

    def test_record_entry_alert_review_writes_fields_and_is_idempotent(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            pool = self._pool_with_receipt(path)
            saved = pool.record_entry_alert_review(
                "sh600001", status="invalidated", reason="测试理由",
                at="2026-10-14T15:10:00", close=10.4)
            self.assertTrue(saved)
            receipt = pool.records["sh600001"]["last_entry_alert"]
            self.assertEqual(receipt["review_status"], "invalidated")
            self.assertEqual(receipt["review_reason"], "测试理由")
            self.assertAlmostEqual(receipt["review_close"], 10.4)
            # 幂等：二次写入拒绝，原结果不变
            self.assertFalse(pool.record_entry_alert_review(
                "sh600001", status="valid", reason="x", at="2026-10-14T15:11:00"))
            self.assertEqual(
                pool.records["sh600001"]["last_entry_alert"]["review_status"],
                "invalidated")
            # 持久化后重载仍在
            reloaded = ObservationPool(path)
            self.assertEqual(
                reloaded.records["sh600001"]["last_entry_alert"]["review_status"],
                "invalidated")

    def test_entry_review_statuses_only_today_sent_reviewed(self):
        with TemporaryDirectory() as directory:
            pool = self._pool_with_receipt(Path(directory) / "state.json")
            self.assertEqual(pool.entry_review_statuses(datetime(2026, 10, 14)), {})
            pool.record_entry_alert_review(
                "sh600001", status="valid", reason="收盘守住关键线与失效参考位，趋势未转弱",
                at="2026-10-14T15:10:00", close=11.28)
            self.assertEqual(
                pool.entry_review_statuses(datetime(2026, 10, 14)),
                {"sh600001": "valid"})
            # 非当日不进映射
            self.assertEqual(pool.entry_review_statuses(datetime(2026, 10, 15)), {})
