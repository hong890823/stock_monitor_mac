from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import pandas as pd

import fundamental_health as fh
from portfolio_addition_service import PortfolioAdditionService
from portfolio_addition_store import PortfolioAdditionStore
from portfolio_daily_report import format_daily_report
from stock_menubar import StockMenuBar


class FakeStockMenuBar:
    _run_portfolio_analysis = StockMenuBar._run_portfolio_analysis

    def __init__(self):
        self.portfolio = {
            "total_capital": 200000,
            "available_capital": 50000,
            "max_position_pct": 20,
            "positions": [{
                "code": "sh600001", "name": "甲", "quantity": 1000, "cost": 10,
            }],
        }
        self.stock_data = {}
        self.risk_results = []
        self.notifications = []
        self._portfolio_analysis_lock = threading.Lock()
        self.addition_service = Mock()
        self.portfolio_analysis_file = "/tmp/portfolio-addition-test.txt"

    def run_portfolio_analysis(self):
        self._portfolio_analysis_lock.acquire()
        self._run_portfolio_analysis("slot")

    def get_stock_data(self, code):
        return {"code": code, "price": 12.5, "date": "2026-10-15"}

    def get_stock_analysis_history(self, code, data_length=240):
        return pd.DataFrame([{
            "date": "2026-10-15", "open": 12, "high": 13,
            "low": 11, "close": 12.5, "volume": 1000,
        }])

    def _send_portfolio_notification(self, result):
        return None

    def _fundamental_health_for(self, *args, **kwargs):
        return None

    def _leader_hold_for(self, code):
        """替身：本用例不关心板块龙头，恒不抑制做T。"""
        return False, ""

    def _update_daily_report(self, results, slot):
        assessment = self._last_addition_assessment or {}
        addition = assessment.get("recommendation")
        if addition is None and assessment.get("error"):
            addition = assessment
        evaluations = assessment.get("evaluations") or ()
        self.daily_report = format_daily_report(
            {}, results, {}, {
                "generated_at": "15:02",
                "addition_paused": assessment.get("paused", False),
                "addition_holdings": assessment.get("holdings", []),
            },
            addition=addition, evaluations=evaluations,
        )

    def _save_portfolio_state(self, slot):
        return None

    def log(self, message, level):
        return None


class PortfolioAdditionServiceTests(unittest.TestCase):
    def test_prepare_inputs_fetches_missing_fundamentals_and_filters_watchlist(self):
        technical = {
            "sh600001": {
                "price": 12.5,
                "entry_can_buy": True,
                "entry_structure": {
                    "trend_assessment": {"major_trend": "筑底阶段"},
                    "high_position": {"state": "非高位"},
                    "trade_permissions": {"allow_probe": True},
                },
            },
            "sh600002": {"price": 20.0},
        }
        history = pd.DataFrame([{
            "date": "2026-10-15", "open": 12, "high": 13,
            "low": 11, "close": 12.5, "volume": 1000,
        }])
        history_fetcher = Mock(return_value=history)
        result = Mock(
            score=80,
            verdict="健康",
            quarters=[Mock(revenue_yoy=10.0, profit_yoy=12.0)],
            risks=[],
            notes=["基本面稳定"],
            deduct_ratio=0.9,
            gross_margin=30.0,
            net_margin=15.0,
            ocf_to_profit=1.1,
            roe=12.0,
            current_pe=15.0,
            current_pb=2.0,
            pe_percentile=25.0,
            pb_percentile=25.0,
            fair_low=10.0,
            fair_high=14.0,
        )
        fundamentals_fetcher = Mock(return_value=(result, "report"))
        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioAdditionStore(Path(directory) / "cache.json")
            service = PortfolioAdditionService(
                history_fetcher=history_fetcher,
                store=store,
                fundamentals_fetcher=fundamentals_fetcher,
                health_grader=lambda _result, analyzed_at: Mock(
                    level="SOUND", analyzed_at=analyzed_at
                ),
            )
            inputs = service.prepare_inputs({
                "total_capital": 200000,
                "available_capital": 50000,
                "max_position_pct": 20,
                "initial_entry_pct": 7,
                "positions": [
                    {"code": "sh600001", "name": "甲", "quantity": 1000, "cost": 10},
                    {"code": "sh600002", "name": "观察", "quantity": 0, "cost": 0},
                ],
            }, technical, datetime(2026, 10, 15, 15))

            self.assertEqual([item.code for item in inputs], ["sh600001"])
            self.assertEqual(inputs[0].fundamental.health_level, "SOUND")
            self.assertEqual(inputs[0].fundamental.quarter_trends, ((10.0, 12.0),))
            self.assertEqual(inputs[0].missing, ())
            self.assertEqual(inputs[0].initial_entry_pct, 7.0)
            self.assertEqual(
                inputs[0].technical.get("trend_assessment", {}).get("major_trend"),
                "筑底阶段",
            )
            history_fetcher.assert_called_once_with("sh600001", data_length=1250)
            fundamentals_fetcher.assert_called_once_with("sh600001", "甲")

    def test_fundamental_refresh_failure_keeps_old_snapshot_and_reports_missing(self):
        old = Mock()
        technical = {"sh600001": {"price": 12.5}}
        history = pd.DataFrame()
        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioAdditionStore(Path(directory) / "cache.json")
            service = PortfolioAdditionService(
                history_fetcher=Mock(return_value=history),
                store=store,
                fundamentals_fetcher=Mock(side_effect=RuntimeError("network down")),
                health_grader=Mock(),
            )
            service.store = Mock()
            service.store.load.return_value = old
            service.store.is_fresh.return_value = False
            inputs = service.prepare_inputs([{
                "code": "sh600001", "name": "甲", "quantity": 1000,
                "cost": 10, "total_capital": 200000,
                "available_capital": 50000, "max_position_pct": 20,
            }], technical, datetime(2026, 10, 15, 15))

            self.assertIs(inputs[0].fundamental, old)
            self.assertTrue(any("基本面更新失败" in item for item in inputs[0].missing))


    def test_available_capital_missing_maps_to_none_zero_stays_zero(self):
        """可用资金双义修复（2026-10）：键缺失 → None（未填=未知）；
        显式 0 → 0.0（真实无现金），不再一律缺省成 0。"""
        from portfolio_addition_service import _optional_capital

        self.assertIsNone(_optional_capital(None))
        self.assertIsNone(_optional_capital("n/a"))
        self.assertEqual(_optional_capital(0), 0.0)
        self.assertEqual(_optional_capital(50000), 50000.0)

        history = pd.DataFrame()
        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioAdditionStore(Path(directory) / "cache.json")
            service = PortfolioAdditionService(
                history_fetcher=Mock(return_value=history),
                store=store,
                fundamentals_fetcher=Mock(side_effect=RuntimeError("offline")),
                health_grader=Mock(),
            )
            inputs = service.prepare_inputs({
                "total_capital": 200000,
                "max_position_pct": 20,
                "positions": [
                    {"code": "sh600001", "name": "甲", "quantity": 1000, "cost": 10},
                ],
            }, {"sh600001": {"price": 12.5}}, datetime(2026, 10, 15, 15))
            self.assertIsNone(inputs[0].available_capital)

            inputs = service.prepare_inputs({
                "total_capital": 200000,
                "available_capital": 0,
                "max_position_pct": 20,
                "positions": [
                    {"code": "sh600001", "name": "甲", "quantity": 1000, "cost": 10},
                ],
            }, {"sh600001": {"price": 12.5}}, datetime(2026, 10, 15, 15))
            self.assertEqual(inputs[0].available_capital, 0.0)


class ServiceSharedPublishAndThrottleTests(unittest.TestCase):
    """任务4（2026-10-27）：双缓存统一发布 + 失败 4 小时节流 + 报告期口径。"""

    def setUp(self):
        fh.clear_cache()

    def tearDown(self):
        fh.clear_cache()

    @staticmethod
    def _result(**overrides):
        base = dict(
            score=80, verdict="良好",
            quarters=[
                SimpleNamespace(revenue_yoy=10.0, profit_yoy=12.0, net_profit=1.0),
            ],
            risks=[], notes=["基本面稳定"],
            deduct_ratio=0.9, gross_margin=30.0, net_margin=15.0,
            ocf_to_profit=1.1, roe=12.0, current_pe=15.0, current_pb=2.0,
            pe_percentile=25.0, pb_percentile=25.0, fair_low=10.0, fair_high=14.0,
            latest=SimpleNamespace(date="2026-09-30"),
        )
        base.update(overrides)
        return SimpleNamespace(**base)

    def _service(self, store, fetcher):
        return PortfolioAdditionService(
            history_fetcher=Mock(return_value=pd.DataFrame()),
            store=store,
            fundamentals_fetcher=fetcher,
        )

    def test_success_writes_both_fh_cache_and_store_snapshot(self):
        fetcher = Mock(return_value=(self._result(), "report"))
        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioAdditionStore(Path(directory) / "cache.json")
            service = self._service(store, fetcher)
            missing: list = []
            snapshot = service._fundamental("sh600001", "甲", datetime(2026, 10, 15, 15), missing)

            self.assertEqual([], missing)
            # 提醒链：fh 内存缓存已写入（一次抓取两条链共享）
            health = fh.health_of("sh600001")
            self.assertIsNotNone(health)
            self.assertEqual("SOUND", health.level)
            # 加仓链：持久快照已写入
            loaded = store.load("sh600001")
            self.assertIsNotNone(loaded)
            self.assertEqual("SOUND", loaded.health_level)
            self.assertEqual(((10.0, 12.0),), loaded.quarter_trends)
            self.assertEqual(snapshot.analyzed_at, loaded.analyzed_at)

    def test_analyzed_at_uses_actual_report_period_date(self):
        # 数据实际报告期（最新报告期期末日 2026-09-30）优先于运行日
        fetcher = Mock(return_value=(self._result(), "report"))
        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioAdditionStore(Path(directory) / "cache.json")
            service = self._service(store, fetcher)
            missing: list = []
            snapshot = service._fundamental("sh600001", "甲", datetime(2026, 10, 15, 15), missing)

            self.assertEqual("2026-09-30", snapshot.analyzed_at)

    def test_analyzed_at_falls_back_to_run_date_without_report_period(self):
        result = self._result(latest=None)
        fetcher = Mock(return_value=(result, "report"))
        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioAdditionStore(Path(directory) / "cache.json")
            service = self._service(store, fetcher)
            missing: list = []
            snapshot = service._fundamental("sh600001", "甲", datetime(2026, 10, 15, 15), missing)

            self.assertEqual("2026-10-15", snapshot.analyzed_at)

    def test_failure_is_throttled_for_four_hours(self):
        fetcher = Mock(side_effect=RuntimeError("network down"))
        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioAdditionStore(Path(directory) / "cache.json")
            service = self._service(store, fetcher)
            now = datetime(2026, 10, 15, 15)

            first: list = []
            service._fundamental("sh600001", "甲", now, first)
            self.assertTrue(any("基本面更新失败" in item for item in first))
            self.assertEqual(1, fetcher.call_count)

            # 4 小时内：不再白等网络，直接按缺失交代
            second: list = []
            service._fundamental("sh600001", "甲", now + timedelta(hours=1), second)
            self.assertEqual(1, fetcher.call_count)
            self.assertTrue(any("不重试" in item for item in second))

            # 超过 4 小时：恢复重试
            third: list = []
            service._fundamental("sh600001", "甲", now + timedelta(hours=5), third)
            self.assertEqual(2, fetcher.call_count)

    def test_success_clears_failure_throttle(self):
        failing = Mock(side_effect=RuntimeError("network down"))
        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioAdditionStore(Path(directory) / "cache.json")
            service = self._service(store, failing)
            now = datetime(2026, 10, 15, 15)

            service._fundamental("sh600001", "甲", now, [])
            service._fundamental("sh600001", "甲", now + timedelta(minutes=1), [])
            self.assertEqual(1, failing.call_count)  # 第二次被节流

            # 成功一次后节流清除：紧接着的失败会重新计数（下次失败重新计时）。
            # 新鲜度看抓取时间而不是报告期；要绕过 30 天缓存需把时钟推到 40 天后。
            service.fundamentals_fetcher = Mock(return_value=(
                self._result(latest=SimpleNamespace(date="2026-01-15")), "report",
            ))
            service._fundamental("sh600001", "甲", now + timedelta(hours=5), [])
            failing_after = Mock(side_effect=RuntimeError("down again"))
            service.fundamentals_fetcher = failing_after
            later = now + timedelta(days=40)
            service._fundamental("sh600001", "甲", later, [])
            self.assertEqual(1, failing_after.call_count)

            throttled: list = []
            service._fundamental("sh600001", "甲", later + timedelta(minutes=1), throttled)
            self.assertEqual(1, failing_after.call_count)  # 被节流（有旧缓存时静默用旧值）


class StockMenuBarAdditionIntegrationTests(unittest.TestCase):
    @patch("stock_menubar.format_portfolio_report", return_value="raw")
    @patch("stock_menubar.evaluate_position")
    @patch("stock_menubar.analyze_history", return_value={"price": 12.5})
    @patch("stock_menubar.select_addition_candidate", return_value=None)
    def test_missing_holding_quote_is_not_masked_by_watchlist_result(
        self, select, analyze, evaluate, _raw_report
    ):
        from portfolio_priority import today
        app = FakeStockMenuBar()
        app.portfolio["positions"].append({"code": "sh600002", "name": "乙", "quantity": 0, "cost": 0})
        app.get_stock_data = lambda code: None if code == "sh600001" else {"price": 12.5, "date": today()}
        evaluate.return_value = {
            "code": "sh600002", "name": "乙", "quantity": 0, "price": 12.5,
            "support": 11, "trade_date": today(), "data_as_of": today(),
        }
        app.addition_service.prepare_inputs.return_value = []
        with patch("stock_menubar.decision_for_result", return_value={"order": 5}):
            app.run_portfolio_analysis()
        self.assertTrue(app._last_addition_assessment["paused"])
        self.assertIn("甲（sh600001）｜未评估", app.daily_report)

    @patch("stock_menubar.format_portfolio_report", return_value="raw")
    @patch("stock_menubar.evaluate_position")
    @patch("stock_menubar.analyze_history")
    @patch("stock_menubar.select_addition_candidate", return_value=None)
    @patch("stock_menubar.assess_holding")
    def test_no_candidate_keeps_evaluations_with_or_without_portfolio_risk(
        self, assess, select, analyze, evaluate, _raw_report
    ):
        from portfolio_priority import today
        for price in (9, 12.5):
            with self.subTest(price=price):
                app = FakeStockMenuBar()
                analyze.return_value = {"price": price}
                evaluate.return_value = {
                    "code": "sh600001", "name": "甲", "quantity": 1000,
                    "price": price, "support": 11.5, "ma20": 11,
                    "trade_date": today(), "data_as_of": today(),
                    "priority_evidence": {}, "fundamental_level": "OK",
                }
                app.addition_service.prepare_inputs.return_value = [SimpleNamespace(fundamental=None)]
                assess.return_value = SimpleNamespace(
                    code="sh600001", name="甲", selected=False, shares=0,
                    reasons=("综合分低于70",), missing=(),
                )
                app.run_portfolio_analysis()
                self.assertNotIn("error", app._last_addition_assessment)
                self.assertEqual(app._last_addition_assessment["evaluations"], (assess.return_value,))
                self.assertIn("综合分低于70", app.daily_report)

    @patch("stock_menubar.format_portfolio_report", return_value="raw")
    @patch("stock_menubar.evaluate_position")
    @patch("stock_menubar.analyze_history")
    @patch("stock_menubar.select_addition_candidate")
    @patch("stock_menubar.assess_holding")
    def test_addition_failure_keeps_existing_portfolio_report(
        self, assess, select, analyze, evaluate, _raw_report
    ):
        app = FakeStockMenuBar()
        analyze.return_value = {"price": 12.5, "entry_stop_price": 11.5}
        evaluate.return_value = {"code": "sh600001", "risk": "none"}
        app.addition_service.prepare_inputs = Mock(
            side_effect=RuntimeError("network down")
        )
        app.run_portfolio_analysis()
        self.assertTrue(app.risk_results)
        self.assertIn("加仓评估暂不可用", app.daily_report)
        self.assertIn("不影响原风险结论", app.daily_report)
        self.assertEqual(app.notifications, [])
        assess.assert_not_called()
        select.assert_not_called()

    @patch("stock_menubar.format_portfolio_report", return_value="raw")
    @patch("stock_menubar.evaluate_position")
    @patch("stock_menubar.analyze_history")
    @patch("stock_menubar.select_addition_candidate")
    @patch("stock_menubar.assess_holding")
    def test_success_passes_single_recommendation_to_report(
        self, assess, select, analyze, evaluate, _raw_report
    ):
        from portfolio_addition import AdditionRecommendation
        from portfolio_priority import today

        app = FakeStockMenuBar()
        technical = {"price": 12.5, "entry_stop_price": 11.5}
        analyze.return_value = technical
        # 完整、当日新鲜的持仓结果：decision_for_result 判 HOLD（order 5），
        # 不触发“先处理未解决风险”的加仓降级分支
        evaluate.return_value = {
            "code": "sh600001", "name": "甲", "quantity": 1000, "price": 12.5,
            "support": 11.5, "ma20": 11.0,
            "trade_date": today(), "data_as_of": today(),
            "priority_evidence": {}, "price_position": {"location_key": "MID"},
            "continuation_state": "HOLD_CONTINUATION", "fundamental_level": "OK",
            "fundamental_reasons": [],
        }
        prepared = Mock(code="sh600001")
        app.addition_service.prepare_inputs.return_value = [prepared]
        assessment = Mock(code="sh600001", name="甲", data_date="2026-10-15")
        assess.return_value = assessment
        # 真实数据类：降级分支用 dataclasses.replace，不接受 SimpleNamespace
        recommendation = AdditionRecommendation(
            code="sh600001", name="甲", selected=True,
            composite_score=82, technical_score=78, fundamental_score=88,
            yearly_score=92, monthly_score=86, weekly_score=80,
            shares=300, amount=3000, stop_price=11.5,
            position_pct_before=6.25, position_pct_after=8.125,
            reasons=("趋势良好",), missing=(),
        )
        select.return_value = recommendation
        app.run_portfolio_analysis()
        self.assertIs(app._last_addition_assessment["recommendation"], recommendation)
        self.assertTrue(app._last_addition_assessment["recommendation"].selected)
        self.assertIn("甲（sh600001）", app.daily_report)
        self.assertIn("300股", app.daily_report)
        self.assertEqual(app.notifications, [])


if __name__ == "__main__":
    unittest.main()
