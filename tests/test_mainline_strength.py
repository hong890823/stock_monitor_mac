#!/usr/bin/env python3

from datetime import date, timedelta
import json
import math
import unittest

from mainline_strength import (
    MainlineStrengthPolicy,
    SectorStrengthDay,
    SectorStrengthPoint,
    SectorType,
    normalize_sector_name,
)
from sector_strength_history import SectorStrengthHistoryJson


def point(day, *, change=2.0, rank=10.0, turnover=10.0, net=1.0):
    return SectorStrengthPoint(
        sector_type=SectorType.INDUSTRY,
        name="半导体（概念）",
        code="BK1001",
        date=day.isoformat(),
        change_pct=change,
        change_rank_pct=rank,
        turnover_rank_pct=turnover,
        main_net_ratio_pct=net,
    )


def day(index, *, strong):
    sample = date(2026, 10, 5) + timedelta(days=index)
    if strong:
        return SectorStrengthDay(sample.isoformat(), (point(sample),))
    return SectorStrengthDay(
        sample.isoformat(),
        (point(sample, change=-0.5, rank=50.0, turnover=50.0, net=0.0),),
    )


def five_day_history(strong):
    return [day(index, strong=index in strong) for index in range(5)]


def mainline_history():
    return five_day_history({0, 1, 3, 4})


def mild_weak_point():
    current_day = date(2026, 10, 9)
    return point(current_day, change=-0.5, rank=50.0, turnover=50.0, net=0.0)


def first_weak_history():
    history = five_day_history({0, 1, 2, 3})
    current_day = date(2026, 10, 9)
    return history[:-1] + [SectorStrengthDay(
        current_day.isoformat(),
        (point(current_day, change=-0.5, rank=50.0, turnover=50.0, net=0.0),),
    )]


def second_weak_point():
    return point(date(2026, 10, 10), change=-0.5, rank=50.0, turnover=50.0, net=0.0)


def severe_break_point():
    current_day = date(2026, 10, 10)
    return point(current_day, change=-3.0, rank=90.0, turnover=90.0, net=-5.0)


class MainlineStrengthTests(unittest.TestCase):
    def test_three_of_five_with_latest_strong_is_mainline(self):
        history = five_day_history({0, 2, 4})
        evidence = MainlineStrengthPolicy.assess(history, current=history[-1].points[0])
        self.assertTrue(evidence.is_mainline)
        self.assertEqual(evidence.strong_days, 3)

    def test_single_day_strong_is_not_mainline(self):
        current = day(4, strong=True)
        evidence = MainlineStrengthPolicy.assess([current], current=current.points[0])
        self.assertFalse(evidence.is_mainline)

    def test_first_normal_divergence_is_retained(self):
        current = mild_weak_point()
        evidence = MainlineStrengthPolicy.assess(mainline_history(), current=current)
        self.assertTrue(evidence.is_mainline)
        self.assertTrue(evidence.strong_watch)

    def test_second_weak_day_or_severe_break_exits(self):
        self.assertFalse(MainlineStrengthPolicy.assess(
            first_weak_history(), current=second_weak_point()
        ).is_mainline)
        self.assertFalse(MainlineStrengthPolicy.assess(
            mainline_history(), current=severe_break_point()
        ).is_mainline)

    def test_name_normalization_and_history_json_are_stable(self):
        self.assertEqual(normalize_sector_name(" 半导体-概念板块 "), "半导体")
        history = five_day_history({0, 2, 4})
        payload = json.loads(SectorStrengthHistoryJson.encode(history + [history[-1]]))
        self.assertEqual(len(payload), 5)
        self.assertEqual(payload[-1]["date"], history[-1].date)
        self.assertTrue(math.isfinite(payload[-1]["points"][0]["change_pct"]))


if __name__ == "__main__":
    unittest.main()
