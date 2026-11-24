#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""散户行为代理的事件研究：恐慌末端 / 亢奋末端。

回答一个问题：「跌到恐慌、涨到亢奋时，后续收益是否真的和基准不同？」
只读本地日线缓存，不联网、不抓全市场、不产生交易指令。

设计要点：
1. **无未来函数**：信号在 T 日收盘后用 T 及之前的 K 线判定，T+1 开盘入场；
2. **基准与超额**：同时报绝对收益和「个股 − 指数」超额收益，避免牛市样本
   把所有形态都算成有效；
3. **对照组**：每个形态配一个「去掉关键条件」的对照（恐慌不缩量、亢奋继续
   加速），否则无法判断触发条件本身有没有信息；
4. **重叠处理**：连续触发算一个事件段；再用 MAX_HORIZON 天间隔做独立事件，
   避免 N 虚高；
5. **样本不足就直说**：独立事件少于 --min-events 时只输出描述，不下结论。

用法：
    python3 backtest_retail_reversal.py
    python3 backtest_retail_reversal.py --cache _backtest_bars_cache.json --out /tmp/r.json

参数是候选值，未经收益校准；要改先看 docs/strategies/主力跟随与散户反向分层.md。
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence


CACHE_PATH = "_backtest_bars_cache.json"
RESULT_PATH = "_backtest_retail_reversal.json"
INDEX_CODE = "sh000001"

HORIZONS = (1, 3, 5, 10)
MAX_HORIZON = max(HORIZONS)
MIN_BARS = 65                 # 需要 MA60 + 20 日量能基线

# 恐慌末端（候选值）
PANIC_DROP_PCT = -0.04        # 放量大跌的单日跌幅
PANIC_VOL_RATIO = 1.3         # 「放量」阈值，与 volume_ratio.py 一致
PANIC_SHRINK_RATIO = 0.8      # 「缩量」阈值，与 volume_ratio.py 一致
PANIC_WINDOW = 3              # 大跌发生在 T-3 ~ T-1
PANIC_DRAWDOWN = -0.10        # 距 20 日高点回撤
PANIC_TREND_FLOOR = 0.88      # 收盘不低于 MA60 的 88%，避免接飞刀

# 亢奋末端（候选值）
EUPH_RUN5 = 0.10              # 近 5 日涨幅
EUPH_VOL_RATIO = 1.3
EUPH_NEAR_HIGH = 0.97         # 收盘 ≥ 60 日最高价的 97%
EUPH_STALL_PCT = 0.01         # 当日涨幅 ≤1% 视为放量滞涨

PANIC = "PANIC"
PANIC_NO_SHRINK = "PANIC_NO_SHRINK"
EUPHORIA = "EUPHORIA"
EUPHORIA_NO_STALL = "EUPHORIA_NO_STALL"
FLAGS = (PANIC, PANIC_NO_SHRINK, EUPHORIA, EUPHORIA_NO_STALL)


@dataclass(frozen=True)
class Params:
    """形态阈值；默认值即上方常量，敏感性分析通过替换字段实现。"""
    panic_drop_pct: float = PANIC_DROP_PCT
    panic_vol_ratio: float = PANIC_VOL_RATIO
    panic_shrink_ratio: float = PANIC_SHRINK_RATIO
    panic_window: int = PANIC_WINDOW
    panic_drawdown: float = PANIC_DRAWDOWN
    panic_trend_floor: float = PANIC_TREND_FLOOR
    euph_run5: float = EUPH_RUN5
    euph_vol_ratio: float = EUPH_VOL_RATIO
    euph_near_high: float = EUPH_NEAR_HIGH
    euph_stall_pct: float = EUPH_STALL_PCT


DEFAULT_PARAMS = Params()


@dataclass(frozen=True)
class Indicator:
    date: str
    close: float
    pct: float
    vol_ratio: float
    ma20: float
    ma60: float
    dd20: float
    high60: float
    run5: float


@dataclass
class DayRecord:
    code: str
    date: str
    t: int
    flags: frozenset
    entry_open: float
    fwd: Dict[int, float]
    idx_fwd: Dict[int, float]
    excess: Dict[int, float]
    regime: str = ""
    head: Dict[str, bool] = field(default_factory=dict)
    independent: Dict[str, bool] = field(default_factory=dict)


def load_bars(cache_path: str) -> dict:
    if not os.path.exists(cache_path):
        raise FileNotFoundError(f"找不到本地缓存：{cache_path}（本脚本不联网取数）")
    with open(cache_path, encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError("缓存格式应为 {code: [bar, ...]}")
    return payload


def compute_indicators(bars: Sequence[dict]) -> List[Optional[Indicator]]:
    """逐日指标；只用当日及之前的数据。"""
    closes = [float(b["close"]) for b in bars]
    highs = [float(b["high"]) for b in bars]
    volumes = [float(b["volume"]) for b in bars]
    out: List[Optional[Indicator]] = []

    for i, bar in enumerate(bars):
        if i < MIN_BARS - 1:
            out.append(None)
            continue
        pct = closes[i] / closes[i - 1] - 1 if closes[i - 1] > 0 else 0.0
        base_volume = sum(volumes[i - 20:i]) / 20
        vol_ratio = volumes[i] / base_volume if base_volume > 0 else 0.0
        ma20 = sum(closes[i - 19:i + 1]) / 20
        ma60 = sum(closes[i - 59:i + 1]) / 60
        high20 = max(highs[i - 19:i + 1])
        high60 = max(highs[i - 59:i + 1])
        out.append(Indicator(
            date=str(bar["date"]),
            close=closes[i],
            pct=pct,
            vol_ratio=vol_ratio,
            ma20=ma20,
            ma60=ma60,
            dd20=closes[i] / high20 - 1 if high20 > 0 else 0.0,
            high60=high60,
            run5=closes[i] / closes[i - 5] - 1 if closes[i - 5] > 0 else 0.0,
        ))
    return out


def _recent_panic_drop(indicators: Sequence[Optional[Indicator]], i: int, params: Params) -> bool:
    for j in range(max(0, i - params.panic_window), i):
        indicator = indicators[j]
        if indicator and indicator.pct <= params.panic_drop_pct and indicator.vol_ratio >= params.panic_vol_ratio:
            return True
    return False


def excess_return(stock_return: float, index_return: float) -> float:
    """个股相对指数的超额收益；两者都是小数收益率。"""
    return (1 + stock_return) / (1 + index_return) - 1


def flag_day(
    indicators: Sequence[Optional[Indicator]],
    i: int,
    params: Params = DEFAULT_PARAMS,
) -> frozenset:
    """T 日形态标签；对照组与主组互斥。"""
    indicator = indicators[i]
    if indicator is None:
        return frozenset()
    flags = set()

    near_high = indicator.high60 > 0 and indicator.close >= indicator.high60 * params.euph_near_high
    if near_high and indicator.run5 >= params.euph_run5 and indicator.vol_ratio >= params.euph_vol_ratio:
        flags.add(EUPHORIA if indicator.pct <= params.euph_stall_pct else EUPHORIA_NO_STALL)

    trend_ok = indicator.ma60 > 0 and indicator.close > indicator.ma60 * params.panic_trend_floor
    if (_recent_panic_drop(indicators, i, params)
            and indicator.dd20 <= params.panic_drawdown and trend_ok):
        flags.add(PANIC if indicator.vol_ratio <= params.panic_shrink_ratio else PANIC_NO_SHRINK)

    return frozenset(flags)


def iter_forward_days(bars: Sequence[dict], index_by_date: Dict[str, dict]):
    """产出可评价交易日及其前瞻收益；信号日不使用 T 之后的数据。"""
    for t in range(MIN_BARS - 1, len(bars) - MAX_HORIZON):
        entry_bar = bars[t + 1]
        entry_open = float(entry_bar["open"])
        entry_index = index_by_date.get(str(entry_bar["date"]))
        if entry_open <= 0 or entry_index is None or float(entry_index["open"]) <= 0:
            continue

        fwd: Dict[int, float] = {}
        idx_fwd: Dict[int, float] = {}
        excess: Dict[int, float] = {}
        complete = True
        for horizon in HORIZONS:
            exit_bar = bars[t + horizon]
            exit_index = index_by_date.get(str(exit_bar["date"]))
            if exit_index is None:
                complete = False
                break
            fwd[horizon] = float(exit_bar["close"]) / entry_open - 1
            idx_fwd[horizon] = float(exit_index["close"]) / float(entry_index["open"]) - 1
            excess[horizon] = excess_return(fwd[horizon], idx_fwd[horizon])
        if not complete:
            continue
        yield t, entry_open, fwd, idx_fwd, excess


def build_records(
    code: str,
    bars: Sequence[dict],
    index_by_date: Dict[str, dict],
    params: Params = DEFAULT_PARAMS,
) -> List[DayRecord]:
    """每个可评价交易日一条记录，含前瞻收益；信号日不使用 T 之后的数据。"""
    indicators = compute_indicators(bars)
    records: List[DayRecord] = []

    for t, entry_open, fwd, idx_fwd, excess in iter_forward_days(bars, index_by_date):
        records.append(DayRecord(
            code=code,
            date=str(bars[t]["date"]),
            t=t,
            flags=flag_day(indicators, t, params),
            entry_open=entry_open,
            fwd=fwd,
            idx_fwd=idx_fwd,
            excess=excess,
        ))
    return records


def mark_events(records: Sequence[DayRecord]) -> None:
    """标记事件段首日与独立事件（间隔 ≥ MAX_HORIZON 个交易日）。"""
    ordered = sorted(records, key=lambda r: (r.code, r.t))
    for flag in FLAGS:
        last_code = None
        last_t = None
        last_independent = None
        for record in ordered:
            if flag not in record.flags:
                continue
            if record.code != last_code:
                last_code, last_t, last_independent = record.code, None, None
            is_head = last_t is None or record.t - last_t > 1
            record.head[flag] = is_head
            if is_head and (last_independent is None or record.t - last_independent >= MAX_HORIZON):
                record.independent[flag] = True
                last_independent = record.t
            last_t = record.t


def index_maps(index_bars: Sequence[dict]):
    """指数日期→K线、日期→位置、收盘序列；供分层与敏感性分析复用。"""
    by_date = {str(bar["date"]): bar for bar in index_bars}
    position = {str(bar["date"]): i for i, bar in enumerate(index_bars)}
    closes = [float(bar["close"]) for bar in index_bars]
    return by_date, position, closes


def regime_on(date: str, position: Dict[str, int], closes: Sequence[float]) -> str:
    """记录日大盘是否在 MA20 上方；只用当日及之前数据。"""
    i = position.get(date)
    if i is None or i < 19:
        return ""
    ma20 = sum(closes[i - 19:i + 1]) / 20
    return "MK_UP" if closes[i] > ma20 else "MK_DOWN"


def _stats(values: Sequence[float]) -> Optional[dict]:
    values = list(values)
    if not values:
        return None
    wins = [v for v in values if v > 0]
    losses = [v for v in values if v < 0]
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(losses) / len(losses)) if losses else 0.0
    return {
        "n": len(values),
        "win_rate": len(wins) / len(values),
        "avg": sum(values) / len(values),
        "median": statistics.median(values),
        "p25": statistics.quantiles(values, n=4)[0] if len(values) >= 4 else None,
        "p75": statistics.quantiles(values, n=4)[2] if len(values) >= 4 else None,
        "payoff": (avg_win / avg_loss) if avg_loss > 0 else None,
    }


def summarize(records: Sequence[DayRecord], flag: Optional[str] = None) -> dict:
    """flag=None 为全样本基准；否则只取独立事件。"""
    if flag is None:
        subset = list(records)
        head_count = None
    else:
        subset = [r for r in records if flag in r.flags and r.independent.get(flag)]
        head_count = sum(1 for r in records if flag in r.flags and r.head.get(flag))
    raw_count = len(records) if flag is None else sum(1 for r in records if flag in r.flags)

    block = {"n_raw": raw_count, "n_episodes": head_count, "n_independent": len(subset), "horizons": {}}
    for horizon in HORIZONS:
        block["horizons"][str(horizon)] = {
            "abs": _stats([r.fwd[horizon] for r in subset]),
            "excess": _stats([r.excess[horizon] for r in subset]),
        }
    return block


def _pct(value: Optional[float]) -> str:
    return f"{value * 100:+.2f}%" if value is not None else "—"


def _rate(value: Optional[float]) -> str:
    return f"{value * 100:.0f}%" if value is not None else "—"


def _decision_line(label: str, group: dict, baseline: dict, min_events: int) -> str:
    if group["n_independent"] < min_events:
        return f"- {label}：独立事件 {group['n_independent']} 个，低于 {min_events}，不下结论"
    stat = group["horizons"]["5"]["excess"]
    base = baseline["horizons"]["5"]["excess"]
    if not stat or not base:
        return f"- {label}：5 日超额数据缺失"
    diff = stat["avg"] - base["avg"]
    verdict = "高于" if diff > 0 else "低于" if diff < 0 else "持平于"
    return f"- {label}：5 日超额均值 {_pct(stat['avg'])}，{verdict}基准 {_pct(base['avg'])}（差 {_pct(diff)}）"


def format_report(payload: dict) -> str:
    meta = payload["meta"]
    groups = payload["groups"]
    lines = [
        "=" * 78,
        "散户行为代理 · 事件研究报告（本地缓存，未联网）",
        "=" * 78,
        f"代码数 {meta['codes']}｜K 线区间 {meta['date_range'][0]} ~ {meta['date_range'][1]}"
        f"｜可评价交易日 {meta['total_days']}",
        "入场 T+1 开盘，出场 T+h 收盘；超额 = 个股收益 − 同期指数收益。",
        "事件口径与候选阈值见 docs/strategies/主力跟随与散户反向分层.md。",
        "",
        "【一】事件组 vs 基准（独立事件）",
        "-" * 78,
    ]
    header = f"{'组':<18}{'原始N':>7}{'段数':>6}{'独立N':>7}"
    for horizon in (1, 5, 10):
        header += f"{'T+' + str(horizon) + '超额':>10}{'胜率':>7}"
    lines.append(header)

    labels = [
        ("基准（全部交易日）", None),
        ("恐慌末端", PANIC),
        ("对照：放量大跌未缩量", PANIC_NO_SHRINK),
        ("亢奋末端", EUPHORIA),
        ("对照：放量继续加速", EUPHORIA_NO_STALL),
    ]
    for label, flag in labels:
        block = groups["BASELINE" if flag is None else flag]
        row = f"{label:<18}{block['n_raw']:>7}"
        row += f"{'—' if block['n_episodes'] is None else block['n_episodes']:>6}"
        row += f"{block['n_independent']:>7}"
        for horizon in (1, 5, 10):
            stat = block["horizons"][str(horizon)]["excess"]
            row += f"{_pct(stat['avg']) if stat else '—':>10}{_rate(stat['win_rate']) if stat else '—':>7}"
        lines.append(row)

    lines += ["", "【二】结论判读（5 日超额，自动对比）", "-" * 78]
    baseline = groups["BASELINE"]
    for label, flag in [("恐慌末端", PANIC), ("恐慌对照", PANIC_NO_SHRINK),
                        ("亢奋末端", EUPHORIA), ("亢奋对照", EUPHORIA_NO_STALL)]:
        lines.append(_decision_line(label, groups[flag], baseline, meta["min_events"]))

    lines += ["", "【三】大盘 MA20 分层（5 日超额均值）", "-" * 78]
    for flag in (PANIC, EUPHORIA):
        for regime_key, regime_label in (("MK_UP", "大盘 MA20 上方"), ("MK_DOWN", "大盘 MA20 下方")):
            stat = groups[flag].get("regimes", {}).get(regime_key, {}).get("5")
            lines.append(f"{flag:<18}{regime_label:<14}N={stat['n']:>5}  {_pct(stat['avg'])}" if stat
                         else f"{flag:<18}{regime_label:<14}N=    0  —")

    lines += ["", "【四】限制", "-" * 78]
    lines.append("- 样本仅来自本地缓存，不是全市场；不得把均值差异直接当成可交易优势。")
    lines.append("- 未扣交易成本、未考虑涨跌停与流动性；A 股 T+1 也会改变实际可执行性。")
    lines.append("- 阈值是文档中的候选值，本文不改动任何现有模块或 gate。")
    if meta.get("warnings"):
        for warning in meta["warnings"]:
            lines.append(f"- 注意：{warning}")
    return "\n".join(lines)


def run(cache_path: str, codes: Optional[Sequence[str]] = None, min_events: int = 20) -> dict:
    cache = load_bars(cache_path)
    index_bars = cache.get(INDEX_CODE)
    if not isinstance(index_bars, list) or len(index_bars) < MIN_BARS:
        raise ValueError(f"缓存里缺少数 {INDEX_CODE} 日线，无法计算超额收益")
    index_by_date, index_position, index_closes = index_maps(index_bars)

    universe = list(codes) if codes else [
        code for code, bars in cache.items()
        if code != INDEX_CODE and isinstance(bars, list) and len(bars) >= MIN_BARS + MAX_HORIZON
    ]
    universe = [code for code in universe if cache.get(code)]
    if not universe:
        raise ValueError("缓存里没有可评价的个股")

    records: List[DayRecord] = []
    dates: List[str] = []
    for code in universe:
        bars = cache[code]
        bars = sorted(bars, key=lambda b: str(b["date"]))
        dates.extend(str(b["date"]) for b in bars)
        records.extend(build_records(code, bars, index_by_date))

    for record in records:
        record.regime = regime_on(record.date, index_position, index_closes)

    mark_events(records)

    if not records:
        raise ValueError("没有可评价记录：检查缓存日期是否连续、是否少指数")

    groups = {"BASELINE": summarize(records)}
    for flag in FLAGS:
        block = summarize(records, flag)
        block["regimes"] = {
            regime: {str(h): _stats_of_horizon(records, flag, regime, h) for h in HORIZONS}
            for regime in ("MK_UP", "MK_DOWN")
        }
        groups[flag] = block

    warnings: List[str] = []
    for flag in (PANIC, EUPHORIA):
        if groups[flag]["n_independent"] < min_events:
            warnings.append(f"{flag} 独立事件仅 {groups[flag]['n_independent']} 个，结论仅为描述")
    if len(universe) < 30:
        warnings.append(f"仅 {len(universe)} 只股票，样本远小于全市场，代表性有限")

    return {
        "meta": {
            "cache": cache_path,
            "codes": len(universe),
            "date_range": (min(dates), max(dates)),
            "total_days": sum(len(cache[code]) for code in universe),
            "horizons": list(HORIZONS),
            "min_events": min_events,
            "warnings": warnings,
        },
        "groups": groups,
    }


def _stats_of_horizon(records: Sequence[DayRecord], flag: str, regime: str, horizon: int) -> Optional[dict]:
    subset = [
        r for r in records
        if flag in r.flags and r.independent.get(flag) and r.regime == regime
    ]
    return _stats([r.excess[horizon] for r in subset])


def main() -> int:
    parser = argparse.ArgumentParser(description="散户行为代理事件研究（本地缓存，不联网）")
    parser.add_argument("--cache", default=CACHE_PATH, help="本地日线缓存 JSON")
    parser.add_argument("--codes", default="", help="指定代码，逗号分隔；默认用缓存里的全部个股")
    parser.add_argument("--out", default=RESULT_PATH, help="结果 JSON 路径")
    parser.add_argument("--min-events", type=int, default=20, help="独立事件低于此数不下结论")
    args = parser.parse_args()

    codes = [code.strip() for code in args.codes.split(",") if code.strip()] or None
    try:
        payload = run(args.cache, codes=codes, min_events=args.min_events)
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
