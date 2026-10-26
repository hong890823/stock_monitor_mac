from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from candidate_evidence import build_candidate_evidence, build_sector_strength_day
from candidate_ranking_policy import CandidateRankingPolicy
from sector_strength_history import SectorStrengthHistoryStore


def sector_rows():
    return [
        {"name": "半导体", "change": 2.0, "volume": 200},
        {"name": "机器人", "change": 3.0, "volume": 100},
        {"name": "医药", "change": -1.0, "volume": 300},
        {"name": "银行", "change": 0.5, "volume": 400},
    ]


def strong_history():
    rows = []
    for offset, date in enumerate(("2026-10-12", "2026-10-13", "2026-10-14")):
        rows.append(build_sector_strength_day(
            date,
            [
                {"name": "半导体", "change": 4.0, "volume": 400},
                {"name": "机器人", "change": 3.0 - offset * 0.1, "volume": 300},
                {"name": "医药", "change": 2.0, "volume": 200},
                {"name": "银行", "change": 1.0, "volume": 100},
            ],
        ))
    return rows


class CandidateEvidenceTests(unittest.TestCase):
    def test_sector_day_builds_change_and_turnover_rank_percentiles(self):
        day = build_sector_strength_day("2026-10-14", sector_rows())
        points = {point.name: point for point in day.points}
        self.assertEqual(points["机器人"].change_rank_pct, 25)
        self.assertEqual(points["半导体"].change_rank_pct, 50)
        self.assertEqual(points["银行"].turnover_rank_pct, 25)
        self.assertEqual(points["医药"].turnover_rank_pct, 50)

    def test_zero_turnover_is_missing_not_capacity_support(self):
        day = build_sector_strength_day("2026-10-14", [
            {"name": "半导体", "change": 2.0, "volume": 0},
        ])
        self.assertIsNone(day.points[0].turnover_rank_pct)

    def test_zero_main_net_ratio_is_kept_as_real_zero(self):
        day = build_sector_strength_day(
            "2026-10-14",
            [{"name": "半导体", "change": 2.0, "volume": 100}],
            sector_flows={"半导体": {"net_ratio_pct": 0}},
        )
        self.assertEqual(day.points[0].main_net_ratio_pct, 0)

    def test_candidate_selects_strongest_linked_mainline_without_fabricating_missing_ranks(self):
        evidence = build_candidate_evidence(
            {
                "code": "sh600001",
                "change_pct": 2.5,
                "limit_streak": 2,
                "open_count": 1,
                "seal_quality_score": 82,
                "seal_quality_coverage_pct": 95,
                "related_sectors": ["半导体", "机器人"],
            },
            build_sector_strength_day("2026-10-14", [
                {"name": "半导体", "change": 4.0, "volume": 400},
                {"name": "机器人", "change": 3.0, "volume": 300},
                {"name": "医药", "change": 2.0, "volume": 200},
                {"name": "银行", "change": 1.0, "volume": 100},
            ]),
            strong_history(),
        )
        self.assertTrue(evidence.mainline_evidence.is_mainline)
        self.assertEqual(evidence.mainline_evidence.label, "持续主线")
        self.assertEqual(evidence.candidate_role_evidence["sector_change_pct"], 4.0)
        self.assertEqual(evidence.candidate_role_evidence["sector_change_rank_pct"], 25)
        self.assertEqual(evidence.candidate_role_evidence["open_count"], 1)
        self.assertIsNone(evidence.candidate_role_evidence["stock_turnover_rank_pct"])

    def test_single_day_strong_sector_does_not_receive_mainline_role_points(self):
        current = build_sector_strength_day(
            "2026-10-14", [{"name": "半导体", "change": 3, "volume": 100}]
        )
        evidence = build_candidate_evidence(
            {"code": "sh600001", "change_pct": 2, "related_sectors": ["半导体"]},
            current,
            [],
        )
        result = CandidateRankingPolicy.score(
            technical_score=100,
            mainline=evidence.mainline_evidence,
            **evidence.candidate_role_evidence,
        )
        self.assertFalse(evidence.mainline_evidence.is_mainline)
        self.assertEqual(result.breakdown.role_points, 0)

    def test_missing_related_sector_gets_no_unrelated_mainline_credit(self):
        current = build_sector_strength_day("2026-10-14", sector_rows())
        evidence = build_candidate_evidence(
            {"code": "sh600001", "change_pct": 2}, current, strong_history()
        )
        self.assertFalse(evidence.mainline_evidence.is_mainline)
        self.assertIsNone(evidence.selected_sector)
        self.assertIsNone(evidence.candidate_role_evidence["sector_change_pct"])


class SectorStrengthHistoryStoreTests(unittest.TestCase):
    def test_store_replaces_same_day_and_keeps_only_ten_days(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sectors.json"
            store = SectorStrengthHistoryStore(path)
            for day in range(1, 12):
                store.upsert(build_sector_strength_day(
                    f"2026-10-{day:02d}",
                    [{"name": "半导体", "change": day / 10, "volume": day}],
                ))
            store.upsert(build_sector_strength_day(
                "2026-10-11", [{"name": "半导体", "change": 9, "volume": 99}]
            ))
            restored = SectorStrengthHistoryStore(path)
            self.assertEqual(len(restored.days), 10)
            self.assertEqual(restored.days[-1].points[0].change_pct, 9)

    def test_failed_atomic_replace_preserves_previous_history(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "sectors.json"
            store = SectorStrengthHistoryStore(path)
            store.upsert(build_sector_strength_day(
                "2026-10-14", [{"name": "半导体", "change": 1, "volume": 1}]
            ))
            original = path.read_text(encoding="utf-8")
            with patch("sector_strength_history.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    store.upsert(build_sector_strength_day(
                        "2026-10-15", [{"name": "半导体", "change": 2, "volume": 2}]
                    ))
            self.assertEqual(path.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
