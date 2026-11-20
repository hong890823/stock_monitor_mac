"""持久化 macOS 菜单栏应用已提交的提醒历史。"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping


class AlertHistoryStore:
    VERSION = 1
    MAX_RECORDS = 500

    def __init__(self, path, max_records=None):
        self.path = Path(path)
        self.max_records = max_records or self.MAX_RECORDS
        self._lock = threading.Lock()

    def load(self):
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            if payload.get("version") != self.VERSION:
                return []
            records = payload.get("records")
            return [item for item in records if isinstance(item, dict)] if isinstance(records, list) else []
        except (OSError, ValueError, TypeError):
            return []

    def record(self, payload: Mapping[str, Any]):
        row = {key: value for key, value in dict(payload).items() if value is not None}
        row.setdefault("id", f"alert-{datetime.now().timestamp():.6f}")
        row.setdefault("at", datetime.now().isoformat(timespec="seconds"))
        with self._lock:
            records = self.load()
            records.append(row)
            records = records[-self.max_records:]
            self._atomic_save(records)
        return row

    def _atomic_save(self, records):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent,
                prefix=".alert_history.", suffix=".tmp", delete=False,
            ) as handle:
                temp_path = handle.name
                json.dump(
                    {"version": self.VERSION, "records": records},
                    handle, ensure_ascii=False, allow_nan=False, indent=2,
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
            temp_path = None
        finally:
            if temp_path and os.path.exists(temp_path):
                os.unlink(temp_path)
