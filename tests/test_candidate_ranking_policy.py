#!/usr/bin/env python3

import unittest

from candidate_ranking_policy import CandidateRankingPolicy, CandidateScoreBreakdown
from mainline_strength import MainlineEvidence


def evidence(*, mainline, latest_strong=True, strong_watch=False, history_days=5):
    return MainlineEvidence(
        is_mainline=mainline,
        strong_watch=strong_watch,
        strong_days=3,
        evaluated_days=5,
        latest_strong=latest_strong,
        first_divergence=strong_watch,
        severe_break=False,
        history_days=history_days,
        label="测试",
        reason="测试",
    )


def active_mainline():
    return evidence(mainline=True)


def single_day():
    return evidence(mainline=False, latest_strong=True)


def diverging():
    return evidence(mainline=True, latest_strong=False, strong_watch=True)


def strong_role_inputs():
    return {
        "sector_change_pct": 2,
        "sector_change_rank_pct": 0.1,
        "sector_turnover_rank_pct": 0.1,
        "sector_main_net_ratio_pct": 1,
        "stock_change_pct": 2,
        "stock_turnover_rank_pct": 0.05,
        "limit_streak": 2,
        "seal_quality_score": 80,
        "seal_quality_coverage_pct": 90,
    }


class CandidateRankingPolicyTests(unittest.TestCase):
    def test_full_mainline_candidate_scores_100(self):
        result = CandidateRankingPolicy.score(
            technical_score=100, mainline=active_mainline(),
            sector_change_pct=2, sector_change_rank_pct=.1,
            sector_turnover_rank_pct=.1, sector_main_net_ratio_pct=1,
            stock_change_pct=2, stock_turnover_rank_pct=.05,
            limit_streak=2, seal_quality_score=80, seal_quality_coverage_pct=90,
        )
        self.assertEqual(result.breakdown, CandidateScoreBreakdown(35, 35, 20, 10, 100))

    def test_single_day_strong_has_no_core_role(self):
        result = CandidateRankingPolicy.score(
            technical_score=100, mainline=single_day(), **strong_role_inputs()
        )
        self.assertEqual(result.breakdown.sector_points, 18)
        self.assertEqual(result.breakdown.role_points, 0)

    def test_normal_mainline_divergence_keeps_roles_but_scores_25_sector(self):
        result = CandidateRankingPolicy.score(
            technical_score=100, mainline=diverging(), **strong_role_inputs()
        )
        self.assertEqual(result.breakdown.sector_points, 25)
        self.assertEqual(result.breakdown.role_points, 20)

    def test_missing_evidence_only_reduces_confidence(self):
        result = CandidateRankingPolicy.score(
            technical_score=100, mainline=active_mainline(),
            sector_change_pct=2, sector_change_rank_pct=.1,
            stock_change_pct=2, stock_turnover_rank_pct=20,
        )
        self.assertEqual(result.breakdown.role_points, 0)
        self.assertEqual(result.breakdown.confidence_points, 6)
        self.assertEqual(result.score_ceiling, 90)
        self.assertIn("缺核心角色证据", result.missing_components)

    def test_missing_mainline_evidence_exposes_real_score_ceiling(self):
        result = CandidateRankingPolicy.score(
            technical_score=100, mainline={},
        )
        self.assertEqual(result.breakdown.total, 35)
        self.assertEqual(result.score_ceiling, 45)
        self.assertIn("缺主线/板块证据", result.missing_components)

    def test_rank_is_stable_for_equal_scores(self):
        first = CandidateRankingPolicy.score(technical_score=70, mainline=single_day())
        second = CandidateRankingPolicy.score(technical_score=70, mainline=single_day())
        self.assertEqual(CandidateRankingPolicy.rank([first, second]), [first, second])


if __name__ == "__main__":
    unittest.main()
