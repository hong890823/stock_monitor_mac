#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import unittest

from alert_push_policy import PUSH, RECORD_ONLY, classify_alert


class AlertPushPolicyTests(unittest.TestCase):
    def assertPush(self, decision, msg=None):
        self.assertEqual(decision.delivery, PUSH, msg or decision.reason)
        self.assertTrue(decision.is_push)
        self.assertTrue(decision.reason)

    def assertRecord(self, decision, msg=None):
        self.assertEqual(decision.delivery, RECORD_ONLY, msg or decision.reason)
        self.assertFalse(decision.is_push)
        self.assertTrue(decision.reason)

    # ── 事实与观察类 ─────────────────────────────────────────

    def test_observation_entry_pushes(self):
        self.assertPush(classify_alert(kind="OBSERVATION_ENTRY"))

    def test_seal_event_matrix(self):
        self.assertPush(classify_alert(kind="SEAL_EVENT", seal_kind="炸板"))
        self.assertRecord(classify_alert(kind="SEAL_EVENT", seal_kind="封板"))
        self.assertRecord(classify_alert(kind="SEAL_EVENT", seal_kind="回封"))
        self.assertPush(classify_alert(kind="SEAL_EVENT"))  # 未知事件 fail-open

    def test_leader_event_records(self):
        for leader_kind in ("strong", "faded", "blowout_repeat", "sealed"):
            with self.subTest(leader_kind=leader_kind):
                self.assertRecord(classify_alert(kind="LEADER_EVENT", leader_kind=leader_kind))

    def test_market_alert_matrix(self):
        self.assertRecord(classify_alert(kind="MARKET_ALERT", alert_type="gap_fade", alert_level="warning"))
        self.assertPush(classify_alert(kind="MARKET_ALERT", alert_type="speed", alert_level="danger"))
        self.assertPush(classify_alert(kind="MARKET_ALERT", alert_type="plunge", alert_level="crash"))
        self.assertRecord(classify_alert(kind="MARKET_ALERT", alert_type="weaken", alert_level="warning"))
        self.assertRecord(classify_alert(kind="MARKET_ALERT", alert_type="weaken", alert_level="info"))

    def test_dip_rebound_records(self):
        self.assertRecord(classify_alert(kind="DIP_REBOUND"))

    def test_flow_advice_observation_records(self):
        self.assertRecord(classify_alert(kind="FLOW_ADVICE_OBSERVATION"))

    def test_first_board_reclaim_records(self):
        self.assertRecord(classify_alert(kind="FIRST_BOARD_RECLAIM_OBSERVATION"))

    def test_portfolio_intraday_forward_records(self):
        self.assertRecord(classify_alert(kind="PORTFOLIO_INTRADAY_FORWARD"))

    # ── 点火分级双段 ─────────────────────────────────────────

    def test_ignition_observation_and_confirm_push(self):
        self.assertPush(classify_alert(kind="IGNITION", phase="observe"))
        self.assertPush(classify_alert(kind="IGNITION", phase="confirm"))
        self.assertPush(classify_alert(kind="IGNITION"))

    def test_ignition_outcome_records(self):
        self.assertRecord(classify_alert(kind="IGNITION_OUTCOME"))
        self.assertRecord(classify_alert(kind="IGNITION", phase="outcome"))

    # ── 组合状态与补仓 ───────────────────────────────────────

    def test_portfolio_state_matrix(self):
        self.assertRecord(classify_alert(kind="PORTFOLIO_STATE", portfolio_state="WATCH"))
        self.assertPush(classify_alert(kind="PORTFOLIO_STATE", portfolio_state="EXIT"))
        self.assertPush(classify_alert(kind="PORTFOLIO_STATE", portfolio_state="REDUCE"))
        self.assertRecord(classify_alert(
            kind="PORTFOLIO_STATE", portfolio_state="EXIT", suppress_push=True))
        self.assertRecord(classify_alert(
            kind="PORTFOLIO_STATE", portfolio_state="REDUCE", suppress_push=True))
        self.assertPush(classify_alert(kind="PORTFOLIO_STATE", portfolio_state="???"))

    def test_holding_add_matrix(self):
        self.assertPush(classify_alert(
            kind="HOLDING_ADD", advice={"confirmed": True}, support_valid=True))
        self.assertRecord(classify_alert(
            kind="HOLDING_ADD", advice={"confirmed": True}, support_valid=False))
        self.assertRecord(classify_alert(
            kind="HOLDING_ADD", advice={"confirmed": True}, support_valid=None))
        self.assertRecord(classify_alert(
            kind="HOLDING_ADD", advice={"confirmed": False}, support_valid=True))
        self.assertRecord(classify_alert(kind="HOLDING_ADD_WAIT"))

    def test_etf_support_observation_pushes(self):
        self.assertPush(classify_alert(kind="ETF_SUPPORT_OBSERVATION"))

    # ── 盘中信号：处置指令 vs 观察 ───────────────────────────

    def test_next_day_review_pushes(self):
        self.assertPush(classify_alert(kind="INTRADAY_SIGNAL", signal_type="T+1次日处置"))

    def test_risk_disposal_matrix(self):
        for signal_type in ("跌破支撑", "离场风险"):
            with self.subTest(signal_type=signal_type):
                self.assertPush(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type, guard_level="actionable"))
                self.assertPush(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type, guard_level="next_day"))
                self.assertRecord(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type, guard_level="risk_fact"))
                self.assertRecord(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type, guard_level="observation"))
                self.assertPush(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type,
                    advice={"confirmed": True}))
                self.assertRecord(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type,
                    advice={"confirmed": False}))

    def test_exit_window_and_t_sell_matrix(self):
        for signal_type in ("反弹至压力", "冲高做T"):
            with self.subTest(signal_type=signal_type):
                self.assertPush(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type, guard_level="actionable"))
                self.assertRecord(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type, guard_level="observation"))
                self.assertPush(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type,
                    advice={"confirmed": True}))
                self.assertRecord(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type,
                    advice={"confirmed": False}))

    def test_support_op_requires_valid_support_and_actionable(self):
        for signal_type in ("站回支撑", "回踩接回", "回踩支撑"):
            with self.subTest(signal_type=signal_type):
                self.assertPush(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type,
                    guard_level="actionable", support_valid=True))
                self.assertRecord(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type,
                    guard_level="actionable", support_valid=False))
                self.assertRecord(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type,
                    guard_level="actionable", support_valid=None))
                self.assertRecord(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type,
                    guard_level="observation", support_valid=True))

    def test_observation_signal_types_record(self):
        for signal_type in (
            "强势延续观察", "龙头封板暂缓", "高成交额谨慎观察",
            "趋势转弱观察", "交易条件观察", "高开低走", "放量突破",
        ):
            with self.subTest(signal_type=signal_type):
                self.assertRecord(classify_alert(
                    kind="INTRADAY_SIGNAL", signal_type=signal_type,
                    guard_level="actionable", support_valid=True))

    # ── fail-open ────────────────────────────────────────────

    def test_unknown_kind_or_signal_defaults_to_push(self):
        self.assertPush(classify_alert())
        self.assertPush(classify_alert(kind="SOME_NEW_KIND"))
        self.assertPush(classify_alert(kind="INTRADAY_SIGNAL", signal_type="未来信号"))


class EntryReviewClassificationTests(unittest.TestCase):
    """尾盘失效复核（2026-11-30）的投递分类与盘后放行成员。"""

    def test_observation_entry_review_is_push(self):
        decision = classify_alert(kind="OBSERVATION_ENTRY_REVIEW")
        self.assertTrue(decision.is_push)
        self.assertIn("买点失效复核", decision.reason)

    def test_after_hours_push_kinds_contains_entry_review(self):
        from alert_push_policy import AFTER_HOURS_PUSH_KINDS, TODAY_SIGNAL_KINDS
        self.assertIn("OBSERVATION_ENTRY_REVIEW", AFTER_HOURS_PUSH_KINDS)
        # 买点确认进今日信号（2026-11-30 行为变化）
        self.assertIn("OBSERVATION_ENTRY", TODAY_SIGNAL_KINDS)


if __name__ == "__main__":
    unittest.main()
