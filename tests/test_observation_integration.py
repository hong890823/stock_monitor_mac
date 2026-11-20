from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import pandas as pd
import numpy as np

from five_one_three import FiveOneThreeStage
from candidate_evidence import build_sector_strength_day
from observation_pool import ObservationPool
from sector_strength_history import SectorStrengthHistoryStore
from stock_menubar import StockMenuBar
from tests.test_observation_pool import _bars, _high_break_bars, _hit


class ObservationIntegrationTests(unittest.TestCase):
    def app(self, directory):
        app = StockMenuBar.__new__(StockMenuBar)
        app.log_dir = directory
        app.observation_pool = ObservationPool(Path(directory) / "pool.json")
        app._observation_refresh_lock = threading.Lock()
        app._observation_next_refresh_at = None
        app._observation_last_error = None
        app.stock_data = {}
        app._limit_stocks = {"up": [], "down": []}
        app.log = lambda *args: None
        return app

    def test_only_actionable_screen_hits_enter_observation_pool(self):
        hits = StockMenuBar._observation_hits(
            strict=[{"code": "sh600001", "name": "甲", "price": 10}],
            relaxed=[{"code": "sh600001", "name": "甲", "price": 10}],
            five=[{
                "code": "sz000001",
                "name": "乙",
                "price": 8,
                "stage": FiveOneThreeStage.CONFIRMED,
            }],
        )

        self.assertEqual(
            {(item["code"], item["source"]) for item in hits},
            {
                ("sh600001", "strict"),
                ("sz000001", "five_confirmed"),
            },
        )

    def test_strong_hit_keeps_risk_context(self):
        hits = StockMenuBar._observation_hits(
            strict=[], relaxed=[], five=[],
            strong=[{
                "code": "sz000001",
                "name": "强势股",
                "price": 10.0,
                "strong_state": "STRONG_CONTINUATION",
                "risk_line": "MA20",
                "risk_price": 9.6,
                "continuation_state": "HOLD_CONTINUATION",
                "continuation_hold": {"state": "HOLD_CONTINUATION"},
            }],
        )
        self.assertEqual(hits[0]["source"], "strong")
        self.assertEqual(hits[0]["strong_state"], "STRONG_CONTINUATION")
        self.assertEqual(hits[0]["risk_line"], "MA20")
        self.assertEqual(hits[0]["risk_price"], 9.6)
        self.assertEqual(hits[0]["continuation_state"], "HOLD_CONTINUATION")
        self.assertEqual(hits[0]["continuation_hold"]["state"], "HOLD_CONTINUATION")

    def test_eligible_limit_up_hit_enters_limit_continuation_strategy(self):
        limit_up = [{
            "code": "sh600001",
            "name": "涨停股",
            "price": 10.0,
            "change_pct": 10.0,
            "source": "EASTMONEY_LIMIT_POOL",
            "limit_streak": 2,
            "open_count": 0,
            "seal_to_turnover_pct": 20.0,
            "seal_quality_score": 82,
            "seal_quality_coverage_pct": 90,
        }]

        hits = StockMenuBar._observation_hits(
            strict=[], relaxed=[], five=[], strong=[], limit=limit_up
        )

        self.assertEqual(hits[0]["source"], "limit")
        self.assertTrue(hits[0]["limit_candidate"])
        self.assertEqual(hits[0]["limit_streak"], 2)
        self.assertEqual(hits[0]["seal_quality_score"], 82)

    def test_unqualified_limit_up_hit_uses_leader_track(self):
        limit_up = [{
            "code": "sh600002",
            "name": "普通涨停股",
            "price": 8.0,
            "change_pct": 10.0,
            "source": "SINA_SCAN",
            "limit_streak": 1,
        }]

        hits = StockMenuBar._observation_hits(
            strict=[], relaxed=[], five=[], strong=[], limit=limit_up
        )

        self.assertEqual(hits[0]["source"], "limit")
        self.assertFalse(hits[0]["limit_candidate"])
        self.assertEqual(
            ObservationPool._new_record(hits[0], "2026-10-26")["strategy"],
            "LEADER",
        )

    def test_existing_candidate_upgrades_when_eligible_limit_up_is_seen(self):
        with TemporaryDirectory() as directory:
            pool = ObservationPool(Path(directory) / "pool.json")
            pool.review(
                [{"code": "sh600001", "name": "原候选", "source": "relaxed"}],
                datetime(2026, 10, 23, 18),
                histories={"sh600001": _bars("2026-10-23")},
                benchmark=_bars("2026-10-23"),
            )
            pool.review(
                [{
                    "code": "sh600001",
                    "name": "原候选",
                    "source": "limit",
                    "limit_candidate": True,
                    "limit_streak": 2,
                    "open_count": 0,
                    "seal_quality_score": 82,
                    "seal_quality_coverage_pct": 90,
                }],
                datetime(2026, 10, 26, 18),
                histories={"sh600001": _bars()},
                benchmark=_bars(),
            )

            record = pool.records["sh600001"]
            self.assertEqual(record["strategy"], "LIMIT_UP_CONTINUATION")
            self.assertEqual(record["limit_streak"], 2)
            self.assertEqual(record["open_count"], 0)
            self.assertEqual(record["seal_quality_score"], 82)

    def test_limit_seal_block_clears_after_stock_leaves_limit_pool(self):
        with TemporaryDirectory() as directory:
            pool = ObservationPool(Path(directory) / "pool.json")
            pool.review(
                [{
                    "code": "sh600001",
                    "name": "涨停股",
                    "source": "limit",
                    "limit_candidate": True,
                    "limit_streak": 1,
                }],
                datetime(2026, 10, 26, 18),
                histories={"sh600001": _bars("2026-10-26")},
                benchmark=_bars("2026-10-26"),
            )
            self.assertTrue(pool.records["sh600001"]["limit_up_blocked"])

            pool.review(
                [],
                datetime(2026, 10, 27, 18),
                histories={"sh600001": _bars("2026-10-27")},
                benchmark=_bars("2026-10-27"),
            )

            record = pool.records["sh600001"]
            self.assertFalse(record["limit_up_blocked"])
            self.assertFalse(record["last_limit_seal_event"]["sealed"])

    def test_screen_results_save_keeps_previous_state_when_value_is_not_json_safe(self):
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            app.screen_results_state_file = str(Path(directory) / "screen.json")
            app.indicator_data = [{"code": "sh600001", "score": 3}]
            app.relaxed_indicator_data = []
            app.strong_candidate_data = []
            app.five_one_three_data = []
            app.five_one_three_stats = {}
            app._indicator_group_at = datetime(2026, 10, 26, 18)
            app._pattern_group_at = None
            app._save_screen_results()

            app.indicator_data = [{"code": "sh600001", "score": np.int64(4)}]
            app._save_screen_results()

            payload = json.loads(Path(app.screen_results_state_file).read_text())
            self.assertEqual(payload["strict"][0]["score"], 4)

    def test_screen_results_restore_limit_up_snapshot(self):
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            app.screen_results_state_file = str(Path(directory) / "screen.json")
            app.indicator_data = []
            app.relaxed_indicator_data = []
            app.strong_candidate_data = []
            app.five_one_three_data = []
            app.five_one_three_stats = {}
            app._indicator_group_at = None
            app._pattern_group_at = None
            app._limit_stocks = {
                "up": [{
                    "code": "sh600000",
                    "name": "涨停股",
                    "price": 10.0,
                    "change_pct": 10.0,
                    "source": "EASTMONEY_LIMIT_POOL",
                }],
                "down": [],
                "source": "EASTMONEY_LIMIT_POOL",
            }
            app._limit_stocks_at = datetime(2026, 10, 26, 18)
            app._save_screen_results()

            restored = self.app(directory)
            restored.screen_results_state_file = app.screen_results_state_file
            restored.indicator_data = []
            restored.relaxed_indicator_data = []
            restored.strong_candidate_data = []
            restored.five_one_three_data = []
            restored.five_one_three_stats = {}
            restored._limit_stocks = {"up": [], "down": []}
            restored._limit_stocks_at = None

            class FixedDatetime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return cls(2026, 10, 26, 18)

            # 快照保质期以当前日期判断；固定时钟避免测试随真实日期过期。
            with patch("stock_menubar.datetime", FixedDatetime):
                restored._load_screen_results()

            self.assertEqual(restored._limit_stocks["up"][0]["name"], "涨停股")
            self.assertEqual(restored._limit_stocks_at, datetime(2026, 10, 26, 18))

    def test_daily_strong_candidate_keeps_eligibility_and_risk_line(self):
        bars = _bars()
        candidate = StockMenuBar._strong_candidate_from_bars(
            "sz000001", "强势股", bars,
        )
        ma20 = sum(bar["close"] for bar in bars[-20:]) / 20
        self.assertEqual(candidate["strong_state"], "STRONG_CONTINUATION")
        self.assertTrue(candidate["eligible_candidate"])
        self.assertEqual(candidate["risk_line"], "MA20")
        self.assertEqual(candidate["continuation_hold"]["state"], "HOLD_CONTINUATION")
        self.assertAlmostEqual(
            candidate["bias_pct"], (bars[-1]["close"] / ma20 - 1) * 100,
        )

    def test_dynamic_break_stock_is_not_returned_as_strong_candidate(self):
        candidate = StockMenuBar._strong_candidate_from_bars(
            "sz000001", "高位股", _high_break_bars(),
        )
        self.assertIsNone(candidate)

    def test_strong_candidate_rejects_low_that_breaks_prior_support(self):
        bars = _bars()
        bars[-1]["low"] = min(bar["low"] for bar in bars[-20:-1]) - 0.2
        candidate = StockMenuBar._strong_candidate_from_bars(
            "sz000001", "破支撑股", bars,
        )
        self.assertIsNone(candidate)

    def test_extended_stock_is_observation_only(self):
        bars = _high_break_bars()
        bars[-1].update(open=20.0, high=20.4, low=19.9, close=20.3, volume=120)
        candidate = StockMenuBar._strong_candidate_from_bars(
            "sz000001", "高位股", bars,
        )
        self.assertEqual(candidate["strong_state"], "EXTENDED_CONTINUATION")
        self.assertFalse(candidate["eligible_candidate"])
        self.assertEqual(candidate["continuation_hold"]["state"], "PROFIT_PROTECTION")

    def test_strong_candidates_survive_screen_state_reload(self):
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            app.screen_results_state_file = str(Path(directory) / "screen.json")
            app.indicator_data = []
            app.relaxed_indicator_data = []
            app.strong_candidate_data = []
            app.five_one_three_data = []
            app.five_one_three_stats = {}
            app._indicator_group_at = None
            app._pattern_group_at = None
            app.indicator_results_stale = False
            app.indicator_results_stale_at = None
            strong = [{
                "code": "sh600001",
                "name": "强势股",
                "price": 10.0,
                "strong_state": "STRONG_CONTINUATION",
                "risk_line": "MA20",
                "risk_price": 9.6,
            }]
            app._merge_screen_results(
                strict=[], relaxed=[], strong=strong, five=[], stats={},
                include_patterns=False, completed_at=datetime.now(),
            )

            restored = self.app(directory)
            restored.screen_results_state_file = app.screen_results_state_file
            restored.indicator_data = []
            restored.relaxed_indicator_data = []
            restored.strong_candidate_data = []
            restored.five_one_three_data = []
            restored.five_one_three_stats = {}
            restored._load_screen_results()
            self.assertEqual(restored.strong_candidate_data, strong)

    def test_existing_candidate_is_reviewed_even_without_new_screen_hits(self):
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            with patch.object(app, "get_stock_analysis_history", return_value=pd.DataFrame(_bars("2026-10-13"))), \
                 patch.object(app, "get_stock_data", return_value={"name": "测试股份"}):
                app._refresh_observation_pool([_hit()], datetime(2026, 10, 13, 18))
            with patch.object(app, "get_stock_analysis_history", return_value=pd.DataFrame(_bars())), \
                 patch.object(app, "get_stock_data", return_value={"name": "测试股份"}):
                app._refresh_observation_pool([], datetime(2026, 10, 14, 18))
            record = app.observation_pool.records["sh600001"]
            # 第二个完整交易日门槛通过后按文档口径晋级为日线候选
            self.assertEqual(record["status"], "ready")
            self.assertTrue(record["can_enter"])
            self.assertEqual(record["last_reviewed_date"], "2026-10-14")
            self.assertIn("买点已确认", (Path(directory) / "_screen_observation.txt").read_text())

    def test_observation_history_requests_include_long_trend_window(self):
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            calls = []

            def history(code, data_length=240):
                calls.append((code, data_length))
                return pd.DataFrame(_bars())

            with patch.object(app, "get_stock_analysis_history", side_effect=history), \
                 patch.object(app, "get_stock_data", return_value={"name": "测试股份"}):
                app._refresh_observation_pool([_hit()], datetime(2026, 10, 14, 18))

            self.assertTrue(calls)
            self.assertEqual({length for _, length in calls}, {400})

    def test_refresh_passes_complete_mainline_and_role_evidence_to_pool(self):
        rows = [
            {"name": "半导体", "change": 4.0, "volume": 400},
            {"name": "机器人", "change": 3.0, "volume": 300},
            {"name": "医药", "change": 2.0, "volume": 200},
            {"name": "银行", "change": 1.0, "volume": 100},
        ]
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            app.sector_data = {"_all": rows}
            app._concept_summary_cache = {"sectors": []}
            app._sector_map = {}
            app._capital_flow_cache = SimpleNamespace(get_any=lambda _name: None)
            app._sector_strength_history = SectorStrengthHistoryStore(
                Path(directory) / "sector_strength.json"
            )
            for date in ("2026-10-12", "2026-10-13"):
                app._sector_strength_history.upsert(
                    build_sector_strength_day(date, rows)
                )
            captured = {}

            def review(_hits, _at, **kwargs):
                captured.update(kwargs)

            app.observation_pool.review = review
            hit = dict(
                _hit(),
                change_pct=2.5,
                limit_streak=2,
                open_count=1,
                seal_quality_score=82,
                seal_quality_coverage_pct=95,
                related_sectors=["半导体"],
            )
            with patch.object(app, "get_stock_analysis_history", return_value=pd.DataFrame(_bars())), \
                 patch.object(app, "get_stock_data", return_value={"name": "测试股份"}):
                app._refresh_observation_pool([hit], datetime(2026, 10, 14, 18))

            evidence = captured["candidate_evidence"]["sh600001"]
            self.assertTrue(evidence["mainline_evidence"]["is_mainline"])
            self.assertEqual(evidence["candidate_role_evidence"]["sector_change_rank_pct"], 25)
            self.assertEqual(evidence["candidate_role_evidence"]["open_count"], 1)
            self.assertEqual(len(app._sector_strength_history.days), 3)

    def test_candidate_evidence_survives_one_invalid_history_row(self):
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            app.sector_data = {"_all": []}
            app._concept_summary_cache = {"sectors": []}
            app._sector_map = {}
            app._capital_flow_cache = SimpleNamespace(get_any=lambda _name: None)
            bad_history = _bars()
            bad_history[-1]["close"] = float("nan")
            payloads = app._candidate_evidence_payloads(
                {"sh600001"}, [_hit()], {"sh600001": bad_history},
                datetime(2026, 10, 14, 18),
            )
            self.assertIn("candidate_role_evidence", payloads["sh600001"])

    def test_review_failure_retains_candidate_and_schedules_retry(self):
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            with patch.object(app, "get_stock_analysis_history", side_effect=RuntimeError("offline")), \
                 patch.object(app, "get_stock_data", return_value=None):
                app._refresh_observation_pool([_hit()], datetime(2026, 10, 14, 18))
            self.assertEqual(app.observation_pool.records["sh600001"]["observation_days"], 0)
            self.assertIsNotNone(app._observation_last_error)
            self.assertEqual(app._observation_next_refresh_at, datetime(2026, 10, 14, 19, 30))

    def test_same_day_duplicate_hits_do_not_reset_state(self):
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            with patch.object(app, "get_stock_analysis_history", return_value=pd.DataFrame(_bars())), \
                 patch.object(app, "get_stock_data", return_value={"name": "测试股份"}):
                app._refresh_observation_pool([_hit()], datetime(2026, 10, 14, 18))
                app._refresh_observation_pool([_hit("relaxed")], datetime(2026, 10, 14, 20))
            self.assertEqual(app.observation_pool.records["sh600001"]["observation_days"], 1)
            self.assertEqual(len(app.observation_pool.records["sh600001"]["sources"]), 2)

    def test_st_name_is_retained_even_when_stock_history_request_fails(self):
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            app.observation_pool.review([_hit()], datetime(2026, 10, 13, 18))
            with patch.object(app, "get_stock_analysis_history", side_effect=RuntimeError("offline")), \
                 patch.object(app, "get_stock_data", return_value={"name": "ST测试"}):
                app._refresh_observation_pool([], datetime(2026, 10, 14, 18))
            self.assertEqual(app.observation_pool.records["sh600001"]["status"], "eliminated")

    def test_auto_review_only_runs_after_close_and_respects_next_attempt(self):
        with TemporaryDirectory() as directory:
            app = self.app(directory)
            app.observation_pool.review([_hit()], datetime(2026, 10, 13, 18))

            class InlineThread:
                def __init__(self, target, args=(), **kwargs):
                    self.target, self.args = target, args

                def start(self):
                    self.target(*self.args)

            with patch("stock_menubar.threading", SimpleNamespace(Thread=InlineThread)), \
                 patch.object(app, "get_stock_analysis_history", side_effect=RuntimeError("offline")), \
                 patch.object(app, "get_stock_data", return_value=None):
                app.maybe_refresh_observation_pool(datetime(2026, 10, 14, 14))
                self.assertIsNone(app._observation_next_refresh_at)
                app.maybe_refresh_observation_pool(datetime(2026, 10, 14, 15, 10))
                self.assertEqual(app._observation_next_refresh_at, datetime(2026, 10, 14, 16, 40))
                app.maybe_refresh_observation_pool(datetime(2026, 10, 14, 15, 11))
                self.assertEqual(app._observation_next_refresh_at, datetime(2026, 10, 14, 16, 40))


if __name__ == "__main__":
    unittest.main()
