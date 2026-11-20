"""按实际持仓派生分仓数量，独立保存用户选择的底仓目标。"""

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import tempfile


def _share_count(value):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("股数必须是非负整数") from error
    if isinstance(value, bool) or not math.isfinite(number) or number < 0 or not number.is_integer():
        raise ValueError("股数必须是非负整数")
    return int(number)


def _validate_policy(policy):
    if not isinstance(policy, dict) or policy.get("mode") not in ("core_rolling", "risk"):
        raise ValueError("分仓模式无效")
    target = _share_count(policy.get("core_target"))
    if target % 100:
        raise ValueError("底仓目标须为100股的整数倍（可填0）")
    if policy["mode"] == "risk" and target != 0:
        raise ValueError("风险观察模式不能设置底仓目标")
    return {"mode": policy["mode"], "core_target": target}


def _normalize_code(code):
    normalized = str(code or "").strip().lower()
    if not re.fullmatch(r"(?:sh|sz|bj)\d{6}", normalized):
        raise ValueError("股票代码无效")
    return normalized


@dataclass(frozen=True)
class PositionAllocation:
    core: int
    rolling: int
    risk: int
    core_target: int
    configured: bool = True

    def label(self):
        quantities = f"底仓{self.core:,}股 · 滚动仓{self.rolling:,}股 · 风险观察仓{self.risk:,}股"
        if not self.configured:
            return f"分仓未设置（暂列观察） · {quantities}"
        return quantities


def allocate_position(quantity, policy=None):
    quantity = _share_count(quantity)
    if policy is None:
        return PositionAllocation(0, 0, quantity, 0, configured=False)
    policy = _validate_policy(policy)
    if policy["mode"] == "risk":
        return PositionAllocation(0, 0, quantity, 0)
    core = min(quantity, policy["core_target"])
    return PositionAllocation(core, quantity - core, 0, policy["core_target"])


def recommend_position_allocation(position, assessment=None):
    """Recommend a conservative core/rolling split from explainable risk evidence.

    A missing assessment fails closed to risk observation. The recommendation is
    advisory only; it never changes the stored user policy automatically.
    """
    try:
        quantity = _share_count((position or {}).get("quantity", 0))
    except ValueError:
        return {
            "mode": "risk", "core_target": 0, "rolling_target": 0,
            "risk_target": 0, "ratio": 0.0, "tier": "invalid",
            "reason": "持仓数量无效，暂不生成分仓建议",
        }
    name = str((position or {}).get("name") or (position or {}).get("code") or "该股票")
    if quantity <= 0:
        return {
            "mode": "risk", "core_target": 0, "rolling_target": 0,
            "risk_target": 0, "ratio": 0.0, "tier": "empty",
            "reason": "当前没有持仓，等待重新持有后再评估",
        }
    if not isinstance(assessment, dict):
        return {
            "mode": "risk", "core_target": 0, "rolling_target": 0,
            "risk_target": quantity, "ratio": 0.0, "tier": "unverified",
            "reason": "等待完整分析，不提前设定长期底仓",
        }

    evidence = assessment.get("priority_evidence") or {}
    continuation = str(assessment.get("continuation_state") or "").upper()
    fundamental = str(assessment.get("fundamental_level") or "").upper()
    state = str(assessment.get("state") or "").upper()
    structural = bool(assessment.get("structural_risk")) or continuation in {
        "BREAK_DEFENSE", "DISTRIBUTION_RISK",
    }
    trend_weak = bool(assessment.get("trend_weak")) or int(assessment.get("closes_below_ma20") or 0) >= 3
    high_risk = bool(assessment.get("high_risk"))
    relative = assessment.get("relative_strength")
    try:
        relative = float(relative)
    except (TypeError, ValueError):
        relative = None
    is_st = name.upper().startswith("ST") or "ST" in name.upper()[:3]
    exit_triggered = bool(evidence.get("exit_triggered"))
    risk_confirmed = bool(evidence.get("risk_confirmed"))
    if is_st or exit_triggered or state in {"EXIT", "REDUCE"} or (risk_confirmed and high_risk):
        return {
            "mode": "risk", "core_target": 0, "rolling_target": 0,
            "risk_target": quantity, "ratio": 0.0, "tier": "risk",
            "reason": "存在高风险或退出级证据，不预设长期底仓，也不自动接回",
        }
    if fundamental == "ALERT" and (structural or trend_weak):
        return {
            "mode": "risk", "core_target": 0, "rolling_target": 0,
            "risk_target": quantity, "ratio": 0.0, "tier": "risk",
            "reason": "基本面警示叠加结构转弱，先列风险观察",
        }

    if structural and relative is not None and relative >= 2:
        ratio, tier, reason = 0.35, "defensive_core", "结构转弱但相对大盘仍有韧性，保留较小底仓"
    elif structural:
        ratio, tier, reason = 0.30, "defensive_core", "结构转弱，底仓控制在较低比例，余量仅作滚动观察"
    elif not trend_weak and relative is not None and relative >= 5:
        ratio, tier, reason = 0.65, "core", "趋势未明显转弱且相对大盘较强，保留较高核心仓"
    elif not trend_weak:
        ratio, tier, reason = 0.50, "balanced", "趋势尚可但强度证据一般，底仓与滚动仓均衡分配"
    else:
        ratio, tier, reason = 0.40, "cautious", "趋势偏弱但未达到风险观察条件，降低底仓并保留滚动空间"
    core_target = min(quantity, int(quantity * ratio) // 100 * 100)
    if core_target == 0 and quantity >= 100:
        core_target = 100
    return {
        "mode": "core_rolling", "core_target": core_target,
        "rolling_target": quantity - core_target, "risk_target": 0,
        "ratio": core_target / quantity if quantity else 0.0,
        "tier": tier, "reason": reason,
    }


class PositionAllocationStore:
    def __init__(self, path):
        self.path = Path(path)
        self.policies = {}
        self.load_error = ""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("policies"), dict):
                raise ValueError("分仓配置结构或版本无效")
            policies = {}
            for code, policy in data["policies"].items():
                normalized = _normalize_code(code)
                if normalized in policies:
                    raise ValueError("分仓配置含重复股票")
                policies[normalized] = _validate_policy(policy)
            self.policies = policies
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError, ValueError) as error:
            self.load_error = f"分仓配置读取失败：{error}；请检查 {self.path}，暂不覆盖原文件"

    def get_policy(self, code):
        policy = self.policies.get(str(code or "").strip().lower())
        return dict(policy) if policy is not None else None

    def set_policy(self, code, policy):
        if self.load_error:
            raise ValueError(self.load_error)
        code = _normalize_code(code)
        policy = _validate_policy(policy)
        policies = dict(self.policies)
        policies[code] = policy
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent,
                prefix=".allocations.", suffix=".tmp", delete=False,
            ) as handle:
                temp_path = handle.name
                json.dump({"version": 1, "policies": policies}, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, self.path)
            self.policies = policies
        finally:
            if temp_path and os.path.exists(temp_path):
                os.unlink(temp_path)
