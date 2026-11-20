"""Offline, observation-only ETF turnover/support monitor.

Input turnover is actual cumulative traded yuan, never shares or price * volume.
Numeric fields must be finite numbers; dates/times are YYYY-MM-DD/HH:MM:SS.
Naive datetimes mean Shanghai time; aware ``now`` is converted to UTC+08:00.
The caller supplies trading-session quotes (holidays cannot be inferred offline).

Conservative policy: nominal five-minute slots use the first actual sample from
0 through 45 seconds AFTER each clock boundary. Measured duration must be
270..330 seconds and every intervening sampling gap <=90 seconds, within one
session. Missed anchors or invalid duration invalidate the slot, never select a
later sample to repair it. No interpolation or boundary-volume estimate is made.
Persisted/displayed amount is the actual cumulative difference with actual
start/end timestamps and duration. Compare measured yuan/second against the
historical median yuan/second for the SAME nominal slot, using >=5 distinct
earlier observed weekdays within 20 retained session dates including today.
This normalizes duration only for comparison, never the observed amount.
Legacy scalar state windows represent exact 300-second intervals and remain
readable, preserving acknowledgements. A turnover reset quarantines that
instrument for the day and removes its historical intervals.

A surge requires >=100 million actual yuan and >=3 times the historical rate. Its
benchmark must be at least 0.3% below previous close. Support requires three
fresh paired ETF/index observations after completion, >=30 seconds apart,
with <=90-second gaps, no new lows, and nondecreasing confirmation prices.
ETF recovery must reach 0.1% above the surge-window low, index recovery 0.05%
above its window-end price. Candidates expire after five minutes. Quotes are
at most 60 seconds old, never future-dated; paired timestamps differ <=30s.

observe() returns date/generated_at/status/lines/alerts. Status is one of
warmup, observing, support, invalid, stale, closed. Every default ETF has a line.
Alerts contain id/date/generated_at/group/benchmark/codes/title/message.
An alert is only an observation, not net buying, investor identity or permission
to buy. Same-index ETFs form one group, not independent market confirmations.
Call acknowledge(alert) ONLY after successful delivery; it accepts an unchanged
alert from the latest observe call. Unacknowledged alerts retry only on another
fresh valid observation. Acknowledged group/day identities survive restart.

The caller owns one monitor per state path (no cross-process writers). JSON is
atomically replaced; failed writes leave memory and disk unchanged. Malformed
or unsupported persisted state raises ValueError without rewriting the file;
explicit external repair is required. There is no network or notification I/O.
"""

import copy
import json
import math
import os
import re
import tempfile
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median


DEFAULT_ETFS = (
    {"code": "sh510300", "name": "沪深300ETF", "benchmark": "sh000300", "group": "沪深300"},
    {"code": "sh510330", "name": "沪深300ETF华夏", "benchmark": "sh000300", "group": "沪深300"},
    {"code": "sh510050", "name": "上证50ETF", "benchmark": "sh000016", "group": "上证50"},
    {"code": "sh510500", "name": "中证500ETF", "benchmark": "sh000905", "group": "中证500"},
)
WINDOW_SECONDS = 300
MAX_ANCHOR_DELAY_SECONDS = 45
MIN_MEASURED_WINDOW_SECONDS = 270
MAX_MEASURED_WINDOW_SECONDS = 330
MAX_SAMPLE_GAP_SECONDS = 90
MAX_QUOTE_AGE_SECONDS = 60
MAX_PAIR_SKEW_SECONDS = 30
MIN_HISTORY_DAYS = 5
MAX_STATE_DAYS = 20
MIN_TURNOVER_YUAN = 100_000_000
MIN_SURGE_RATIO = 3.0
MIN_BENCHMARK_DROP = 0.003
MIN_CONFIRMATIONS = 3
MIN_CONFIRMATION_SPACING_SECONDS = 30
MIN_ETF_RECOVERY = 0.001
MIN_BENCHMARK_RECOVERY = 0.0005
SHANGHAI = timezone(timedelta(hours=8))
DISCLAIMER = "成交额非净流入，资金身份未知；仅供观察，不构成买入依据。"


def _number(value, positive=False):
    try:
        return (type(value) in (int, float) and math.isfinite(value)
                and (value > 0 if positive else value >= 0))
    except OverflowError:
        return False


def _session(at):
    clock = at.hour * 3600 + at.minute * 60 + at.second
    if at.weekday() >= 5:
        return None
    if 34200 <= clock <= 41400:
        return "morning"
    if 46800 <= clock <= 54000:
        return "afternoon"
    return None


def _anchor(at):
    return at.second <= MAX_ANCHOR_DELAY_SECONDS and at.microsecond == 0 and at.minute % 5 == 0


def _nominal(at):
    return at.replace(minute=at.minute // 5 * 5, second=0, microsecond=0)


def _measurement(window):
    if isinstance(window, dict):
        return window["amount"], window["seconds"]
    return window, WINDOW_SECONDS


def _window_start(at):
    return (_session(at) is not None and _anchor(at)
            and (at.hour, at.minute) not in ((11, 30), (15, 0)))


def _parse_quote(raw, now):
    if not isinstance(raw, Mapping):
        return None
    if not all(_number(raw.get(key), key != "turnover")
               for key in ("price", "prev_close", "turnover")):
        return None
    if raw.get("turnover_unit", "yuan") not in ("yuan", "CNY"):
        return None
    day, clock = raw.get("date"), raw.get("time")
    if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return None
    if not isinstance(clock, str) or not re.fullmatch(r"\d{2}:\d{2}:\d{2}", clock):
        return None
    try:
        at = datetime.fromisoformat(day + "T" + clock)
    except ValueError:
        return None
    if (at.date() != now.date() or _session(at) != _session(now)
            or not _session(at) or not 0 <= (now - at).total_seconds() <= MAX_QUOTE_AGE_SECONDS):
        return None
    return dict(at=at.isoformat(), **{key: raw[key] for key in ("price", "prev_close", "turnover")})


def _empty_etf():
    return {"last": None, "active": None, "windows": {}, "candidate": None, "quarantined": False}


def _empty_day():
    return {"etfs": {}, "benchmarks": {}, "sent": []}


def _require(condition):
    if not condition:
        raise ValueError("Invalid ETF monitor state; explicit repair required")


def _keys(value, names):
    _require(isinstance(value, dict) and set(value) == set(names.split()))


def _state_time(value, day=None):
    _require(isinstance(value, str))
    at = datetime.fromisoformat(value)
    _require(at.tzinfo is None and at.isoformat() == value)
    if day is not None:
        _require(at.strftime("%Y-%m-%d") == day and _session(at) is not None)
    return at


def _validate_state(state):
    _keys(state, "version last_observed_at days")
    _require(type(state["version"]) is int and state["version"] == 1)
    _require(isinstance(state["days"], dict) and len(state["days"]) <= MAX_STATE_DAYS)
    latest = _state_time(state["last_observed_at"]) if state["last_observed_at"] is not None else None
    _require(latest is not None or not state["days"])
    _require(latest is None or _session(latest) is not None)
    codes = {item["code"] for item in DEFAULT_ETFS}
    benchmarks = {item["benchmark"] for item in DEFAULT_ETFS}
    groups = {item["group"] for item in DEFAULT_ETFS}
    for day, data in state["days"].items():
        _state_time(day + "T10:00:00", day)
        _require(day <= latest.strftime("%Y-%m-%d"))
        _keys(data, "etfs benchmarks sent")
        _require(isinstance(data["sent"], list) and all(isinstance(group, str) for group in data["sent"]))
        _require(len(data["sent"]) == len(set(data["sent"])) and set(data["sent"]) <= groups)
        _require(isinstance(data["etfs"], dict) and set(data["etfs"]) <= codes)
        _require(isinstance(data["benchmarks"], dict) and set(data["benchmarks"]) <= benchmarks)
        for code, record in list(data["etfs"].items()) + list(data["benchmarks"].items()):
            is_etf = code in codes
            _keys(record, "last active windows candidate quarantined" if is_etf else "last quarantined")
            _require(type(record["quarantined"]) is bool)
            last = record["last"]
            last_at = None
            if last is not None:
                _keys(last, "at price prev_close turnover")
                last_at = _state_time(last["at"], day)
                _require(last_at <= latest)
                _require(all(_number(last[key], key != "turnover") for key in ("price", "prev_close", "turnover")))
            if not is_etf:
                continue
            _require(isinstance(record["windows"], dict) and len(record["windows"]) <= 48)
            for clock, window in record["windows"].items():
                nominal = _state_time(day + "T" + clock, day)
                _require(_window_start(nominal) and nominal == _nominal(nominal) and last_at is not None)
                if isinstance(window, dict):
                    _keys(window, "amount seconds start end")
                    start = _state_time(window["start"], day)
                    end = _state_time(window["end"], day)
                    _require(_anchor(start) and _anchor(end) and _session(start) == _session(end))
                    _require(_nominal(start) == nominal and _nominal(end) == nominal + timedelta(seconds=WINDOW_SECONDS))
                    _require(_number(window["seconds"]) and window["seconds"] == (end - start).total_seconds())
                    _require(MIN_MEASURED_WINDOW_SECONDS <= window["seconds"] <= MAX_MEASURED_WINDOW_SECONDS)
                    _require(end <= last_at and _number(window["amount"]))
                else:
                    _require(nominal + timedelta(seconds=WINDOW_SECONDS) <= last_at and _number(window))
            active = record["active"]
            if active is not None:
                _keys(active, "start turnover low")
                start = _state_time(active["start"], day)
                _require(_window_start(start) and last_at is not None)
                _require(start <= last_at < _nominal(start) + timedelta(seconds=WINDOW_SECONDS))
                _require(_number(active["turnover"]) and active["turnover"] <= last["turnover"])
                _require(_number(active["low"], True) and active["low"] <= last["price"])
            candidate = record["candidate"]
            if candidate is not None:
                _keys(candidate, "end amount baseline low price benchmark_floor benchmark_price last_confirm_at count")
                end = _state_time(candidate["end"], day)
                _require(last_at is not None and end <= last_at and _anchor(end))
                start_clock = (_nominal(end) - timedelta(seconds=WINDOW_SECONDS)).strftime("%H:%M:%S")
                _require(start_clock in record["windows"])
                window = record["windows"][start_clock]
                _require(_measurement(window)[0] == candidate["amount"])
                _require(window["end"] == candidate["end"] if isinstance(window, dict) else end == _nominal(end))
                _require(all(_number(candidate[key], True) for key in
                             ("amount", "baseline", "low", "price", "benchmark_floor", "benchmark_price")))
                _require(candidate["amount"] >= MIN_TURNOVER_YUAN)
                _require(candidate["amount"] >= MIN_SURGE_RATIO * candidate["baseline"])
                _require(candidate["low"] <= candidate["price"])
                _require(candidate["benchmark_floor"] <= candidate["benchmark_price"])
                confirmed = _state_time(candidate["last_confirm_at"], day)
                _require(end <= confirmed <= last_at)
                _require(type(candidate["count"]) is int and 0 <= candidate["count"] <= MIN_CONFIRMATIONS)
            if record["quarantined"]:
                _require(not record["windows"] and active is None and candidate is None)


class EtfSupportMonitor:
    """Persistent, single-owner monitor; all market input is supplied by callers."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._pending = {}
        self._state = {"version": 1, "last_observed_at": None, "days": {}}
        if self.path.exists():
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
                _validate_state(state)
            except (ValueError, TypeError, KeyError, OverflowError) as error:
                raise ValueError("Invalid ETF monitor state; explicit repair required") from error
            self._state = state

    def _save(self, state):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix="." + self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(state, output, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        self._state = state

    def _history(self, state, day, code, clock):
        windows = [entry["etfs"][code]["windows"][clock]
                for past, entry in state["days"].items() if past < day
                and code in entry["etfs"] and clock in entry["etfs"][code]["windows"]]
        return [amount / seconds for amount, seconds in map(_measurement, windows)]

    def _accept(self, record, quote):
        if record["quarantined"]:
            return "累计成交额回退或昨收变更，当日隔离"
        if quote is None:
            return "数据缺失或无效/过期"
        previous = record["last"]
        if previous is not None:
            if quote["at"] <= previous["at"]:
                return "重复或迟到行情"
            if quote["turnover"] < previous["turnover"] or quote["prev_close"] != previous["prev_close"]:
                record["quarantined"] = True
                if "windows" in record:
                    record.update(windows={}, active=None, candidate=None)
                return "累计成交额回退或昨收变更，当日隔离"
        return None

    def _advance(self, record, quote):
        at = datetime.fromisoformat(quote["at"])
        previous = record["last"]
        active = record["active"]
        completed = None
        if active is not None:
            start = datetime.fromisoformat(active["start"])
            nominal_end = _nominal(start) + timedelta(seconds=WINDOW_SECONDS)
            gap = (at - datetime.fromisoformat(previous["at"])).total_seconds()
            elapsed = (at - start).total_seconds()
            if (gap > MAX_SAMPLE_GAP_SECONDS or at > nominal_end + timedelta(seconds=MAX_ANCHOR_DELAY_SECONDS)
                    or _session(start) != _session(at)):
                active = None
            else:
                active["low"] = min(active["low"], quote["price"])
                if at >= nominal_end:
                    if _anchor(at) and MIN_MEASURED_WINDOW_SECONDS <= elapsed <= MAX_MEASURED_WINDOW_SECONDS:
                        clock = _nominal(start).strftime("%H:%M:%S")
                        amount = quote["turnover"] - active["turnover"]
                        record["windows"][clock] = dict(amount=amount, seconds=elapsed, start=active["start"], end=quote["at"])
                        completed = (clock, amount, active["low"], elapsed)
                    active = None
        if (active is None and _window_start(at)
                and (previous is None or _nominal(datetime.fromisoformat(previous["at"])) < _nominal(at))):
            active = {"start": quote["at"], "turnover": quote["turnover"], "low": quote["price"]}
        record["active"] = active
        record["last"] = quote
        return completed

    def _support(self, record, quote, benchmark):
        candidate = record["candidate"]
        if candidate is None:
            return False
        at = datetime.fromisoformat(quote["at"])
        end = datetime.fromisoformat(candidate["end"])
        previous_at = datetime.fromisoformat(candidate["last_confirm_at"])
        if (at - end).total_seconds() > WINDOW_SECONDS:
            record["candidate"] = None
            return False
        if benchmark is None:
            record["candidate"] = None
            return False
        benchmark_at = datetime.fromisoformat(benchmark["at"])
        if (benchmark_at <= end or at <= end):
            return False
        if (abs((at - benchmark_at).total_seconds()) > MAX_PAIR_SKEW_SECONDS
                or quote["price"] < candidate["low"]
                or benchmark["price"] < candidate["benchmark_floor"]
                or benchmark["price"] > benchmark["prev_close"] * (1 - MIN_BENCHMARK_DROP)
                or (at - previous_at).total_seconds() > MAX_SAMPLE_GAP_SECONDS):
            record["candidate"] = None
            return False
        if (at - previous_at).total_seconds() < MIN_CONFIRMATION_SPACING_SECONDS:
            return False
        if quote["price"] < candidate["price"] or benchmark["price"] < candidate["benchmark_price"]:
            candidate["count"] = 0
        else:
            candidate["count"] = min(MIN_CONFIRMATIONS, candidate["count"] + 1)
        candidate.update(price=quote["price"], benchmark_price=benchmark["price"], last_confirm_at=quote["at"])
        return (candidate["count"] >= MIN_CONFIRMATIONS
                and quote["price"] >= candidate["low"] * (1 + MIN_ETF_RECOVERY)
                and benchmark["price"] >= candidate["benchmark_floor"] * (1 + MIN_BENCHMARK_RECOVERY))

    def observe(self, quotes: Mapping, benchmarks: Mapping, now: datetime) -> dict:
        """Consume strictly forward fresh snapshots; persist only this path."""
        if not isinstance(now, datetime):
            raise ValueError("now must be a datetime")
        if now.tzinfo is not None:
            now = now.astimezone(SHANGHAI).replace(tzinfo=None)
        day = now.strftime("%Y-%m-%d")
        snapshot = {"date": day, "generated_at": now.isoformat(), "status": "warmup", "lines": [], "alerts": []}
        self._pending = {}
        if not _session(now):
            snapshot.update(status="closed", lines=["ETF观察：非交易时段。" + DISCLAIMER])
            return snapshot
        latest = self._state["last_observed_at"]
        if latest is not None and now <= datetime.fromisoformat(latest):
            snapshot.update(status="stale", lines=["ETF观察：重复或迟到快照已拒绝。" + DISCLAIMER])
            return snapshot
        if not isinstance(quotes, Mapping) or not isinstance(benchmarks, Mapping):
            snapshot.update(status="invalid", lines=["ETF观察：行情映射无效。" + DISCLAIMER])
            return snapshot
        state = copy.deepcopy(self._state)
        today = state["days"].setdefault(day, _empty_day())
        for expired in sorted(state["days"])[:-MAX_STATE_DAYS]:
            del state["days"][expired]
        state["last_observed_at"] = now.isoformat()
        fresh_benchmarks = {}
        for code in sorted({item["benchmark"] for item in DEFAULT_ETFS}):
            quote = _parse_quote(benchmarks.get(code), now)
            record = today["benchmarks"].setdefault(code, {"last": None, "quarantined": False})
            if self._accept(record, quote) is None:
                record["last"] = quote
                fresh_benchmarks[code] = quote
        valid_count = 0
        trained_count = 0
        supported = {}
        for item in DEFAULT_ETFS:
            code = item["code"]
            prefix = item["name"] + " " + code + "："
            quote = _parse_quote(quotes.get(code), now)
            record = today["etfs"].setdefault(code, _empty_etf())
            error = self._accept(record, quote)
            if error:
                if error != "重复或迟到行情":
                    record.update(active=None, candidate=None)
                snapshot["lines"].append(prefix + error)
                continue
            valid_count += 1
            completed = self._advance(record, quote)
            benchmark = fresh_benchmarks.get(item["benchmark"])
            if completed is not None:
                clock, amount, low, seconds = completed
                history = self._history(state, day, code, clock)
                baseline = median(history) * seconds if len(history) >= MIN_HISTORY_DAYS else 0
                paired = (benchmark is not None and
                          abs((datetime.fromisoformat(quote["at"]) - datetime.fromisoformat(benchmark["at"])).total_seconds()) <= MAX_PAIR_SKEW_SECONDS)
                if (baseline > 0 and amount >= MIN_TURNOVER_YUAN and amount >= MIN_SURGE_RATIO * baseline
                        and paired and benchmark["price"] <= benchmark["prev_close"] * (1 - MIN_BENCHMARK_DROP)):
                    record["candidate"] = dict(
                        end=quote["at"], amount=amount, baseline=baseline, low=low,
                        price=quote["price"], benchmark_floor=benchmark["price"],
                        benchmark_price=benchmark["price"], last_confirm_at=quote["at"], count=0,
                    )
            is_support = self._support(record, quote, benchmark)
            if is_support:
                supported.setdefault(item["group"], []).append(item)
            if not record["windows"]:
                snapshot["lines"].append(prefix + "数据不足：等待名义5分钟实测窗口（边界后≤45秒、实测270–330秒，无采样缺口）")
                continue
            clock = max(record["windows"])
            window = record["windows"][clock]
            amount, seconds = _measurement(window)
            history = self._history(state, day, code, clock)
            end_clock = (datetime.fromisoformat(day + "T" + clock) + timedelta(minutes=5)).strftime("%H:%M")
            actual_start = window["start"][11:] if isinstance(window, dict) else clock
            actual_end = window["end"][11:] if isinstance(window, dict) else end_clock + ":00"
            detail = (f"名义{clock[:5]}–{end_clock} 实测{actual_start}–{actual_end}（{seconds:g}秒）"
                      f"实际成交额{amount / 100_000_000:.2f}亿；")
            if len(history) < MIN_HISTORY_DAYS or median(history) <= 0:
                detail += f"数据不足：同时间段有效历史{len(history)}/{MIN_HISTORY_DAYS}日，暖机中"
            else:
                trained_count += 1
                ratio = (amount / seconds) / median(history)
                detail += f"实测成交速率为同时间段历史中位数{ratio:.2f}倍；"
                if is_support:
                    detail += "异常放量后多样本止跌回升，疑似承接观察"
                elif amount < MIN_TURNOVER_YUAN or ratio < MIN_SURGE_RATIO:
                    detail += "低于异常放量门槛"
                else:
                    detail += "放量不等于承接：指数/止跌回升确认不足"
            snapshot["lines"].append(prefix + detail)
        snapshot["lines"].append(DISCLAIMER)
        snapshot["status"] = "observing" if trained_count else "warmup"
        if not valid_count:
            snapshot["status"] = "invalid"
        if supported:
            snapshot["status"] = "support"
        for group, items in supported.items():
            if group in today["sent"]:
                continue
            codes = [item["code"] for item in items]
            snapshot["alerts"].append({
                "id": f"etf-support:{day}:{group}", "date": day,
                "generated_at": snapshot["generated_at"], "group": group,
                "benchmark": items[0]["benchmark"], "codes": codes,
                "title": f"{group} ETF疑似承接观察",
                "message": f"{group}同指数组（{len(codes)}只ETF，不构成独立市场确认）："
                           + "、".join(codes) + "名义5分钟窗口实测成交速率异常放量后，指数下跌背景下多样本止跌回升。" + DISCLAIMER,
            })
        self._save(state)
        self._pending = {alert["id"]: copy.deepcopy(alert) for alert in snapshot["alerts"]}
        return snapshot

    def acknowledge(self, alert):
        """Persist delivery acknowledgement, never mark an attempted send sent."""
        if not isinstance(alert, dict) or not isinstance(alert.get("id"), str):
            raise ValueError("Unknown or stale ETF alert acknowledgement")
        if self._pending.get(alert["id"]) != alert:
            raise ValueError("Unknown or stale ETF alert acknowledgement")
        state = copy.deepcopy(self._state)
        sent = state["days"][alert["date"]]["sent"]
        if alert["group"] not in sent:
            sent.append(alert["group"])
            self._save(state)
        del self._pending[alert["id"]]
