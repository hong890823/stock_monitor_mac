#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from candidate_state_policy import CandidateState, CandidateStrategy
from capital_flow import CapitalFlowSnapshot
from capital_flow_policy import FundFlowTone
from observation_pool import ObservationPool


def legacy_payload():
    return {
        "version": 2,
        "records": {
            "sh600000": {
                "code": "sh600000",
                "name": "样本",
                "sources": ["strict"],
                "first_observed_date": "2026-10-20",
                "last_seen_date": "2026-10-22",
                "last_reviewed_date": None,
                "observation_days": 1,
                "status": "observing",
                "reason": "历史",
                "data_status": "已复核",
                "price": 10,
                "score": 1,
                "stop_price": None,
                "history": [],
            }
        },
    }


class ObservationPoolV3Tests(unittest.TestCase):
    @staticmethod
    def flow(day, net_ratio):
        date = f"2026-10-{day:02d}"
        return CapitalFlowSnapshot(
            key="sh600001", name="样本", kind="stock", quote_date=date,
            as_of=datetime.fromisoformat(f"{date}T15:00:00"),
            source="EastMoney.fflow.kline", scope="个股", session="daily",
            net_yi=net_ratio / 100, net_ratio_pct=net_ratio, turnover_yi=1.0,
        )

    def test_version_two_migrates_without_guessing_new_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pool.json"
            path.write_text(json.dumps(legacy_payload()), encoding="utf-8")
            pool = ObservationPool(path)
            self.assertIsNone(pool.load_error)
            record = pool.records["sh600000"]
            self.assertEqual(record["strategy"], CandidateStrategy.PRE_BREAKOUT.value)
            self.assertEqual(record["state"], CandidateState.OBSERVING.value)
            self.assertEqual(record["entry_destination"], "PRE_BREAKOUT / 启动前潜力")
            self.assertIsNone(record["seal_quality_score"])
            self.assertEqual(record["flow_window"], [])
            self.assertEqual(record["related_sectors"], [])
            self.assertEqual(record["risk_evidence"], [])

    def test_save_round_trip_uses_current_version(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pool.json"
            path.write_text(json.dumps(legacy_payload()), encoding="utf-8")
            pool = ObservationPool(path)
            pool._save(pool.records)
            payload = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(payload["version"], 4)
            self.assertTrue(payload["config"]["promotion_environment_gate_enabled"])
            loaded = ObservationPool(path)
            self.assertIsNone(loaded.load_error)
            self.assertEqual(loaded.records["sh600000"]["state"], "OBSERVING")

    def test_null_risk_facts_are_migrated_instead_of_treated_as_clear(self):
        payload = legacy_payload()
        record = payload["records"]["sh600000"]
        record.update(
            risk_facts=None,
            risk_level=None,
            price=9.8,
            technical_assessment={"trend_weak": True, "level": "风险优先"},
            trend_assessment={
                "evidence": {"ma20": 10.2, "closes_below_ma20": 3},
            },
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pool.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            pool = ObservationPool(path)
        record = pool.records["sh600000"]
        self.assertEqual(record["risk_level"], "high")
        self.assertIn("有效跌破M20", record["risk_summary"])

    def test_required_rounds_follow_limit_streak(self):
        self.assertEqual(ObservationPool.required_confirmation_rounds(2), 2)
        self.assertEqual(ObservationPool.required_confirmation_rounds(3), 3)

    def test_intraday_samples_confirm_after_two_time_separated_rounds(self):
        pool = ObservationPool()
        pool.records["sh600001"] = {
            "code": "sh600001", "name": "样本", "sources": ["strict"],
            "first_observed_date": "2026-10-20", "status": "observing",
            "strategy": CandidateStrategy.PRE_BREAKOUT.value,
            "state": CandidateState.OBSERVING.value,
            "observation_dates": ["2026-10-22", "2026-10-23"],
            "weak_dates": [], "history": [],
        }
        first = pool.observe_candidate_sample(
            "sh600001", datetime(2026, 10, 23, 10, 0),
            ordinary_gates_passed=True, price_trend_valid=True,
        )
        self.assertEqual(first["state"], CandidateState.NEAR_ENTRY.value)
        confirmed = pool.observe_candidate_sample(
            "sh600001", datetime(2026, 10, 23, 10, 20),
            ordinary_gates_passed=True, price_trend_valid=True,
        )
        self.assertEqual(confirmed["state"], CandidateState.BUY_CANDIDATE.value)
        self.assertEqual(confirmed["confirmation_rounds"], 2)

    def test_three_board_requires_three_samples_and_seal_resets(self):
        pool = ObservationPool()
        pool.records["sh600002"] = {
            "code": "sh600002", "name": "三板", "sources": ["limit"],
            "first_observed_date": "2026-10-20", "status": "observing",
            "strategy": CandidateStrategy.LIMIT_UP_CONTINUATION.value,
            "state": CandidateState.OBSERVING.value,
            "limit_streak": 3,
            "observation_dates": ["2026-10-22", "2026-10-23"],
            "weak_dates": [], "history": [],
        }
        current = pool.records["sh600002"]
        for minute in (0, 20, 40):
            current = pool.observe_candidate_sample(
                "sh600002", datetime(2026, 10, 23, 10, minute),
                ordinary_gates_passed=True, price_trend_valid=True,
                limit_streak=3,
            )
        self.assertEqual(current["state"], CandidateState.BUY_CANDIDATE.value)
        self.assertEqual(current["confirmation_rounds"], 3)

        sealed = pool.observe_candidate_sample(
            "sh600002", datetime(2026, 10, 23, 11, 0),
            ordinary_gates_passed=True, price_trend_valid=True,
            limit_streak=3, sealed=True,
        )
        self.assertEqual(sealed["state"], CandidateState.OBSERVING.value)
        self.assertEqual(sealed["confirmation_rounds"], 0)
        self.assertTrue(sealed["continuous_observation"])

    def test_environment_gate_off_records_evidence_without_blocking(self):
        pool = ObservationPool()
        pool.records["sh600003"] = {
            "code": "sh600003", "name": "样本", "sources": ["strict"],
            "first_observed_date": "2026-10-20", "status": "observing",
            "strategy": CandidateStrategy.PRE_BREAKOUT.value,
            "state": CandidateState.OBSERVING.value,
            "observation_dates": [], "weak_dates": [], "history": [],
        }
        result = pool.apply_promotion_environment(
            pool.records["sh600003"],
            {
                "shanghai_change_pct": -1.0,
                "limit_up_count": 10,
                "limit_down_count": 30,
            },
            enabled=False,
            at=datetime(2026, 10, 23, 15),
        )
        self.assertFalse(result["blocked"])
        self.assertTrue(result["evidence"])
        self.assertIsNone(result["reason"])

    def test_flow_window_keeps_five_dates_and_blocks_sustained_outflow(self):
        pool = ObservationPool()
        pool.records["sh600001"] = {
            "code": "sh600001", "name": "样本", "sources": ["strict"],
            "first_observed_date": "2026-10-20", "status": "observing",
            "strategy": CandidateStrategy.PRE_BREAKOUT.value,
            "state": CandidateState.OBSERVING.value,
            "observation_dates": [], "weak_dates": [], "history": [],
            "flow_window": [],
        }
        for day in (17, 18, 19, 20, 21, 22):
            result = pool.record_fund_flow_snapshot(
                "sh600001", self.flow(day, -4.0), change_pct=-1.0
            )
        self.assertEqual(len(result["flow_window"]), 5)
        self.assertEqual(result["flow_window"][0]["quote_date"], "2026-10-18")
        self.assertEqual(
            result["flow_window_assessment"]["tone"],
            FundFlowTone.SUSTAINED_OUTFLOW.value,
        )
        self.assertTrue(result["_flow_blocks_promotion"])

    def test_legacy_record_gets_chip_defaults(self):
        # 旧缓存没有 chip 键：迁移补默认值，不炸也不猜数据
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pool.json"
            path.write_text(json.dumps(legacy_payload()), encoding="utf-8")
            pool = ObservationPool(path)
            record = pool.records["sh600000"]
            self.assertIsNone(record.get("chip_metrics"))
            self.assertIsNone(record.get("chip_line"))

    @staticmethod
    def _bars(count=400):
        rows = []
        day = datetime(2025, 1, 6)
        for index in range(count):
            while day.weekday() >= 5:
                day += timedelta(days=1)
            close = 10 + index * 0.01
            rows.append({"date": day.strftime("%Y-%m-%d"), "open": close * 0.995,
                         "high": close * 1.01, "low": close * 0.99,
                         "close": close, "volume": 1000.0})
            day += timedelta(days=1)
        return rows

    def test_review_copies_chip_fields_into_record(self):
        pool = ObservationPool()
        at = datetime(2026, 11, 26, 15, 30)
        hit = {"code": "sh600001", "name": "样本", "source": "limit",
               "quote_date": "2026-11-26", "limit_streak": 1, "open_count": 0,
               "seal_quality_score": 70, "seal_quality_coverage_pct": 80,
               "chip_metrics": {"profit_ratio_pct": 30.0},
               "chip_line": "筹码：获利盘30%", "price": 10.0}
        pool.review([hit], at, histories={"sh600001": self._bars()}, benchmark=self._bars())
        record = pool.records["sh600001"]
        self.assertEqual(record["chip_line"], "筹码：获利盘30%")
        self.assertEqual(record["chip_metrics"], {"profit_ratio_pct": 30.0})

    def test_item_for_exposes_chip_fields(self):
        from observation_ui import _item_for
        record = {"code": "sh600001", "name": "样本",
                  "chip_line": "筹码：获利盘30%",
                  "chip_metrics": {"profit_ratio_pct": 30.0},
                  "history": []}
        item = _item_for(record, datetime(2026, 11, 26, 15, 30))
        self.assertEqual(item["chip_line"], "筹码：获利盘30%")
        self.assertEqual(item["chip_metrics"]["profit_ratio_pct"], 30.0)


if __name__ == "__main__":
    unittest.main()
