import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from position_allocation import (
    PositionAllocationStore,
    allocate_position,
    recommend_position_allocation,
)


class PositionAllocationTests(unittest.TestCase):
    def setUp(self):
        self.allocate = allocate_position
        self.store_class = PositionAllocationStore
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "allocations.json"
        self.store = self.store_class(self.path)
        self.policy = {"mode": "core_rolling", "core_target": 600}

    def test_recommendation_uses_risk_mode_for_new_or_unverified_holding(self):
        recommendation = recommend_position_allocation(
            {"code": "sh600001", "name": "新持仓", "quantity": 900},
            None,
        )
        self.assertEqual(recommendation["mode"], "risk")
        self.assertEqual(recommendation["core_target"], 0)
        self.assertIn("等待完整分析", recommendation["reason"])

    def test_recommendation_reduces_core_for_structural_weakness(self):
        recommendation = recommend_position_allocation(
            {"code": "sh600118", "name": "中国卫星", "quantity": 900},
            {
                "continuation_state": "BREAK_DEFENSE",
                "trend_weak": True,
                "relative_strength": 5.7,
                "fundamental_level": "NEUTRAL",
                "priority_evidence": {"risk_confirmed": False, "exit_triggered": False},
            },
        )
        self.assertEqual(recommendation["mode"], "core_rolling")
        self.assertEqual(recommendation["core_target"], 300)
        self.assertEqual(recommendation["rolling_target"], 600)

    def test_recommendation_keeps_larger_core_for_stronger_holding(self):
        recommendation = recommend_position_allocation(
            {"code": "sh600089", "name": "特变电工", "quantity": 1700},
            {
                "continuation_state": "RANGE",
                "trend_weak": False,
                "relative_strength": 7.6,
                "fundamental_level": "NEUTRAL",
                "priority_evidence": {"risk_confirmed": False, "exit_triggered": False},
            },
        )
        self.assertEqual(recommendation["mode"], "core_rolling")
        self.assertEqual(recommendation["core_target"], 1100)
        self.assertEqual(recommendation["rolling_target"], 600)

    def test_quantity_changes_preserve_core_target_without_recreating_rolling(self):
        for quantity, core, rolling in [(800, 600, 200), (600, 600, 0),
                                        (500, 500, 0), (1000, 600, 400), (0, 0, 0)]:
            with self.subTest(quantity=quantity):
                result = self.allocate(quantity, self.policy)
                self.assertEqual((result.core, result.rolling, result.risk), (core, rolling, 0))
                self.assertEqual(result.core_target, 600)

    def test_risk_observation_tracks_all_shares_without_rolling(self):
        for quantity in (20000, 10000, 0, 22000):
            result = self.allocate(quantity, {"mode": "risk", "core_target": 0})
            self.assertEqual((result.core, result.rolling, result.risk), (0, 0, quantity))

    def test_unknown_stock_is_unconfigured_not_a_trading_recommendation(self):
        result = self.allocate(700, None)
        self.assertEqual((result.core, result.rolling, result.risk), (0, 0, 700))
        self.assertFalse(result.configured)

    def test_odd_lots_are_not_lost_or_rounded_up(self):
        for quantity in (50, 599, 601, 850):
            result = self.allocate(quantity, self.policy)
            self.assertEqual(result.core + result.rolling + result.risk, quantity)
            self.assertLessEqual(result.core, quantity)

    def test_invalid_quantities_and_policies_are_rejected(self):
        for quantity in (-1, 1.5, float("nan"), float("inf"), True):
            with self.subTest(quantity=quantity), self.assertRaises(ValueError):
                self.allocate(quantity, self.policy)
        for policy in ({"mode": "core_rolling", "core_target": -100},
                       {"mode": "core_rolling", "core_target": 150},
                       {"mode": "core_rolling", "core_target": True},
                       {"mode": "risk", "core_target": 600},
                       {"mode": "typo", "core_target": 0}):
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                self.allocate(800, policy)

    def test_custom_target_survives_restart_and_cost_only_edit(self):
        self.store.set_policy("SH600875", self.policy)
        loaded = self.store_class(self.path)
        self.assertEqual(loaded.get_policy("sh600875"), self.policy)
        self.assertEqual(self.allocate(800, loaded.get_policy("sh600875")).rolling, 200)
        self.assertEqual(self.allocate(600, loaded.get_policy("sh600875")).rolling, 0)
        self.assertEqual(loaded.get_policy("sh600875")["core_target"], 600)

    def test_failed_write_keeps_previous_policy_on_disk_and_in_memory(self):
        self.store.set_policy("sh600875", self.policy)
        before = self.path.read_bytes()
        with patch("position_allocation.os.replace", side_effect=OSError("磁盘写入失败")):
            with self.assertRaises(OSError):
                self.store.set_policy("sh600875", {"mode": "risk", "core_target": 0})
        self.assertEqual(self.store.get_policy("sh600875"), self.policy)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.path.parent.glob(".allocations.*")), [])

    def test_corrupt_or_unknown_version_file_is_not_silently_overwritten(self):
        for text in ("broken json", '{"version": 9, "policies": {}}',
                     '{"version": 1, "policies": {"sh600875": {"mode": "oops"}}}'):
            self.path.write_text(text, encoding="utf-8")
            store = self.store_class(self.path)
            self.assertTrue(store.load_error)
            self.assertIsNone(store.get_policy("sh600875"))
            with self.assertRaises(ValueError):
                store.set_policy("sh600875", self.policy)
            self.assertEqual(self.path.read_text(encoding="utf-8"), text)

    def test_editing_one_policy_preserves_other_stocks(self):
        self.store.set_policy("sh600875", self.policy)
        self.store.set_policy("sh600759", {"mode": "risk", "core_target": 0})
        loaded = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(loaded["policies"]["sh600875"], self.policy)
        self.assertEqual(len(loaded["policies"]), 2)


if __name__ == "__main__":
    unittest.main()
