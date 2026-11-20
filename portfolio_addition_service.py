#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为持仓多周期加仓评估准备行情与基本面输入。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
import math
import threading
from typing import Any, Dict, List, Mapping, Optional

import pandas as pd

from fundamental_health import grade_result, publish_shared
from fundamentals import fetch_and_analyze
from portfolio_addition import FundamentalSnapshot, HoldingAssessmentInput
from portfolio_addition_store import PortfolioAdditionStore


def _finite(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _optional_capital(value: Any) -> Optional[float]:
    """可用资金双义修复（2026-10）：键缺失/None/无效 → None（未填=未知）；
    显式数值（含 0）→ 该数值，0 表示真实无现金。"""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _report_period_date(result: Any) -> Optional[str]:
    """数据实际报告期（最新报告期 date，如 "2026-09-30"）；取不到返回 None。"""
    latest = getattr(result, "latest", None)
    date = getattr(latest, "date", None)
    if not isinstance(date, str) or len(date) < 10:
        return None
    candidate = date[:10]
    try:
        datetime.strptime(candidate, "%Y-%m-%d")
    except ValueError:
        return None
    return candidate


class PortfolioAdditionService:
    # 持久性失败节流（参照 fundamental_health.RETRY_AFTER_FAILURE_MS 的模式）：
    # 失败后 4 小时内不再对该股白等网络，缓存到期也直接用旧快照/按缺失处理。
    RETRY_AFTER_FAILURE_MS = 4 * 60 * 60 * 1000

    def __init__(
        self,
        *,
        history_fetcher,
        store: PortfolioAdditionStore,
        fundamentals_fetcher=fetch_and_analyze,
        health_grader=grade_result,
        max_workers: int = 2,
    ):
        self.history_fetcher = history_fetcher
        self.store = store
        self.fundamentals_fetcher = fundamentals_fetcher
        self.health_grader = health_grader
        self.max_workers = max(1, min(int(max_workers), 2))
        self._failure_at_ms: Dict[str, float] = {}
        self._failure_lock = threading.Lock()

    @staticmethod
    def _positions(positions) -> List[Mapping[str, Any]]:
        if isinstance(positions, Mapping):
            candidates = positions.get("positions", [])
        else:
            candidates = positions or []
        return [item for item in candidates if _finite(item.get("quantity"), 0.0) > 0]

    def _failure_throttled(self, code: str, now: datetime) -> bool:
        with self._failure_lock:
            last = self._failure_at_ms.get(code)
            if last is None:
                return False
            return now.timestamp() * 1000 - last < self.RETRY_AFTER_FAILURE_MS

    def _mark_failure(self, code: str, now: datetime) -> None:
        with self._failure_lock:
            self._failure_at_ms[code] = now.timestamp() * 1000

    def _clear_failure(self, code: str) -> None:
        with self._failure_lock:
            self._failure_at_ms.pop(code, None)

    def _fundamental(
        self,
        code: str,
        name: str,
        now: datetime,
        missing: List[str],
    ) -> Optional[FundamentalSnapshot]:
        cached = self.store.load(code)
        if cached is not None and self.store.is_fresh(cached, now):
            return cached
        if self._failure_throttled(code, now):
            # 近期失败过节流中：不再白等网络；无缓存时按缺失交代一句。
            if cached is None:
                missing.append("基本面近期拉取失败，4 小时内不重试，本次按缺失处理")
            return cached
        try:
            result, _report = self.fundamentals_fetcher(code, name)
            # analyzed_at 优先用数据实际报告期（最新报告期期末日），
            # 取不到再退回运行日。
            analyzed_at = _report_period_date(result) or now.strftime("%Y-%m-%d")
            # 双缓存统一发布：一次成功抓取同时写提醒链内存缓存（fh.publish）
            # 与加仓链持久快照（store.save）。
            _health, snapshot = publish_shared(
                code,
                result,
                analyzed_at=analyzed_at,
                fetched_at=now.isoformat(timespec="seconds"),
                store=self.store,
                grader=self.health_grader,
            )
            self._clear_failure(code)
            return snapshot
        except Exception as error:
            self._mark_failure(code, now)
            reason = f"基本面更新失败：{error}"
            missing.append(reason)
            return cached

    def _prepare_one(
        self,
        position: Mapping[str, Any],
        technical_by_code: Mapping[str, Any],
        now: datetime,
    ) -> HoldingAssessmentInput:
        code = str(position.get("code", "") or "")
        name = str(position.get("name", "") or code)
        technical = dict(technical_by_code.get(code) or {})
        entry_info = dict(technical.get("entry_structure") or {})
        for key in ("trend_assessment", "high_position", "trade_permissions"):
            if key not in technical and key in entry_info:
                technical[key] = entry_info[key]
        missing: List[str] = []
        try:
            history = self.history_fetcher(code, data_length=1250)
            if not isinstance(history, pd.DataFrame):
                history = pd.DataFrame(history or [])
        except Exception as error:
            history = pd.DataFrame()
            missing.append(f"长周期行情获取失败：{error}")
        fundamental = self._fundamental(code, name, now, missing)
        price = _finite(technical.get("price"), _finite(position.get("price")))
        return HoldingAssessmentInput(
            code=code,
            name=name,
            quantity=_finite(position.get("quantity")),
            cost=_finite(position.get("cost")),
            price=price,
            total_capital=_finite(position.get("total_capital")),
            available_capital=_optional_capital(position.get("available_capital")),
            max_position_pct=_finite(position.get("max_position_pct"), 20.0),
            daily_history=history,
            technical=dict(technical),
            fundamental=fundamental,
            missing=tuple(missing),
            initial_entry_pct=_finite(position.get("initial_entry_pct"), 5.0),
        )

    def prepare_inputs(
        self,
        positions,
        technical_by_code: Mapping[str, Any],
        now: datetime,
    ) -> List[HoldingAssessmentInput]:
        holdings = self._positions(positions)
        if isinstance(positions, Mapping):
            defaults = {
                "total_capital": positions.get("total_capital"),
                "available_capital": positions.get("available_capital"),
                "max_position_pct": positions.get("max_position_pct", 20),
                "initial_entry_pct": positions.get("initial_entry_pct", 5),
            }
            holdings = [
                {**defaults, **position}
                for position in holdings
            ]
        results: Dict[int, HoldingAssessmentInput] = {}
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {
                executor.submit(self._prepare_one, position, technical_by_code, now): index
                for index, position in enumerate(holdings)
            }
            for future in as_completed(futures):
                index = futures[future]
                position = holdings[index]
                try:
                    results[index] = future.result()
                except Exception as error:
                    code = str(position.get("code", "") or "")
                    results[index] = HoldingAssessmentInput(
                        code=code,
                        name=str(position.get("name", "") or code),
                        quantity=_finite(position.get("quantity")),
                        cost=_finite(position.get("cost")),
                        price=_finite(position.get("price")),
                        total_capital=_finite(position.get("total_capital")),
                        available_capital=_optional_capital(
                            position.get("available_capital")
                        ),
                        max_position_pct=_finite(position.get("max_position_pct"), 20),
                        daily_history=pd.DataFrame(),
                        technical=dict(technical_by_code.get(code) or {}),
                        fundamental=self.store.load(code),
                        missing=(f"加仓数据准备失败：{error}",),
                        initial_entry_pct=_finite(
                            position.get("initial_entry_pct"), 5.0
                        ),
                    )
        return [results[index] for index in range(len(holdings))]
