#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import unittest
from datetime import datetime

from selection_menu import build_today_signal_rows

TODAY = "2026-11-26"
AT = datetime(2026, 11, 26, 15, 0)


def record(at, kind, code="sz002185", name="华天科技", signal_type=None, **extra):
    row = {"at": at, "kind": kind, "code": code, "name": name}
    if signal_type:
        row["signal_type"] = signal_type
    row.update(extra)
    return row


class TodaySignalRowsTests(unittest.TestCase):
    def test_membership_filter(self):
        records = [
            record(f"{TODAY} 10:30:00", "FIRST_BOARD_RECLAIM_OBSERVATION", code="a"),
            record(f"{TODAY} 10:31:00", "INTRADAY_SIGNAL", code="b", signal_type="放量突破"),
            record(f"{TODAY} 10:32:00", "INTRADAY_SIGNAL", code="c", signal_type="回踩支撑"),
            record(f"{TODAY} 10:33:00", "IGNITION", code="d"),
            record(f"{TODAY} 10:34:00", "IGNITION_OUTCOME", code="e", result="faded"),
            record(f"{TODAY} 10:35:00", "FLOW_ADVICE_OBSERVATION", code="f"),
            record(f"{TODAY} 10:36:00", "SEAL_EVENT", code="g"),
            record(f"{TODAY} 10:37:00", "PORTFOLIO_STATE", code="h"),
            record(f"{TODAY} 10:38:00", "INTRADAY_SIGNAL", code="i", signal_type="交易条件观察"),
        ]
        rows, count = build_today_signal_rows(records, at=AT)
        self.assertEqual(count, 5)
        joined = "\n".join(rows)
        for expect in ("首板转强观察", "放量突破", "回踩买点", "点火观察", "点火回落"):
            self.assertIn(expect, joined)
        for absent in ("资金", "封板", "PORTFOLIO", "待确认"):
            self.assertNotIn(absent, joined)


class EntryReviewSuffixTests(unittest.TestCase):
    """尾盘复核标注（2026-11-30）：买点语义行追加复核结论。"""

    def test_observation_entry_kind_included_with_buy_confirm_label(self):
        records = [record(f"{TODAY} 10:30:00", "OBSERVATION_ENTRY", code="a", name="甲")]
        rows, count = build_today_signal_rows(records, at=AT)
        self.assertEqual(count, 1)
        self.assertIn("买点确认", rows[0])
        self.assertIn("甲(a)", rows[0])

    def test_entry_review_suffix_on_buy_point_rows(self):
        entry = [record(f"{TODAY} 10:30:00", "OBSERVATION_ENTRY", code="a", name="甲")]
        rows, _ = build_today_signal_rows(entry, at=AT, entry_reviews={"a": "invalidated"})
        self.assertIn("买点确认｜尾盘复核：已失效", rows[0])
        rows, _ = build_today_signal_rows(entry, at=AT, entry_reviews={"a": "valid"})
        self.assertIn("买点确认｜尾盘复核：仍成立", rows[0])
        pullback = [record(f"{TODAY} 10:30:00", "INTRADAY_SIGNAL", code="a",
                           signal_type="回踩支撑")]
        rows, _ = build_today_signal_rows(pullback, at=AT, entry_reviews={"a": "invalidated"})
        self.assertIn("回踩买点｜尾盘复核：已失效", rows[0])

    def test_review_suffix_absent_for_non_buy_point_rows(self):
        records = [record(f"{TODAY} 10:30:00", "IGNITION", code="a", name="甲")]
        rows, _ = build_today_signal_rows(records, at=AT, entry_reviews={"a": "invalidated"})
        self.assertNotIn("尾盘复核", rows[0])

    def test_entry_reviews_default_empty_keeps_old_behavior(self):
        records = [record(f"{TODAY} 10:30:00", "OBSERVATION_ENTRY", code="a", name="甲")]
        rows, _ = build_today_signal_rows(records, at=AT)
        self.assertNotIn("尾盘复核", rows[0])

    def test_per_code_dedup_keeps_latest(self):
        records = [
            record(f"{TODAY} 09:40:00", "IGNITION", code="a"),
            record(f"{TODAY} 09:42:00", "IGNITION_OUTCOME", code="a", result="confirmed"),
            record(f"{TODAY} 09:41:00", "FIRST_BOARD_RECLAIM_OBSERVATION", code="b"),
        ]
        rows, count = build_today_signal_rows(records, at=AT)
        self.assertEqual(count, 2)
        a_rows = [row for row in rows if "(a)" in row]
        self.assertEqual(len(a_rows), 1)
        self.assertIn("点火确认", a_rows[0])  # 最新一条是 outcome(=confirmed)
        self.assertIn("09:42", a_rows[0])

    def test_date_boundary_excludes_other_days(self):
        records = [
            record(f"{TODAY} 10:30:00", "IGNITION", code="a"),
            record("2026-11-25 10:30:00", "IGNITION", code="b"),
        ]
        rows, count = build_today_signal_rows(records, at=AT)
        self.assertEqual(count, 1)
        self.assertIn("(a)", rows[0])

    def test_row_format(self):
        rows, _ = build_today_signal_rows(
            [record(f"{TODAY} 11:05:00", "INTRADAY_SIGNAL", code="sz000001",
                    name="平安银行", signal_type="放量突破")],
            at=AT,
        )
        self.assertEqual(rows, ["⚡ 平安银行(sz000001)｜放量突破｜11:05"])

    def test_empty_and_malformed_input(self):
        self.assertEqual(build_today_signal_rows([], at=AT), ([], 0))
        self.assertEqual(build_today_signal_rows(None, at=AT), ([], 0))
        self.assertEqual(build_today_signal_rows([{"at": f"{TODAY} 10:00:00"}], at=AT), ([], 0))

    def test_newest_first_ordering(self):
        records = [
            record(f"{TODAY} 10:00:00", "IGNITION", code="a"),
            record(f"{TODAY} 11:00:00", "IGNITION", code="b"),
        ]
        rows, _ = build_today_signal_rows(records, at=AT)
        self.assertIn("(b)", rows[0])
        self.assertIn("(a)", rows[1])


if __name__ == "__main__":
    unittest.main()
