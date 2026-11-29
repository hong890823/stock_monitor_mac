"""按完整交易日日线复核选股候选，复用现有入场结构规则。"""

from __future__ import annotations

from copy import deepcopy
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from capital_flow import CapitalFlowSnapshot
from capital_flow_policy import assess_window
from continuation_hold_policy import (
    ContinuationHoldInput,
    assess_continuation_hold,
    continuation_hold_to_dict,
    format_continuation_hold_info,
)
from candidate_ranking_policy import CandidateRankingPolicy
from candidate_risk_evidence import (
    BREAKOUT_FAILED,
    DATA_INCOMPLETE,
    DISTRIBUTION,
    ENV_BLOCKED,
    FLOW_OUT,
    HIGH_BIAS,
    MA20_BREAK,
    MA20_NOT_RECLAIMED,
    MAJOR_TREND_DOWN,
    MARKET_BELOW_MA20,
    MARKET_BLOCKED,
    MONTHLY_WEAK,
    OVERHEATED,
    SECTOR_WEAK,
    SHORT_TREND_WEAK,
    SUPPORT_BREAK,
    WEEKLY_WEAK,
    blocking_facts,
    evidence_lines,
    fact,
    facts_level,
    MARKET_GATE_KINDS,
    hard_blocking_facts,
    is_deferral,
    is_market_gate,
    legacy_facts,
    merge_facts,
    promotion_blockers,
    soft_blocking_facts,
    summarize,
)
from candidate_state_policy import (
    CandidateReviewInput,
    CandidateState,
    CandidateStrategy,
    advance_candidate,
    required_confirmation_rounds,
    route_source,
)
import json
import math
import os
from pathlib import Path
import re
import tempfile

from entry_structure import Ma20Slope, VolumeState, compute_entry_input, evaluate
from high_position_policy import HighPositionInput, assess_high_position, high_position_to_dict
from promotion_environment_policy import PromotionEnvironmentInput, evaluate_environment
from observation_ui import (
    _candidate_sort_key,
    build_observation_view,
    decorate_stock,
    is_near_entry_ready,
)
from strong_continuation_policy import (
    StrongContinuationInput,
    assess_strong_continuation,
    breakout_reference_from_closes,
    strong_continuation_to_dict,
)
from trend_assessment import (
    assess_trend,
    build_trade_permissions,
    trend_assessment_to_dict,
)
from technical_assessment import TechnicalAssessmentPolicy
from selection_entry_policy import entry_timing_blocker, ma5_bias_pct
from acceleration_policy import assess_from_bars, entry_blocker as acceleration_entry_blocker
from multi_timeframe_trend import evaluate as evaluate_multi_timeframe

import pandas as pd


def completed_bars(rows, at):
    bars = {}
    for row in rows or []:
        date = str(row.get("date", ""))[:10]
        day = datetime.strptime(date, "%Y-%m-%d")
        if day.weekday() >= 5 or date > at.strftime("%Y-%m-%d"):
            continue
        if date == at.strftime("%Y-%m-%d") and at.hour < 15:
            continue
        bar = {field: float(row[field]) for field in ("open", "high", "low", "close", "volume")}
        if not all(math.isfinite(value) and value > 0 for value in bar.values()):
            raise ValueError("日线包含无效价格或成交量")
        if not bar["low"] <= min(bar["open"], bar["close"]) <= max(bar["open"], bar["close"]) <= bar["high"]:
            raise ValueError("日线高低价不一致")
        bars[date] = dict(bar, date=date)
    return [bars[date] for date in sorted(bars)]


class ObservationPool:
    MIN_OBSERVATION_DAYS = 2
    MAX_OBSERVATION_DAYS = 10
    REENTRY_COOLDOWN_DAYS = 5
    STATE_VERSION = 4
    ACTIVE_STATUSES = {"observing", "ready"}
    STRATEGY_DESTINATIONS = {
        CandidateStrategy.PRE_BREAKOUT.value: "PRE_BREAKOUT / 启动前潜力",
        CandidateStrategy.LEADER.value: "LEADER / 强势龙头",
        CandidateStrategy.LIMIT_UP_CONTINUATION.value: "LIMIT_UP_CONTINUATION / 涨停持续观察",
    }
    SOURCE_LABELS = {
        "strict": "严格", "relaxed": "宽松", "five_confirmed": "513确认",
        "five_waiting": "513观察", "strong": "强势延续", "limit": "涨停池",
    }
    def __init__(self, state_path=None):
        self.state_path = Path(state_path) if state_path else None
        self.records = {}
        self.load_error = None
        self._first_board_receipts_dirty = False
        self.config = {"promotion_environment_gate_enabled": True,
                       "candidate_alerts_enabled": True, "candidate_alerts_per_minute": 3}
        if self.state_path and self.state_path.exists():
            try:
                payload = json.loads(self.state_path.read_text(encoding="utf-8"))
                if payload.get("version") not in {2, 3, self.STATE_VERSION}:
                    raise ValueError("观察池文件版本无效")
                if not isinstance(payload.get("records"), dict):
                    raise ValueError("观察池文件版本或结构无效")
                config = payload.get("config") or {}
                if isinstance(config.get('candidate_alerts_enabled'), bool):
                    self.config['candidate_alerts_enabled'] = config['candidate_alerts_enabled']
                budget = config.get('candidate_alerts_per_minute')
                if type(budget) is int and 0 <= budget <= 100:
                    self.config['candidate_alerts_per_minute'] = budget
                if isinstance(config.get("promotion_environment_gate_enabled"), bool):
                    self.config["promotion_environment_gate_enabled"] = (
                        config["promotion_environment_gate_enabled"]
                    )
                legacy_payload = payload.get("version") in {2, 3}
                migration_changed = False
                for code, record in payload["records"].items():
                    if not isinstance(record, dict) or record.get("code") != code:
                        raise ValueError("观察记录结构无效")
                    normalized = self._normalize_record(
                        record,
                        recover_highest_state=(
                            legacy_payload
                            or record.get("highest_state") not in {
                                item.value for item in CandidateState
                            }
                        ),
                    )
                    self.records[code] = normalized
                    migration_changed = migration_changed or normalized != record
                if migration_changed:
                    self._save(self.records)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
                self.load_error = f"观察池读取失败：{error}"

    @staticmethod
    def _parse_confirmation_timestamp(value):
        if isinstance(value, datetime):
            return value
        if not value:
            return None
        text = str(value)
        if "T" not in text and " " not in text:
            return None
        try:
            return datetime.fromisoformat(text)
        except (TypeError, ValueError):
            return None

    @classmethod
    def _recover_highest_buy_confirmation(cls, record):
        """从明确的旧确认记录恢复买点里程碑，绝不将普通 ready 猜作已确认。"""
        confirmed = False
        timestamps = []

        def inspect(source):
            nonlocal confirmed
            if not isinstance(source, dict):
                return
            source_decision = str(source.get("decision") or source.get("reason") or "")
            source_confirms_buy = (
                source.get("state") == CandidateState.BUY_CANDIDATE.value
                or (
                    source.get("status") == "ready"
                    and "买点已确认" in source_decision
                )
            )
            entry_timestamp = cls._parse_confirmation_timestamp(
                source.get("entry_confirmed_at")
            )
            if entry_timestamp is not None:
                timestamps.append(entry_timestamp)
                confirmed = True
            if source_confirms_buy:
                confirmed = True
                if entry_timestamp is None:
                    source_timestamp = None
                    for key in ("highest_state_at", "last_confirmation_at"):
                        source_timestamp = cls._parse_confirmation_timestamp(source.get(key))
                        if source_timestamp is not None:
                            timestamps.append(source_timestamp)
                            break
                    if source_timestamp is None:
                        try:
                            timestamps.append(datetime.strptime(
                                str(source.get("last_reviewed_date") or "")[:10], "%Y-%m-%d"
                            ).replace(hour=15))
                        except ValueError:
                            pass
            for snapshot in source.get("history") or []:
                if not isinstance(snapshot, dict):
                    continue
                decision = str(snapshot.get("decision") or snapshot.get("reason") or "")
                snapshot_confirms_buy = (
                    snapshot.get("state") == CandidateState.BUY_CANDIDATE.value
                    or (
                        snapshot.get("status") == "ready"
                        and "买点已确认" in decision
                    )
                )
                if not snapshot_confirms_buy:
                    continue
                confirmed = True
                for key in ("highest_state_at", "entry_confirmed_at", "at"):
                    timestamp = cls._parse_confirmation_timestamp(snapshot.get(key))
                    if timestamp is not None:
                        timestamps.append(timestamp)
                        break
                else:
                    try:
                        timestamps.append(datetime.strptime(
                            str(snapshot.get("date") or "")[:10], "%Y-%m-%d"
                        ).replace(hour=15))
                    except ValueError:
                        pass

        inspect(record)
        for previous in record.get("previous_rounds") or []:
            inspect(previous)
        return confirmed, min(timestamps) if timestamps else None

    @classmethod
    def _normalize_record(cls, record, *, recover_highest_state=False):
        normalized = deepcopy(record)
        # 旧缓存可能把字段写成 null；只有真正的列表才算已经写入结构化证据。
        # 否则 risk_facts=None 会被误当作“已评估且无风险”，导致风险列表失去原因。
        has_structured_risk = isinstance(normalized.get("risk_facts"), list)
        if normalized.get("status") not in cls.ACTIVE_STATUSES | {"expired", "eliminated"}:
            raise ValueError("观察记录状态无效")
        datetime.strptime(normalized["first_observed_date"], "%Y-%m-%d")
        if not isinstance(normalized.get("history"), list) or not isinstance(normalized.get("sources"), list):
            raise ValueError("观察记录历史无效")

        sources = normalized.get("sources") or []
        strategy = normalized.get("strategy")
        if strategy not in cls.STRATEGY_DESTINATIONS:
            strategy = route_source(
                ",".join(str(source) for source in sources),
                strong_candidate="strong" in sources,
                limit_candidate="limit" in sources,
            ).value
        old_status = normalized.get("status")
        state = normalized.get("state")
        if state not in {item.value for item in CandidateState}:
            state = {
                "ready": CandidateState.NEAR_ENTRY.value,
                "expired": CandidateState.ELIMINATED.value,
                "eliminated": CandidateState.ELIMINATED.value,
            }.get(old_status, CandidateState.OBSERVING.value)

        raw_highest_state = normalized.get("highest_state")
        has_valid_highest_state = raw_highest_state in {
            item.value for item in CandidateState
        }
        defaults = {
            "strategy": strategy,
            "state": state,
            "entry_destination": cls.STRATEGY_DESTINATIONS[strategy],
            "confirmation_rounds": 0,
            "last_confirmation_at": None,
            "confirmation_started_at": None,
            "limit_streak": None,
            "open_count": None,
            "seal_quality_score": None,
            "seal_quality_coverage_pct": None,
            "data_coverage": None,
            "chip_metrics": None,
            "chip_line": None,
            "related_sectors": [],
            "flow_window": [],
            "risk_evidence": [],
            "risk_facts": [],
            "risk_level": "none",
            "promotion_blockers": [],
            "risk_summary": "",
            "breakout_risk": None,
            "last_limit_seal_event": None,
            "eliminated_reason": None,
            "exit_date": None,
            "reentry_cooldown_until": None,
            "observation_dates": [],
            "gated_dates": [],
            "weak_dates": [],
            "continuous_observation": False,
            "limit_up_blocked": False,
            "environment_evidence": [],
            "environment_gate_reason": None,
            "_environment_blocked": False,
            "_flow_blocks_promotion": False,
            "flow_window_assessment": None,
            "technical_assessment": None,
            "technical_trend_snapshot": None,
            "mainline_evidence": None,
            "candidate_role_evidence": None,
            "candidate_score_breakdown": None,
            "candidate_composite_score": None,
            # 历史确认里程碑必须独立于当前 state；旧缓存仅从明确确认记录恢复。
            "highest_state": state,
            "highest_state_date": None,
            "highest_state_at": None,
            # 展示排序的个股真值。缺失保持 None/NONE，绝不伪造默认质量或风险。
            "structure_quality": "NONE",
            "relative_strength_pct": None,
            "market_risk": None,
            "limit_up_shrink_acceleration": False,
        }
        for key, value in defaults.items():
            normalized.setdefault(key, value)
        if not has_structured_risk:
            # 旧缓存没有结构化证据：只把已有判断迁移成事实，不凭空补风险。
            normalized["risk_facts"] = legacy_facts(normalized)
            normalized["risk_level"] = facts_level(normalized["risk_facts"])
            normalized["promotion_blockers"] = promotion_blockers(
                normalized["risk_facts"]
            )
            normalized["risk_summary"] = summarize(
                normalized["risk_facts"], limit=2
            )
            if normalized["risk_facts"]:
                existing = list(normalized.get("risk_evidence") or [])
                for line in evidence_lines(normalized["risk_facts"], limit=4):
                    if line not in existing:
                        existing.append(line)
                normalized["risk_evidence"] = existing
        else:
            normalized["risk_level"] = facts_level(normalized["risk_facts"])
            normalized["promotion_blockers"] = promotion_blockers(
                normalized["risk_facts"]
            )
            normalized["risk_summary"] = summarize(
                normalized["risk_facts"], limit=2
            )
        if recover_highest_state:
            confirmed, confirmed_at = cls._recover_highest_buy_confirmation(record)
            if confirmed:
                normalized["highest_state"] = CandidateState.BUY_CANDIDATE.value
                normalized["highest_state_date"] = (
                    confirmed_at.date().isoformat() if confirmed_at is not None else None
                )
                normalized["highest_state_at"] = (
                    confirmed_at.isoformat() if confirmed_at is not None else None
                )
            elif not has_valid_highest_state:
                normalized["highest_state"] = normalized["state"]
                normalized["highest_state_date"] = None
                normalized["highest_state_at"] = None
        elif not has_valid_highest_state:
            normalized["highest_state"] = normalized["state"]
            normalized["highest_state_date"] = None
            normalized["highest_state_at"] = None
        if normalized.get("structure_quality") not in CandidateRankingPolicy.STRUCTURE_RANKS:
            normalized["structure_quality"] = "NONE"
        if normalized.get("market_risk") not in {None, *CandidateRankingPolicy.MARKET_RISK_RANKS}:
            normalized["market_risk"] = None
        normalized["status"] = {
            CandidateState.OBSERVING.value: "observing",
            CandidateState.NEAR_ENTRY.value: "ready",
            CandidateState.BUY_CANDIDATE.value: "ready",
            CandidateState.ELIMINATED.value: "eliminated",
        }[normalized["state"]]
        return normalized

    def _save(self, records):
        if self.state_path is None:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.state_path.parent,
                                             prefix=".observation.", suffix=".tmp", delete=False) as handle:
                temp_path = handle.name
                json.dump(
                    {
                        "version": self.STATE_VERSION,
                        "config": self.config,
                        "records": records,
                    },
                    handle,
                    ensure_ascii=False,
                    allow_nan=False,
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.state_path)
        finally:
            if temp_path and os.path.exists(temp_path):
                os.unlink(temp_path)

    @staticmethod
    def _new_record(hit, date):
        strategy = route_source(
            hit.get("source", "relaxed"),
            strong_candidate=hit.get("strong_candidate", False),
            limit_candidate=hit.get("limit_candidate", False),
        ).value
        return {
            "code": hit["code"], "name": hit.get("name") or hit["code"],
            "sources": [], "first_observed_date": date, "last_seen_date": date,
            "last_reviewed_date": None, "observation_days": 0, "status": "observing",
            "reason": "新入池，等待完整日线复核", "data_status": "待复核",
            "price": None, "score": 0, "stop_price": None, "history": [],
            "strategy": strategy,
            "state": CandidateState.OBSERVING.value,
            "entry_destination": ObservationPool.STRATEGY_DESTINATIONS[strategy],
            "confirmation_rounds": 0, "last_confirmation_at": None,
            "confirmation_started_at": None, "limit_streak": hit.get("limit_streak"),
            "open_count": hit.get("open_count"),
            "seal_quality_score": hit.get("seal_quality_score"),
            "seal_quality_coverage_pct": hit.get("seal_quality_coverage_pct"),
            "data_coverage": hit.get("data_coverage"),
            "chip_metrics": hit.get("chip_metrics"),
            "chip_line": hit.get("chip_line"),
            "related_sectors": list(hit.get("related_sectors") or []),
            "flow_window": list(hit.get("flow_window") or []),
            "risk_evidence": list(hit.get("risk_evidence") or []),
            "risk_facts": [],
            "risk_level": "none",
            "promotion_blockers": [],
            "risk_summary": "",
            "breakout_risk": hit.get("breakout_risk"),
            "last_limit_seal_event": hit.get("last_limit_seal_event"),
            "eliminated_reason": None, "exit_date": None,
            "reentry_cooldown_until": None,
            "observation_dates": [], "gated_dates": [], "weak_dates": [],
            "continuous_observation": bool(hit.get("continuous_observation", False)),
            "limit_up_blocked": bool(hit.get("limit_up_blocked", False)),
            "limit_up_shrink_acceleration": bool(hit.get("limit_up_shrink_acceleration", False)),
            "environment_evidence": [], "environment_gate_reason": None,
            "_environment_blocked": False,
            "_flow_blocks_promotion": False,
            "flow_window_assessment": None,
            "highest_state": CandidateState.OBSERVING.value,
            "highest_state_date": None,
            "highest_state_at": None,
            "structure_quality": "NONE",
            "relative_strength_pct": None,
            "market_risk": None,
        }

    @staticmethod
    def _relative_strength_pct(bars, benchmark):
        """计算与大盘同日期窗口的超额收益，缺数据返回 None。"""
        market_by_date = {
            str(bar.get("date") or "")[:10]: bar
            for bar in (benchmark or [])
            if isinstance(bar, dict)
        }
        paired = [
            (bar, market_by_date.get(bar["date"]))
            for bar in (bars or [])[-6:]
            if market_by_date.get(bar.get("date")) is not None
        ]
        if len(paired) < 2:
            return None
        first_stock, first_market = paired[0]
        last_stock, last_market = paired[-1]
        try:
            stock_return = last_stock["close"] / first_stock["close"] - 1.0
            market_return = last_market["close"] / first_market["close"] - 1.0
        except (KeyError, TypeError, ZeroDivisionError):
            return None
        value = (stock_return - market_return) * 100
        return value if math.isfinite(value) else None

    @staticmethod
    def _structure_quality(entry, high_result, *, post_limit_daily_base=False):
        state = getattr(entry.state, "name", str(entry.state))
        high_state = getattr(high_result.state, "name", str(high_result.state))
        if high_state == "SECOND_WAVE_CONFIRMED":
            return "SECOND_WAVE_CONFIRMED"
        if post_limit_daily_base:
            return "POST_LIMIT_DAILY_BASE"
        if state == "PULLBACK_M20" and entry.can_buy:
            return "M20_PULLBACK_CONFIRMED"
        if state == "BREAKOUT" and entry.can_buy:
            return "BREAKOUT_CONFIRMED"
        if state != "NO_STRUCTURE":
            return "SETUP_WATCH"
        return "NONE"

    @staticmethod
    def _assess(
        bars,
        benchmark,
        strong_candidate=False,
        *,
        leader_candidate=False,
        technical_assessment=None,
        technical_trend_snapshot=None,
        mainline_evidence=None,
        candidate_role_evidence=None,
    ):
        snapshot_provided = technical_trend_snapshot is not None
        date = bars[-1]["date"]
        market = [bar for bar in benchmark if bar["date"] <= date]
        benchmark_ok = None
        if len(market) >= 20 and market[-1]["date"] == date:
            benchmark_ok = market[-1]["close"] >= sum(bar["close"] for bar in market[-20:]) / 20
        entry_input = compute_entry_input(
            [bar["close"] for bar in bars], [bar["high"] for bar in bars],
            [bar["low"] for bar in bars], [bar["volume"] for bar in bars],
            benchmark_ok=benchmark_ok,
        )
        if entry_input is None:
            raise ValueError("日线不足25根")
        entry = evaluate(entry_input)
        trend_result = assess_trend(
            pd.DataFrame(bars),
            price=bars[-1]["close"],
            benchmark_ok=benchmark_ok,
        )
        sample = bars[-60:]
        low60 = min(bar["low"] for bar in sample)
        high60 = max(bar["high"] for bar in sample)
        if high60 > low60:
            location_ratio = (bars[-1]["close"] - low60) / (high60 - low60)
            price_location = (
                "HIGH" if location_ratio >= 0.85
                else "LOW" if location_ratio <= 0.15
                else "MID"
            )
            range_width_pct = (high60 - low60) / low60 * 100
        else:
            price_location = "MID"
            range_width_pct = 0.0
        # 量比统一口径：当日量 ÷ 前20日均量（不含当日），与 entry_structure 一致；
        # 含当日的分母会在放量日稀释量比
        prior_volume_bars = bars[-21:-1]
        average_volume20 = (
            sum(bar["volume"] for bar in prior_volume_bars) / len(prior_volume_bars)
            if prior_volume_bars else None
        )
        volume_ratio = (
            bars[-1]["volume"] / average_volume20 if average_volume20 else None
        )
        true_ranges = [
            max(
                bar["high"] - bar["low"],
                abs(bar["high"] - bars[index - 1]["close"]),
                abs(bar["low"] - bars[index - 1]["close"]),
            )
            for index, bar in enumerate(bars[-14:], start=max(1, len(bars) - 14))
        ]
        # 支撑剔除当前 K 线：把 bars[-1] 的 low 放进 min() 会让
        # `low >= support` 恒真，派发/跌破支撑等 high 级风险永远不可达。
        prior_support = min(bar["low"] for bar in bars[-20:-1])
        support_holds = bars[-1]["low"] >= prior_support
        recent_lows = [bar["low"] for bar in bars[-3:]]
        previous_lows = [bar["low"] for bar in bars[-6:-3]]
        lower_pivots_rising = (
            min(recent_lows) >= min(previous_lows) if previous_lows else None
        )
        high_result = assess_high_position(HighPositionInput(
            price=bars[-1]["close"],
            price_location=price_location,
            range_width_pct=range_width_pct,
            atr=sum(true_ranges) / len(true_ranges) if true_ranges else None,
            volume_ratio=volume_ratio,
            close=bars[-1]["close"],
            open=bars[-1]["open"],
            bar_position=(
                (bars[-1]["close"] - bars[-1]["low"])
                / (bars[-1]["high"] - bars[-1]["low"])
                if bars[-1]["high"] > bars[-1]["low"] else None
            ),
            lower_pivots_rising=lower_pivots_rising,
            support_holds=support_holds,
            support=prior_support,
            resistance=max(bar["high"] for bar in bars[-20:]),
            short_trend=trend_result.short_trend.value,
            market_ok=benchmark_ok,
            sector_ok=None,
            timeframe=None,
        ))
        permissions = build_trade_permissions(
            trend_result,
            entry.can_buy,
            high_result.state,
            benchmark_ok,
            None,
            None,
            "buy",
            0.0,
            0.0,
        )
        ma5 = sum(bar["close"] for bar in bars[-5:]) / 5
        ma10 = sum(bar["close"] for bar in bars[-10:]) / 10
        ma20 = sum(bar["close"] for bar in bars[-20:]) / 20
        ma20_prev = sum(bar["close"] for bar in bars[-21:-1]) / 20
        bias_pct = (bars[-1]["close"] - ma20) / ma20 * 100 if ma20 else 0.0
        breakout_reference = breakout_reference_from_closes(
            [bar["close"] for bar in bars]
        )
        strong_result = assess_strong_continuation(StrongContinuationInput(
            price=bars[-1]["close"],
            ma5=ma5,
            ma10=ma10,
            ma20=ma20,
            ma20_prev=ma20_prev,
            price_location=price_location,
            bias_pct=bias_pct,
            breakout_reference=breakout_reference,
            volume_ratio=volume_ratio,
            lower_pivots_rising=lower_pivots_rising,
            support_holds=support_holds,
            market_ok=benchmark_ok,
            sector_ok=None,
        ))
        strong_info = strong_continuation_to_dict(strong_result)
        # 突破/延伸判定只对强势来源生效；普通候选除非近5日真的站上过突破参考位，
        # 否则“价格低于80日最高点”只是正常区间，不应被写成突破失败。
        recent_closes = [bar["close"] for bar in bars[-6:-1]]
        attempted_breakout = bool(
            breakout_reference is not None
            and any(close >= breakout_reference for close in recent_closes)
        )
        strong_applicable = bool(strong_candidate) or attempted_breakout
        if not strong_applicable:
            strong_info = dict(
                strong_info,
                state="NOT_STRONG",
                reasons=("非强势来源，未启用突破/延伸判定",),
                blockers=(),
                risk_warning=False,
                risk_confirmed=False,
                eligible_candidate=False,
            )
        hold_result = assess_continuation_hold(ContinuationHoldInput(
            strong_state=strong_info["state"],
            high_state=high_result.state.name,
            risk_line=strong_info.get("risk_line"),
            risk_price=strong_result.risk_price,
            bias_pct=bias_pct,
            volume_ratio=volume_ratio,
            first_wave=strong_result.state.name in {
                "STRONG_CONTINUATION", "EXTENDED_CONTINUATION",
            },
            timeframe_ok=None,
        ))
        hold_info = continuation_hold_to_dict(hold_result)
        # 文档口径：日线候选 = entry.can_buy + 大盘过滤；强势延续要求只对
        # strong 来源生效（其入池依据就是强势结构），普通候选不得隐含加门槛，
        # 否则严格/宽松/513 命中的股票永远停在观察状态
        confirmed_pullback = entry.can_buy and entry.state.name == 'PULLBACK_M20'
        timing_blocker = entry_timing_blocker(
            bars[-1]['close'], ma5, strong_state=strong_info['state'],
            confirmed_pullback=confirmed_pullback,
        ) if strong_candidate or leader_candidate else None
        acceleration = assess_from_bars(
            bars, price=bars[-1]["close"], volume_ratio=volume_ratio,
        )
        acceleration_blocker = acceleration_entry_blocker(
            acceleration, leader=leader_candidate, confirmed_pullback=confirmed_pullback,
        )
        strong_ok = ((not strong_candidate) or strong_result.eligible_candidate
                     or (strong_info['state'] == 'EXTENDED_CONTINUATION' and confirmed_pullback))
        entry_can_buy = (
            strong_ok
            and entry.can_buy
            and not timing_blocker
            and not acceleration_blocker
            and high_result.state.value not in {"高位派发风险", "二波候选"}
        )
        can_enter = entry_can_buy
        trend_info = trend_assessment_to_dict(trend_result)
        multi_trend = None
        try:
            multi_trend = evaluate_multi_timeframe(pd.DataFrame(bars), date)
        except (TypeError, ValueError, KeyError):
            multi_trend = None
        technical_input = {
            "price": bars[-1]["close"],
            "price_change": (
                (bars[-1]["close"] / bars[-2]["close"] - 1) * 100
                if len(bars) >= 2 and bars[-2]["close"] else 0
            ),
            "ma5": ma5,
            "ma10": ma10,
            "ma20": ma20,
            "ma60": sum(bar["close"] for bar in bars[-60:]) / min(60, len(bars)),
            "support": min(bar["low"] for bar in bars[-20:-1]),
            "resistance": max(bar["high"] for bar in bars[-20:]),
            "rsi": None,
            "macd": {},
            "kdj": {},
            "volume_ratio": volume_ratio,
            "volume_price_signal": "",
            "price_position": {"location_key": price_location},
            "volatility": {"atr": sum(true_ranges) / len(true_ranges) if true_ranges else None},
            # TechnicalAssessmentPolicy 读顶层 high_position 与入场结构状态；
            # 此前缺 high_position 导致高位派发封顶 55 分失效、结构分缺失
            "high_position": high_position_to_dict(high_result),
            "entry_structure": {
                "trend_assessment": trend_info,
                "trend_weak": entry.trend_weak,
                "state": entry.state.name,
                "blockers": list(entry.blockers or ()),
                "volume_state": entry.volume_state.value
                if hasattr(entry.volume_state, "value") else str(entry.volume_state),
            },
        }
        if technical_assessment is None:
            try:
                technical_assessment = asdict(TechnicalAssessmentPolicy.evaluate(
                    technical_input,
                    (
                        ObservationPool._trend_value(technical_trend_snapshot, "weekly_trend")
                        if snapshot_provided
                        else multi_trend.week_trend
                    ) if multi_trend is not None or snapshot_provided else None,
                    (
                        ObservationPool._trend_value(technical_trend_snapshot, "monthly_trend")
                        if snapshot_provided
                        else multi_trend.month_trend
                    ) if multi_trend is not None or snapshot_provided else None,
                ))
            except (TypeError, ValueError, KeyError):
                technical_assessment = None
        if technical_trend_snapshot is None and technical_assessment is not None:
            technical_trend_snapshot = {
                "code": "", "name": "", "as_of": date,
                "technical_score": technical_assessment.get("technical_score", 0),
                "trend_points": technical_assessment.get("trend_points", 0),
                "structure_points": technical_assessment.get("structure_points", 0),
                "momentum_points": technical_assessment.get("momentum_points", 0),
                "risk_points": technical_assessment.get("risk_points", 0),
                "weekly_trend": (
                    multi_trend.week_trend.value
                    if multi_trend is not None else "MISSING"
                ),
                "monthly_trend": (
                    multi_trend.month_trend.value
                    if multi_trend is not None else "MISSING"
                ),
                "trend_weak": bool(technical_assessment.get("trend_weak", False)),
                "allows_add_position": bool(technical_assessment.get("allows_add_position", False)),
                "primary_advice": technical_assessment.get("primary_advice", ""),
                "advice_reason": technical_assessment.get("reason", ""),
                "_generated": True,
            }
        elif technical_trend_snapshot is not None:
            technical_trend_snapshot = dict(technical_trend_snapshot)
            technical_trend_snapshot.setdefault("weekly_trend", "MISSING")
            technical_trend_snapshot.setdefault("monthly_trend", "MISSING")
        mainline_info = (
            dict(mainline_evidence)
            if isinstance(mainline_evidence, dict)
            else mainline_evidence.to_dict()
            if hasattr(mainline_evidence, "to_dict")
            else {}
        )
        ranking_evidence = dict(candidate_role_evidence or {})
        ranking = CandidateRankingPolicy.score(
            technical_score=(technical_assessment or {}).get("technical_score", 0),
            mainline=mainline_info,
            **ranking_evidence,
        )
        structure_quality = ObservationPool._structure_quality(entry, high_result)
        relative_strength_pct = ObservationPool._relative_strength_pct(bars, market)
        score = sum((entry.ma20_slope == Ma20Slope.UP, entry.volume_state == VolumeState.SHRINK,
                     entry.can_buy, benchmark_ok is True))
        reason = "；".join(filter(None, (
            f"{trend_result.major_trend.value}：{trend_result.summary}",
            "；".join(high_result.reasons or high_result.blockers),
            "；".join(entry.blockers or entry.reasons) or entry.state_label,
            (
                "；".join(strong_info.get("reasons") or ())
                if strong_applicable else ""
            ),
            format_continuation_hold_info(hold_info),
            (technical_assessment or {}).get("reason"),
            mainline_info.get("reason"),
        )))
        technical_level = str((technical_assessment or {}).get("level") or "")
        snapshot_trends = {
            str((technical_trend_snapshot or {}).get("weekly_trend") or "MISSING").upper(),
            str((technical_trend_snapshot or {}).get("monthly_trend") or "MISSING").upper(),
        }
        price = bars[-1]["close"]
        high_state = high_result.state.name
        risk_facts = []
        if entry.trend_weak and entry_input.ma20 > 0:
            risk_facts.append(fact(
                MA20_BREAK, "有效跌破M20",
                f"收盘{price:.2f} < M20 {entry_input.ma20:.2f}",
                severity="high", blocks_promotion=True,
                price=price, reference=entry_input.ma20, date=date,
            ))
        elif (
            entry_input.closes_below_ma20 >= 2
            and entry_input.ma20 > 0 and price < entry_input.ma20
        ):
            risk_facts.append(fact(
                MA20_NOT_RECLAIMED, "跌破M20后未重新站稳",
                f"连续{entry_input.closes_below_ma20}日收在M20下方",
                severity="high", blocks_promotion=True,
                price=price, reference=entry_input.ma20, date=date,
            ))
        if any("突破前高后快速回落" in str(blocker) for blocker in entry.blockers):
            risk_facts.append(fact(
                BREAKOUT_FAILED, "突破前高后快速回落",
                f"近5日曾站上前高，现价{price:.2f}已跌回",
                severity="high", blocks_promotion=True,
                price=price, reference=entry_input.prior_high, date=date,
            ))
        if high_state in {"DISTRIBUTION_RISK"}:
            risk_facts.append(fact(
                DISTRIBUTION, "高位派发风险",
                "、".join((high_result.reasons or high_result.blockers or [])[:2]),
                severity="high", blocks_promotion=True, price=price, date=date,
            ))
        if bool((technical_assessment or {}).get("broken_support")):
            risk_facts.append(fact(
                SUPPORT_BREAK, "跌破20日支撑", "收盘低于近20日最低价",
                severity="high", blocks_promotion=True, price=price,
                reference=min(bar["low"] for bar in bars[-20:]), date=date,
            ))
        major_trend = str(trend_result.major_trend.value)
        if major_trend.startswith("大趋势向下"):
            risk_facts.append(fact(
                MAJOR_TREND_DOWN, "日线大趋势向下",
                "；".join((trend_result.reasons or ())[:2])
                or "周月线偏弱或价格跌破MA250",
                severity="watch", blocks_promotion=True, price=price,
                reference=technical_input.get("ma60"), date=date,
            ))
        short_trend = str(trend_result.short_trend.value)
        if short_trend in {"近期偏弱", "向下"} and not entry.trend_weak:
            risk_facts.append(fact(
                SHORT_TREND_WEAK, "短期趋势偏弱",
                "；".join((trend_result.reasons or ())[:2]) or short_trend,
                severity="watch", blocks_promotion=True, price=price, date=date,
            ))
        if bool((technical_assessment or {}).get("hot_risk")):
            risk_facts.append(fact(
                OVERHEATED, "短线高位/过热",
                str((technical_assessment or {}).get("reason") or ""),
                severity="watch", blocks_promotion=False, price=price, date=date,
            ))
        if abs(bias_pct) >= 8.0:
            risk_facts.append(fact(
                HIGH_BIAS, "乖离过大",
                f"现价高于M20 {bias_pct:.1f}%",
                severity="watch", blocks_promotion=False,
                price=price, reference=ma20, date=date,
            ))
        weekly_value = str((technical_trend_snapshot or {}).get("weekly_trend") or "").upper()
        monthly_value = str((technical_trend_snapshot or {}).get("monthly_trend") or "").upper()
        if weekly_value == "WEAK":
            risk_facts.append(fact(
                WEEKLY_WEAK, "周线转弱", "完整周K收盘低于周MA20；限制晋级，不按个股破位处理",
                severity="watch", blocks_promotion=True, date=date,
            ))
        if monthly_value == "WEAK":
            risk_facts.append(fact(
                MONTHLY_WEAK, "月线偏弱", "完整月K收盘低于月MA12；仅作环境背景",
                severity="info", blocks_promotion=False, date=date,
            ))
        if benchmark_ok is False:
            benchmark_close = market[-1]["close"] if market else None
            benchmark_ma20 = (
                sum(bar["close"] for bar in market[-20:]) / 20
                if len(market) >= 20 else None
            )
            risk_facts.append(fact(
                MARKET_BELOW_MA20, "大盘低于M20",
                (
                    f"上证{benchmark_close:.2f} < M20 {benchmark_ma20:.2f}"
                    if benchmark_close is not None and benchmark_ma20 else
                    "上证收盘低于自身20日均线，暂停晋级"
                ),
                severity="watch", blocks_promotion=True,
                price=benchmark_close, reference=benchmark_ma20, date=date,
            ))
        if snapshot_provided and "MISSING" in snapshot_trends:
            risk_facts.append(fact(
                DATA_INCOMPLETE, "周/月周期数据缺失", "等待完整周期后再确认",
                severity="watch", blocks_promotion=True, date=date,
            ))
        strong_state = str(strong_info.get("state") or "")
        if strong_applicable and strong_state in {
            "REJECTED_BREAKOUT", "M5_BREAK_RISK", "M20_BREAK_RISK", "DISTRIBUTION_RISK",
        }:
            labels = {
                "REJECTED_BREAKOUT": "突破失败",
                "M5_BREAK_RISK": "跌破MA5风险线",
                "M20_BREAK_RISK": "跌破MA20风险线",
                "DISTRIBUTION_RISK": "高位派发风险",
            }
            confirmed = bool(strong_result.risk_confirmed)
            risk_facts.append(fact(
                BREAKOUT_FAILED if strong_state == "REJECTED_BREAKOUT" else strong_state,
                labels[strong_state],
                (
                    f"参考位{breakout_reference:.2f}" if breakout_reference
                    else "强势结构失效"
                ),
                severity="high" if confirmed else "watch",
                blocks_promotion=True, price=price,
                reference=breakout_reference or strong_result.risk_price, date=date,
            ))
        if timing_blocker:
            risk_facts.append(fact(
                'ENTRY_TIMING_EXTENDED', '短线入场过度延伸', timing_blocker,
                severity='watch', blocks_promotion=True, price=price, reference=ma5, date=date,
            ))
            can_enter = False
            reason = timing_blocker + '；' + reason
        if acceleration_blocker:
            risk_facts.append(fact(
                'ACCELERATION_EXTENDED', '放量加速末端', acceleration_blocker,
                severity='watch', blocks_promotion=True, price=price,
                reference=acceleration.high_60, date=date,
            ))
            can_enter = False
            reason = acceleration_blocker + '；' + reason
        risk_facts = merge_facts(risk_facts)
        if technical_level == "风险优先":
            can_enter = False
            detail = summarize(blocking_facts(risk_facts), limit=2, include_detail=False)
            reason = (f"风险优先：{detail}；" if detail else "风险优先：") + reason
        if bool((technical_assessment or {}).get("trend_weak")):
            can_enter = False
            reason = "趋势转弱：有效跌破M20；" + reason
        if snapshot_provided and "MISSING" in snapshot_trends:
            can_enter = False
            reason = "数据不足，等待完整周期；" + reason
        if benchmark_ok is None:
            reason = "大盘同日完整日线暂缺，等待复核；" + reason
        return {"date": date, "price": bars[-1]["close"],
                "volume": bars[-1]["volume"], "score": score,
                "can_enter": can_enter, "trend_weak": entry.trend_weak,
                "entry_can_buy": entry_can_buy,
                "ma5_bias_pct": ma5_bias_pct(price, ma5),
                "entry_timing_blocker": timing_blocker,
                "acceleration": acceleration.state.value,
                "acceleration_blocker": acceleration_blocker,
                "structure": entry.state_label, "ma20": entry_input.ma20,
                "volume_ratio": entry_input.volume_ratio, "benchmark_ok": benchmark_ok,
                "stop_price": entry.stop_price, "invalid_rule": entry.invalid_rule, "reason": reason,
                "trend_assessment": trend_assessment_to_dict(trend_result),
                "high_position": high_position_to_dict(high_result),
                "strong_continuation": strong_info,
                "continuation_hold": hold_info,
                "strong_state": strong_info["state"],
                "risk_line": strong_info.get("risk_line"),
                "risk_price": strong_result.risk_price,
                "strong_risk_confirmed": bool(
                    strong_applicable and strong_result.risk_confirmed
                ),
                # 结构化的具体风险事实：展示层和状态机共用这一份口径。
                "risk_facts": risk_facts,
                "risk_level": facts_level(risk_facts),
                "risk_evidence": evidence_lines(risk_facts, limit=4),
                "promotion_blockers": promotion_blockers(risk_facts),
                "trade_permissions": {
                    "allow_normal_buy": (permissions.allow_normal_buy
                                         and not timing_blocker
                                         and not acceleration_blocker),
                    "allow_add": permissions.allow_add,
                    "allow_reentry": permissions.allow_reentry,
                    "allow_t": permissions.allow_t,
                    "allow_probe": permissions.allow_probe,
                    "risk_only": permissions.risk_only,
                    "blockers": list(permissions.blockers),
                    "gate_blockers": [list(pair) for pair in permissions.gate_blockers],
                },
                "trend_mode": trend_result.conflict.name,
                "missing_data": list(trend_result.missing_data) + list(high_result.missing_data),
                "technical_assessment": technical_assessment,
                "technical_trend_snapshot": technical_trend_snapshot,
                "mainline_evidence": mainline_info,
                "candidate_role_evidence": dict(ranking_evidence),
                "candidate_score_breakdown": ranking.breakdown.to_dict(),
                "candidate_composite_score": ranking.breakdown.total,
                "structure_quality": structure_quality,
                "relative_strength_pct": relative_strength_pct,
                # 市场风险由 apply_promotion_environment 写入 record 后回填；未评估时保持空。
                "market_risk": None,
            }

    @staticmethod
    def _trend_value(snapshot, key):
        from multi_timeframe_trend import PeriodTrend
        value = (snapshot or {}).get(key, "MISSING")
        value = getattr(value, "value", value)
        try:
            return PeriodTrend(str(value).upper())
        except (TypeError, ValueError):
            return PeriodTrend.MISSING

    @staticmethod
    def required_confirmation_rounds(limit_streak):
        return required_confirmation_rounds(limit_streak)

    @staticmethod
    def _legacy_status(state):
        return {
            CandidateState.OBSERVING.value: "observing",
            CandidateState.NEAR_ENTRY.value: "ready",
            CandidateState.BUY_CANDIDATE.value: "ready",
            CandidateState.ELIMINATED.value: "eliminated",
        }[state]

    def apply_promotion_environment(
        self,
        record,
        environment,
        *,
        enabled=None,
        at=None,
    ):
        if self.load_error:
            raise ValueError(self.load_error)
        enabled = (
            self.config.get("promotion_environment_gate_enabled", False)
            if enabled is None else bool(enabled)
        )
        decision = evaluate_environment(
            PromotionEnvironmentInput(
                shanghai_change_pct=environment.get("shanghai_change_pct"),
                shenzhen_change_pct=environment.get("shenzhen_change_pct"),
                limit_up_count=environment.get("limit_up_count"),
                limit_down_count=environment.get("limit_down_count"),
                board_changes=list(environment.get("board_changes") or []),
            ),
            enabled=enabled,
        )
        record.update(
            environment_evidence=list(decision.evidence),
            environment_gate_reason=decision.reason,
            _environment_blocked=decision.blocked,
            market_risk=decision.market_risk,
        )
        if at:
            record["environment_evaluated_at"] = at.isoformat()
        return {
            "blocked": decision.blocked,
            "reason": decision.reason,
            "evidence": list(decision.evidence),
            "market_risk": decision.market_risk,
        }

    def observe_candidate_sample(
        self,
        code,
        at,
        *,
        ordinary_gates_passed,
        price_trend_valid,
        trend_weak=False,
        sealed=False,
        environment_blocked=False,
        limit_streak=None,
    ):
        if self.load_error:
            raise ValueError(self.load_error)
        code = str(code or "").lower()
        if code not in self.records:
            raise KeyError(f"观察记录不存在：{code}")
        records = deepcopy(self.records)
        record = records[code]
        transition = advance_candidate(
            record,
            CandidateReviewInput(
                at=at,
                ordinary_gates_passed=ordinary_gates_passed,
                trend_weak=trend_weak,
                price_trend_valid=price_trend_valid,
                fresh_sample=True,
                sealed=sealed,
                limit_streak=(
                    record.get("limit_streak")
                    if limit_streak is None else limit_streak
                ),
                environment_blocked=environment_blocked,
            ),
        )
        record.clear()
        record.update(transition.record)
        record["status"] = self._legacy_status(record["state"])
        record["last_reviewed_date"] = at.strftime("%Y-%m-%d")
        record["data_status"] = "已复核"
        if transition.blockers:
            record["reason"] = "；".join(transition.blockers)
        elif record["state"] == CandidateState.BUY_CANDIDATE.value:
            record["reason"] = "买点已确认，仅代表观察状态升级，不代表自动下单"
        elif record["state"] == CandidateState.NEAR_ENTRY.value:
            record["reason"] = "买点待确认，继续等待时间分离的新行情样本"
        elif record["state"] == CandidateState.ELIMINATED.value:
            record["reason"] = record.get("eliminated_reason") or "候选已淘汰"
        else:
            record["reason"] = "继续观察"
        if record["status"] not in self.ACTIVE_STATUSES:
            record["closed_date"] = at.strftime("%Y-%m-%d")
        self._save(records)
        self.records = records
        return deepcopy(record)

    @staticmethod
    def _near_entry_ready(latest):
        """个股结构已进入可跟踪区间，但不等同于完整买点。"""
        return is_near_entry_ready(latest)

    def _set_status(self, record, review_at=None, fresh_sample=True):
        history = record["history"]
        latest = history[-1]
        record.update({key: latest[key] for key in (
            "price", "score", "stop_price", "structure", "invalid_rule",
            "can_enter", "benchmark_ok", "trend_assessment", "high_position",
            "trade_permissions", "trend_mode", "missing_data", "strong_continuation",
            "strong_state", "risk_line", "risk_price", "strong_risk_confirmed",
            "continuation_hold", "technical_assessment", "technical_trend_snapshot",
            "mainline_evidence", "candidate_role_evidence", "candidate_score_breakdown",
            "candidate_composite_score", "structure_quality", "relative_strength_pct",
            "market_risk", "risk_facts", "risk_level", "promotion_blockers",
            "ma5_bias_pct", "entry_timing_blocker",
        ) if key in latest})
        record["last_reviewed_date"] = latest["date"]
        record["observation_days"] = len(history)
        strong_state = latest.get("strong_state")
        if "sealed" in latest:
            # 历史 K 线重放时以该 K 线自己的封板标记为准，不能被“今天是
            # 否仍在涨停池”覆盖。
            sealed = bool(latest.get("sealed"))
            latest["sealed"] = sealed
        else:
            sealed = bool(
                (record.get("last_limit_seal_event") or {}).get("sealed")
            )
            latest["sealed"] = sealed
        # 口径与 limit_up_acceleration / 文档一致：当前成交量为此前 5 日均量
        # 的 80% 以下，而不是 20 日均量 90%。
        try:
            current_volume = float(latest.get("volume"))
        except (TypeError, ValueError):
            current_volume = None
        prior_volumes = [
            float(item.get("volume")) for item in history[-6:-1]
            if isinstance(item, dict) and item.get("volume") is not None
        ]
        prior_volumes = [
            value for value in prior_volumes if math.isfinite(value) and value > 0
        ]
        shrink_ratio = None
        if current_volume is not None and current_volume > 0 and prior_volumes:
            shrink_ratio = current_volume / (sum(prior_volumes) / len(prior_volumes))
        record["limit_up_shrink_acceleration"] = bool(
            sealed and shrink_ratio is not None and shrink_ratio <= 0.8
        )
        base_facts = list(latest.get("risk_facts") or [])
        extra_facts = []
        if str(record.get("market_risk") or "").upper() == "BLOCKED":
            extra_facts.append(fact(
                MARKET_BLOCKED, "市场风险阻断", "大盘涨跌停广度转弱",
                severity="watch", blocks_promotion=True, date=latest.get("date", ""),
            ))
        if latest.get("_environment_blocked", record.get("_environment_blocked")):
            extra_facts.append(fact(
                ENV_BLOCKED, "晋级环境阻断",
                str(record.get("environment_gate_reason") or "市场环境转弱"),
                severity="watch", blocks_promotion=True, date=latest.get("date", ""),
            ))
        if latest.get("_flow_blocks_promotion", record.get("_flow_blocks_promotion")):
            # 资金流阻断是观察级、可恢复的环境证据：暂停晋级但不清空轮次，
            # 也不能按 high 级个股风险降档。
            extra_facts.append(fact(
                FLOW_OUT, "资金持续净流出", "近3个有效交易日平均净流向为负",
                severity="watch", blocks_promotion=True, date=latest.get("date", ""),
            ))
        if record.get("limit_up_shrink_acceleration"):
            extra_facts.append(fact(
                "LIMIT_SHRINK_ACCEL", "涨停缩量加速", "封板缩量，承接需次日确认",
                severity="watch", blocks_promotion=False, date=latest.get("date", ""),
            ))
        role_evidence = latest.get("candidate_role_evidence") or {}
        mainline_evidence = latest.get("mainline_evidence") or {}
        try:
            sector_change = float(role_evidence.get("sector_change_pct"))
        except (TypeError, ValueError):
            sector_change = None
        board_weak_non_mainline = bool(
            sector_change is not None and sector_change <= -1.0
            and not bool(mainline_evidence.get("is_mainline"))
        )
        if board_weak_non_mainline:
            extra_facts.append(fact(
                SECTOR_WEAK, "所属板块弱势",
                f"板块{sector_change:+.1f}%且非主线",
                severity="watch", blocks_promotion=True, date=latest.get("date", ""),
            ))
        risk_facts = merge_facts(base_facts, extra_facts)
        record["risk_facts"] = risk_facts
        record["risk_level"] = facts_level(risk_facts)
        record["risk_evidence"] = evidence_lines(risk_facts, limit=4)
        record["promotion_blockers"] = promotion_blockers(risk_facts)
        record["risk_summary"] = summarize(risk_facts, limit=2)
        dynamic_risk = strong_state in {"M20_BREAK_RISK", "M5_BREAK_RISK"}
        strong_structural_risk = (
            strong_state in {"REJECTED_BREAKOUT", "DISTRIBUTION_RISK"}
            and "strong" in record.get("sources", [])
        )
        if dynamic_risk or strong_structural_risk:
            confirmed = latest.get("strong_risk_confirmed") is True
            state = CandidateState.ELIMINATED.value if confirmed else CandidateState.OBSERVING.value
            decision = "破位确认" if confirmed else "风险预警"
            risk_line = latest.get("risk_line") or "动态"
            risk_price = latest.get("risk_price")
            risk_price_text = f" {risk_price:.2f}" if risk_price is not None else ""
            reason = f"{decision}：{strong_state}，参考{risk_line}{risk_price_text}，风险优先于候选晋级"
            record["can_enter"] = False
            if state == CandidateState.OBSERVING.value:
                # 风险期内的降级清理确认轮次：不清理的话旧轮次会在风险
                # 解除后直接复活继续计数（绕过重新确认）
                record["confirmation_rounds"] = 0
                record["confirmation_started_at"] = None
                record["last_confirmation_at"] = None
        elif strong_state == "EXTENDED_CONTINUATION" and not latest.get('entry_can_buy'):
            state, reason = CandidateState.OBSERVING.value, "高位或乖离较大，仅作延伸观察，不进入确定候选"
            record["can_enter"] = False
        elif strong_state == "MISSING":
            state, reason = CandidateState.OBSERVING.value, "强势延续核心数据不足，不做默认放行，等待复核"
            record["can_enter"] = False
        else:
            review_at = review_at or datetime.fromisoformat(f"{latest['date']}T15:00:00")
            transition = advance_candidate(
                record,
                CandidateReviewInput(
                    at=review_at,
                    ordinary_gates_passed=(
                        latest.get("entry_can_buy", latest.get("can_enter")) is True
                    ),
                    trend_weak=latest.get("trend_weak", False),
                    price_trend_valid=not latest.get("trend_weak", False),
                    fresh_sample=fresh_sample,
                    sealed=sealed,
                    limit_streak=record.get("limit_streak"),
                    environment_blocked=bool(
                        latest.get("_environment_blocked", record.get("_environment_blocked"))
                        or latest.get("_flow_blocks_promotion", record.get("_flow_blocks_promotion"))
                    ),
                    structure_risk=(
                        str((latest.get("high_position") or {}).get("state") or "")
                        == "高位派发风险"
                    ),
                    soft_structure_blocked=any(
                        str(item.get("kind") or "").upper() not in (
                            MARKET_GATE_KINDS | {FLOW_OUT, DATA_INCOMPLETE}
                        )
                        for item in soft_blocking_facts(latest.get("risk_facts") or [])
                    ),
                    deferral_blocked=(
                        latest.get("benchmark_ok") is None
                        or is_deferral(latest.get("risk_facts") or [])
                    ),
                    near_entry_ready=self._near_entry_ready(latest),
                    market_gate_blocked=bool(
                        latest.get("benchmark_ok") is False
                        or is_market_gate(latest.get("risk_facts") or [])
                        or latest.get("_environment_blocked", record.get("_environment_blocked"))
                    ),
                ),
            )
            record.update(transition.record)
            latest = record["history"][-1]
            state = record["state"]
            if transition.blockers:
                reason = "；".join(transition.blockers) + "；" + latest["reason"]
            elif state == CandidateState.BUY_CANDIDATE.value:
                reason = "买点已确认，仅代表观察状态升级，不代表自动下单"
            elif state == CandidateState.NEAR_ENTRY.value:
                reason = f"买点待确认：{latest['reason']}"
            else:
                reason = latest["reason"]

        # 只有“个股结构/趋势”事实才触发降级并清空确认轮次。
        # 大盘低于M20 由 advance_candidate 的普通门槛处理；月线弱只作为
        # 环境背景展示，不再单独把候选永久按在观察态。
        # 市场类阻断（含 MARKET_BLOCKED）只暂停执行，不降档、不清轮次；
        # 资金流阻断同样属于可恢复的观察级证据，不能按个股硬风险处理。
        hard_structural_blocking = [
            item for item in hard_blocking_facts(risk_facts)
            if str(item.get("kind") or "").upper() not in (
                MARKET_GATE_KINDS | {FLOW_OUT}
            )
        ]
        soft_structural_blocking = [
            item for item in soft_blocking_facts(risk_facts)
            if str(item.get("kind") or "").upper() not in (
                MARKET_GATE_KINDS | {FLOW_OUT, DATA_INCOMPLETE}
            )
        ]
        missing_trend = {
            str((latest.get("technical_trend_snapshot") or {}).get("weekly_trend") or "").upper(),
            str((latest.get("technical_trend_snapshot") or {}).get("monthly_trend") or "").upper(),
        } & {"MISSING"}
        demoted_by_technical_gate = False
        if hard_structural_blocking and state != CandidateState.ELIMINATED.value:
            state = CandidateState.OBSERVING.value
            record["can_enter"] = False
            detail = summarize(hard_structural_blocking, limit=2, include_detail=True)
            reason = f"降级观察：{detail or '结构风险未解除'}；" + reason
            demoted_by_technical_gate = True
        elif soft_structural_blocking and state != CandidateState.ELIMINATED.value:
            if state == CandidateState.BUY_CANDIDATE.value:
                state = CandidateState.NEAR_ENTRY.value
            record["can_enter"] = False
            detail = summarize(soft_structural_blocking, limit=2, include_detail=True)
            reason = f"观察级风险暂缓晋级（保留确认轮次）：{detail}；" + reason
        elif (
            missing_trend
            and not (latest.get("technical_trend_snapshot") or {}).get("_generated")
            and state != CandidateState.ELIMINATED.value
        ):
            if state == CandidateState.BUY_CANDIDATE.value:
                state = CandidateState.NEAR_ENTRY.value
            record["can_enter"] = False
            reason = "数据不足，等待完整周期；" + reason
        if demoted_by_technical_gate:
            # 只有确定性风险才清空确认轮次；观察级证据只暂停晋级。
            record["confirmation_rounds"] = 0
            record["confirmation_started_at"] = None
            record["last_confirmation_at"] = None
        role_evidence = latest.get("candidate_role_evidence") or {}
        mainline_evidence = latest.get("mainline_evidence") or {}
        try:
            sector_change = float(role_evidence.get("sector_change_pct"))
        except (TypeError, ValueError):
            sector_change = None
        board_weak_non_mainline = bool(
            sector_change is not None and sector_change <= -1.0
            and not bool(mainline_evidence.get("is_mainline"))
        )
        market_gate_blocked = bool(
            latest.get("benchmark_ok") is False or is_market_gate(risk_facts)
        )
        market_blocked_non_mainline = bool(
            record.get("_environment_blocked")
            and not bool(mainline_evidence.get("is_mainline"))
        )
        if market_gate_blocked:
            record["can_enter"] = False
            reason = "大盘低于M20，暂停执行（结构晋级保留）；" + reason
        elif market_blocked_non_mainline:
            # 市场弱是执行否决，不是个股掉档。保留结构状态和确认轮次，
            # 避免指数在 M20 下方时整池候选被永久压回观察。
            record["can_enter"] = False
            reason = "市场环境转弱，暂停执行（结构晋级保留）；" + reason
        elif board_weak_non_mainline and state != CandidateState.ELIMINATED.value:
            if state in {
                CandidateState.NEAR_ENTRY.value,
                CandidateState.BUY_CANDIDATE.value,
            }:
                state = CandidateState.NEAR_ENTRY.value
            record["can_enter"] = False
            reason = "所属板块明确弱势且非主线，暂停晋级（保留确认轮次）；" + reason
        record["state"] = state
        if state != CandidateState.BUY_CANDIDATE.value:
            # 降级路径统一清理晋级时间戳：技术门控/风险分支绕过 advance_candidate
            # 直接改写 state，不清理会让 selection_menu 把残留记录误判回买点候选
            record.pop("entry_confirmed_at", None)
        status = self._legacy_status(state)
        if state == CandidateState.OBSERVING.value and len(history) == 1:
            reason = "首个完整交易日，继续观察；" + reason
        if state == CandidateState.ELIMINATED.value and not record.get("eliminated_reason"):
            record["eliminated_reason"] = reason
        record.update(status=status, reason=reason, data_status="已复核")
        if latest["benchmark_ok"] is None or is_deferral(risk_facts):
            # 数据门控是执行否决：即使结构仍在待确认态，也不能沿用盘中
            # can_enter=True，更不能把缺同日大盘/周期数据的记录当作已复核。
            record["can_enter"] = False
            record["data_status"] = (
                "待复核：大盘同日完整日线暂缺"
                if latest["benchmark_ok"] is None
                else "待复核：周/月周期数据缺失"
            )
        if status not in self.ACTIVE_STATUSES:
            record["closed_date"] = latest["date"]
        latest.update(status=status, decision=reason)

    def review(
        self,
        hits,
        at=None,
        *,
        histories=None,
        benchmark=None,
        names=None,
        candidate_evidence=None,
    ):
        if self.load_error:
            raise ValueError(self.load_error)
        at = at or datetime.now()
        histories, names = histories or {}, names or {}
        candidate_evidence = candidate_evidence or {}
        try:
            market = completed_bars(benchmark, at)
        except (ValueError, TypeError, KeyError):
            market = []
        raw_dates = {
            str(row.get("date", ""))[:10]
            for row in (benchmark or [])
            if isinstance(row, dict)
        }
        candidate_bar_dates = []
        for hit in hits:
            code = str(hit.get("code") or "").lower()
            rows = histories.get(code) or []
            raw_dates.update(
                str(row.get("date", ""))[:10]
                for row in rows
                if isinstance(row, dict)
            )
            try:
                bars = completed_bars(rows, at)
            except (ValueError, TypeError, KeyError):
                bars = []
            if bars:
                candidate_bar_dates.append(bars[-1]["date"])
        # 开盘（9:30）后当日出现行情数据即按当日复核；原第二个子句
        # >= 900 恒被 >= 570 覆盖，属死代码已移除
        in_or_after_session = at.hour * 60 + at.minute >= 570
        if (
            at.weekday() < 5
            and in_or_after_session
            and at.strftime("%Y-%m-%d") in raw_dates
        ):
            date = at.strftime("%Y-%m-%d")
        elif market:
            date = market[-1]["date"]
        elif candidate_bar_dates:
            date = max(candidate_bar_dates)
        else:
            date = at.strftime("%Y-%m-%d")
        current_limit_codes = {
            str(hit.get("code") or "").lower()
            for hit in hits
            if hit.get("source") == "limit"
        }
        records = deepcopy(self.records)
        for hit in hits:
            code = str(hit.get("code") or "").lower()
            if not re.fullmatch(r"(?:sh|sz)\d{6}", code):
                continue
            record = records.setdefault(code, self._new_record(dict(hit, code=code), date))
            if record["status"] not in self.ACTIVE_STATUSES:
                try:
                    closed_date = record.get("closed_date") or record["last_reviewed_date"] or record["first_observed_date"]
                    new_bars = [bar for bar in completed_bars(histories.get(code), at) if bar["date"] > closed_date]
                except (ValueError, TypeError, KeyError):
                    new_bars = []
                if len(new_bars) < self.REENTRY_COOLDOWN_DAYS:
                    continue
                previous = {key: value for key, value in record.items() if key != "previous_rounds"}
                rounds = record.get("previous_rounds", []) + [previous]
                record = self._new_record(dict(hit, code=code), date)
                # 重新命中后开始干净的观察/确认轮次，但保留历史最高买点里程碑，
                # 以便结构恢复至待确认时进入“优先复参与”，而不是复用旧确认轮次。
                previous_highest = previous.get("highest_state") or previous.get("state")
                if previous_highest == CandidateState.BUY_CANDIDATE.value:
                    record.update(
                        highest_state=CandidateState.BUY_CANDIDATE.value,
                        highest_state_date=previous.get("highest_state_date")
                        or previous.get("last_reviewed_date"),
                        highest_state_at=previous.get("highest_state_at")
                        or previous.get("entry_confirmed_at"),
                    )
                record["previous_rounds"] = rounds[-5:]
                records[code] = record
            record["name"] = hit.get("name") or record["name"]
            record["last_seen_date"] = date
            source = hit.get("source", "relaxed")
            if source in self.SOURCE_LABELS and source not in record["sources"]:
                record["sources"].append(source)
            for key in ("chip_metrics", "chip_line"):
                if hit.get(key) is not None:
                    record[key] = hit.get(key)
            if source == "limit":
                pool_date = hit.get('quote_date')
                if pool_date and hit.get('limit_streak') == 1:
                    record['first_board_date'] = pool_date
                elif hit.get('limit_streak') != 1:
                    record.pop('first_board_date', None)
                for key in (
                    "limit_streak", "open_count", "seal_quality_score",
                    "seal_quality_coverage_pct", "data_coverage",
                ):
                    if key in hit:
                        record[key] = hit.get(key)
                if hit.get("related_sectors"):
                    record["related_sectors"] = list(hit.get("related_sectors"))
                record["continuous_observation"] = True
                record["limit_up_blocked"] = True
                record["last_limit_seal_event"] = dict(
                    hit.get("last_limit_seal_event") or {},
                    sealed=True,
                    date=date,
                )
                strategy = route_source(
                    source,
                    limit_candidate=bool(hit.get("limit_candidate")),
                ).value
                record["strategy"] = strategy
                record["entry_destination"] = self.STRATEGY_DESTINATIONS[strategy]
        for code, record in records.items():
            if record["status"] not in self.ACTIVE_STATUSES:
                continue
            if code not in current_limit_codes:
                record["limit_up_blocked"] = False
                if record.get("last_limit_seal_event"):
                    record["last_limit_seal_event"] = dict(
                        record["last_limit_seal_event"],
                        sealed=False,
                        closed_date=date,
                    )
            record["name"] = names.get(code) or record["name"]
            if "ST" in record["name"].upper() or "退" in record["name"]:
                # state 必须同步落盘：_normalize_record 加载时按 state 反算 status，
                # 只改 status 不改 state 会让 ST 记录在重启后“复活”回观察中
                record.update(
                    status="eliminated",
                    state=CandidateState.ELIMINATED.value,
                    reason="名称出现ST或退市标记，淘汰观察",
                    eliminated_reason="名称出现ST或退市标记，淘汰观察",
                    data_status="已复核",
                    closed_date=date,
                )
                continue
            try:
                bars = completed_bars(histories.get(code), at)
                if len(bars) < 25:
                    raise ValueError("完整日线暂缺或不足25根")
                for index, bar in enumerate(bars):
                    if bar["date"] < record["first_observed_date"]:
                        continue
                    if record["last_reviewed_date"] and bar["date"] < record["last_reviewed_date"]:
                        continue
                    historical_bar = bar["date"] < date
                    # 补做历史复核时，只能使用截至该日的个股数据；当前板块/
                    # 主线证据和当前市场/资金阻断不能回放到历史每一天。
                    evidence = {} if historical_bar else (candidate_evidence.get(code) or {})
                    assessment = self._assess(
                        bars[:index + 1], market,
                        strong_candidate="strong" in record.get("sources", []),
                        leader_candidate=record.get('strategy') in {'LEADER', 'LIMIT_UP_CONTINUATION'},
                        technical_assessment=evidence.get("technical_assessment"),
                        technical_trend_snapshot=evidence.get("technical_trend_snapshot"),
                        mainline_evidence=evidence.get("mainline_evidence"),
                        candidate_role_evidence=evidence.get("candidate_role_evidence"),
                    )
                    assessment["market_risk"] = (
                        None if historical_bar else record.get("market_risk")
                    )
                    assessment["_environment_blocked"] = (
                        False if historical_bar
                        else bool(record.get("_environment_blocked"))
                    )
                    assessment["_flow_blocks_promotion"] = (
                        False if historical_bar
                        else bool(record.get("_flow_blocks_promotion"))
                    )
                    # 封板标记必须跟着 K 线走：跨日后上一交易日已离开涨停池，
                    # 若重放该日 K 线还用“当前是否封板”，封板日会被补记成普通观察日。
                    existing_bar = next(
                        (item for item in record["history"]
                         if item.get("date") == bar["date"]),
                        None,
                    )
                    if existing_bar is not None and "sealed" in existing_bar:
                        assessment["sealed"] = bool(existing_bar.get("sealed"))
                    elif bar["date"] == date:
                        assessment["sealed"] = bool(
                            (record.get("last_limit_seal_event") or {}).get("sealed")
                        )
                    previous_permissions = record.get("trade_permissions") or {}
                    if (
                        previous_permissions.get("allow_normal_buy") is True
                        and not assessment.get('entry_timing_blocker')
                        and assessment.get("strong_state") == "STRONG_CONTINUATION"
                        and not assessment.get("trend_weak")
                        and (assessment.get("high_position") or {}).get("state")
                        not in {"高位派发风险", "二波候选"}
                    ):
                        assessment["trade_permissions"] = dict(
                            previous_permissions,
                            allow_normal_buy=True,
                        )
                    already_reviewed = bar["date"] == record.get("last_reviewed_date")
                    history = record["history"]
                    if history and history[-1]["date"] == bar["date"]:
                        history[-1] = assessment
                    else:
                        history.append(assessment)
                    # 同一天已复核过的 K 线只更新评估，不再算一轮新确认，
                    # 否则每次盘后复评都会把历史轮次重放一遍。
                    self._set_status(
                        record,
                        datetime.fromisoformat(f"{bar['date']}T15:00:00"),
                        fresh_sample=not already_reviewed,
                    )
                    if record["status"] not in self.ACTIVE_STATUSES:
                        break
                if record["status"] in self.ACTIVE_STATUSES:
                    if not record["history"]:
                        record["data_status"] = "待复核：入池后尚无完整日线"
                    elif market and bars[-1]["date"] < market[-1]["date"]:
                        record["data_status"] = f"待复核：个股日线停留在{bars[-1]['date']}"
                        record["state"] = CandidateState.OBSERVING.value
                        record["status"] = "observing"
                        record["reason"] = "个股日线落后大盘，清空候选确认轮次后等待同日复核"
                        record["confirmation_rounds"] = 0
                        record["confirmation_started_at"] = None
                        record["last_confirmation_at"] = None
                        record.pop("entry_confirmed_at", None)
            except (ValueError, TypeError, KeyError) as error:
                record["data_status"] = f"待复核：{error}"
                record["status"] = "observing"
        self._save(records)
        self.records = records
        return records

    def active_records(self):
        return [record for record in self.records.values() if record["status"] in self.ACTIVE_STATUSES]

    def record_entry_alert(self, alert):
        if self.load_error:
            raise ValueError(self.load_error)
        record = self.records.get(alert["code"])
        if not record or record["first_observed_date"] != alert["first_observed_date"]:
            return
        records = deepcopy(self.records)
        records[alert["code"]]["last_entry_alert"] = dict(alert, delivery_status="sent")
        self.records = records
        self._save(records)

    def record_entry_alert_review(self, code, *, status, reason, at, close=None):
        """记录当日买点回执的尾盘复核结果（幂等：已有 review_status 则跳过）。

        前置条件同复核范围：last_entry_alert 为当日、delivery_status=sent、
        尚未复核；不满足返回 False。新字段为 review_status/review_at/
        review_reason/review_close，与 evaluate 的同日去重字段（date/
        delivery_status）互不干扰。
        """
        if self.load_error:
            raise ValueError(self.load_error)
        record = self.records.get(code)
        receipt = (record or {}).get("last_entry_alert") or {}
        today = str(at)[:10]
        if (not record or receipt.get("date") != today
                or receipt.get("delivery_status", "sent") != "sent"
                or receipt.get("review_status")):
            return False
        records = deepcopy(self.records)
        entry = records[code]["last_entry_alert"]
        entry["review_status"] = status
        entry["review_at"] = at
        entry["review_reason"] = reason
        if close is not None:
            entry["review_close"] = close
        self.records = records
        self._save(records)
        return True

    def entry_review_statuses(self, at=None):
        """当日已复核的买点回执状态映射 {code: review_status}。

        范围：last_entry_alert.date == 当日、delivery_status=sent、已复核；
        供「今日信号」的尾盘复核标注用。
        """
        if self.load_error:
            return {}
        today = (at or datetime.now()).strftime("%Y-%m-%d")
        statuses = {}
        for code, record in self.records.items():
            receipt = record.get("last_entry_alert") or {}
            if (receipt.get("date") == today
                    and receipt.get("delivery_status", "sent") == "sent"
                    and receipt.get("review_status")):
                statuses[code] = receipt["review_status"]
        return statuses

    def candidate_alerts_allowed(self, now):
        if self.load_error or not self.config.get('candidate_alerts_enabled', True):
            return False
        budget = self.config.get('candidate_alerts_per_minute', 3)
        if type(budget) is not int or budget <= 0:
            return False
        count = 0
        for record in self.records.values():
            for key in ('last_entry_alert', 'last_first_board_alert'):
                receipt = record.get(key) or {}
                if receipt.get('delivery_status', 'sent') != 'sent':
                    continue
                try:
                    stamp = datetime.fromisoformat(receipt['at'])
                    count += 0 <= (now - stamp).total_seconds() < 60
                except (KeyError, ValueError, TypeError):
                    continue
        return count < budget

    def record_first_board_alert(self, alert, delivery_status="sent"):
        if self.load_error:
            raise ValueError(self.load_error)
        record = self.records.get(alert['code'])
        if not record or record.get('first_observed_date') != alert['first_observed_date']:
            return
        records = deepcopy(self.records)
        # delivery_status：sent=已推送；record_only=仅记录未推送（投递分类降级）
        records[alert['code']]['last_first_board_alert'] = dict(alert, delivery_status=delivery_status)
        self.records = records
        self._first_board_receipts_dirty = True
        self.flush_first_board_receipts()

    def flush_first_board_receipts(self):
        if self._first_board_receipts_dirty:
            self._save(self.records)
            self._first_board_receipts_dirty = False

    def stage_entry_alert(self, alert):
        if self.load_error:
            raise ValueError(self.load_error)
        record = self.records.get(alert["code"])
        if not record or record["first_observed_date"] != alert["first_observed_date"]:
            return
        records = deepcopy(self.records)
        records[alert["code"]]["last_entry_alert"] = dict(alert, delivery_status="pending")
        self._save(records)
        self.records = records

    @staticmethod
    def _flow_snapshot(row):
        as_of = row.get("as_of")
        return CapitalFlowSnapshot(
            key=str(row.get("key") or row.get("code") or ""),
            name=str(row.get("name") or ""),
            kind=str(row.get("kind") or "stock"),
            quote_date=str(row.get("quote_date") or ""),
            as_of=(
                as_of if isinstance(as_of, datetime)
                else datetime.fromisoformat(str(as_of))
            ),
            source=str(row.get("source") or ""),
            scope=str(row.get("scope") or ""),
            session=str(row.get("session") or ""),
            net_yi=row.get("net_yi"),
            net_ratio_pct=row.get("net_ratio_pct"),
            inflow_yi=row.get("inflow_yi"),
            outflow_yi=row.get("outflow_yi"),
            large_net_yi=row.get("large_net_yi"),
            super_large_net_yi=row.get("super_large_net_yi"),
            stale=bool(row.get("stale", False)),
            turnover_yi=row.get("turnover_yi"),
        )

    def record_fund_flow_snapshot(self, code, snapshot, change_pct=None):
        if self.load_error:
            raise ValueError(self.load_error)
        code = str(code or "").lower()
        if code not in self.records:
            raise KeyError(f"观察记录不存在：{code}")
        if not isinstance(snapshot, CapitalFlowSnapshot):
            raise TypeError("资金流快照类型无效")
        records = deepcopy(self.records)
        record = records[code]
        row = asdict(snapshot)
        row["as_of"] = snapshot.as_of.isoformat()
        by_date = {
            item.get("quote_date"): item
            for item in record.get("flow_window", [])
            if isinstance(item, dict) and item.get("quote_date")
        }
        by_date[snapshot.quote_date] = row
        flow_window = [by_date[key] for key in sorted(by_date)[-5:]]
        assessment = assess_window(
            [self._flow_snapshot(item) for item in flow_window],
            change_pct,
        )
        assessment_dict = asdict(assessment)
        assessment_dict["tone"] = assessment.tone.value
        assessment_dict["sample_dates"] = list(assessment.sample_dates)
        record["flow_window"] = flow_window
        record["flow_window_assessment"] = assessment_dict
        record["_flow_blocks_promotion"] = assessment.blocks_promotion
        # 资金流阻断只能暂停晋级：OBSERVING 不得被“升级”为 NEAR_ENTRY，
        # BUY_CANDIDATE 最多降到待确认，确认轮次必须保留。阻断事实立即写入，
        # 让选股页/报告与后台状态一致。
        existing_facts = [
            item for item in (record.get("risk_facts") or [])
            if str(item.get("kind") or "").upper() != FLOW_OUT
        ]
        if assessment.blocks_promotion and record.get("state") != CandidateState.ELIMINATED.value:
            if record.get("state") == CandidateState.BUY_CANDIDATE.value:
                record["state"] = CandidateState.NEAR_ENTRY.value
                record["status"] = "ready"
            record["can_enter"] = False
            record["reason"] = assessment.reason
            existing_facts.append(fact(
                FLOW_OUT, "资金持续净流出", "近3个有效交易日平均净流向为负",
                severity="watch", blocks_promotion=True,
                date=snapshot.quote_date,
            ))
        record["risk_facts"] = merge_facts(existing_facts)
        record["risk_level"] = facts_level(record["risk_facts"])
        record["promotion_blockers"] = promotion_blockers(record["risk_facts"])
        self._save(records)
        self.records = records
        return deepcopy(record)

    def _legacy_menu_lines(self, limit=20, at=None):
        records = list(self.records.values())
        if self.load_error:
            return [self.load_error]
        view = build_observation_view(self, at)
        lines = view["focus_lines"] + [f"日线候选（等待回踩确认，非当前买点） · {view['ready_count']}只",
                 "至少2个完整交易日 + 有效入场结构；10日未确认退出",
                 "晋级复用入场规则；数据异常待复核，不按扫描缺席淘汰"]
        labels = {"ready": "日线候选·等待回踩确认", "observing": "继续观察", "eliminated": "已淘汰", "expired": "观察到期"}
        for status, label in labels.items():
            group = sorted(
                (record for record in records if record["status"] == status),
                key=_candidate_sort_key,
            )
            lines.append(f"{label} · {len(group)}只")
            for record in group[:limit]:
                price = f"{record['price']:.2f}" if record["price"] is not None else "--"
                sources = "/".join(self.SOURCE_LABELS[source] for source in record["sources"])
                review_date = record["last_reviewed_date"] or "尚未复核"
                lines.append(decorate_stock(f"{record['name']}({record['code']}) | 复核收盘价{price} | 第{record['observation_days']}天 | {record['score']}/4项", record, view))
                lines.append(f"入池{record['first_observed_date']} {sources} | 数据{review_date} | {record['reason']}")
                if record["data_status"] != "已复核":
                    lines.append(record["data_status"])
                if record.get("last_entry_alert") and record["last_entry_alert"].get("delivery_status", "sent") == "sent":
                    alert = record["last_entry_alert"]
                    lines.append(f"最近买点提醒 {alert['at']} | 当时触发价{alert['price']:.2f}（非当前买点）")
                if status == "ready" and record["stop_price"]:
                    lines.append(f"失效参考{record['stop_price']:.2f} | {record['invalid_rule']}")
            if len(group) > limit:
                lines.append(f"…其余{len(group) - limit}只，完整记录见观察池报告")
        return lines

    def _legacy_report(self):
        lines = ["持续观察池（按最近完整交易日复核）",
                 "评分4项：M20上行、缩量、入场结构、大盘过滤；满足项数并非收益概率",
                 "淘汰后至少经过5根新完整日线且重新命中选股，才开始下一轮观察。", ""]
        lines.extend(self.menu_lines(limit=len(self.records)))
        lines.append("\n逐日复核")
        for record in self.records.values():
            lines.append(f"\n{record['name']}({record['code']})")
            if record.get("last_entry_alert") and record["last_entry_alert"].get("delivery_status", "sent") == "sent":
                lines.append(record["last_entry_alert"]["body"])
            for snapshot in record["history"]:
                decision = snapshot.get("decision") or snapshot.get("reason") or record.get("reason") or "已复核"
                lines.append(f"{snapshot['date']} | 收盘{snapshot['price']:.2f} | {snapshot['score']}/4项 | {decision}")
            for previous in record.get("previous_rounds", []):
                lines.append(f"历史观察轮次 {previous['first_observed_date']}：{previous['reason']}")
        return "\n".join(lines)

    @staticmethod
    def _compact_display_reason(reason, limit=72):
        text = str(reason or "").split("；", 1)[0].strip()
        return text if len(text) <= limit else text[:limit - 1] + "…"

    def menu_lines(self, limit=8, at=None):
        """供轻量展示使用的紧凑观察池摘要，状态只按 canonical section 分组。"""
        if self.load_error:
            return [self.load_error]
        from observation_ui import build_observation_view, SECTION_META, _today_alert
        at = at or datetime.now()
        view = build_observation_view(self, at)
        lines = [
            "观察池摘要｜今日提醒{} · 待确认{} · 观察{} · 暂缓{} · 风险{}".format(
                view["buy_count"], view["ready_count"],
                view["section_counts"]["observing"],
                view["section_counts"]["deferred"],
                view["section_counts"]["risk"],
            )
        ]
        for record in self.records.values():
            alert = _today_alert(record, at)
            if alert is None:
                continue
            lines.append(
                f"📋 {record['name']}({record['code']})｜{alert['at'][11:16]} "
                f"当时触发价{float(alert['price']):.2f}（非当前买点）"
            )
        for key, icon, label in SECTION_META:
            rows = view["sections"][key]
            if not rows:
                continue
            lines.append(f"{icon} {label} · {len(rows)}只")
            for row in rows[:limit]:
                reason = (
                    row.get("risk_summary")
                    or self._compact_display_reason(row.get("reason"), 36)
                )
                chip = row.get("chip_metrics") or {}
                profit = chip.get("profit_ratio_pct")
                chip_bonus = f"｜筹码获利{profit:.0f}%" if profit is not None else ""
                lines.append(
                    f"  {row['name']}({row['code']})｜{reason}{chip_bonus}"
                )
            if len(rows) > limit:
                lines.append(f"  …其余{len(rows) - limit}只见完整观察报告")
        return lines

    def report(self):
        """紧凑观察报告：当前状态、今日事件和近期审计各只出现一次。"""
        if self.load_error:
            return "持续观察池\n\n" + self.load_error
        from observation_ui import build_observation_view, SECTION_META, _today_alert
        now = datetime.now()
        view = build_observation_view(self, now)
        lines = [
            "持续观察池",
            f"生成时间：{now:%Y-%m-%d %H:%M}",
            "口径：候选状态仅代表日线观察晋级，不代表自动下单；盘中提醒是独立确认。",
            "",
            "一、当前状态",
            "今日提醒{}｜可参与{}｜优先复参与{}｜待确认{}｜观察{}｜暂缓{}｜风险{}".format(
                view["buy_count"], view["section_counts"]["buy"],
                view["section_counts"]["priority_reentry"], view["section_counts"]["near"],
                view["section_counts"]["observing"], view["section_counts"]["deferred"],
                view["section_counts"]["risk"],
            ),
        ]
        market_blocked = sum(
            1 for record in self.active_records()
            if record.get("benchmark_ok") is False
        )
        if market_blocked:
            lines.append(
                f"大盘门控：上证收盘低于自身M20，{market_blocked}只暂停晋级；"
                "无确定性个股破位的归入暂缓参与。"
            )
        for key, icon, label in SECTION_META:
            rows = view["sections"][key]
            if not rows:
                continue
            heading = f"{icon} {label} · {len(rows)}只"
            if key == "risk":
                counts = Counter(
                    str(item.get("label") or "")
                    for row in rows
                    for item in (row.get("risk_facts") or [])
                    if str(item.get("severity") or "") == "high" and item.get("label")
                )
                if counts:
                    heading += "（" + "、".join(
                        f"{name} {count}只" for name, count in counts.most_common(3)
                    ) + "）"
            lines.extend(["", heading])
            display_limit = 12 if key in {"buy", "priority_reentry", "near"} else 8
            for row in rows[:display_limit]:
                reason = (
                    row.get("risk_summary")
                    or self._compact_display_reason(row.get("reason"))
                )
                price = f"{row['price']:.2f}" if isinstance(row.get("price"), (int, float)) else "--"
                stop = f"｜失效参考{row['stop_price']:.2f}" if isinstance(row.get("stop_price"), (int, float)) else ""
                lines.append(
                    f"{row['name']}({row['code']})｜收盘{price}｜日线{row.get('last_reviewed_date') or '--'}{stop}｜{reason}"
                )
                if row.get("chip_line"):
                    lines.append(f"    {row['chip_line']}（估算）")
            if len(rows) > display_limit:
                lines.append(f"…其余{len(rows) - display_limit}只同状态候选省略")

        events = []
        latest_sent = []
        for record in self.records.values():
            alert = _today_alert(record, now)
            if alert:
                events.append((record, alert))
            else:
                alert = record.get("last_entry_alert") or {}
                if (
                    alert.get("at") and alert.get("price") is not None
                    and alert.get("delivery_status", "sent") == "sent"
                ):
                    latest_sent.append((record, alert))
        lines.extend(["", "二、最近买点提醒（非当前买点）"])
        if events:
            for record, alert in sorted(events, key=lambda item: item[1]["at"], reverse=True):
                stop = alert.get("stop_price")
                stop_text = f"{stop:.2f}" if isinstance(stop, (int, float)) else "--"
                lines.append(
                    f"今日 {alert['at'][11:16]}｜{record['name']}({record['code']})｜触发价{float(alert['price']):.2f}｜"
                    f"当前{record.get('state')}｜失效参考{stop_text}"
                )
        elif latest_sent:
            record, alert = max(latest_sent, key=lambda item: item[1].get("at", ""))
            stop = alert.get("stop_price")
            stop_text = f"{stop:.2f}" if isinstance(stop, (int, float)) else "--"
            lines.append(
                f"最近一次 {alert.get('at', '')[:16].replace('T', ' ')}｜"
                f"{record['name']}({record['code']})｜触发价{float(alert['price']):.2f}｜"
                f"当前{record.get('state')}｜失效参考{stop_text}"
            )
        else:
            lines.append("暂无已成功投递的买点提醒。")

        lines.extend([
            "",
            "三、复核口径",
            "状态依据最近完整日线；个股日线落后大盘、资金持续流出、市场转弱或弱板块非主线时会暂停晋级并重新确认。",
            "为避免重复，本报告不逐条重复历史 reason；完整原始日线与证据保存在观察池状态文件。",
        ])
        return "\n".join(lines)
