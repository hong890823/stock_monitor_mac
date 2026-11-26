#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""投递分类（alert_push_policy → _notify）的仅记录通道契约测试。"""

import os
import sys
import unittest
from datetime import datetime
from unittest.mock import Mock


sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from stock_menubar import StockMenuBar


def make_subject():
    subject = object.__new__(StockMenuBar)
    subject.log = Mock()
    subject._is_market_open = Mock(return_value=True)
    subject._daily_advice_store = Mock()
    subject._deliver_notification = Mock(return_value=True)
    subject._record_alert_history = Mock()
    subject.portfolio = {"positions": []}
    return subject


class RecordOnlyDeliveryTests(unittest.TestCase):
    def test_record_only_kind_writes_history_without_delivery(self):
        subject = make_subject()
        sent = subject._notify(
            "💧 资金环境观察", "现价 30.00", "观察事实",
            history={"kind": "FLOW_ADVICE_OBSERVATION", "code": "sh600519"},
        )
        self.assertEqual(sent, "record_only")
        self.assertTrue(sent)          # 真值契约：调用方按已消费处理
        self.assertIsNot(sent, True)   # 但不等于已推送
        subject._deliver_notification.assert_not_called()
        subject._record_alert_history.assert_called_once()
        kwargs = subject._record_alert_history.call_args.kwargs
        self.assertEqual("record_only", kwargs.get("delivery_status"))
        self.assertEqual("record", subject._record_alert_history.call_args.args[4])

    def test_record_only_never_touches_advice_store(self):
        subject = make_subject()
        subject._notify(
            "🔎 交易条件观察", "现价 30.00", "条件未过，仅观察",
            history={"kind": "INTRADAY_SIGNAL", "signal_type": "交易条件观察",
                     "code": "sh600519"},
        )
        subject._daily_advice_store.prepare.assert_not_called()

    def test_pushable_kind_still_delivers(self):
        subject = make_subject()
        sent = subject._notify(
            "💥 华天科技 炸板", "封板事件", "涨停打开",
            history={"kind": "SEAL_EVENT", "seal_kind": "炸板", "code": "sz002185"},
        )
        self.assertIs(sent, True)
        subject._deliver_notification.assert_called_once()
        subject._record_alert_history.assert_not_called()  # 由投递层记录 submitted

    def test_record_history_false_bypasses_classifier(self):
        subject = make_subject()
        sent = subject._notify(
            "🚨 告警打断测试", "测试", "验通道",
            record_history=False, allow_after_hours=True,
            history={"kind": "FLOW_ADVICE_OBSERVATION"},
        )
        self.assertIs(sent, True)
        subject._deliver_notification.assert_called_once()

    def test_after_hours_gate_precedes_classification(self):
        subject = make_subject()
        subject._is_market_open = Mock(return_value=False)
        sent = subject._notify(
            "💧 资金环境观察", "现价 30.00", "观察事实",
            history={"kind": "FLOW_ADVICE_OBSERVATION", "code": "sh600519"},
        )
        self.assertIs(sent, False)
        subject._record_alert_history.assert_not_called()
        subject._deliver_notification.assert_not_called()

    def test_intraday_actionable_signal_pushes_and_waits_record(self):
        subject = make_subject()
        subject.portfolio = {"positions": [
            {"code": "sz002185", "name": "华天科技", "quantity": 300},
        ]}
        sent = subject._notify(
            "📈 华天科技 冲高做T", "现价 14.40", "做T候选",
            history={"kind": "INTRADAY_SIGNAL", "signal_type": "冲高做T",
                     "code": "sz002185",
                     "advice": {"confirmed": True, "guard_level": "actionable"}},
        )
        self.assertIs(sent, True)
        subject._deliver_notification.assert_called_once()

        sent = subject._notify(
            "🔎 华天科技 做T条件待确认", "现价 14.40", "条件未过；不执行做T",
            history={"kind": "INTRADAY_SIGNAL", "signal_type": "交易条件观察",
                     "code": "sz002185"},
        )
        self.assertEqual(sent, "record_only")


class DisposalDedupTests(unittest.TestCase):
    def test_mark_and_query_resets_by_date(self):
        subject = object.__new__(StockMenuBar)
        subject._daily_disposal_pushed = {"date": "", "codes": set()}
        at = datetime(2026, 11, 26, 10, 0)
        self.assertFalse(subject._disposal_already_pushed("sh600522", at=at))
        subject._mark_disposal_pushed("sh600522", at=at)
        self.assertTrue(subject._disposal_already_pushed("sh600522", at=at))
        self.assertFalse(subject._disposal_already_pushed("sh600522", at=at.replace(day=27)))
        # 跨日后重置：旧记录不再压制
        subject._mark_disposal_pushed("sh600522", at=at.replace(day=27))
        self.assertTrue(subject._disposal_already_pushed("sh600522", at=at.replace(day=27)))

    def test_absent_bucket_is_safe(self):
        subject = object.__new__(StockMenuBar)
        self.assertFalse(subject._disposal_already_pushed("sh600522"))


if __name__ == "__main__":
    unittest.main()
