import os
import sys
import unittest
from datetime import datetime
from unittest.mock import ANY, Mock


sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from intraday_tactics import IntradaySignalType, IntradayTactics
from stock_menubar import StockMenuBar, signal_results_for_positions


class IntradayNotificationTests(unittest.TestCase):
    def test_market_open_window_ends_at_1500(self):
        self.assertTrue(StockMenuBar._is_market_open(datetime(2026, 10, 29, 9, 30)))
        self.assertTrue(StockMenuBar._is_market_open(datetime(2026, 10, 29, 14, 59)))
        self.assertFalse(StockMenuBar._is_market_open(datetime(2026, 10, 29, 11, 30)))
        self.assertFalse(StockMenuBar._is_market_open(datetime(2026, 10, 29, 15, 0)))
        self.assertFalse(StockMenuBar._is_market_open(datetime(2026, 10, 29, 16, 0)))
        self.assertFalse(StockMenuBar._is_market_open(datetime(2026, 10, 31, 10, 0)))

    def test_notification_is_skipped_after_market_close(self):
        subject = object.__new__(StockMenuBar)
        subject.log = Mock()
        subject._notify_via_usernotifications = Mock()

        sent = subject._notify(
            "盘中信号", "现价 30.00", "破位待确认",
            at=datetime(2026, 10, 29, 16, 0),
        )

        self.assertFalse(sent)
        subject._notify_via_usernotifications.assert_not_called()

    def test_context_note_is_appended_to_delivered_body(self):
        subject = object.__new__(StockMenuBar)
        subject._daily_advice_store = None
        subject._is_market_open = Mock(return_value=True)
        subject._deliver_notification = Mock(return_value=True)

        sent = subject._notify(
            "盘中信号", "现价 30.00", "破位待确认",
            context_note="｜大盘资金流出",
        )

        self.assertTrue(sent)
        kwargs = subject._deliver_notification.call_args.kwargs
        self.assertEqual("破位待确认\n｜大盘资金流出", kwargs["body"])

    def test_flow_advice_observation_bypasses_daily_advice_store(self):
        """资金观察按投递分类只留痕：不推送、不进当日建议库。"""
        subject = object.__new__(StockMenuBar)
        subject._daily_advice_store = Mock()
        subject._is_market_open = Mock(return_value=True)
        subject.portfolio = {"positions": []}
        subject._deliver_notification = Mock(return_value=True)
        subject._record_alert_history = Mock()

        sent = subject._notify(
            "💧 资金环境观察", "现价 30.00", "大盘与个股同步流出",
            level="info",
            history={"kind": "FLOW_ADVICE_OBSERVATION", "code": "sh600519"},
        )

        self.assertEqual(sent, "record_only")
        self.assertTrue(sent)  # 真值契约：调用方按已消费处理
        subject._daily_advice_store.prepare.assert_not_called()
        subject._deliver_notification.assert_not_called()
        subject._record_alert_history.assert_called_once()
        self.assertEqual(
            "record_only",
            subject._record_alert_history.call_args.kwargs.get("delivery_status"),
        )

    def test_shallow_break_notification_is_one_clear_action(self):
        signal = IntradayTactics().evaluate(
            code="sh600522",
            name="中天科技",
            price=30.0,
            change_pct=-1.2,
            volume_ratio=1.0,
            limit_pct=10.0,
            support=30.5,
            resistance=32.5,
            score=-1,
            quantity=2000,
            cost=32.0,
        )

        self.assertEqual(signal.signal_type, IntradaySignalType.BREAK_SUPPORT)
        body = signal.notification_body
        self.assertNotIn("\n", body)
        self.assertLessEqual(len(body), 36)
        self.assertIn("30.50", body)
        self.assertIn("反抽不站回", body)
        self.assertIn("减约600股", body)

    def test_deep_break_notification_keeps_both_core_branches(self):
        signal = IntradayTactics().evaluate(
            code="sh600522",
            name="中天科技",
            price=30.0,
            change_pct=-1.2,
            volume_ratio=1.0,
            limit_pct=10.0,
            support=30.5,
            resistance=32.5,
            score=-1,
            quantity=2000,
            cost=45.0,
            total_capital=200_000.0,
        )

        self.assertEqual(signal.signal_type, IntradaySignalType.BREAK_SUPPORT)
        body = signal.notification_body
        self.assertNotIn("\n", body)
        self.assertLessEqual(len(body), 36)
        self.assertIn("不割肉", body)
        self.assertIn("32.50", body)
        self.assertIn("站回", body)

    def test_portfolio_notification_guards_raw_intraday_copy_and_logs_detail(self):
        subject = object.__new__(StockMenuBar)
        subject._portfolio_signals = {}
        subject._notify = Mock()
        subject.log = Mock()
        result = {
            "code": "sh600522",
            "name": "中天科技",
            "price": 30.0,
            "signal": "买入观察",
            "intraday_signal": {
                "type": "跌破支撑",
                "title": "⚠️ 中天科技 跌破支撑",
                "body": "完整策略说明",
                "notification_body": "支撑30.50｜反抽不站回减约600股",
            },
        }

        subject._send_portfolio_notification(result)

        subject._notify.assert_any_call(
            "⚠️ 中天科技 破位风险观察",
            "现价 30.00",
            "风险观察：破位待确认，现在不卖。",
            history=ANY,
        )
        forward_history = subject._notify.call_args_list[0].kwargs.get("history") or {}
        self.assertEqual("PORTFOLIO_INTRADAY_FORWARD", forward_history.get("kind"))
        logs = "\n".join(call.args[0] for call in subject.log.call_args_list)
        self.assertIn("支撑30.50｜反抽不站回减约600股", logs)
        self.assertIn("完整策略说明", logs)

    def test_state_risk_title_matches_no_sell_body(self):
        """未达到卖出处置时，标题不能继续叫「减仓风险/减仓评估」。"""
        from portfolio_priority import today

        subject = object.__new__(StockMenuBar)
        subject._portfolio_signals = {}
        subject._notify = Mock()
        subject.log = Mock()

        subject._send_portfolio_notification({
            "code": "sh600522",
            "name": "中天科技",
            "price": 30.0,
            "signal": "减仓风险",
            "quantity": 2000,
            "sellable_quantity": 2000,
            "support": 30.5,
            "ma20": 31.0,
            "trade_date": today(),
            "data_as_of": today(),
            "priority_evidence": {},
        })

        subject._notify.assert_called_once_with(
            "中天科技·风险待确认",
            "现价 30.00",
            "跌破支撑待确认，暂不加仓，观察能否收回；不等于立即卖出",
            history=ANY,
        )
        state_history = subject._notify.call_args.kwargs.get("history") or {}
        self.assertEqual("PORTFOLIO_STATE", state_history.get("kind"))
        self.assertEqual("WATCH", state_history.get("portfolio_state"))

    def test_portfolio_state_notification_cannot_bypass_guard(self):
        """行情日期陈旧时状态通知只能给失败安全文案，不得出现任何动作指令。"""
        subject = object.__new__(StockMenuBar)
        subject._portfolio_signals = {}
        subject._notify = Mock()
        subject.log = Mock()

        subject._send_portfolio_notification({
            "code": "sh600522",
            "name": "中天科技",
            "price": 30.0,
            "signal": "冲高做T",
            "quantity": 300,
            "sellable_quantity": 300,
            "trade_date": "2026-10-20",
        })

        subject._notify.assert_called_once_with(
            "中天科技·风险待确认",
            "现价 30.00",
            "行情或技术数据缺失/日期不一致，先刷新核实，不据此生成买卖动作",
            history=ANY,
        )

    def test_portfolio_trend_weak_uses_next_checkpoint(self):
        from portfolio_priority import today

        subject = object.__new__(StockMenuBar)
        subject._portfolio_signals = {}
        subject._notify = Mock()
        subject.log = Mock()

        subject._send_portfolio_notification({
            "code": "sh600522",
            "name": "中天科技",
            "price": 30.0,
            "signal": "趋势转弱观察",
            "support": 28.0,
            "ma20": 31.0,
            "trade_date": today(),
            "data_as_of": today(),
            "priority_evidence": {},
        })

        subject._notify.assert_called_once_with(
            "中天科技·风险待确认",
            "现价 30.00",
            "趋势转弱，暂不加仓，观察能否重新站稳；跌破均线不等于触发卖出",
            history=ANY,
        )

    def test_leader_hold_notification_is_one_clear_action(self):
        """龙头封板：横幅按「事实｜动作」给一个动作，不带换行。"""
        signal = IntradayTactics().evaluate(
            code="sh600522",
            name="中天科技",
            price=28.30,
            change_pct=6.3,
            volume_ratio=1.5,
            limit_pct=10.0,
            support=26.16,
            resistance=38.48,
            score=3,
            quantity=1000,
            leader_hold=True,
            leader_note="龙头封板",
        )

        self.assertEqual(signal.signal_type, IntradaySignalType.T_HOLD_LEADER)
        self.assertEqual(signal.title, "📈 中天科技 龙头封板｜暂缓做T")
        body = signal.notification_body
        self.assertNotIn("\n", body)
        self.assertLessEqual(len(body), 36)
        self.assertIn("暂缓做T", body)


class SignalResultsScopeTests(unittest.TestCase):
    """盘中信号只覆盖当前持仓（2026-12-01 回归）。

    删除/移出持仓后、下一轮分析落地前 _last_portfolio_results 仍是旧快照，
    遍历旧快照会用旧数量给已删股票继续产生信号与置信度记录。
    """

    def test_stale_results_are_limited_to_current_positions(self):
        results = [
            {"code": "sh600619", "quantity": 100},
            {"code": "sh603004", "quantity": 300},  # 已删除的持仓
        ]
        positions = [{"code": "sh600619", "quantity": 100}]

        kept = signal_results_for_positions(results, positions)

        self.assertEqual([row["code"] for row in kept], ["sh600619"])

    def test_empty_results_positions_or_missing_code(self):
        self.assertEqual(signal_results_for_positions(None, None), [])
        self.assertEqual(signal_results_for_positions([{"code": "sh600619"}], []), [])
        self.assertEqual(
            signal_results_for_positions([{"quantity": 1}], [{"code": "sh600619"}]),
            [],
        )


if __name__ == '__main__':
    unittest.main()
