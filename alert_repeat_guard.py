#!/usr/bin/env python3
"""等待类信号（TRADE_WAIT）的重复抑制：同一只股票的等待文案未变化时不重复提醒。

当前仅用于 stock_menubar 的 TRADE_WAIT 去重（等待提示会在每个轮询周期
重新评估，若不抑制会连发）；其余盘中信号由跃迁状态（triggered / pending /
冷却）自身抑制，不经过本守卫。上下文重置时调用 clear 解除抑制。
"""

from __future__ import annotations

from typing import Any, Dict, Hashable


class AlertRepeatGuard:
    def __init__(self) -> None:
        self._last: Dict[str, Hashable] = {}

    def accept(self, code: str, signature: Any) -> bool:
        key = str(code)
        current = self._last.get(key)
        if current == signature:
            return False
        self._last[key] = signature
        return True

    def clear(self, code: str) -> None:
        self._last.pop(str(code), None)
