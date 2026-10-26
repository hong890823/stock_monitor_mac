#!/usr/bin/env python3

from pathlib import Path
import tempfile
import unittest

from multi_timeframe_trend import PeriodTrend
from technical_assessment import TechnicalAssessment
from technical_trend_snapshot import (
    TechnicalTrendSnapshot,
    TechnicalTrendSnapshotJson,
    TechnicalTrendSnapshotStore,
)


def assessment():
    return TechnicalAssessment(
        technical_score=82,
        trend_points=30,
        structure_points=20,
        momentum_points=17,
        risk_points=15,
        level="较强待确认",
        primary_advice="可小仓观察",
        reason="趋势与结构较好",
        trend_weak=False,
        broken_support=False,
        hot_risk=False,
        allows_add_position=True,
    )


def snapshot(code):
    return TechnicalTrendSnapshot.from_assessment(
        code=code,
        name=f"股票{code[-1]}",
        as_of="2026-10-26",
        assessment=assessment(),
        weekly_trend=PeriodTrend.UP,
        monthly_trend=PeriodTrend.REPAIR,
    )


class TechnicalTrendSnapshotTests(unittest.TestCase):
    def test_snapshot_json_is_sorted_and_round_trips(self):
        snapshots = [snapshot("sh000002"), snapshot("sh000001")]
        raw = TechnicalTrendSnapshotJson.encode(snapshots)
        self.assertLess(raw.index("sh000001"), raw.index("sh000002"))
        self.assertEqual(
            TechnicalTrendSnapshotJson.decode(raw),
            sorted(snapshots, key=lambda item: item.code),
        )

    def test_unknown_trend_falls_back_to_missing(self):
        result = TechnicalTrendSnapshotJson.decode([{
            "code": "x",
            "weekly_trend": "UNKNOWN",
            "monthly_trend": "UNKNOWN",
        }])
        self.assertEqual(result[0].weekly_trend, PeriodTrend.MISSING)
        self.assertEqual(result[0].monthly_trend, PeriodTrend.MISSING)

    def test_invalid_numeric_cache_row_is_ignored_without_raising(self):
        snapshots = TechnicalTrendSnapshotJson.decode(
            '[{"code":"sh600000","technical_score":"bad"},'
            '{"code":"sh600001","technical_score":71}]'
        )
        self.assertEqual([item.code for item in snapshots], ["sh600001"])

    def test_old_cache_uses_waiting_copy_and_ignores_add_guidance(self):
        result = TechnicalTrendSnapshotJson.decode([{
            "code": "x",
            "addPositionGuidance": "旧补仓建议",
        }])[0]
        self.assertEqual(result.primary_advice, "暂无操作建议，等待重新计算")
        self.assertEqual(result.advice_reason, "旧缓存未包含评分依据，等待重新计算")

    def test_store_uses_temp_file_and_replace(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "_technical_trend_snapshot.json"
            store = TechnicalTrendSnapshotStore(path)
            store.save([snapshot("sh000001")])
            self.assertEqual(store.load()[0].code, "sh000001")


if __name__ == "__main__":
    unittest.main()
