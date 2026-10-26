#!/usr/bin/env python3

from datetime import date, timedelta, datetime
import unittest

from candidate_ranking_policy import CandidateRankingPolicy
from mainline_strength import MainlineEvidence
from observation_pool import ObservationPool


def bars(count=65):
    end_date = date(2026, 10, 14)
    dates = []
    while len(dates) < count:
        if end_date.weekday() < 5:
            dates.append(end_date)
        end_date -= timedelta(days=1)
    rows = []
    for index, current in enumerate(reversed(dates)):
        close = 10.0 + index * 0.02
        rows.append({
            "date": current.isoformat(), "open": close,
            "high": close + 0.3, "low": close - 0.3,
            "close": close, "volume": 60 if index >= 60 else 100,
        })
    return rows


def evidence(*, level="较强待确认", weekly="UP", monthly="UP", trend_weak=False, mainline=None):
    return {
        "technical_assessment": {
            "technical_score": 82,
            "trend_points": 30,
            "structure_points": 20,
            "momentum_points": 17,
            "risk_points": 15,
            "level": level,
            "primary_advice": "唯一建议",
            "trend_weak": trend_weak,
        },
        "technical_trend_snapshot": {
            "weekly_trend": weekly,
            "monthly_trend": monthly,
            "trend_weak": trend_weak,
        },
        "mainline_evidence": mainline,
        "candidate_role_evidence": {
            "sector_change_pct": 2,
            "sector_change_rank_pct": 10,
            "sector_turnover_rank_pct": 10,
            "sector_main_net_ratio_pct": 1,
            "stock_change_pct": 2,
            "stock_turnover_rank_pct": 5,
            "limit_streak": 0,
            "seal_quality_score": None,
            "seal_quality_coverage_pct": None,
        },
    }


def mainline(*, mainline_status=True, latest_strong=True, strong_watch=False):
    return {
        "is_mainline": mainline_status,
        "strong_watch": strong_watch,
        "strong_days": 3,
        "evaluated_days": 5,
        "latest_strong": latest_strong,
        "first_divergence": strong_watch,
        "severe_break": False,
        "history_days": 5,
        "label": "持续主线" if mainline_status else "单日强势·尚未形成主线",
        "reason": "测试",
    }


class ObservationMainlineIntegrationTests(unittest.TestCase):
    def assess(self, payload):
        return ObservationPool._assess(
            bars(), bars(), strong_candidate=True,
            technical_assessment=payload.get("technical_assessment"),
            technical_trend_snapshot=payload.get("technical_trend_snapshot"),
            mainline_evidence=payload.get("mainline_evidence"),
            candidate_role_evidence=payload.get("candidate_role_evidence"),
        )

    def test_four_of_four_cannot_override_risk_priority(self):
        record = self.assess(evidence(level="风险优先"))
        self.assertFalse(record["can_enter"])
        self.assertIn("风险优先", record["reason"])

    def test_single_day_strong_does_not_promote_mainline_role(self):
        record = self.assess(evidence(mainline=mainline(mainline_status=False)))
        self.assertEqual(record["candidate_score_breakdown"]["role_points"], 0)

    def test_missing_trend_stays_observing_and_score_four_stays_four(self):
        record = self.assess(evidence(weekly="MISSING", monthly="MISSING"))
        self.assertEqual(record["score"], 4)
        self.assertFalse(record["can_enter"])
        self.assertIn("数据不足", record["reason"])

    def test_review_persists_new_fields(self):
        pool = ObservationPool()
        pool.review(
            [{"code": "sh600001", "name": "甲", "source": "strict"}],
            datetime(2026, 10, 14, 18),
            histories={"sh600001": bars()},
            benchmark=bars(),
            candidate_evidence={"sh600001": evidence(mainline=mainline())},
        )
        record = pool.records["sh600001"]
        self.assertIn("technical_assessment", record["history"][-1])
        self.assertIn("candidate_composite_score", record)
        self.assertIn("candidate_role_evidence", record["history"][-1])


if __name__ == "__main__":
    unittest.main()
