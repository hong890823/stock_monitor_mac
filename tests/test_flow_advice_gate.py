#!/usr/bin/env python3
"""四象限资金建议对盘中动作的抑制/暂缓边界。"""

import os
import sys
import unittest
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from intraday_tactics import IntradaySignal, IntradaySignalType
from market_flow_advice import FlowAdvice
from tests.test_intraday_trade_integration import FakeLedger, bar, subject


def flow_advice(**overrides):
    values = dict(
        quadrant="both_outflow",
        label="资金同步流出",
        note="大盘与个股资金同步流出；风险复核优先。",
        short="｜大盘与个股资金流出",
    )
    values.update(overrides)
    return FlowAdvice(**values)


def signal(signal_type, body="原始盘口条件"):
    return IntradaySignal(signal_type, "标题", body, body)


class FlowAdviceGateTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 20, 10, 46)
        self.app = subject(
            [bar("2026-10-20 10:45:00", 12.1)],
            [bar("2026-10-20 10:30:00", 12.1)],
            FakeLedger(),
        )

    def apply(self, signal_type, advice):
        return self.app._apply_intraday_trade_policy(
            signal(signal_type), "sz000737", "北方铜业", 12.1, 12.0, 13.0,
            now=self.now, buy_capacity_quantity=100,
            trade_date="2026-10-20", flow_advice=advice,
        )

    def test_both_outflow_turns_executable_buy_into_observation(self):
        for signal_type in (IntradaySignalType.PULLBACK, IntradaySignalType.T_BUY):
            with self.subTest(signal_type=signal_type):
                result = self.apply(signal_type, flow_advice(suppress_buy=True))
                self.assertEqual(IntradaySignalType.TRADE_WAIT, result.signal_type)
                self.assertEqual({}, result.advice)
                self.assertIn("仅观察", result.notification_body)
                self.assertNotIn("可买入", result.notification_body)
                self.assertNotIn("小仓补", result.notification_body)

    def test_both_inflow_defers_t_sell_as_fund_observation(self):
        result = self.apply(
            IntradaySignalType.T_SELL,
            flow_advice(
                quadrant="both_inflow", label="资金共振偏多",
                note="大盘与个股资金同步流入。", short="｜资金共振偏多",
                defer_t_sell=True,
            ),
        )
        self.assertEqual(IntradaySignalType.T_HOLD_CAUTION, result.signal_type)
        self.assertEqual({}, result.advice)
        self.assertIn("资金共振偏多", result.title)
        self.assertNotIn("高成交额", result.title)
        self.assertIn("暂缓", result.notification_body)

    def test_risk_signal_is_not_suppressed_by_flow_advice(self):
        result = self.apply(
            IntradaySignalType.BREAK_SUPPORT,
            flow_advice(suppress_buy=True),
        )
        self.assertNotEqual("🔎 北方铜业 资金环境观察", result.title)

    def test_missing_flow_advice_keeps_existing_path(self):
        result = self.app._apply_intraday_trade_policy(
            signal(IntradaySignalType.PULLBACK), "sz000737", "北方铜业",
            12.1, 12.0, 13.0, now=self.now, trade_date="2026-10-20",
        )
        self.assertNotEqual("🔎 北方铜业 资金环境观察", result.title)


if __name__ == "__main__":
    unittest.main()