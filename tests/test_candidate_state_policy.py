#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import unittest
from datetime import datetime

from candidate_state_policy import (
    CandidateReviewInput,
    CandidateState,
    CandidateStrategy,
    advance_candidate,
    effective_observation_dates,
    required_confirmation_rounds,
    route_source,
)


def review(at, ordinary=True, trend_weak=False, **overrides):
    values = dict(
        at=at,
        ordinary_gates_passed=ordinary,
        trend_weak=trend_weak,
        price_trend_valid=True,
        fresh_sample=True,
        sealed=False,
        limit_streak=1,
        environment_blocked=False,
    )
    values.update(overrides)
    return CandidateReviewInput(**values)


def record(**overrides):
    values = {
        "state": CandidateState.OBSERVING.value,
        "strategy": CandidateStrategy.PRE_BREAKOUT.value,
        "confirmation_rounds": 0,
        "confirmation_started_at": None,
        "last_confirmation_at": None,
        "observation_dates": [],
        "weak_dates": [],
        "continuous_observation": False,
        "limit_up_blocked": False,
    }
    values.update(overrides)
    return values


class CandidateStatePolicyTests(unittest.TestCase):
    def test_rounds_follow_limit_streak(self):
        self.assertEqual(required_confirmation_rounds(1), 2)
        self.assertEqual(required_confirmation_rounds(2), 2)
        self.assertEqual(required_confirmation_rounds(3), 3)
        self.assertEqual(required_confirmation_rounds(9), 3)

    def test_source_routes_to_three_strategy_tracks(self):
        self.assertEqual(route_source("strict"), CandidateStrategy.PRE_BREAKOUT)
        self.assertEqual(route_source("five_waiting"), CandidateStrategy.PRE_BREAKOUT)
        self.assertEqual(route_source("strong"), CandidateStrategy.LEADER)
        self.assertEqual(
            route_source("limit", limit_candidate=True),
            CandidateStrategy.LIMIT_UP_CONTINUATION,
        )

    def test_two_round_confirmation_uses_time_separated_samples(self):
        # 已满两个完整交易日的候选（观察日期已有两天），盘中两轮时间分离样本完成确认
        seeded = record(observation_dates=["2026-10-22", "2026-10-23"])
        state = advance_candidate(
            seeded,
            review(datetime(2026, 10, 23, 10, 0)),
        )
        self.assertEqual(state.record["confirmation_rounds"], 1)
        self.assertEqual(state.record["state"], CandidateState.NEAR_ENTRY.value)

        too_close = advance_candidate(
            state.record,
            review(datetime(2026, 10, 23, 10, 10)),
        )
        self.assertEqual(too_close.record["confirmation_rounds"], 1)
        self.assertTrue(too_close.blockers)

        confirmed = advance_candidate(
            too_close.record,
            review(datetime(2026, 10, 23, 10, 15)),
        )
        self.assertEqual(confirmed.record["confirmation_rounds"], 2)
        self.assertEqual(confirmed.record["state"], CandidateState.BUY_CANDIDATE.value)

    def test_confirmation_window_expires_after_45_minutes(self):
        started = record(
            state=CandidateState.NEAR_ENTRY.value,
            observation_dates=["2026-10-22", "2026-10-23"],
            confirmation_rounds=1,
            confirmation_started_at=datetime(2026, 10, 23, 10, 0).isoformat(),
            last_confirmation_at=datetime(2026, 10, 23, 10, 0).isoformat(),
        )
        state = advance_candidate(
            started,
            review(datetime(2026, 10, 23, 11, 1)),
        )
        self.assertEqual(state.record["confirmation_rounds"], 1)
        self.assertEqual(state.record["state"], CandidateState.NEAR_ENTRY.value)
        self.assertEqual(
            state.record["confirmation_started_at"],
            datetime(2026, 10, 23, 11, 1).isoformat(),
        )

    def test_three_board_candidate_requires_three_rounds(self):
        current = record(observation_dates=["2026-10-22", "2026-10-23"])
        for minute in (0, 20, 40):
            current = advance_candidate(
                current,
                review(datetime(2026, 10, 23, 10, minute), limit_streak=3),
            ).record
        self.assertEqual(current["confirmation_rounds"], 3)
        self.assertEqual(current["state"], CandidateState.BUY_CANDIDATE.value)

    def test_price_trend_invalid_keeps_observing(self):
        # 价格/趋势条件未通过时不推进确认（价格门槛单独即拦截）
        state = advance_candidate(
            record(),
            review(
                datetime(2026, 10, 23, 10, 0),
                price_trend_valid=False,
            ),
        )
        self.assertEqual(state.record["confirmation_rounds"], 0)
        self.assertEqual(state.record["state"], CandidateState.OBSERVING.value)
        self.assertTrue(any("价格" in reason for reason in state.blockers))

    def test_soft_risk_downgrades_one_step_without_resetting_rounds(self):
        current = record(
            state=CandidateState.BUY_CANDIDATE.value,
            observation_dates=["2026-10-21", "2026-10-22"],
            confirmation_rounds=2,
            confirmation_started_at=datetime(2026, 10, 22, 15).isoformat(),
            last_confirmation_at=datetime(2026, 10, 22, 15).isoformat(),
            entry_confirmed_at=datetime(2026, 10, 22, 15).isoformat(),
        )
        paused = advance_candidate(
            current,
            review(datetime(2026, 10, 23, 15), soft_structure_blocked=True),
        )
        self.assertEqual(paused.record["state"], CandidateState.NEAR_ENTRY.value)
        self.assertEqual(paused.record["confirmation_rounds"], 2)
        self.assertNotIn("entry_confirmed_at", paused.record)

        resumed = advance_candidate(
            paused.record,
            review(datetime(2026, 10, 24, 15)),
        )
        self.assertEqual(resumed.record["state"], CandidateState.BUY_CANDIDATE.value)
        self.assertEqual(resumed.record["confirmation_rounds"], 3)

    def test_soft_risk_does_not_push_structure_ready_candidate_back_to_observing(self):
        state = advance_candidate(
            record(),
            review(
                datetime(2026, 10, 23, 15),
                ordinary=False,
                near_entry_ready=True,
                soft_structure_blocked=True,
            ),
        )
        self.assertEqual(state.record["state"], CandidateState.NEAR_ENTRY.value)
        self.assertEqual(state.record["confirmation_rounds"], 0)

    def test_market_gate_does_not_block_near_entry_progress(self):
        at = datetime(2026, 10, 23, 15)
        state = advance_candidate(
            record(),
            review(
                at,
                ordinary=False,
                near_entry_ready=True,
                market_gate_blocked=True,
            ),
        )
        self.assertEqual(state.record["state"], CandidateState.NEAR_ENTRY.value)
        self.assertIn("2026-10-23", state.record["gated_dates"])
        self.assertTrue(any("市场环境暂缓执行" in reason for reason in state.blockers))

    def test_market_gate_does_not_demote_existing_buy_candidate(self):
        current = record(
            state=CandidateState.BUY_CANDIDATE.value,
            observation_dates=["2026-10-21", "2026-10-22"],
            confirmation_rounds=2,
            confirmation_started_at=datetime(2026, 10, 22, 15).isoformat(),
            last_confirmation_at=datetime(2026, 10, 22, 15).isoformat(),
            entry_confirmed_at=datetime(2026, 10, 22, 15).isoformat(),
        )
        state = advance_candidate(
            current,
            review(datetime(2026, 10, 23, 15), market_gate_blocked=True),
        )
        self.assertEqual(state.record["state"], CandidateState.BUY_CANDIDATE.value)
        self.assertEqual(state.record["confirmation_rounds"], 3)
        self.assertEqual(state.record["entry_confirmed_at"], "2026-10-23T15:00:00")

    def test_gated_days_still_validate_a_mature_structure(self):
        current = record(
            observation_dates=["2026-10-21", "2026-10-22"],
            gated_dates=["2026-10-21", "2026-10-22"],
            confirmation_rounds=1,
            confirmation_started_at=datetime(2026, 10, 22, 15).isoformat(),
            last_confirmation_at=datetime(2026, 10, 22, 15).isoformat(),
        )
        state = advance_candidate(
            current,
            review(datetime(2026, 10, 23, 15), market_gate_blocked=True),
        )
        self.assertEqual(state.record["state"], CandidateState.BUY_CANDIDATE.value)
        self.assertEqual(state.record["confirmation_rounds"], 2)
        self.assertEqual(effective_observation_dates(state.record), [])

    def test_gated_days_do_not_consume_ten_day_elimination_window(self):
        current = record(
            observation_dates=[f"2026-10-{day:02d}" for day in range(11, 21)],
            gated_dates=["2026-10-11", "2026-10-12", "2026-10-13"],
        )
        state = advance_candidate(
            current,
            review(datetime(2026, 10, 21, 15), ordinary=False),
        )
        self.assertNotEqual(state.record["state"], CandidateState.ELIMINATED.value)
        self.assertEqual(len(effective_observation_dates(state.record)), 8)

    def test_same_day_gate_is_removed_when_data_becomes_complete(self):
        at = datetime(2026, 10, 23, 15)
        gated = advance_candidate(
            record(),
            review(at, ordinary=False, deferral_blocked=True),
        ).record
        self.assertIn("2026-10-23", gated["gated_dates"])

        recovered = advance_candidate(
            gated,
            review(at, ordinary=False, near_entry_ready=True),
        ).record
        self.assertNotIn("2026-10-23", recovered["gated_dates"])

    def test_confirmed_structure_risk_still_resets_rounds(self):
        current = record(
            state=CandidateState.BUY_CANDIDATE.value,
            observation_dates=["2026-10-21", "2026-10-22"],
            confirmation_rounds=2,
            confirmation_started_at=datetime(2026, 10, 22, 15).isoformat(),
            last_confirmation_at=datetime(2026, 10, 22, 15).isoformat(),
        )
        reset = advance_candidate(
            current,
            review(datetime(2026, 10, 23, 15), structure_risk=True),
        )
        self.assertEqual(reset.record["state"], CandidateState.OBSERVING.value)
        self.assertEqual(reset.record["confirmation_rounds"], 0)

    def test_sealed_candidate_observes_and_reseal_resets_confirmation(self):
        pending = record(
            state=CandidateState.NEAR_ENTRY.value,
            confirmation_rounds=1,
            confirmation_started_at=datetime(2026, 10, 23, 10, 0).isoformat(),
            last_confirmation_at=datetime(2026, 10, 23, 10, 0).isoformat(),
        )
        state = advance_candidate(
            pending,
            review(datetime(2026, 10, 23, 10, 30), sealed=True),
        )
        self.assertEqual(state.record["state"], CandidateState.OBSERVING.value)
        self.assertEqual(state.record["confirmation_rounds"], 0)
        self.assertTrue(state.record["continuous_observation"])
        self.assertTrue(state.record["limit_up_blocked"])
        self.assertEqual(state.blockers, ())

    def test_three_consecutive_weak_days_eliminate(self):
        current = record()
        for day in (21, 22, 23):
            current = advance_candidate(
                current,
                review(datetime(2026, 10, day, 15), trend_weak=True),
            ).record
        self.assertEqual(current["state"], CandidateState.ELIMINATED.value)

    def test_non_weak_day_resets_consecutive_weak_streak(self):
        # “连续”语义：弱一天、强一天、再弱两天不淘汰（累计口径才会）。
        # 用门槛未过的样本隔离弱日语义，避免晋级分支干扰
        current = record()
        for day, weak in ((21, True), (22, False), (23, True), (24, True)):
            current = advance_candidate(
                current,
                review(datetime(2026, 10, day, 15), ordinary=False, trend_weak=weak),
            ).record
        self.assertEqual(current["state"], CandidateState.OBSERVING.value)
        self.assertEqual(len(current["weak_dates"]), 2)

        # 第三个连续弱日才淘汰
        eliminated = advance_candidate(
            current,
            review(datetime(2026, 10, 27, 15), ordinary=False, trend_weak=True),
        ).record
        self.assertEqual(eliminated["state"], CandidateState.ELIMINATED.value)

    def test_sealed_days_do_not_count_toward_observation_limit(self):
        # 封板期间不累计观察日期：脱离涨停池后首次未封板复核不应立即触发
        # 10 日上限淘汰
        current = record(
            observation_dates=[f"2026-10-{day:02d}" for day in range(1, 9)]  # 8 个未封板观察日
        )
        sealed_days = [advance_candidate(
            current,
            review(datetime(2026, 10, day, 15), sealed=True),
        ).record for day in (9, 10, 11, 12, 13)]
        after_seal = sealed_days[-1]
        self.assertEqual(len(after_seal["observation_dates"]), 8)

        reopened = advance_candidate(
            after_seal,
            review(datetime(2026, 10, 14, 15), ordinary=False),
        ).record
        self.assertEqual(len(reopened["observation_dates"]), 9)
        self.assertNotEqual(reopened["state"], CandidateState.ELIMINATED.value)

    def test_ten_unconfirmed_observation_days_eliminate(self):
        current = record(
            observation_dates=[f"2026-10-{day:02d}" for day in range(11, 21)]
        )
        state = advance_candidate(
            current,
            review(datetime(2026, 10, 21, 15), ordinary=False),
        )
        self.assertEqual(state.record["state"], CandidateState.ELIMINATED.value)

    def test_daily_review_cadence_counts_rounds_across_days(self):
        # 生产复核链路每天 15:00 只复核一次：相邻复核间隔必然远超 45 分钟窗口，
        # 此时每个复核交易日计一轮，两个交易日完成确认（文档状态规则的口径）
        current = record(observation_dates=["2026-10-22", "2026-10-23"])
        current = advance_candidate(
            current, review(datetime(2026, 10, 23, 15)),
        ).record
        self.assertEqual(current["confirmation_rounds"], 1)
        self.assertEqual(current["state"], CandidateState.NEAR_ENTRY.value)

        confirmed = advance_candidate(
            current, review(datetime(2026, 10, 26, 15)),
        ).record
        self.assertEqual(confirmed["confirmation_rounds"], 2)
        self.assertEqual(confirmed["state"], CandidateState.BUY_CANDIDATE.value)

    def test_long_gap_between_daily_reviews_restarts_confirmation(self):
        current = record(
            observation_dates=["2026-10-22", "2026-10-23"],
            confirmation_rounds=1,
            confirmation_started_at=datetime(2026, 10, 23, 15).isoformat(),
            last_confirmation_at=datetime(2026, 10, 23, 15).isoformat(),
        )
        restarted = advance_candidate(
            current, review(datetime(2026, 10, 30, 15)),
        )
        self.assertEqual(restarted.record["confirmation_rounds"], 1)
        self.assertTrue(any("重新计时" in reason for reason in restarted.blockers))

    def test_promotion_requires_two_complete_days(self):
        # 未满两个完整交易日时，即使门槛全部通过也保持观察
        state = advance_candidate(
            record(observation_dates=["2026-10-23"]),
            review(datetime(2026, 10, 23, 15)),
        )
        self.assertEqual(state.record["state"], CandidateState.OBSERVING.value)
        self.assertTrue(any("完整交易日" in reason for reason in state.blockers))

    def test_missing_or_non_fresh_sample_does_not_mutate(self):
        original = record()
        state = advance_candidate(
            original,
            review(datetime(2026, 10, 23, 15), fresh_sample=False),
        )
        self.assertEqual(state.record, original)
        self.assertTrue(state.blockers)


if __name__ == "__main__":
    unittest.main()
