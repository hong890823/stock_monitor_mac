#!/usr/bin/env python3
"""统一技术评估的稳定 JSON 快照。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, Iterable, List, Mapping, Optional, Union

from multi_timeframe_trend import PeriodTrend
from technical_assessment import TechnicalAssessment


@dataclass(frozen=True)
class TechnicalTrendSnapshot:
    code: str
    name: str
    as_of: str
    technical_score: int
    trend_points: int
    structure_points: int
    momentum_points: int
    risk_points: int
    weekly_trend: PeriodTrend
    monthly_trend: PeriodTrend
    trend_weak: bool
    allows_add_position: bool
    primary_advice: str
    advice_reason: str

    @classmethod
    def from_assessment(
        cls,
        code: str,
        name: str,
        as_of: str,
        assessment: TechnicalAssessment,
        weekly_trend: PeriodTrend,
        monthly_trend: PeriodTrend,
    ) -> "TechnicalTrendSnapshot":
        return cls(
            code=str(code),
            name=str(name),
            as_of=str(as_of),
            technical_score=int(assessment.technical_score),
            trend_points=int(assessment.trend_points),
            structure_points=int(assessment.structure_points),
            momentum_points=int(assessment.momentum_points),
            risk_points=int(assessment.risk_points),
            weekly_trend=PeriodTrend(weekly_trend),
            monthly_trend=PeriodTrend(monthly_trend),
            trend_weak=bool(assessment.trend_weak),
            allows_add_position=bool(assessment.allows_add_position),
            primary_advice=str(assessment.primary_advice),
            advice_reason=str(assessment.reason),
        )

    @property
    def summary(self) -> str:
        return (
            f"技术 {self.technical_score}/100｜周K{self.weekly_trend.value}｜"
            f"月K{self.monthly_trend.value}"
        )

    @property
    def evidence_summary(self) -> str:
        return (
            f"趋势 {self.trend_points}/35｜均线结构 {self.structure_points}/25｜"
            f"量价动量 {self.momentum_points}/20｜风险控制 {self.risk_points}/20"
        )


class TechnicalTrendSnapshotJson:
    @staticmethod
    def encode(snapshots: Iterable[TechnicalTrendSnapshot]) -> str:
        rows = []
        for snapshot in sorted(snapshots, key=lambda item: item.code):
            rows.append({
                "code": snapshot.code,
                "name": snapshot.name,
                "as_of": snapshot.as_of,
                "technical_score": snapshot.technical_score,
                "trend_points": snapshot.trend_points,
                "structure_points": snapshot.structure_points,
                "momentum_points": snapshot.momentum_points,
                "risk_points": snapshot.risk_points,
                "weekly_trend": snapshot.weekly_trend.value,
                "monthly_trend": snapshot.monthly_trend.value,
                "trend_weak": snapshot.trend_weak,
                "allows_add_position": snapshot.allows_add_position,
                "primary_advice": snapshot.primary_advice,
                "advice_reason": snapshot.advice_reason,
            })
        return json.dumps(rows, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def decode(raw: Union[str, bytes, None, Iterable[Mapping[str, Any]]]) -> List[TechnicalTrendSnapshot]:
        if raw is None:
            return []
        try:
            payload = json.loads(raw) if isinstance(raw, (str, bytes)) else list(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return []
        if not isinstance(payload, list):
            return []
        result = []
        for row in payload:
            if not isinstance(row, Mapping):
                continue
            code = str(row.get("code") or "").strip()
            if not code:
                continue
            try:
                result.append(TechnicalTrendSnapshot(
                    code=code,
                    name=str(row.get("name") or ""),
                    as_of=str(row.get("as_of") or ""),
                    technical_score=int(row.get("technical_score") or 0),
                    trend_points=int(row.get("trend_points") or 0),
                    structure_points=int(row.get("structure_points") or 0),
                    momentum_points=int(row.get("momentum_points") or 0),
                    risk_points=int(row.get("risk_points") or 0),
                    weekly_trend=TechnicalTrendSnapshotJson._trend(row.get("weekly_trend")),
                    monthly_trend=TechnicalTrendSnapshotJson._trend(row.get("monthly_trend")),
                    trend_weak=bool(row.get("trend_weak") or False),
                    allows_add_position=bool(row.get("allows_add_position") or False),
                    primary_advice=str(row.get("primary_advice") or "暂无操作建议，等待重新计算"),
                    advice_reason=str(row.get("advice_reason") or "旧缓存未包含评分依据，等待重新计算"),
                ))
            except (TypeError, ValueError):
                continue
        return sorted(result, key=lambda item: item.code)

    @staticmethod
    def _trend(value: Any) -> PeriodTrend:
        try:
            return PeriodTrend(str(value))
        except ValueError:
            return PeriodTrend.MISSING


class TechnicalTrendSnapshotStore:
    def __init__(self, path: Union[str, Path]):
        self.path = Path(path)
        self.error: Optional[str] = None

    def save(self, snapshots: Union[Mapping[str, TechnicalTrendSnapshot], Iterable[TechnicalTrendSnapshot]]) -> None:
        values = snapshots.values() if isinstance(snapshots, Mapping) else snapshots
        payload = TechnicalTrendSnapshotJson.encode(values)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self.path.parent),
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                handle.write(payload)
                temp_path = Path(handle.name)
            os.replace(str(temp_path), str(self.path))
            self.error = None
        except OSError as error:
            self.error = str(error)
            if temp_path is not None:
                try:
                    temp_path.unlink()
                except OSError:
                    pass
            raise

    def load(self) -> List[TechnicalTrendSnapshot]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self.error = None
            return []
        except OSError as error:
            self.error = str(error)
            return []
        result = TechnicalTrendSnapshotJson.decode(raw)
        self.error = None if result or not raw.strip() else "技术快照缓存为空"
        return result
