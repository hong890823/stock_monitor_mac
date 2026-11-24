#!/usr/bin/env python3
"""持仓四象限切换的低频观察通知接入测试。"""

import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

from capital_flow import FlowCache
from intraday_fund_flow import FundFlowWindowTracker
from market_flow_advice import FlowAdviceTracker
from stock_menubar import StockMenuBar
from tests.test_capital_flow_integration import snapshot


class HoldingFlowAdviceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        subject = object.__new__(StockMenuBar)
        subject.portfolio = {
            "positions": [{"code": "sh600519", "name": "贵州茅台", "quantity": 100}]
        }
        self.now = datetime.now().replace(microsecond=0)
        subject.stock_data = {
            "sh600519": {"date": self.now.strftime("%Y-%m-%d"), "price": 10.0}
        }
        subject._capital_flow_cache = FlowCache(max_age_seconds=150)
        subject._capital_flow_lock = threading.Lock()
        subject._flow_advice_window_tracker = FundFlowWindowTracker()
        subject._flow_advice_lock = threading.Lock()
        subject._flow_advice_tracker = FlowAdviceTracker(
            Path(self.directory.name) / "flow_advice.json"
        )
        subject._flow_advice_state_error = False
        subject._capital_flow_sector_names_for = mock.Mock(return_value=[])
        subject._display_stock_name = mock.Mock(
            side_effect=lambda code, name=None: name or code
        )
        subject._notify = mock.Mock(return_value=True)
        self.subject = subject

    def put(self, key, net, ratio, turnover, at):
        kind = "market" if key == "market" else "stock"
        item = replace(
            snapshot(key, net, kind=kind, as_of=at),
            net_ratio_pct=ratio,
            turnover_yi=turnover,
        )
        self.subject._capital_flow_cache.put(item)
        self.subject._flow_context_for(key, now=at)

    def feed_outflow(self):
        base = self.now - timedelta(minutes=15)
        mid = self.now - timedelta(minutes=5)
        for at, market_net, market_turnover, stock_net, stock_turnover in (
            (base, 100.0, 20000, 2.0, 100),
            (mid, -50.0, 20050, -1.0, 101),
            (self.now, -100.0, 20100, -2.0, 102),
        ):
            self.put("market", market_net, -2.0 if at != base else 2.0, market_turnover, at)
            self.put("sh600519", stock_net, -4.0 if at != base else 4.0, stock_turnover, at)

    def test_quadrant_switch_sends_one_observation_notification(self):
        self.feed_outflow()

        self.subject._check_holding_flow_advice()

        self.subject._notify.assert_called_once()
        kwargs = self.subject._notify.call_args.kwargs
        body = self.subject._notify.call_args.args[2]
        self.assertEqual("FLOW_ADVICE_OBSERVATION", kwargs["history"]["kind"])
        self.assertIn("同步流出", body)
        self.assertIn("非操作指令", body)

    def test_same_quadrant_does_not_repeat_notification(self):
        self.feed_outflow()
        self.subject._check_holding_flow_advice()
        self.subject._check_holding_flow_advice()

        self.assertEqual(1, self.subject._notify.call_count)

    def test_corrupt_state_disables_notification_without_touching_signals(self):
        self.subject._flow_advice_state_error = True
        self.feed_outflow()

        self.subject._check_holding_flow_advice()

        self.subject._notify.assert_not_called()


if __name__ == "__main__":
    unittest.main()