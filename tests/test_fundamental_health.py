#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基本面健康分级测试：亮红灯触发、周期封顶、倾向文案、缓存保质。"""

import unittest
from pathlib import Path
from types import SimpleNamespace
import tempfile

from fundamental_health import (
    RETRY_AFTER_FAILURE_MS,
    FundamentalHealth,
    clear_cache,
    grade,
    health_of,
    mark_attempt,
    needs_fetch,
    publish,
    publish_shared,
    tendency,
)


class _Risk:
    def __init__(self, level, text):
        self.level = level
        self.text = text


class _Quarter:
    def __init__(self, revenue_yoy=None, profit_yoy=None, net_profit=None, turned_to_loss=False):
        self.revenue_yoy = revenue_yoy
        self.profit_yoy = profit_yoy
        self.net_profit = net_profit
        self.turned_to_loss = turned_to_loss


class TestGrade(unittest.TestCase):
    def test_weak_score_is_red(self):
        health = grade(45, "较差")
        self.assertEqual(health.level, "ALERT")

    def test_alert_risk_is_red_even_with_good_score(self):
        health = grade(80, "良好", risks=[_Risk("ALERT", "公告提示：立案调查")])
        self.assertEqual(health.level, "ALERT")
        self.assertTrue(any("立案" in reason for reason in health.reasons))

    def test_two_quarters_double_decline_is_red(self):
        health = grade(
            75, "良好",
            quarters=[
                _Quarter(-5.0, -3.0),
                _Quarter(-25.0, -30.0),
                _Quarter(-22.0, -40.0),
            ],
        )
        self.assertEqual(health.level, "ALERT")

    def test_single_quarter_double_decline_is_neutral(self):
        health = grade(
            75, "良好",
            quarters=[_Quarter(10.0, 8.0), _Quarter(-25.0, -30.0)],
        )
        self.assertEqual(health.level, "NEUTRAL")

    def test_missing_yoy_does_not_count_as_downturn(self):
        health = grade(
            75, "良好",
            quarters=[_Quarter(None, None), _Quarter(None, None)],
        )
        self.assertEqual(health.level, "SOUND")

    def test_cyclical_note_caps_at_sound(self):
        health = grade(76, "良好", notes=["周期股在盈利高点的低 PE 是陷阱"])
        self.assertEqual(health.level, "NEUTRAL")

    def test_forecast_downgrade_is_red(self):
        health = grade(76, "良好", risks=[_Risk("ALERT", "公告提示：业绩预亏")])
        self.assertEqual(health.level, "ALERT")


class TestTurnedToLoss(unittest.TestCase):
    """任务1：当季亏损（由盈转亏）不再逃过变脸检测。"""

    def test_profit_to_loss_quarter_is_red(self):
        # 上季盈利、本季亏损：profit_yoy=None，靠 turned_to_loss 标志亮红灯
        health = grade(
            75, "良好",
            quarters=[
                _Quarter(10.0, 8.0),
                _Quarter(5.0, None, net_profit=-2.0, turned_to_loss=True),
            ],
        )
        self.assertEqual(health.level, "ALERT")
        self.assertTrue(any("由盈转亏" in reason for reason in health.reasons))

    def test_loss_quarters_participate_in_double_decline(self):
        # 连续两季亏损且营收同比都 ≤ -20%：亏损季（profit_yoy=None）也参与
        # 双降判定，不再让「最近两季」窗口回退到更早季度。
        health = grade(
            75, "良好",
            quarters=[
                _Quarter(10.0, 8.0),
                _Quarter(-25.0, None, net_profit=-1.0),
                _Quarter(-22.0, None, net_profit=-2.0),
            ],
        )
        self.assertEqual(health.level, "ALERT")
        self.assertTrue(any("双双下滑" in reason for reason in health.reasons))

    def test_profitable_quarters_stay_unaffected(self):
        health = grade(
            75, "良好",
            quarters=[_Quarter(10.0, 8.0), _Quarter(12.0, 9.0, net_profit=1.0)],
        )
        self.assertEqual(health.level, "SOUND")

    def test_non_quarter_objects_without_flag_are_ignored(self):
        # 无 turned_to_loss 属性的对象（Mock/旧结构）不误判
        health = grade(75, "良好", quarters=[SimpleNamespace(revenue_yoy=5.0, profit_yoy=6.0)])
        self.assertEqual(health.level, "SOUND")


class TestPublishShared(unittest.TestCase):
    """任务4：双缓存统一发布入口——一次成功抓取同时写两条链。"""

    def setUp(self):
        clear_cache()

    def tearDown(self):
        clear_cache()

    @staticmethod
    def _result(**overrides):
        base = dict(
            score=80, verdict="良好",
            quarters=[SimpleNamespace(revenue_yoy=10.0, profit_yoy=12.0, net_profit=1.0)],
            risks=[], notes=[], deduct_ratio=0.9, ocf_to_profit=1.1, roe=12.0,
            fair_low=8.0, fair_high=12.0,
        )
        base.update(overrides)
        return SimpleNamespace(**base)

    def test_publish_shared_writes_both_fh_cache_and_store_snapshot(self):
        from portfolio_addition_store import PortfolioAdditionStore

        with tempfile.TemporaryDirectory() as directory:
            store = PortfolioAdditionStore(Path(directory) / "cache.json")
            health, snapshot = publish_shared(
                "sh600519", self._result(), analyzed_at="2026-09-30", store=store,
            )

            self.assertEqual(health.level, "SOUND")
            # 提醒链：内存缓存已写入
            cached_health = health_of("sh600519")
            self.assertIsNotNone(cached_health)
            self.assertEqual("SOUND", cached_health.level)
            # 加仓链：持久快照已写入
            loaded = store.load("sh600519")
            self.assertIsNotNone(loaded)
            self.assertEqual("2026-09-30", loaded.analyzed_at)
            self.assertEqual(((10.0, 12.0),), loaded.quarter_trends)

    def test_publish_shared_survives_store_failure(self):
        # store.save 抛错不影响内存缓存与返回的快照（下次运行重试）
        def _boom(code, snapshot):
            raise ValueError("bad code")

        store = SimpleNamespace(save=_boom)
        health, snapshot = publish_shared(
            "sz000001", self._result(score=45), analyzed_at="2026-09-30", store=store,
        )
        self.assertIsNotNone(health_of("sz000001"))
        self.assertIsNotNone(snapshot)
        self.assertEqual(health.level, "ALERT")  # 低分本身构成恶化信号

    def test_publish_shared_supports_custom_grader(self):
        # 加仓链注入自定义分级器（保持 PortfolioAdditionService 的可测性）
        calls = []

        def grader(result, analyzed_at=""):
            calls.append(analyzed_at)
            return SimpleNamespace(level="NEUTRAL")

        health, _snapshot = publish_shared(
            "sh600519", self._result(), analyzed_at="2026-09-30", grader=grader,
        )
        self.assertEqual(["2026-09-30"], calls)
        self.assertEqual(health.level, "NEUTRAL")


class ProfitToLossEndToEndTests(unittest.TestCase):
    """端到端：真实分析管线（上季盈利、本季亏损）产出的信号能被分级捕获。"""

    def test_analyze_result_with_loss_quarter_grades_red(self):
        from fundamentals import FinancialPeriod, FundamentalPayload, Fundamentals

        def period(date, cum_net, cum_revenue):
            return FinancialPeriod(
                date=date, revenue=cum_revenue, operate_cost=cum_revenue * 0.8,
                net_profit=cum_net, deduct_net_profit=cum_net * 0.9,
                operating_cash_flow=cum_net, sales_cash=cum_revenue, capex=1.0,
            )

        # 每季营收 40 亿；净利 25 年每季 3 亿、26Q1/Q2 各 3 亿、26Q3 亏 2 亿
        payload = FundamentalPayload(
            code="sh600000", name="测试股", price=20.0, total_shares=100.0,
            periods=[
                period("2025-03-31", 3.0, 40.0),
                period("2025-06-30", 6.0, 80.0),
                period("2025-09-30", 9.0, 120.0),
                period("2025-12-31", 12.0, 160.0),
                period("2026-03-31", 3.0, 40.0),
                period("2026-06-30", 6.0, 80.0),
                period("2026-09-30", 4.0, 120.0),  # 26Q3 单季净利 4−6 = −2 亿
            ],
            balance=None, valuations=[], peers=None,
            main_business=[], announcements=[],
        )
        from fundamental_health import grade_result

        health = grade_result(Fundamentals.analyze(payload), analyzed_at="2026-10-27")
        self.assertEqual("ALERT", health.level)
        self.assertTrue(any("由盈转亏" in reason for reason in health.reasons))


class TestTendency(unittest.TestCase):
    def test_deep_labels_script_priority(self):
        red = grade(40, "较差")
        self.assertIn("亮红灯", tendency(red, deep=True))
        self.assertIn("剧本①", tendency(red, deep=True))
        sound = grade(76, "良好")
        self.assertIn("未见恶化", tendency(sound, deep=True))
        self.assertIn("剧本②", tendency(sound, deep=True))

    def test_shallow_mentions_fundamentals_even_without_data(self):
        self.assertIn("未分析", tendency(None, deep=False))
        self.assertIn("暂无数据", tendency(None, deep=True))

    def test_deep_missing_fundamentals_gives_actionable_guidance(self):
        result = tendency(None, deep=True)

        self.assertIn("风险承受能力", result)
        self.assertIn("等待企稳", result)
        self.assertIn("补充基本面", result)
        self.assertNotIn("自行取舍", result)

    def test_deep_neutral_fundamentals_gives_actionable_guidance(self):
        result = tendency(grade(60, "一般"), deep=True)

        self.assertIn("风险承受能力", result)
        self.assertIn("等待企稳", result)
        self.assertIn("程序不替你做最终决定", result)
        self.assertNotIn("自行取舍", result)


class TestCache(unittest.TestCase):
    def setUp(self):
        clear_cache()

    def tearDown(self):
        clear_cache()

    def test_fresh_cache_is_used_without_fetching(self):
        health = FundamentalHealth("SOUND", 76, "良好", ["评分 76（良好）"], "2026-10-09 10:00")
        day_ms = 24 * 60 * 60 * 1000
        publish("sh600522", health, fetched_at_ms=1_000_000)
        self.assertFalse(needs_fetch("sh600522", now_ms=1_000_000 + 13 * day_ms))
        self.assertTrue(needs_fetch("sh600522", now_ms=1_000_000 + 15 * day_ms))

    def test_failed_fetch_retries_with_throttle(self):
        self.assertTrue(needs_fetch("sz000001", now_ms=RETRY_AFTER_FAILURE_MS + 1))
        mark_attempt("sz000001", now_ms=1_000_000)
        self.assertFalse(needs_fetch("sz000001", now_ms=1_000_000 + RETRY_AFTER_FAILURE_MS - 1))
        self.assertTrue(needs_fetch("sz000001", now_ms=1_000_000 + RETRY_AFTER_FAILURE_MS))


if __name__ == "__main__":
    unittest.main()
