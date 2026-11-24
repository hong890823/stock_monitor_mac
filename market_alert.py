#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""大盘预警系统（优化版）

参考 Android 版优化建议，重点改进：
1. 通知合并：同一轮行情只发一条汇总通知
2. 重新武装：指数反弹后恢复预警能力
3. 量能基线：使用同时段历史数据，避免时间分布误判
4. 确认轮次：连续两轮确认，减少瞬时波动误报
5. 数据校验：过滤异常数据（价格为0、时间戳异常等）
6. 信号语义：反弹改为"弱势反抽观察"，不暗示买入

核心原则：
预警系统的重点不是尽可能多地发通知，而是在真正值得用户注意时发出一条清晰、可执行的通知。
"""

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from typing import Dict, List, Optional, Tuple, Set
from collections import defaultdict

from gap_fade_policy import evaluate_gap_fade, index_message, trading_minutes_since_open


class AlertLevel(Enum):
    """预警级别（按严重程度递增）"""
    INFO = "info"        # 提示（弱势反抽观察）
    WARNING = "warning"  # 转弱（市场明显走弱）
    DANGER = "danger"    # 风险（需要控制仓位）
    CRASH = "crash"      # 严重风险（系统性风险）


@dataclass
class MarketAlert:
    """预警事件"""
    level: AlertLevel
    title: str
    body: str
    icon: str
    index_name: str
    change_pct: float
    timestamp: datetime
    alert_type: str  # 'absolute' | 'speed' | 'volume' | 'recovery' | 'correlation'
    extra_info: Dict = field(default_factory=dict)


@dataclass
class IndexSnapshot:
    """指数快照"""
    code: str
    name: str
    price: float
    change_pct: float
    volume: float  # 成交额（亿）
    timestamp: datetime
    # 高开低走判定所需；旧调用方/测试不传时保持 None，不改变原预警行为。
    open_price: Optional[float] = None
    prev_close: Optional[float] = None
    high_price: Optional[float] = None


@dataclass
class AlertState:
    """预警状态跟踪"""
    level_triggered: Set[str] = field(default_factory=set)  # 已触发的级别
    last_trigger_time: Optional[datetime] = None
    confirm_count: int = 0  # 连续确认计数
    pending_level: Optional[AlertLevel] = None  # 待确认的级别
    day_low: float = float('inf')
    day_high: float = float('-inf')
    armed: bool = True  # 是否处于武装状态（可触发预警）
    last_alert_pct: Optional[float] = None  # 上次提醒时的跌幅，用于继续下探时再提醒
    last_speed_slot: Optional[datetime] = None
    speed_streak: int = 0
    speed_volume_pending: Optional[Dict] = None


class MarketAlertEngine:
    """大盘预警引擎（优化版）"""

    def __init__(self, config: Optional[Dict] = None):
        self.config = config or {}

        # ── 绝对跌幅阈值（分级） ──
        self.absolute_thresholds = self.config.get('absolute_thresholds', {
            AlertLevel.WARNING: -0.8,   # 转弱：-0.8%
            AlertLevel.DANGER: -1.2,     # 风险：-1.2%
            AlertLevel.CRASH: -2.5,      # 严重风险：-2.5%
        })

        # ── 速度预警阈值（5分钟窗口） ──
        self.speed_thresholds = self.config.get('speed_thresholds', {
            AlertLevel.WARNING: -0.5,
            AlertLevel.DANGER: -0.8,
            AlertLevel.CRASH: -1.2,
        })
        self.speed_observation_threshold = self.config.get(
            'speed_observation_threshold', -0.3
        )
        self.speed_volume_confirm_ratio = self.config.get(
            'speed_volume_confirm_ratio', 1.5
        )
        # 急跌确认的"未企稳"门槛：上一窗挂起 pending 后，下一窗跌幅仍
        # 需 ≤ 该值才算急跌延续（默认 -0.1%）；高于它视为已企稳。
        self.speed_continuation_min_pct = self.config.get(
            'speed_continuation_min_pct', -0.1
        )
        self.speed_window = self.config.get('speed_window', 300)  # 5分钟

        # ── 量能阈值（相对同时段基线） ──
        self.volume_thresholds = self.config.get('volume_thresholds', {
            1.5: '放量',
            2.0: '巨量',
            3.0: '天量',
        })

        # ── 反弹（弱势反抽）阈值 ──
        self.recovery_threshold = self.config.get('recovery_threshold', 0.5)
        self.recovery_min_drop = self.config.get('recovery_min_drop', -0.8)  # 此前至少跌0.8%

        # ── 多指数共振条件 ──
        # 与默认值合并，允许用户只覆盖个别键；默认值与历史硬编码行为一致。
        self.correlation_conditions = {
            'min_falling_count': 2,      # 至少2个指数下跌
            'min_falling_pct': -0.8,     # 每个跌幅至少-0.8%
            'min_avg_pct': -0.7,         # 平均跌幅至少-0.7%
            'severe_single_pct': -1.2,   # 或单个指数跌幅达-1.2%
        }
        self.correlation_conditions.update(
            self.config.get('correlation_conditions') or {}
        )

        # ── 重新武装阈值 ──
        self.rearm_threshold = self.config.get('rearm_threshold', -0.6)

        # ── 继续下探重复提醒步长（已触发后每再跌这么多就再提醒一次）──
        self.realert_step = self.config.get('realert_step', -0.5)

        # ── 确认轮次 ──
        self.confirm_rounds = self.config.get('confirm_rounds', 2)  # 需要连续2轮确认

        # ── 状态跟踪 ──
        self._history: Dict[str, List[IndexSnapshot]] = {}  # code -> [snapshots]
        self._states: Dict[str, AlertState] = {}  # code -> AlertState
        self._volume_intervals: Dict[str, List[Tuple[datetime, float]]] = defaultdict(
            list
        )
        self._volume_check_cache: Dict[Tuple[str, datetime], Optional[Dict]] = {}
        self._correlation_triggered_today = False
        self._speed_correlation_triggered_slots: Set[datetime] = set()
        self._last_speed_check: Dict[str, datetime] = {}
        self._pending_alerts: List[MarketAlert] = []  # 待合并的通知
        # 每只指数当日只报一次高开低走（反弹后重新高开低走另行重置）
        self._gap_fade_triggered: Set[str] = set()

        # 速度检测节流
        self._speed_check_interval = 60  # 每分钟最多检测一次

    def update(self, snapshot: IndexSnapshot) -> List[MarketAlert]:
        """更新指数数据并返回待发送的预警（需要调用 flush_alerts 获取合并通知）"""
        # ── 数据校验 ──
        if not self._validate_snapshot(snapshot):
            return []

        code = snapshot.code

        # 初始化状态
        if code not in self._states:
            self._states[code] = AlertState()

        state = self._states[code]

        # 更新历史
        if code not in self._history:
            self._history[code] = []
        self._history[code].append(snapshot)

        # 保留最近1小时
        cutoff = snapshot.timestamp - timedelta(hours=1)
        self._history[code] = [s for s in self._history[code] if s.timestamp >= cutoff]

        # 更新日内高低点
        state.day_low = min(state.day_low, snapshot.price)
        state.day_high = max(state.day_high, snapshot.price)

        # ── 检查重新武装 ──
        self._check_rearm(snapshot, state)

        # ── 各维度检测 ──
        alerts = []

        # 1. 绝对跌幅（需要确认轮次）
        abs_alert = self._check_absolute_alert(snapshot, state)
        if abs_alert:
            alerts.append(abs_alert)

        # 2. 速度预警
        speed_alert = self._check_speed_alert(snapshot, state)
        if speed_alert:
            alerts.append(speed_alert)

        # 3. 量能确认（作为附加信息，不单独触发）
        volume_info = self._check_volume(snapshot)

        # 4. 高开低走（指数级）
        gap_fade_alert = self._check_gap_fade(snapshot)
        if gap_fade_alert:
            alerts.append(gap_fade_alert)

        # 5. 弱势反抽观察
        recovery_alert = self._check_recovery(snapshot, state)
        if recovery_alert:
            alerts.append(recovery_alert)

        # 将量能信息附加到已有预警
        if volume_info and alerts:
            for alert in alerts:
                if 'volume_label' not in alert.extra_info:
                    alert.extra_info['volume_label'] = volume_info['label']
                    alert.extra_info['volume_ratio'] = volume_info['ratio']
                    alert.body += (
                        f"\n📊 {volume_info['label']}下跌"
                        f"（{volume_info['ratio']:.1f}倍）"
                    )

        # 加入待合并队列
        self._pending_alerts.extend(alerts)

        return alerts

    def _validate_snapshot(self, snapshot: IndexSnapshot) -> bool:
        """校验数据有效性"""
        # 价格为0或负数
        if snapshot.price <= 0:
            return False

        # 时间戳异常
        if snapshot.timestamp > datetime.now() + timedelta(minutes=5):
            return False

        # 检查时间戳倒退
        code = snapshot.code
        if code in self._history and self._history[code]:
            last_ts = self._history[code][-1].timestamp
            if snapshot.timestamp < last_ts:
                return False

        # 单次价格跳变过大（>5%）且没有其他指数配合时，可能是异常数据
        if code in self._history and self._history[code]:
            last_price = self._history[code][-1].price
            if last_price > 0:
                change = abs(snapshot.price - last_price) / last_price
                if change > 0.05:  # 5%跳变
                    return False

        return True

    def _check_rearm(self, snapshot: IndexSnapshot, state: AlertState):
        """指数反弹到 rearm_threshold 以上时，清除已触发状态，恢复预警能力。

        注意：旧实现用 `if not state.armed` 作为前提，但 armed 初始为 True 且
        全代码从未置 False，导致 level_triggered 永远不会被清空——
        同级别预警全天只能报一次，后续再怎么跌都静默。这里改为只要有已触发
        状态就清空。
        """
        if snapshot.change_pct >= self.rearm_threshold:
            if state.level_triggered or not state.armed:
                state.armed = True
                for level in (AlertLevel.WARNING, AlertLevel.DANGER, AlertLevel.CRASH):
                    state.level_triggered.discard(level.value)
                state.confirm_count = 0
                state.pending_level = None
                state.last_alert_pct = None

    def _check_gap_fade(self, snapshot: IndexSnapshot) -> Optional[MarketAlert]:
        """指数高开低走：高开 → 跌破开盘价 → 从日高明显回落。

        与绝对跌幅/5分钟急跌相互独立：高开低走往往发生在指数仍为红盘时，
        只盯跌幅阈值会整段静默。每只指数当日只报一次，避免同一走势刷屏。
        """
        code = snapshot.code
        if code in self._gap_fade_triggered:
            return None
        finding = evaluate_gap_fade(
            open_price=snapshot.open_price,
            prev_close=snapshot.prev_close,
            high_price=snapshot.high_price,
            price=snapshot.price,
            session_minutes=trading_minutes_since_open(snapshot.timestamp),
            holding=False,
        )
        if finding is None:
            return None
        self._gap_fade_triggered.add(code)
        title, body, _ = index_message(snapshot.name, finding)
        level = AlertLevel.DANGER if finding.severity == "danger" else AlertLevel.WARNING
        return MarketAlert(
            level=level,
            title=title,
            body=body,
            icon='📉',
            index_name=snapshot.name,
            change_pct=snapshot.change_pct,
            timestamp=snapshot.timestamp,
            alert_type='gap_fade',
            extra_info={
                'trigger_index': snapshot.name,
                'gap_up_pct': finding.gap_up_pct,
                'fade_pct': finding.fade_pct,
                'gain_pct': finding.gain_pct,
            },
        )

    def _check_absolute_alert(
        self, snapshot: IndexSnapshot, state: AlertState
    ) -> Optional[MarketAlert]:
        """检查绝对跌幅预警（带确认轮次）"""
        change_pct = snapshot.change_pct

        # 确定当前应触发的最高级别
        target_level = None
        for level in [AlertLevel.CRASH, AlertLevel.DANGER, AlertLevel.WARNING]:
            if change_pct <= self.absolute_thresholds[level]:
                target_level = level
                break

        if target_level is None:
            # 未达到任何阈值，重置确认计数
            state.confirm_count = 0
            state.pending_level = None
            return None

        # 检查是否已武装
        if not state.armed:
            return None

        # 检查是否已触发过该级别（或更高级别）
        level_order = [AlertLevel.WARNING, AlertLevel.DANGER, AlertLevel.CRASH]
        current_idx = level_order.index(target_level)

        # 检查是否已触发过该级别或更高级别
        already_triggered = any(
            level_order[i].value in state.level_triggered
            for i in range(current_idx, len(level_order))
        )
        if already_triggered:
            # 已经提醒过同级别/更高级别，但若继续大幅下探，必须再喊一次。
            # 否则会出现「13:24 敲完 CRASH，之后一路砸到 -3.9% 却全程静默」。
            if state.last_alert_pct is None:
                return None
            prev_pct = state.last_alert_pct
            if change_pct - prev_pct > self.realert_step:
                return None
            state.last_alert_pct = change_pct
            return self._make_continuation_alert(
                snapshot, target_level, change_pct, prev_pct
            )

        # 如果是升级（触发更高级别），清除低级别状态
        for i in range(current_idx):
            state.level_triggered.discard(level_order[i].value)

        # 确认轮次检查
        if target_level == AlertLevel.WARNING:
            # WARNING 需要连续两轮确认
            if state.pending_level == target_level:
                state.confirm_count += 1
            else:
                state.pending_level = target_level
                state.confirm_count = 1

            if state.confirm_count < self.confirm_rounds:
                return None
        else:
            # DANGER 和 CRASH 单轮触发
            pass

        # 触发预警
        state.level_triggered.add(target_level.value)
        state.confirm_count = 0
        state.pending_level = None

        icon = {
            AlertLevel.WARNING: '📉',
            AlertLevel.DANGER: '🚨',
            AlertLevel.CRASH: '🛑',
        }[target_level]

        title = {
            AlertLevel.WARNING: '转弱提醒',
            AlertLevel.DANGER: '跌幅风险',
            AlertLevel.CRASH: '严重下跌',
        }[target_level]

        # 构建正文（包含所有主要指数）
        indices_text = self._format_indices_snapshot()

        # 记录本次提醒时的跌幅，用于后续"继续下探"时再次提醒
        state.last_alert_pct = change_pct

        return MarketAlert(
            level=target_level,
            title=f"{icon} {snapshot.name} {title}",
            body=f"{indices_text}\n指数跌幅达到预警阈值，请核对风险位。",
            icon=icon,
            index_name=snapshot.name,
            change_pct=change_pct,
            timestamp=snapshot.timestamp,
            alert_type='absolute',
            extra_info={
                'trigger_index': snapshot.name,
                'threshold': self.absolute_thresholds[target_level],
            },
        )

    def _make_continuation_alert(
        self, snapshot: IndexSnapshot, level: AlertLevel,
        change_pct: float, prev_pct: float,
    ) -> MarketAlert:
        """已触发过该级别后继续下探时的再次提醒。

        首次提醒负责"报状态"，这里负责"报恶化"，让用户知道情况比上次更糟，
        而不是在暴跌加深的过程中全程听不到任何声音。
        """
        icon = {
            AlertLevel.WARNING: '📉',
            AlertLevel.DANGER: '🚨',
            AlertLevel.CRASH: '🛑',
        }[level]

        title = {
            AlertLevel.WARNING: '继续走弱',
            AlertLevel.DANGER: '风险加剧',
            AlertLevel.CRASH: '仍在下探',
        }[level]

        indices_text = self._format_indices_snapshot()
        worst = self._worst_snapshot()
        worst_text = f"最弱指数：{worst.name} {worst.change_pct:+.2f}%" if worst else ""

        return MarketAlert(
            level=level,
            title=f"{icon} {snapshot.name} {title}",
            body=(
                f"{indices_text}\n"
                + (f"{worst_text}\n" if worst_text else "")
                + f"{snapshot.name}较上次提醒（{prev_pct:+.2f}%）再跌 "
                f"{change_pct - prev_pct:+.2f}%，当前 {change_pct:+.2f}%，仍在创新低。\n"
                f"请立即核对持仓止损位，不要在下跌途中抄底加仓。"
            ),
            icon=icon,
            index_name=worst.name if worst else '大盘',
            change_pct=worst.change_pct if worst else change_pct,
            timestamp=snapshot.timestamp,
            alert_type='continue',
            extra_info={
                'trigger_index': snapshot.name,
                'is_continuation': True,
            },
        )

    def _level_for_pct(self, change_pct: float) -> Optional[AlertLevel]:
        """按绝对跌幅阈值反推应报级别；用于合并通知与标题对齐。"""
        for level in (AlertLevel.CRASH, AlertLevel.DANGER, AlertLevel.WARNING):
            if change_pct <= self.absolute_thresholds[level] + 1e-9:
                return level
        return None

    def _worst_snapshot(self) -> Optional[IndexSnapshot]:
        """当前跌幅最深的指数快照。"""
        worst = None
        for history in self._history.values():
            if history:
                s = history[-1]
                if worst is None or s.change_pct < worst.change_pct:
                    worst = s
        return worst

    def _speed_window_change(self, snapshot: IndexSnapshot) -> Optional[float]:
        now = snapshot.timestamp
        target_time = now - timedelta(seconds=self.speed_window)
        history = self._history.get(snapshot.code, [])
        old_snapshot = None
        for item in history:
            if item.timestamp <= target_time:
                old_snapshot = item
        if old_snapshot is None or old_snapshot.price <= 0:
            return None
        time_diff = (now - old_snapshot.timestamp).total_seconds()
        if time_diff < self.speed_window * 0.8:
            return None
        # 午休/断网/睡眠后的“跨中断涨跌”不是过去 5 分钟速度。
        if time_diff > self.speed_window * 1.2:
            return None
        return (snapshot.price - old_snapshot.price) / old_snapshot.price * 100

    @staticmethod
    def _speed_slot(timestamp: datetime) -> datetime:
        return timestamp.replace(
            minute=(timestamp.minute // 5) * 5,
            second=0,
            microsecond=0,
        )

    def _make_index_speed_alert(
        self,
        snapshot: IndexSnapshot,
        price_change: float,
        volume_info: Optional[Dict] = None,
    ) -> MarketAlert:
        # 级别映射（对齐文档语义）：文档约定 DANGER/CRASH 才走时效性打断
        # （置顶横幅 + 音效）。单指数急跌本质是风险的先行信号而非大盘
        # 风险本身，因此仅普通急跌档保持 WARNING（普通通知，不打断）；
        # 当 5 分钟跌幅达到 speed_thresholds 的 CRASH 值（默认 -1.2%，即
        # 文档的"严重风险/系统性风险"档）时才升到 CRASH 级别，让通知侧
        # 按 urgent 通道打断。介于 WARNING 与 CRASH 之间的跌幅不升
        # DANGER——单指数急跌不足以定性"大盘风险"，保守取 WARNING。
        if price_change <= self.speed_thresholds[AlertLevel.CRASH] + 1e-9:
            level = AlertLevel.CRASH
            icon = '🛑'
            title = f"🛑 {snapshot.name} 严重急跌"
            tail_text = "急跌幅度已达严重档，请立即核对风险位。"
        else:
            level = AlertLevel.WARNING
            icon = '⚠️'
            title = f"⚠️ {snapshot.name} 急跌风险"
            tail_text = "尚非大盘风险。"
        volume_text = ""
        extra_info = {
            'speed_pct_per_min': price_change / 5,
            'window_change': price_change,
            'scope': 'index',
        }
        if volume_info:
            volume_text = (
                f"，{volume_info['label']}且下个5分钟未企稳"
            )
            extra_info.update({
                'volume_label': volume_info['label'],
                'volume_ratio': volume_info['ratio'],
            })
        return MarketAlert(
            level=level,
            title=title,
            body=(
                f"过去5分钟下跌 {abs(price_change):.2f}%{volume_text}；"
                f"{tail_text}"
            ),
            icon=icon,
            index_name=snapshot.name,
            change_pct=price_change,
            timestamp=snapshot.timestamp,
            alert_type='speed_index_risk',
            extra_info=extra_info,
        )

    def _check_speed_alert(
        self, snapshot: IndexSnapshot, state: AlertState
    ) -> Optional[MarketAlert]:
        """按独立5分钟窗口检查指数转弱、急跌和放量延续。"""
        now = snapshot.timestamp
        if now.hour == 9 and now.minute < 35:
            return None
        if now.hour == 13 and now.minute < 5:
            return None

        speed_slot = self._speed_slot(now)
        if state.last_speed_slot == speed_slot:
            return None
        price_change = self._speed_window_change(snapshot)
        if price_change is None:
            return None
        state.last_speed_slot = speed_slot

        if state.speed_volume_pending is not None:
            # 急跌确认的"未企稳"门槛：旧逻辑只要 price_change < 0（哪怕
            # -0.01%）就触发"急跌延续"，微跌噪声也打断用户。改为下一窗
            # 仍明显下跌（≤ speed_continuation_min_pct，默认 -0.1%）才算
            # 未企稳；高于该值（微跌或反弹）视为已企稳，清除 pending
            # 且不发提醒。
            if price_change <= self.speed_continuation_min_pct + 1e-9:
                volume_info = state.speed_volume_pending
                state.speed_volume_pending = None
                state.level_triggered.add('speed_index_risk')
                return self._make_index_speed_alert(
                    snapshot, price_change, volume_info
                )
            state.speed_volume_pending = None

        if price_change <= self.speed_thresholds[AlertLevel.DANGER] + 1e-9:
            state.level_triggered.add('speed_index_risk')
            return self._make_index_speed_alert(snapshot, price_change)

        if price_change <= self.speed_observation_threshold + 1e-9:
            state.speed_streak += 1
        else:
            state.speed_streak = 0

        volume_info = self._check_volume(snapshot)
        if (
            price_change <= self.speed_thresholds[AlertLevel.WARNING] + 1e-9
            and volume_info
            and volume_info['ratio'] >= self.speed_volume_confirm_ratio
        ):
            state.speed_volume_pending = volume_info
        else:
            state.speed_volume_pending = None

        if (
            state.speed_streak >= self.confirm_rounds
            and 'speed_observation' not in state.level_triggered
        ):
            state.level_triggered.add('speed_observation')
            return MarketAlert(
                level=AlertLevel.INFO,
                title=f"🔎 {snapshot.name} 5分钟转弱观察",
                body=(
                    f"过去5分钟下跌 {abs(price_change):.2f}%，"
                    "连续2个窗口走弱；仅作观察。"
                ),
                icon='🔎',
                index_name=snapshot.name,
                change_pct=price_change,
                timestamp=snapshot.timestamp,
                alert_type='speed_observation',
                extra_info={
                    'window_change': price_change,
                    'scope': 'index',
                },
            )
        return None

    def check_speed_correlation(
        self, snapshots: List[IndexSnapshot]
    ) -> Optional[MarketAlert]:
        """只有多指数同窗急跌才升级为大盘风险。"""
        if len(snapshots) < 2:
            return None
        speed_slot = self._speed_slot(max(s.timestamp for s in snapshots))
        if speed_slot in self._speed_correlation_triggered_slots:
            return None

        changes = []
        for snapshot in snapshots:
            change = self._speed_window_change(snapshot)
            if change is not None:
                changes.append((snapshot, change))
        # 用 speed_thresholds[WARNING] 而非硬编码 -0.5，与 _check_speed_alert
        # 的口径保持一致（配置改速度阈值时此处同步生效）。
        warning_speed = self.speed_thresholds[AlertLevel.WARNING]
        falling = [
            (s, change) for s, change in changes
            if change <= warning_speed + 1e-9
        ]
        if len(falling) < 2:
            return None

        self._speed_correlation_triggered_slots.add(speed_slot)
        worst = min(falling, key=lambda item: item[1])
        indices_text = self._format_indices_from_snapshots(
            [item[0] for item in falling]
        )
        return MarketAlert(
            level=AlertLevel.DANGER,
            title="🚨 大盘风险预警",
            body=(
                f"{indices_text}\n过去5分钟多指数同步下跌，"
                "已升级为大盘风险。"
            ),
            icon='🚨',
            index_name='多指数',
            change_pct=worst[1],
            timestamp=worst[0].timestamp,
            alert_type='speed_correlation',
            extra_info={
                'scope': 'market',
                'falling_count': len(falling),
                'window_change': worst[1],
            },
        )

    def _check_volume(self, snapshot: IndexSnapshot) -> Optional[Dict]:
        """用累计成交额的5分钟增量对比近期增量，返回量能信息。"""
        code = snapshot.code
        cache_key = (code, self._speed_slot(snapshot.timestamp))
        if cache_key in self._volume_check_cache:
            return self._volume_check_cache[cache_key]
        if snapshot.volume <= 0:
            self._volume_check_cache[cache_key] = None
            return None

        target_time = snapshot.timestamp - timedelta(seconds=self.speed_window)
        old_snapshot = None
        for item in self._history.get(code, []):
            if item.timestamp <= target_time:
                old_snapshot = item
        if old_snapshot is None:
            self._volume_check_cache[cache_key] = None
            return None
        gap = (snapshot.timestamp - old_snapshot.timestamp).total_seconds()
        if gap > self.speed_window * 1.2:
            # 数据中断后的累计量差不是 5 分钟量能，不能拿来比基线。
            self._volume_check_cache[cache_key] = None
            return None

        interval_volume = snapshot.volume - old_snapshot.volume
        if interval_volume < 0:
            self._volume_check_cache[cache_key] = None
            return None

        intervals = self._volume_intervals[code]
        # 用最近 4 个已记录槽位作基线；至少 1 个即可判定（开盘初期量能
# 变化本身就是信号）。跨午休/断网造成的长间隔已在上方 gap 检查中剔除。
        baseline_values = [
            value for slot, value in intervals if slot < cache_key[1]
        ][-4:]
        if not baseline_values:
            intervals.append((cache_key[1], interval_volume))
            self._volume_check_cache[cache_key] = None
            return None

        avg_volume = sum(baseline_values) / len(baseline_values)
        if avg_volume <= 0:
            self._volume_check_cache[cache_key] = None
            return None
        volume_ratio = interval_volume / avg_volume
        intervals.append((cache_key[1], interval_volume))

        for threshold, label in sorted(self.volume_thresholds.items(), reverse=True):
            if volume_ratio >= threshold:
                result = {
                    'label': label,
                    'ratio': volume_ratio,
                    'current': interval_volume,
                    'baseline': avg_volume,
                }
                self._volume_check_cache[cache_key] = result
                return result

        self._volume_check_cache[cache_key] = None
        return None

    def _check_recovery(
        self, snapshot: IndexSnapshot, state: AlertState
    ) -> Optional[MarketAlert]:
        """检查弱势反抽观察（注意：不是买入信号！）"""
        code = snapshot.code

        # 此前必须跌幅足够大
        if snapshot.change_pct > self.recovery_min_drop:
            return None

        # 从日内低点反弹
        if state.day_low <= 0 or state.day_low == float('inf'):
            return None

        recovery_pct = (snapshot.price - state.day_low) / state.day_low * 100

        if recovery_pct < self.recovery_threshold:
            return None

        # 检查是否已触发
        recovery_key = f"recovery_{snapshot.timestamp.date()}"
        if recovery_key in state.level_triggered:
            return None

        state.level_triggered.add(recovery_key)

        return MarketAlert(
            level=AlertLevel.INFO,
            title="💡 弱势反抽观察",
            body=(
                f"从今日低点 {state.day_low:.2f} 反弹 {recovery_pct:.2f}%，"
                f"当前价 {snapshot.price:.2f}\n"
                f"注意：这可能只是下跌中继，不构成买入信号。"
            ),
            icon='💡',
            index_name=snapshot.name,
            change_pct=snapshot.change_pct,
            timestamp=snapshot.timestamp,
            alert_type='recovery',
            extra_info={
                'day_low': state.day_low,
                'recovery_pct': recovery_pct,
            },
        )

    def check_correlation(self, snapshots: List[IndexSnapshot]) -> Optional[MarketAlert]:
        """检查多指数共振（合并通知）。

        阈值读 self.correlation_conditions（min_falling_count /
        min_falling_pct / min_avg_pct / severe_single_pct），默认值与
        策略文档一致：≥2 个指数跌幅 ≤-0.8% 且均值 ≤-0.7%，或全跌且
        其一 ≤-1.2%。
        """
        if self._correlation_triggered_today:
            return None

        if len(snapshots) < 2:
            return None

        # 条件1：至少 min_falling_count 个指数跌幅达 min_falling_pct，
        # 且快照平均涨跌幅达 min_avg_pct（此前 avg_change 只展示不参与判定，
        # 与 docstring 声称的口径不符，这里改为真正参与判定）。
        conditions = self.correlation_conditions
        falling_major = [
            s for s in snapshots
            if s.change_pct <= conditions['min_falling_pct']
        ]
        avg_change = sum(s.change_pct for s in snapshots) / len(snapshots)

        condition1 = (
            len(falling_major) >= conditions['min_falling_count']
            and avg_change <= conditions['min_avg_pct']
        )

        # 条件2：三个指数同时下跌，且至少一个跌幅达 severe_single_pct
        all_falling = all(s.change_pct < 0 for s in snapshots)
        has_severe = any(
            s.change_pct <= conditions['severe_single_pct'] for s in snapshots
        )

        condition2 = all_falling and has_severe and len(snapshots) >= 3

        if condition1 or condition2:
            self._correlation_triggered_today = True

            # 构建指数列表
            indices_text = self._format_indices_from_snapshots(snapshots)

            level = (
                AlertLevel.DANGER
                if avg_change <= -1.5 else AlertLevel.WARNING
            )
            icon = '🚨' if level == AlertLevel.DANGER else '📉'
            return MarketAlert(
                level=level,
                title=f"{icon} 大盘风险预警",
                body=(
                    f"{indices_text}\n多个主要指数日跌幅达到风险阈值，"
                    "请核对仓位风险。"
                ),
                icon=icon,
                index_name='多指数',
                change_pct=avg_change,
                timestamp=datetime.now(),
                alert_type='correlation',
                extra_info={
                    'falling_count': len(falling_major),
                    'avg_change': avg_change,
                },
            )

        return None

    def _format_indices_snapshot(self) -> str:
        """格式化所有指数快照"""
        lines = []
        for code, history in self._history.items():
            if history:
                s = history[-1]
                lines.append(f"{s.name} {s.change_pct:+.2f}%")
        return '，'.join(lines) if lines else '暂无数据'

    def _format_indices_from_snapshots(self, snapshots: List[IndexSnapshot]) -> str:
        """从快照列表格式化指数信息"""
        lines = [f"{s.name} {s.change_pct:+.2f}%" for s in snapshots]
        return '，'.join(lines) if lines else '暂无数据'

    def flush_alerts(self) -> Optional[MarketAlert]:
        """获取合并后的预警通知（调用一次后清空队列）"""
        if not self._pending_alerts:
            return None

        # 按级别排序，取最高级别
        level_order = [AlertLevel.CRASH, AlertLevel.DANGER, AlertLevel.WARNING, AlertLevel.INFO]
        self._pending_alerts.sort(
            key=lambda a: level_order.index(a.level)
        )
        highest = self._pending_alerts[0]

        # 合并所有原因
        reasons = []
        for alert in self._pending_alerts:
            if alert.alert_type not in reasons:
                reasons.append(alert.alert_type)

        # 重新构建指数列表（使用最新数据）
        indices_text = self._format_indices_snapshot()

        headline_pct = highest.change_pct
        headline_name = highest.index_name

        level = highest.level
        title = highest.title
        icon = highest.icon
        body = highest.body

        # 标题跌幅必须取本轮最惨的触发项，而不是“最高级别里先入队的那只”。
        # 绝对跌幅合并时取全场最惨指数；速度/量能类则取本轮 change_pct 最负的
        # 那条告警，不能拿它的速度跌幅去套绝对跌幅阈值。
        absolute_alerts = [
            item for item in self._pending_alerts
            if item.alert_type == 'absolute'
        ]
        if absolute_alerts:
            worst = self._worst_snapshot()
            if worst is not None:
                headline_pct = worst.change_pct
                headline_name = worst.name
                derived = self._level_for_pct(worst.change_pct)
                rank = {
                    AlertLevel.INFO: 0, AlertLevel.WARNING: 1,
                    AlertLevel.DANGER: 2, AlertLevel.CRASH: 3,
                }
                if derived is not None and rank[derived] > rank.get(level, 0):
                    level = derived
                    icon = {AlertLevel.WARNING: '📉', AlertLevel.DANGER: '🚨',
                            AlertLevel.CRASH: '🛑'}[level]
                    label = {AlertLevel.WARNING: '转弱提醒', AlertLevel.DANGER: '跌幅风险',
                             AlertLevel.CRASH: '严重下跌'}[level]
                    title = f"{icon} {worst.name} {label}"
                elif worst.name != highest.index_name:
                    title = f"{icon} {worst.name} {highest.title.split(' ')[-1]}"
        else:
            headline_alert = min(
                self._pending_alerts, key=lambda item: item.change_pct
            )
            if headline_alert is not highest:
                headline_pct = headline_alert.change_pct
                headline_name = headline_alert.index_name
                level = headline_alert.level
                title = headline_alert.title
                icon = headline_alert.icon
                body = headline_alert.body

        if indices_text and indices_text not in body:
            body = f"{indices_text}\n{body}"

        # 构建合并通知
        merged = MarketAlert(
            level=level,
            title=title,
            body=body,
            icon=icon,
            index_name=headline_name,
            change_pct=headline_pct,
            timestamp=datetime.now(),
            alert_type='merged',
            extra_info={
                'all_alerts': len(self._pending_alerts),
                'reasons': reasons,
            },
        )

        # 清空队列
        self._pending_alerts.clear()

        return merged

    def get_market_status(self, snapshots: List[IndexSnapshot]) -> Dict:
        """获取市场状态摘要"""
        if not snapshots:
            return {'status': '无数据', 'level': 'info'}

        avg_change = sum(s.change_pct for s in snapshots) / len(snapshots)

        if avg_change <= -2.5:
            status = '🔴 市场严重风险'
            level = 'crash'
        elif avg_change <= -1.2:
            status = '🚨 市场风险'
            level = 'danger'
        elif avg_change <= -0.8:
            status = '📉 市场转弱'
            level = 'warning'
        elif avg_change >= 1.5:
            status = '🟢 市场强势'
            level = 'recover'
        elif avg_change >= 0.5:
            status = '🟢 市场偏强'
            level = 'info'
        else:
            status = '⚪ 市场平稳'
            level = 'info'

        return {
            'status': status,
            'level': level,
            'avg_change': avg_change,
            'indices': [
                {'name': s.name, 'change_pct': s.change_pct, 'price': s.price}
                for s in snapshots
            ],
        }

    def reset_daily(self):
        """每日开盘前重置所有状态"""
        self._states.clear()
        self._history.clear()
        self._volume_intervals.clear()
        self._volume_check_cache.clear()
        self._correlation_triggered_today = False
        self._speed_correlation_triggered_slots.clear()
        self._last_speed_check.clear()
        self._pending_alerts.clear()
        self._gap_fade_triggered.clear()


# ── 辅助函数 ──

def format_alert_notification(alert: MarketAlert) -> Tuple[str, str, str]:
    """格式化预警通知（返回 title, subtitle, body）"""
    title = alert.title
    subtitle = f"{alert.index_name}  {alert.change_pct:+.2f}%"
    body = alert.body

    return title, subtitle, body


def get_alert_summary(alerts: List[MarketAlert]) -> str:
    """获取预警摘要文本"""
    if not alerts:
        return "暂无预警"

    lines = []
    for alert in alerts:
        lines.append(f"{alert.icon} {alert.title}")
        lines.append(f"   {alert.body}")

    return '\n'.join(lines)
