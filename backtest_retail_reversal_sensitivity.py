#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""散户反向信号：阈值敏感性与滚动样本外。

回答两个问题：
1. 首轮「放量继续加速 → 5 日跑输」是不是靠单一阈值挑出来的？
2. 每年只用之前年份选阈值，下一年样本外是否仍然为负？

只读本地缓存，不联网；不改任何业务 gate。

用法：
    python3 backtest_retail_reversal_sensitivity.py --out /tmp/reversal_sensitivity.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Sequence

from backtest_retail_reversal import (
    DEFAULT_PARAMS,
    EUPHORIA_NO_STALL,
    INDEX_CODE,
    MAX_HORIZON,
    MIN_BARS,
    PANIC,
    Params,
    compute_indicators,
    flag_day,
    index_maps,
    iter_forward_days,
    load_bars,
    regime_on,
)


CACHE_PATH = "_backtest_bars_cache.json"
RESULT_PATH = "_backtest_retail_reversal_sensitivity.json"

EUPH_RUN5_GRID = (0.06, 0.08, 0.10, 0.12, 0.15)
EUPH_VOL_GRID = (1.2, 1.3, 1.5, 1.8)
PANIC_DROP_GRID = (-0.03, -0.04, -0.05)
PANIC_SHRINK_GRID = (0.7, 0.8, 0.9)

# 预筛选放宽到网格最松的一档，避免逐组合全量扫描
EUPH_PREFILTER_RUN5 = min(EUPH_RUN5_GRID)
EUPH_PREFILTER_VOL = min(EUPH_VOL_GRID)
EUPH_PREFILTER_NEAR_HIGH = 0.97
PANIC_PREFILTER_DROP = max(PANIC_DROP_GRID)  # 负值里 max 才是最松的一档
PANIC_PREFILTER_VOL = 1.3
PANIC_PREFILTER_DD = -0.09
PANIC_PREFILTER_FLOOR = 0.88


@dataclass(frozen=True)
class Point:
    t: int
    year: int
    excess: Dict[int, float]
    regime: str


@dataclass
class CodeData:
    indicators: list
    points: Dict[int, Point] = field(default_factory=dict)
    euph_t: List[int] = field(default_factory=list)
    panic_t: List[int] = field(default_factory=list)


def _recent_panic_candidate(indicators: Sequence, i: int) -> bool:
    for j in range(max(0, i - 3), i):
        indicator = indicators[j]
        if (indicator and indicator.pct <= PANIC_PREFILTER_DROP
                and indicator.vol_ratio >= PANIC_PREFILTER_VOL):
            return True
    return False


def build_code_data(bars: Sequence[dict], index_by_date, position, index_closes) -> CodeData:
    indicators = compute_indicators(bars)
    data = CodeData(indicators=indicators)
    for t, _entry, _fwd, _idx, excess in iter_forward_days(bars, index_by_date):
        date = str(bars[t]["date"])
        data.points[t] = Point(t=t, year=int(date[:4]), excess=excess,
                               regime=regime_on(date, position, index_closes))

    for i, indicator in enumerate(indicators):
        if indicator is None or i not in data.points:
            continue
        if (indicator.high60 > 0
                and indicator.close >= indicator.high60 * EUPH_PREFILTER_NEAR_HIGH
                and indicator.run5 >= EUPH_PREFILTER_RUN5
                and indicator.vol_ratio >= EUPH_PREFILTER_VOL):
            data.euph_t.append(i)
        if (indicator.dd20 <= PANIC_PREFILTER_DD
                and indicator.ma60 > 0
                and indicator.close > indicator.ma60 * PANIC_PREFILTER_FLOOR
                and _recent_panic_candidate(indicators, i)):
            data.panic_t.append(i)
    return data


def evaluate(codes: Dict[str, CodeData], params: Params, flag: str) -> List[tuple]:
    """返回独立事件的 (year, excess5, excess10, regime)。"""
    candidates = "euph_t" if flag in ("EUPHORIA", EUPHORIA_NO_STALL) else "panic_t"
    events: List[tuple] = []
    for data in codes.values():
        last_t = None
        last_independent = None
        for t in getattr(data, candidates):
            if flag not in flag_day(data.indicators, t, params):
                continue
            point = data.points[t]
            is_head = last_t is None or t - last_t > 1
            if is_head and (last_independent is None or t - last_independent >= MAX_HORIZON):
                events.append((point.year, point.excess[5], point.excess[10], point.regime))
                last_independent = t
            last_t = t
    return events


def _summary(events: Sequence[tuple]) -> Optional[dict]:
    if not events:
        return None
    values = [event[1] for event in events]
    return {
        "n": len(values),
        "mean": statistics.mean(values),
        "median": statistics.median(values),
        "win": sum(1 for value in values if value > 0) / len(values),
        "mean10": statistics.mean(event[2] for event in events),
        "median10": statistics.median(event[2] for event in events),
    }


def euphoria_rows(codes: Dict[str, CodeData]) -> List[dict]:
    rows = []
    for run5 in EUPH_RUN5_GRID:
        for vol in EUPH_VOL_GRID:
            params = replace(DEFAULT_PARAMS, euph_run5=run5, euph_vol_ratio=vol)
            events = evaluate(codes, params, EUPHORIA_NO_STALL)
            rows.append({"run5": run5, "vol": vol, "events": events, "summary": _summary(events)})
    return rows


def panic_rows(codes: Dict[str, CodeData]) -> List[dict]:
    rows = []
    for drop in PANIC_DROP_GRID:
        for shrink in PANIC_SHRINK_GRID:
            params = replace(DEFAULT_PARAMS, panic_drop_pct=drop, panic_shrink_ratio=shrink)
            events = evaluate(codes, params, PANIC)
            rows.append({"drop": drop, "shrink": shrink, "events": events, "summary": _summary(events)})
    return rows


def walk_forward(rows: Sequence[dict], min_train_events: int = 200) -> List[dict]:
    """每年只用更早年份的中位数选阈值，再看下一年表现。"""
    years = sorted({event[0] for row in rows for event in row["events"]})
    results = []
    for test_year in years[1:]:
        chosen = None
        for row in rows:
            train = [event[1] for event in row["events"] if event[0] < test_year]
            if len(train) < min_train_events:
                continue
            score = statistics.median(train)
            if chosen is None or score > chosen[0]:
                chosen = (score, row)
        if chosen is None:
            continue
        oos = [event[1] for event in chosen[1]["events"] if event[0] == test_year]
        if not oos:
            continue
        results.append({
            "test_year": test_year,
            "run5": chosen[1]["run5"],
            "vol": chosen[1]["vol"],
            "n": len(oos),
            "mean": statistics.mean(oos),
            "median": statistics.median(oos),
            "win": sum(1 for value in oos if value > 0) / len(oos),
        })
    return results


def year_stability(rows: Sequence[dict], min_events: int = 30) -> List[dict]:
    """每个年份里，有多少比例的阈值组合中位数为负。"""
    years = sorted({event[0] for row in rows for event in row["events"]})
    results = []
    for year in years:
        medians = []
        for row in rows:
            values = [event[1] for event in row["events"] if event[0] == year]
            if len(values) >= min_events:
                medians.append(statistics.median(values))
        if medians:
            results.append({
                "year": year,
                "share_negative": sum(1 for value in medians if value < 0) / len(medians),
                "combos": len(medians),
            })
    return results


def _pct(value: Optional[float]) -> str:
    return f"{value * 100:+.2f}%" if value is not None else "—"


def format_report(payload: dict) -> str:
    euphoria = payload["euphoria_grid"]
    panic = payload["panic_grid"]
    walk = payload["walk_forward"]
    lines = [
        "=" * 78,
        "散户反向信号 · 阈值敏感性与滚动样本外（本地缓存，未联网）",
        "=" * 78,
        f"股票数 {payload['meta']['codes']}｜交易日 {payload['meta']['days']}｜"
        f"区间 {payload['meta']['date_range'][0]} ~ {payload['meta']['date_range'][1]}",
        "指标为 5 日超额（个股 − 指数），独立事件口径与主脚本一致。",
        "",
        "【一】亢奋加速网格（5 日超额）",
        "-" * 78,
        f"{'5日涨幅':>8}{'放量':>7}{'N':>7}{'均值':>10}{'中位':>10}{'胜率':>7}{'10日均值':>11}",
    ]
    for row in sorted(euphoria, key=lambda r: (r["run5"], r["vol"])):
        summary = row["summary"]
        if summary:
            lines.append(
                f"{row['run5'] * 100:>7.0f}%{row['vol']:>7.1f}{summary['n']:>7}"
                f"{_pct(summary['mean']):>10}{_pct(summary['median']):>10}"
                f"{summary['win'] * 100:>6.0f}%{_pct(summary['mean10']):>11}"
            )
        else:
            lines.append(f"{row['run5'] * 100:>7.0f}%{row['vol']:>7.1f}{'0':>7}{'—':>10}{'—':>10}{'—':>7}{'—':>11}")

    valid = [row["summary"] for row in euphoria if row["summary"]]
    neg_mean = sum(1 for summary in valid if summary["mean"] < 0)
    neg_median = sum(1 for summary in valid if summary["median"] < 0)
    lines += ["", "【二】稳定性", "-" * 78]
    lines.append(f"- {neg_mean}/{len(valid)} 个组合 5 日均值为负；{neg_median}/{len(valid)} 个组合中位数为负。")
    if valid:
        medians = [summary["median"] for summary in valid]
        lines.append(f"- 中位数区间：{_pct(min(medians))} ~ {_pct(max(medians))}。")
    for item in payload.get("year_stability", []):
        lines.append(
            f"- {item['year']}：{item['share_negative'] * 100:.0f}% 的组合中位数为负"
            f"（样本 ≥30 的组合）。"
        )

    lines += ["", "【三】滚动样本外（用之前年份中位数最优的阈值）", "-" * 78]
    if not walk:
        lines.append("- 训练样本不足，无法做滚动验证。")
    for item in walk:
        lines.append(
            f"- {item['test_year']}：选 5日涨幅{item['run5'] * 100:.0f}% / 放量{item['vol']:.1f}，"
            f"N={item['n']}，均值 {_pct(item['mean'])}，中位 {_pct(item['median'])}，"
            f"胜率 {item['win'] * 100:.0f}%"
        )

    lines += ["", "【四】恐慌网格（5 日超额，对照组）", "-" * 78]
    lines.append(f"{'大跌':>7}{'缩量':>7}{'N':>7}{'均值':>10}{'中位':>10}{'胜率':>7}")
    for row in sorted(panic, key=lambda r: (r["drop"], r["shrink"])):
        summary = row["summary"]
        if summary:
            lines.append(
                f"{row['drop'] * 100:>6.0f}%{row['shrink']:>7.1f}{summary['n']:>7}"
                f"{_pct(summary['mean']):>10}{_pct(summary['median']):>10}"
                f"{summary['win'] * 100:>6.0f}%"
            )

    lines += ["", "【五】判读", "-" * 78]
    if valid and neg_median == len(valid):
        lines.append("- 亢奋加速的负超额不依赖单一阈值：所有组合的中位数都为负。")
    elif valid:
        lines.append("- 部分阈值组合失效，结论对参数敏感，不能直接采用。")
    if walk and all(item["median"] < 0 for item in walk):
        lines.append("- 滚动样本外每年中位数仍为负，方向稳定。")
    elif walk:
        lines.append("- 滚动样本外存在正收益年份，稳定性不足。")
    panic_valid = [row["summary"] for row in panic if row["summary"]]
    if panic_valid:
        means = [summary["mean"] for summary in panic_valid]
        medians = [summary["median"] for summary in panic_valid]
        wins = [summary["win"] for summary in panic_valid]
        if all(value > 0 for value in means) and all(value < 0 for value in medians):
            lines.append(
                f"- 恐慌末端：均值全为正（{_pct(min(means))} ~ {_pct(max(means))}），"
                f"但中位数全为负、胜率仅 {min(wins) * 100:.0f}%–{max(wins) * 100:.0f}%；"
                "正均值来自右尾，不构成稳定优势。"
            )
        else:
            lines.append("- 恐慌末端的均值与中位数方向不一致，说明没有稳定优势。")

    lines += ["", "【六】限制", "-" * 78]
    lines.append("- 样本为当前在市股票，存在生存偏差；未扣费用与涨跌停影响。")
    lines.append("- 网格只在 2022–2026 的本地缓存内比较，不是独立市场样本。")
    lines.append("- 结果不进入任何 gate；若要使用，先补样本外与实盘小样本验证。")
    return "\n".join(lines)


def run(cache_path: str = CACHE_PATH, min_train_events: int = 200) -> dict:
    cache = load_bars(cache_path)
    index_bars = cache.get(INDEX_CODE)
    if not isinstance(index_bars, list) or len(index_bars) < MIN_BARS:
        raise ValueError(f"缓存里缺少数 {INDEX_CODE} 日线")
    index_by_date, position, index_closes = index_maps(index_bars)

    codes: Dict[str, CodeData] = {}
    dates: List[str] = []
    for code, bars in cache.items():
        if code == INDEX_CODE or not isinstance(bars, list) or len(bars) < MIN_BARS + MAX_HORIZON:
            continue
        bars = sorted(bars, key=lambda bar: str(bar["date"]))
        dates.extend(str(bar["date"]) for bar in bars)
        codes[code] = build_code_data(bars, index_by_date, position, index_closes)
    if not codes:
        raise ValueError("缓存里没有可评价个股")

    euphoria = euphoria_rows(codes)
    panic = panic_rows(codes)
    walk = walk_forward(euphoria, min_train_events=min_train_events)

    return {
        "meta": {
            "cache": cache_path,
            "codes": len(codes),
            "days": sum(len(data.points) for data in codes.values()),
            "date_range": (min(dates), max(dates)),
            "euphoria_grid": {"run5": list(EUPH_RUN5_GRID), "vol": list(EUPH_VOL_GRID)},
            "panic_grid": {"drop": list(PANIC_DROP_GRID), "shrink": list(PANIC_SHRINK_GRID)},
        },
        "euphoria_grid": [
            {"run5": row["run5"], "vol": row["vol"], "summary": row["summary"]}
            for row in euphoria
        ],
        "panic_grid": [
            {"drop": row["drop"], "shrink": row["shrink"], "summary": row["summary"]}
            for row in panic
        ],
        "walk_forward": walk,
        "year_stability": year_stability(euphoria),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="散户反向信号阈值敏感性与滚动样本外")
    parser.add_argument("--cache", default=CACHE_PATH)
    parser.add_argument("--out", default=RESULT_PATH)
    parser.add_argument("--min-train-events", type=int, default=200)
    args = parser.parse_args()
    try:
        payload = run(args.cache, min_train_events=args.min_train_events)
    except (FileNotFoundError, ValueError) as error:
        print(f"无法运行：{error}", file=sys.stderr)
        return 2
    print(format_report(payload))
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    print(f"\n结果已存：{args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
