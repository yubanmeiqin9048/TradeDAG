"""
回测 1 分钟离散虚拟事件时钟、交易日历过滤与触发入口时刻对齐。
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal

from tradedag_sdk.types import BEIJING, Problem, Rejected

from tradedag.backtest.models import CoalescedTriggerNotice
from tradedag.kernel.calendar import XshgCalendar
from tradedag.workflow.models import (
    DailySchedule,
    Graph,
    IntervalSchedule,
    ManualSchedule,
    Node,
    TriggerNode,
)

PRE_OPEN_SETTLEMENT_TIME = time(9, 0)
OPEN_AUCTION_TIME = time(9, 25)
CLOSE_AUCTION_TIME = time(15, 0)
_MORNING_CONTINUOUS_START = time(9, 30)
_MORNING_FIRST_BAR_END = time(9, 31)
_MORNING_CLOSE = time(11, 30)
_AFTERNOON_CONTINUOUS_START = time(13, 0)
_AFTERNOON_FIRST_BAR_END = time(13, 1)
_AFTERNOON_CONTINUOUS_END = time(14, 57)
_BEIJING_TIME_RE = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$")
_REFERENCE_DAY = date(2000, 1, 3)

type ScheduledTriggerKind = Literal["daily", "interval", "manual"]


class VirtualClock:
    """
    回测沙箱专用的可变北京时间虚拟时钟，与宿主真实墙钟及插件内部时钟完全隔离。
    """

    def __init__(self, initial: datetime) -> None:
        self._now = initial.astimezone(BEIJING)

    def now(self) -> datetime:
        """
        返回当前虚拟北京时间。
        """
        return self._now

    def monotonic(self) -> float:
        """
        返回与当前虚拟时间单调一致的秒数读数。
        """
        return self._now.timestamp()

    def set(self, current: datetime) -> None:
        """
        推进虚拟时钟至指定北京时间时点。
        """
        self._now = current.astimezone(BEIJING)


@dataclass(frozen=True)
class ScheduledTriggerDispatch:
    """
    对齐到日内整分钟检查点后的单个定时、间隔或模拟手动触发派发项。
    """

    workflow_index: int
    workflow_id: str
    entry_id: str
    entry_name: str
    trigger_kind: ScheduledTriggerKind


@dataclass(frozen=True)
class CompiledSchedulePlan:
    """
    多工作流对齐后的日内触发计划与亚分钟间隔合并披露列表。
    """

    triggers_by_time: dict[time, tuple[ScheduledTriggerDispatch, ...]]
    scheduled_times: tuple[time, ...]
    coalesced_triggers: tuple[CoalescedTriggerNotice, ...]


def _add_minutes(base: time, minutes: int) -> time:
    combined = datetime.combine(_REFERENCE_DAY, base) + timedelta(minutes=minutes)
    return combined.time()


def _parse_beijing_time(value: str, *, field: str) -> time:
    cleaned = value.strip()
    if not _BEIJING_TIME_RE.fullmatch(cleaned):
        raise Rejected(Problem("invalid", f"时间格式须为 HH:MM:SS：{value}", field=field))
    return time.fromisoformat(cleaned)


def _entry_display_name(node: Node, config: TriggerNode) -> str:
    if node.name.strip():
        return node.name.strip()
    if config.name.strip():
        return config.name.strip()
    return node.node_id


def align_trigger_checkpoint_time(raw: time) -> time:
    """
    将原始触发时刻按交易时段分层对齐至离散事件检查点。
    仅连续竞价内部（09:30:00–11:30:00 与 13:00:00–14:57:00，不含端点）带非零秒数的时刻向上对齐至下一整分钟；
    其余非连续竞价时段均原样保留秒数。
    """
    clean = raw.replace(microsecond=0)
    in_continuous = (_MORNING_CONTINUOUS_START < clean < _MORNING_CLOSE) or (
        _AFTERNOON_CONTINUOUS_START < clean < _AFTERNOON_CONTINUOUS_END
    )
    if in_continuous and clean.second != 0:
        return _add_minutes(time(clean.hour, clean.minute), 1)
    return clean


def resolve_open_trading_days(
    calendar: XshgCalendar,
    start_date: date,
    end_date: date,
    *,
    live_today: date | None = None,
    live_now: datetime | None = None,
) -> tuple[date, ...]:
    """
    按本地 XSHG 交易日历校验并提取 `[start_date, end_date]` 区间内的升序实际交易日。
    若 `end_date` 等于真实当前自然日且真实时刻尚未进入 `09:15` 开市窗口，前置拒绝启动。
    """
    if start_date > end_date:
        raise Rejected(Problem("invalid", "回测起始日期不能晚于结束日期", field="start_date"))
    live_now_bj = live_now.astimezone(BEIJING) if live_now is not None else None
    resolved_live_today = (
        live_today if live_today is not None else (live_now_bj.date() if live_now_bj is not None else None)
    )
    if resolved_live_today is None:
        raise ValueError("须提供 live_today 或 live_now")
    if end_date > resolved_live_today:
        raise Rejected(Problem("invalid", "回测结束日期不能晚于当前自然日", field="end_date"))
    if end_date == resolved_live_today and live_now_bj is not None and live_now_bj.time() < time(9, 15):
        raise Rejected(
            Problem("invalid", "当前自然日尚未进入 09:15 交易时段，回测结束日期不能选择当日", field="end_date")
        )
    open_days: list[date] = []
    cursor = start_date
    while cursor <= end_date:
        status = calendar.trading_day(cursor)
        if status == "unknown":
            raise Rejected(
                Problem("invalid", f"日期 {cursor.isoformat()} 超出本地沪深交易日历覆盖范围", field="start_date")
            )
        if status == "open":
            open_days.append(cursor)
        cursor += timedelta(days=1)
    if not open_days:
        raise Rejected(Problem("invalid", "所选回测日期区间内没有任何交易日", field="start_date"))
    return tuple(open_days)


def compile_workflow_schedules(
    workflows: Sequence[tuple[str, Graph]],
    manual_schedules: Mapping[tuple[str, str], Sequence[str]] | None = None,
) -> CompiledSchedulePlan:
    """
    编译并对齐所选全部工作流中已启用触发入口的日内调度表，自动合并 `< 60` 秒间隔触发并拦截零可运行入口配置。
    """
    manual_map = dict(manual_schedules) if manual_schedules is not None else {}
    known_manual_entries: set[tuple[str, str]] = set()
    for wf_id, graph in workflows:
        for node in graph.nodes:
            if (
                node.enabled
                and isinstance(node.config, TriggerNode)
                and isinstance(node.config.schedule, ManualSchedule)
            ):
                known_manual_entries.add((wf_id, node.node_id))

    for (wf_id, entry_id), raw_times in manual_map.items():
        if not raw_times:
            continue
        if (wf_id, entry_id) not in known_manual_entries:
            raise Rejected(
                Problem(
                    "invalid",
                    f"手动模拟时刻关联的入口 {entry_id} 不存在、未启用或不是手动触发入口",
                    workflow_id=wf_id,
                    entry_id=entry_id,
                    field="manual_schedules",
                )
            )

    by_time: dict[time, list[ScheduledTriggerDispatch]] = {}
    coalesced: list[CoalescedTriggerNotice] = []

    for wf_index, (wf_id, graph) in enumerate(workflows):
        trigger_nodes = sorted(
            (n for n in graph.nodes if n.enabled and isinstance(n.config, TriggerNode)),
            key=lambda n: n.node_id,
        )
        for node in trigger_nodes:
            config = node.config
            assert isinstance(config, TriggerNode)
            sched = config.schedule
            entry_name = _entry_display_name(node, config)
            entry_times: set[time] = set()
            kind: ScheduledTriggerKind | None = None

            if isinstance(sched, DailySchedule):
                kind = "daily"
                for raw_str in dict.fromkeys(sched.times):
                    parsed = _parse_beijing_time(raw_str, field="times")
                    entry_times.add(align_trigger_checkpoint_time(parsed))
            elif isinstance(sched, IntervalSchedule):
                kind = "interval"
                if sched.seconds < 60:
                    step_seconds = 60
                    coalesced.append(
                        CoalescedTriggerNotice(
                            workflow_id=wf_id,
                            node_id=node.node_id,
                            entry_name=entry_name,
                            original_seconds=sched.seconds,
                            coalesced_seconds=60,
                        )
                    )
                else:
                    step_seconds = sched.seconds
                for window in sorted(sched.windows, key=lambda w: w.start):
                    start_dt = datetime.combine(
                        _REFERENCE_DAY, _parse_beijing_time(window.start, field="windows"), BEIJING
                    )
                    end_dt = datetime.combine(_REFERENCE_DAY, _parse_beijing_time(window.end, field="windows"), BEIJING)
                    cur = start_dt
                    while cur < end_dt:
                        entry_times.add(align_trigger_checkpoint_time(cur.time()))
                        cur += timedelta(seconds=step_seconds)
            elif isinstance(sched, ManualSchedule):
                raw_manual = manual_map.get((wf_id, node.node_id), ())
                if raw_manual:
                    kind = "manual"
                    for raw_str in dict.fromkeys(raw_manual):
                        parsed = _parse_beijing_time(raw_str, field="manual_schedules")
                        entry_times.add(align_trigger_checkpoint_time(parsed))

            if kind is not None and entry_times:
                dispatch = ScheduledTriggerDispatch(
                    workflow_index=wf_index,
                    workflow_id=wf_id,
                    entry_id=node.node_id,
                    entry_name=entry_name,
                    trigger_kind=kind,
                )
                for aligned_t in sorted(entry_times):
                    by_time.setdefault(aligned_t, []).append(dispatch)

    if not by_time:
        raise Rejected(
            Problem(
                "invalid",
                "所选工作流没有任何可自动运行的定时、间隔或已配置模拟时刻的手动触发入口",
                field="manual_schedules",
            )
        )

    ordered_times = tuple(sorted(by_time))
    frozen_by_time = {
        t: tuple(sorted(by_time[t], key=lambda item: (item.workflow_index, item.entry_id))) for t in ordered_times
    }
    return CompiledSchedulePlan(
        triggers_by_time=frozen_by_time,
        scheduled_times=ordered_times,
        coalesced_triggers=tuple(coalesced),
    )


def next_intraday_checkpoint(
    current_time: time | None,
    scheduled_times: tuple[time, ...],
    *,
    has_active_orders: bool,
    extra_checkpoints: Sequence[time] = (),
) -> time | None:
    """
    计算交易日内严格晚于 `current_time` 的下一个离散事件检查点；无在途委托、无挂起唤醒且无触发事件的空分钟自动跳步。
    """
    candidates: list[time] = []

    if current_time is None:
        if scheduled_times:
            candidates.append(scheduled_times[0])
        candidates.append(OPEN_AUCTION_TIME)
        candidates.append(CLOSE_AUCTION_TIME)
    else:
        idx = bisect_right(scheduled_times, current_time)
        if idx < len(scheduled_times):
            candidates.append(scheduled_times[idx])
        if current_time < OPEN_AUCTION_TIME:
            candidates.append(OPEN_AUCTION_TIME)
        if current_time < CLOSE_AUCTION_TIME:
            candidates.append(CLOSE_AUCTION_TIME)

    candidates.extend(
        checkpoint for checkpoint in extra_checkpoints if current_time is None or checkpoint > current_time
    )

    if has_active_orders:
        if current_time is None or current_time < _MORNING_FIRST_BAR_END:
            candidates.append(_MORNING_FIRST_BAR_END)
        elif _MORNING_FIRST_BAR_END <= current_time < _MORNING_CLOSE:
            candidates.append(_add_minutes(current_time, 1))
        elif _MORNING_CLOSE <= current_time < _AFTERNOON_FIRST_BAR_END:
            candidates.append(_AFTERNOON_FIRST_BAR_END)
        elif _AFTERNOON_FIRST_BAR_END <= current_time < _AFTERNOON_CONTINUOUS_END:
            candidates.append(_add_minutes(current_time, 1))

    return min(candidates) if candidates else None


__all__ = [
    "CLOSE_AUCTION_TIME",
    "OPEN_AUCTION_TIME",
    "PRE_OPEN_SETTLEMENT_TIME",
    "CompiledSchedulePlan",
    "ScheduledTriggerDispatch",
    "ScheduledTriggerKind",
    "VirtualClock",
    "align_trigger_checkpoint_time",
    "compile_workflow_schedules",
    "next_intraday_checkpoint",
    "resolve_open_trading_days",
]
