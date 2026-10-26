#!/usr/bin/env python3
"""板块强度历史的稳定 JSON 编解码。"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, Iterable, List, Mapping, Optional, Union

from mainline_strength import SectorStrengthDay, SectorStrengthPoint, SectorType


def _finite(value: Any) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _point_payload(point: SectorStrengthPoint) -> Dict[str, Any]:
    payload = {
        "sector_type": point.sector_type.value,
        "name": str(point.name),
        "code": str(point.code),
        "date": str(point.date)[:10],
    }
    for key in ("change_pct", "change_rank_pct", "turnover_rank_pct", "main_net_ratio_pct"):
        value = _finite(getattr(point, key))
        if value is not None:
            payload[key] = value
    return payload


class SectorStrengthHistoryJson:
    @staticmethod
    def encode(days: Iterable[SectorStrengthDay]) -> str:
        by_date: Dict[str, SectorStrengthDay] = {}
        for day in days or ():
            if isinstance(day, SectorStrengthDay):
                by_date[str(day.date)[:10]] = day
        payload = [
            {
                "date": date,
                "points": [_point_payload(point) for point in by_date[date].points],
            }
            for date in sorted(by_date)[-10:]
        ]
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)

    @staticmethod
    def decode(raw: Union[str, bytes, None, Iterable[Mapping[str, Any]]]) -> List[SectorStrengthDay]:
        if raw is None:
            return []
        try:
            payload = json.loads(raw) if isinstance(raw, (str, bytes)) else list(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return []
        if not isinstance(payload, list):
            return []
        result = []
        for row in payload[-10:]:
            if not isinstance(row, Mapping):
                continue
            date = str(row.get("date") or "")[:10]
            if not date:
                continue
            points = []
            for item in row.get("points") or []:
                if not isinstance(item, Mapping):
                    continue
                try:
                    sector_type = SectorType(str(item.get("sector_type")))
                except ValueError:
                    sector_type = SectorType.INDUSTRY
                points.append(SectorStrengthPoint(
                    sector_type=sector_type,
                    name=str(item.get("name") or ""),
                    code=str(item.get("code") or ""),
                    date=date,
                    change_pct=_finite(item.get("change_pct")),
                    change_rank_pct=_finite(item.get("change_rank_pct")),
                    turnover_rank_pct=_finite(item.get("turnover_rank_pct")),
                    main_net_ratio_pct=_finite(item.get("main_net_ratio_pct")),
                ))
            result.append(SectorStrengthDay(date, tuple(points)))
        return result


class SectorStrengthHistoryStore:
    def __init__(self, path: Union[str, Path]):
        self.path = Path(path)
        self.days: List[SectorStrengthDay] = []
        self.load_error = None
        if self.path.exists():
            try:
                self.days = SectorStrengthHistoryJson.decode(
                    self.path.read_text(encoding="utf-8")
                )
            except (OSError, UnicodeError) as error:
                self.load_error = str(error)

    def upsert(self, day: SectorStrengthDay) -> None:
        if not isinstance(day, SectorStrengthDay):
            raise TypeError("板块强度快照类型无效")
        date = str(day.date)[:10]
        previous = list(self.days)
        self.days = [
            item for item in self.days if str(item.date)[:10] != date
        ] + [day]
        self.days = self.days[-10:]
        try:
            self._save()
        except Exception:
            self.days = previous
            raise

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=".sector-strength.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                temp_path = handle.name
                handle.write(SectorStrengthHistoryJson.encode(self.days))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
        finally:
            if temp_path and os.path.exists(temp_path):
                os.unlink(temp_path)
