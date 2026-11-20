"""Offline ETF observation tests; every state file lives in a temporary directory."""

import copy
import importlib
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


class EtfSupportMonitorTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(
            importlib.util.find_spec("etf_support_monitor"),
            "The independent ETF monitor has not been implemented",
        )
        self.module = importlib.import_module("etf_support_monitor")
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "etf.json"
        self.monitor = self.module.EtfSupportMonitor(self.path)
        self.day = "2026-11-09"

    def quote(self, at, turnover=100_000_000, price=4.0, prev_close=4.0):
        return {
            "price": price,
            "prev_close": prev_close,
            "date": at.strftime("%Y-%m-%d"),
            "time": at.strftime("%H:%M:%S"),
            "turnover": turnover,
        }

    def observe(self, at, turnover=100_000_000, price=4.0,
                index_price=99.0, codes=("sh510300",)):
        return self.monitor.observe(
            {code: self.quote(at, turnover, price) for code in codes},
            {"sh000300": self.quote(at, 1_000_000_000, index_price, 100.0)},
            at,
        )

    def window(self, day, amount=20_000_000, codes=("sh510300",),
               clock="10:00:00", minutes=range(6)):
        start = datetime.fromisoformat(day + "T" + clock)
        for minute in minutes:
            snapshot = self.observe(
                start + timedelta(minutes=minute),
                100_000_000 + amount * minute / 5,
                codes=codes,
            )
        return snapshot

    def train(self, count=5, codes=("sh510300",), clock="10:00:00"):
        for day in ("2026-11-02", "2026-11-03", "2026-11-04",
                    "2026-11-05", "2026-11-06")[:count]:
            self.window(day, codes=codes, clock=clock)

    def confirm(self, minute=8, price=4.012, index_price=99.3,
                codes=("sh510300",)):
        at = datetime.fromisoformat(self.day + "T10:00:00")
        return self.observe(at + timedelta(minutes=minute),
                            220_000_000 + minute * 1_000_000,
                            price, index_price, codes)

    def supported(self, codes=("sh510300",)):
        self.train(codes=codes)
        self.window(self.day, 120_000_000, codes=codes)
        self.confirm(6, 4.004, 99.1, codes)
        self.confirm(7, 4.008, 99.2, codes)
        return self.confirm(codes=codes)

    def text(self, snapshot):
        return "\n".join(snapshot["lines"])

    def test_default_universe_and_snapshot_contract(self):
        self.assertIsInstance(self.module.DEFAULT_ETFS, tuple)
        self.assertEqual(
            [(item["code"], item["benchmark"], item["group"])
             for item in self.module.DEFAULT_ETFS],
            [("sh510300", "sh000300", "沪深300"),
             ("sh510330", "sh000300", "沪深300"),
             ("sh510050", "sh000016", "上证50"),
             ("sh510500", "sh000905", "中证500")],
        )
        snapshot = self.observe(datetime(2026, 11, 9, 10))
        self.assertEqual(set(snapshot), {"date", "generated_at", "status", "lines", "alerts"})
        self.assertEqual(snapshot["date"], self.day)
        self.assertEqual(snapshot["status"], "warmup")
        self.assertEqual(snapshot["alerts"], [])
        self.assertIn("数据不足", self.text(snapshot))

    def test_amount_is_actual_completed_window_delta(self):
        snapshot = self.window(self.day, 120_000_000, minutes=range(5))
        self.assertNotIn("1.20亿", self.text(snapshot))
        snapshot = self.observe(datetime(2026, 11, 9, 10, 5), 220_000_000)
        self.assertIn("1.20亿", self.text(snapshot))
        self.assertIn("10:00", self.text(snapshot))
        self.assertEqual(snapshot["alerts"], [])

    def test_five_distinct_past_dates_are_required(self):
        self.train(count=4)
        self.window(self.day, 120_000_000)
        for minute in (6, 7, 8):
            snapshot = self.confirm(minute)
        self.assertEqual(snapshot["status"], "warmup")
        self.assertEqual(snapshot["alerts"], [])

    def test_wrong_clock_interval_is_not_baseline(self):
        self.train(clock="09:50:00")
        snapshot = self.window(self.day, 120_000_000)
        self.assertEqual(snapshot["status"], "warmup")

    def test_volume_requires_three_fresh_post_window_confirmations(self):
        self.train()
        snapshot = self.window(self.day, 120_000_000)
        self.assertEqual(snapshot["alerts"], [])
        self.assertEqual(self.confirm(6, 4.004, 99.1)["alerts"], [])
        self.assertEqual(self.confirm(7, 4.008, 99.2)["alerts"], [])
        snapshot = self.confirm()
        self.assertEqual(len(snapshot["alerts"]), 1)
        self.assertEqual(snapshot["status"], "support")
        self.assertIn("成交额非净流入", self.text(snapshot))
        self.assertIn("资金身份未知", self.text(snapshot))

    def test_falling_prices_never_count_as_support(self):
        self.train()
        self.window(self.day, 120_000_000)
        for minute in (6, 7, 8):
            snapshot = self.confirm(minute, 4 - minute / 100, 99 - minute / 10)
            self.assertEqual(snapshot["alerts"], [])

    def test_flat_without_recovery_is_not_support(self):
        self.train()
        self.window(self.day, 120_000_000)
        for minute in (6, 7, 8):
            snapshot = self.confirm(minute, 4.0, 99.0)
        self.assertEqual(snapshot["alerts"], [])

    def test_rising_benchmark_is_not_down_market_support(self):
        self.train()
        self.window(self.day, 120_000_000)
        for minute in (6, 7, 8):
            snapshot = self.confirm(minute, index_price=101 + minute / 10)
        self.assertEqual(snapshot["alerts"], [])

    def test_minimum_absolute_amount_and_three_times_median(self):
        self.train()
        self.window(self.day, 60_000_000)
        for minute in (6, 7, 8):
            snapshot = self.confirm(minute)
        self.assertEqual(snapshot["alerts"], [])
        self.assertIn("低于", self.text(snapshot))

    def test_same_index_etfs_generate_one_group_alert(self):
        snapshot = self.supported(("sh510300", "sh510330"))
        self.assertEqual(len(snapshot["alerts"]), 1)
        alert = snapshot["alerts"][0]
        self.assertEqual(alert["group"], "沪深300")
        self.assertEqual(alert["codes"], ["sh510300", "sh510330"])
        self.assertIn("不构成独立市场确认", alert["message"])

    def test_acknowledgement_persists_and_restart_suppresses_repeat(self):
        alert = self.supported()["alerts"][0]
        self.monitor.acknowledge(alert)
        self.monitor = self.module.EtfSupportMonitor(self.path)
        self.assertEqual(self.confirm(9, 4.016, 99.4)["alerts"], [])

    def test_failed_delivery_retries_only_on_fresh_valid_conditions(self):
        alert = self.supported()["alerts"][0]
        self.assertEqual(self.confirm()["alerts"], [])
        self.monitor = self.module.EtfSupportMonitor(self.path)
        fresh = self.confirm(9, 4.016, 99.4)
        self.assertEqual(fresh["alerts"][0]["id"], alert["id"])
        self.assertEqual(self.confirm(10, 3.8, 98.0)["alerts"], [])

    def test_forged_acknowledgement_rejected(self):
        with self.assertRaises(ValueError):
            self.monitor.acknowledge({"date": self.day, "group": "沪深300"})

    def test_gap_excludes_historical_day(self):
        self.train(count=4)
        self.window("2026-11-06", minutes=(0, 1, 4, 5))
        snapshot = self.window(self.day, 120_000_000)
        self.assertEqual(snapshot["status"], "warmup")

    def test_missing_start_anchor_cannot_estimate_window(self):
        snapshot = self.window(self.day, 120_000_000, minutes=(1, 2, 3, 4, 5))
        self.assertNotIn("1.20亿", self.text(snapshot))
        self.assertEqual(snapshot["alerts"], [])

    def test_cumulative_decrease_quarantines_day_and_clears_baseline(self):
        self.train(count=4)
        self.window("2026-11-06")
        snapshot = self.observe(datetime(2026, 11, 6, 10, 6), 1)
        self.assertEqual(snapshot["status"], "invalid")
        self.assertIn("累计成交额回退", self.text(snapshot))
        snapshot = self.window(self.day, 120_000_000)
        self.assertEqual(snapshot["status"], "warmup")

    def test_late_snapshots_leave_state_unchanged(self):
        self.window(self.day)
        before = self.path.read_bytes()
        snapshot = self.observe(datetime(2026, 11, 9, 10, 4))
        self.assertEqual(snapshot["status"], "stale")
        self.assertEqual(self.path.read_bytes(), before)

    def test_invalid_schema_never_uses_volume_as_turnover(self):
        at = datetime(2026, 11, 9, 10)
        invalid = [
            {"turnover": None}, {"turnover": -1}, {"turnover": float("nan")},
            {"turnover": float("inf")}, {"turnover": "1000000"},
            {"price": True}, {"price": 0}, {"prev_close": 0},
            {"time": 100000}, {"time": "10:00"}, {"time": "25:00:00"},
            {"date": "2026-11-08"}, {"date": "20261109"},
            {"time": "09:58:00"}, {"time": "10:00:01"},
            {"turnover_unit": "万元"},
        ]
        for changes in invalid:
            with self.subTest(changes=changes):
                monitor = self.module.EtfSupportMonitor(Path(self.temp.name) / "invalid.json")
                quote = self.quote(at)
                quote.update(changes)
                snapshot = monitor.observe({"sh510300": quote}, {}, at)
                self.assertEqual(snapshot["status"], "invalid")
                self.assertEqual(snapshot["alerts"], [])
                if monitor.path.exists():
                    monitor.path.unlink()
        quote = self.quote(at)
        quote.pop("turnover")
        quote["volume"] = 100_000_000
        self.assertEqual(self.monitor.observe({"sh510300": quote}, {}, at)["status"], "invalid")

    def test_missing_benchmark_prevents_confirmation(self):
        self.train()
        self.window(self.day, 120_000_000)
        for minute in (6, 7, 8):
            at = datetime(2026, 11, 9, 10, minute)
            snapshot = self.monitor.observe(
                {"sh510300": self.quote(at, 230_000_000, 4.02)}, {}, at,
            )
        self.assertEqual(snapshot["alerts"], [])

    def test_duplicates_cannot_supply_three_confirmation_samples(self):
        self.train()
        self.window(self.day, 120_000_000)
        at = datetime(2026, 11, 9, 10, 6)
        for second in (0, 1, 2):
            snapshot = self.monitor.observe(
                {"sh510300": self.quote(at, 230_000_000, 4.02)},
                {"sh000300": self.quote(at, 1_000_000_000, 99.2, 100)},
                at + timedelta(seconds=second),
            )
            self.assertEqual(snapshot["alerts"], [])

    def test_midday_and_weekends_are_closed(self):
        for at in (datetime(2026, 11, 9, 12), datetime(2026, 11, 8, 10)):
            self.assertEqual(self.observe(at)["status"], "closed")

    def test_aware_now_is_converted_to_shanghai(self):
        at = datetime(2026, 11, 9, 10)
        snapshot = self.monitor.observe(
            {"sh510300": self.quote(at)}, {},
            datetime(2026, 11, 9, 2, tzinfo=timezone.utc),
        )
        self.assertEqual(snapshot["date"], self.day)
        self.assertEqual(snapshot["status"], "warmup")

    def test_corrupt_state_fails_closed_without_overwrite(self):
        for data in ("{", "[]", "{}", '{"version":999}',
                     '{"version":1,"days":{},"last_observed_at":"nonsense"}'):
            with self.subTest(data=data):
                self.path.write_text(data)
                with self.assertRaises(ValueError):
                    self.module.EtfSupportMonitor(self.path)
                self.assertEqual(self.path.read_text(), data)

    def test_nested_state_corruption_is_rejected(self):
        self.window(self.day)
        state = json.loads(self.path.read_text())
        damaged = copy.deepcopy(state)
        damaged["days"][self.day]["etfs"]["sh510300"]["windows"]["10:00:00"] = -1
        self.path.write_text(json.dumps(damaged))
        with self.assertRaises(ValueError):
            self.module.EtfSupportMonitor(self.path)

    def test_state_is_bounded_to_twenty_observed_dates(self):
        start = datetime(2026, 9, 1, 10)
        for offset in range(40):
            at = start + timedelta(days=offset)
            if at.weekday() < 5:
                self.observe(at)
        state = json.loads(self.path.read_text())
        self.assertEqual(len(state["days"]), 20)

    def test_atomic_failure_preserves_disk_and_in_memory_state(self):
        self.observe(datetime(2026, 11, 9, 10))
        before = self.path.read_bytes()
        with patch("etf_support_monitor.os.replace", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                self.observe(datetime(2026, 11, 9, 10, 1), 104_000_000)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(sorted(item.name for item in self.path.parent.iterdir()), ["etf.json"])
        self.assertNotEqual(self.observe(datetime(2026, 11, 9, 10, 1), 104_000_000)["status"], "stale")

    def test_huge_numeric_input_is_rejected_without_overflow(self):
        snapshot = self.observe(datetime(2026, 11, 9, 10), turnover=10 ** 1000)
        self.assertEqual(snapshot["status"], "invalid")

    def test_ratio_threshold_uses_historical_median_not_mean(self):
        for day, amount in zip(
                ("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"),
                (20_000_000, 20_000_000, 20_000_000, 20_000_000, 900_000_000)):
            self.window(day, amount)
        snapshot = self.window(self.day, 120_000_000)
        self.assertIn("6.00倍", self.text(snapshot))
        self.confirm(6, 4.004, 99.1)
        self.confirm(7, 4.008, 99.2)
        self.assertEqual(len(self.confirm()["alerts"]), 1)

    def test_large_absolute_amount_below_ratio_threshold_does_not_alert(self):
        for day in ("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"):
            self.window(day, 50_000_000)
        self.window(self.day, 120_000_000)
        for minute in (6, 7, 8):
            snapshot = self.confirm(minute)
        self.assertEqual(snapshot["alerts"], [])
        self.assertIn("2.40倍", self.text(snapshot))

    def test_zero_baseline_is_explicit_warmup(self):
        for day in ("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"):
            self.window(day, 0)
        self.assertEqual(self.window(self.day, 120_000_000)["status"], "warmup")

    def test_restart_preserves_partial_window_and_baseline(self):
        self.train()
        self.window(self.day, 120_000_000, minutes=range(3))
        self.monitor = self.module.EtfSupportMonitor(self.path)
        self.window(self.day, 120_000_000, minutes=range(3, 6))
        self.confirm(6, 4.004, 99.1)
        self.confirm(7, 4.008, 99.2)
        self.assertEqual(len(self.confirm()["alerts"]), 1)

    def test_stale_benchmark_does_not_confirm_fresh_etf(self):
        self.train()
        self.window(self.day, 120_000_000)
        at = datetime(2026, 11, 9, 10, 6)
        for second in (0, 30, 60):
            now = at + timedelta(seconds=second)
            snapshot = self.monitor.observe(
                {"sh510300": self.quote(now, 230_000_000 + second, 4.02)},
                {"sh000300": self.quote(at, 1_000_000_000, 99.2, 100)}, now,
            )
            self.assertEqual(snapshot["alerts"], [])

    def test_confirmation_gap_invalidates_candidate(self):
        self.train()
        self.window(self.day, 120_000_000)
        self.confirm(6, 4.004, 99.1)
        for minute in (8, 9, 10):
            self.assertEqual(self.confirm(minute)["alerts"], [])

    def test_three_rapid_ticks_are_not_three_independent_confirmations(self):
        self.train()
        self.window(self.day, 120_000_000)
        start = datetime(2026, 11, 9, 10, 5, 30)
        for second in (0, 1, 2):
            snapshot = self.observe(start + timedelta(seconds=second), 230_000_000 + second,
                                    4.02, 99.2)
            self.assertEqual(snapshot["alerts"], [])

    def test_benchmark_reset_prevents_support(self):
        self.train()
        self.window(self.day, 120_000_000)
        for minute in (6, 7, 8):
            at = datetime(2026, 11, 9, 10, minute)
            snapshot = self.monitor.observe(
                {"sh510300": self.quote(at, 230_000_000, 4.02)},
                {"sh000300": self.quote(at, 1, 99.2, 100)}, at,
            )
            self.assertEqual(snapshot["alerts"], [])

    def test_reset_quarantine_survives_restart(self):
        self.window(self.day)
        self.observe(datetime(2026, 11, 9, 10, 6), 1)
        self.monitor = self.module.EtfSupportMonitor(self.path)
        snapshot = self.observe(datetime(2026, 11, 9, 10, 7), 130_000_000)
        self.assertEqual(snapshot["status"], "invalid")
        self.assertIn("当日隔离", self.text(snapshot))

    def test_acknowledgement_does_not_suppress_next_day(self):
        self.monitor.acknowledge(self.supported()["alerts"][0])
        self.day = "2026-11-10"
        self.window(self.day, 120_000_000)
        self.confirm(6, 4.004, 99.1)
        self.confirm(7, 4.008, 99.2)
        self.assertEqual(len(self.confirm()["alerts"]), 1)

    def test_failed_acknowledgement_remains_retryable(self):
        alert = self.supported()["alerts"][0]
        before = self.path.read_bytes()
        with patch("etf_support_monitor.os.replace", side_effect=OSError("disk failure")):
            with self.assertRaises(OSError):
                self.monitor.acknowledge(alert)
        self.assertEqual(self.path.read_bytes(), before)
        self.monitor.acknowledge(alert)
        self.assertEqual(self.confirm(9, 4.016, 99.4)["alerts"], [])

    def test_lunch_gap_does_not_create_a_window(self):
        self.observe(datetime(2026, 11, 9, 11, 25), 100_000_000)
        snapshot = self.observe(datetime(2026, 11, 9, 13), 220_000_000)
        self.assertNotIn("1.20亿", self.text(snapshot))
        self.assertEqual(snapshot["alerts"], [])

    def test_closed_root_timestamp_is_corrupt(self):
        self.path.write_text(json.dumps({
            "version": 1, "last_observed_at": "2026-11-09T23:59:00", "days": {},
        }))
        with self.assertRaises(ValueError):
            self.module.EtfSupportMonitor(self.path)

    def test_all_three_benchmark_groups_work_independently(self):
        codes = [item["code"] for item in self.module.DEFAULT_ETFS]
        indices = {item["benchmark"] for item in self.module.DEFAULT_ETFS}
        for day in ("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06", self.day):
            for minute in range(9 if day == self.day else 6):
                at = datetime.fromisoformat(day + "T10:00:00") + timedelta(minutes=minute)
                amount = 120_000_000 if day == self.day else 20_000_000
                recovery = max(0, minute - 5)
                snapshot = self.monitor.observe(
                    {code: self.quote(at, 100_000_000 + amount * minute / 5,
                                      4 + recovery * 0.004) for code in codes},
                    {code: self.quote(at, 1_000_000_000, 99 + recovery * 0.1, 100)
                     for code in indices}, at,
                )
        self.assertEqual({alert["group"] for alert in snapshot["alerts"]},
                         {"沪深300", "上证50", "中证500"})
        for alert in snapshot["alerts"]:
            self.monitor.acknowledge(alert)
        self.module.EtfSupportMonitor(self.path)

    def measured_window(self, day, offsets=(20, 20, 20, 20, 20, 20),
                        amount=20_000_000, minutes=range(6), clock="10:00:00"):
        nominal = datetime.fromisoformat(day + "T" + clock)
        duration = 300 + offsets[5] - offsets[0]
        for minute in minutes:
            elapsed = minute * 60 + offsets[minute] - offsets[0]
            snapshot = self.observe(
                nominal + timedelta(seconds=minute * 60 + offsets[minute]),
                100_000_000 + amount * elapsed / duration,
            )
        return snapshot

    def test_nonzero_second_minute_polling_learns_history_and_support(self):
        for day, offset in zip(
                ("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"),
                (11, 18, 22, 36, 41)):
            self.measured_window(day, (offset,) * 6)
        snapshot = self.measured_window(self.day, amount=120_000_000)
        self.assertEqual(snapshot["status"], "observing")
        self.assertIn("1.20亿", self.text(snapshot))
        self.assertIn("6.00倍", self.text(snapshot))
        self.monitor = self.module.EtfSupportMonitor(self.path)
        for minute in (6, 7, 8):
            snapshot = self.observe(datetime(2026, 11, 9, 10, minute, 20),
                                    220_000_000 + minute * 1_000_000,
                                    4 + (minute - 5) * 0.004, 99 + (minute - 5) * 0.1)
            self.assertEqual(len(snapshot["alerts"]), 1 if minute == 8 else 0)
        self.monitor.acknowledge(snapshot["alerts"][0])
        self.module.EtfSupportMonitor(self.path)

    def test_measured_amount_preserved_and_rates_normalize_duration(self):
        for day, end_offset in zip(
                ("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"),
                (20, 30, 10, 40, 0)):
            offsets = (20, 20, 20, 20, 20, end_offset)
            self.measured_window(day, offsets, amount=(280 + end_offset) * 100_000)
        snapshot = self.measured_window(self.day, (15, 20, 25, 30, 35, 40), amount=130_000_000)
        self.assertIn("1.30亿", self.text(snapshot))
        self.assertIn("4.00倍", self.text(snapshot))
        window = json.loads(self.path.read_text())["days"][self.day]["etfs"]["sh510300"]["windows"]["10:00:00"]
        self.assertEqual(window["amount"], 130_000_000)
        self.assertEqual(window["seconds"], 325)
        self.assertEqual(window["start"], self.day + "T10:00:15")
        self.assertEqual(window["end"], self.day + "T10:05:40")
        self.monitor = self.module.EtfSupportMonitor(self.path)
        for minute in (6, 7, 8):
            snapshot = self.observe(datetime(2026, 11, 9, 10, minute, 40),
                                    230_000_000 + minute * 1_000_000,
                                    4 + (minute - 5) * 0.004, 99 + (minute - 5) * 0.1)
        self.assertEqual(len(snapshot["alerts"]), 1)

    def test_duration_normalization_does_not_turn_long_window_into_surge(self):
        for day in ("2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"):
            self.measured_window(day, (30, 24, 18, 12, 6, 0), amount=40_000_000)
        self.measured_window(self.day, (0, 6, 12, 18, 24, 30), amount=120_000_000)
        for minute in (6, 7, 8):
            snapshot = self.observe(datetime(2026, 11, 9, 10, minute, 30),
                                    220_000_000 + minute * 1_000_000,
                                    4 + (minute - 5) * 0.004, 99 + (minute - 5) * 0.1)
        self.assertEqual(snapshot["alerts"], [])
        self.assertIn("2.45倍", self.text(snapshot))

    def test_offset_window_missing_sample_is_excluded_from_baseline(self):
        self.train(count=4)
        snapshot = self.measured_window("2026-11-06", minutes=(0, 1, 3, 4, 5))
        self.assertNotIn("0.20亿", self.text(snapshot))
        snapshot = self.measured_window(self.day, amount=120_000_000)
        self.assertEqual(snapshot["status"], "warmup")
        self.assertIn("4/5日", self.text(snapshot))

    def test_anchor_after_45_seconds_is_not_used(self):
        for offsets in ((46,) * 6, (20, 20, 20, 20, 20, 46)):
            with self.subTest(offsets=offsets):
                self.monitor = self.module.EtfSupportMonitor(Path(self.temp.name) / str(offsets[0]))
                snapshot = self.measured_window(self.day, offsets, amount=120_000_000)
                self.assertNotIn("1.20亿", self.text(snapshot))
                self.assertEqual(snapshot["status"], "warmup")

    def test_45_second_anchor_and_270_to_330_second_limits_are_inclusive(self):
        for offset in (0, 45):
            self.monitor = self.module.EtfSupportMonitor(Path(self.temp.name) / f"offset{offset}")
            self.assertIn("1.20亿", self.text(self.measured_window(
                self.day, (offset,) * 6, amount=120_000_000)))
        for start_offset, end_offset in ((30, 0), (0, 30)):
            self.monitor = self.module.EtfSupportMonitor(Path(self.temp.name) / f"duration{start_offset}")
            self.assertIn("1.20亿", self.text(self.measured_window(
                self.day, (start_offset, 20, 20, 20, 20, end_offset), amount=120_000_000)))

    def test_out_of_range_duration_is_not_repaired_by_later_anchor(self):
        self.measured_window(self.day, (45, 40, 30, 20, 10, 0), amount=120_000_000)
        snapshot = self.observe(datetime(2026, 11, 9, 10, 5, 30), 250_000_000)
        self.assertNotIn("10:00:00", json.loads(self.path.read_text())["days"][self.day]["etfs"]["sh510300"]["windows"])
        self.assertEqual(snapshot["status"], "warmup")
        self.monitor = self.module.EtfSupportMonitor(Path(self.temp.name) / "too-long")
        snapshot = self.measured_window(self.day, (0, 10, 20, 30, 40, 45), amount=120_000_000)
        self.assertNotIn("1.20亿", self.text(snapshot))

    def test_first_anchor_is_not_replaced_by_later_quote_in_tolerance(self):
        self.observe(datetime(2026, 11, 9, 10, 0, 10), 100_000_000)
        self.observe(datetime(2026, 11, 9, 10, 0, 30), 110_000_000)
        for minute in (1, 2, 3, 4):
            self.observe(datetime(2026, 11, 9, 10, minute, 10), 110_000_000 + minute * 20_000_000)
        snapshot = self.observe(datetime(2026, 11, 9, 10, 5, 10), 220_000_000)
        self.assertIn("1.20亿", self.text(snapshot))
        self.observe(datetime(2026, 11, 9, 10, 5, 30), 230_000_000)
        window = json.loads(self.path.read_text())["days"][self.day]["etfs"]["sh510300"]["windows"]["10:00:00"]
        self.assertEqual(window["amount"], 120_000_000)
        self.assertEqual(window["end"], self.day + "T10:05:10")

    def test_nonzero_offset_never_bridges_lunch(self):
        self.measured_window(self.day, minutes=range(5), clock="11:25:00")
        snapshot = self.observe(datetime(2026, 11, 9, 13, 0, 20), 220_000_000)
        self.assertNotIn("1.20亿", self.text(snapshot))
        windows = json.loads(self.path.read_text())["days"][self.day]["etfs"]["sh510300"]["windows"]
        self.assertEqual(windows, {})

    def test_current_offset_window_gap_blocks_even_with_ready_baseline(self):
        self.train()
        self.measured_window(self.day, amount=120_000_000, minutes=(0, 1, 2, 4, 5))
        for minute in (6, 7, 8):
            snapshot = self.observe(datetime(2026, 11, 9, 10, minute, 20),
                                    220_000_000 + minute * 1_000_000,
                                    4 + (minute - 5) * 0.004, 99 + (minute - 5) * 0.1)
            self.assertEqual(snapshot["alerts"], [])
        self.assertNotIn("1.20亿", self.text(snapshot))

    def test_offset_partial_window_survives_restart(self):
        self.measured_window(self.day, minutes=range(3))
        self.monitor = self.module.EtfSupportMonitor(self.path)
        snapshot = self.measured_window(self.day, minutes=range(3, 6))
        self.assertIn("0.20亿", self.text(snapshot))

    def test_legacy_exact_window_state_preserves_delivery_acknowledgements(self):
        self.monitor.acknowledge(self.supported()["alerts"][0])
        state = json.loads(self.path.read_text())
        for day in state["days"].values():
            for record in day["etfs"].values():
                record["windows"] = {clock: window["amount"]
                                     for clock, window in record["windows"].items()}
        self.path.write_text(json.dumps(state))
        before = self.path.read_bytes()
        self.monitor = self.module.EtfSupportMonitor(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        snapshot = self.confirm(9, 4.016, 99.4)
        self.assertEqual(snapshot["alerts"], [])
        self.assertIn("6.00倍", self.text(snapshot))

    def test_inconsistent_persisted_measured_duration_fails_closed(self):
        self.measured_window(self.day)
        state = json.loads(self.path.read_text())
        state["days"][self.day]["etfs"]["sh510300"]["windows"]["10:00:00"]["seconds"] = 290
        self.path.write_text(json.dumps(state))
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.module.EtfSupportMonitor(self.path)
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
