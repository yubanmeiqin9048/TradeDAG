from __future__ import annotations

from datetime import datetime, time, timedelta
from itertools import pairwise

from tradedag_sdk.types import BEIJING

from tradedag.market.models import MarketData

from .models import (
    DailySchedule,
    EntrySchedule,
    ManualSchedule,
    OrderEventSchedule,
    ScheduleWindow,
    WatchlistEventSchedule,
)


def in_schedule_windows(windows: tuple[ScheduleWindow, ...], at: datetime) -> bool:
    """
    判断给定时点按北京时间是否落入左闭右开时间窗口内；窗口列表为空时视为全时段允许。
    """
    if not windows:
        return True
    t = at.astimezone(BEIJING).time()
    return any(time.fromisoformat(w.start) <= t < time.fromisoformat(w.end) for w in windows)


def _windows_error(windows: tuple[ScheduleWindow, ...]) -> str | None:
    ordered = sorted(windows, key=lambda window: window.start)
    if any(w.start >= w.end for w in ordered):
        return "窗口结束时间须晚于开始时间"
    if any(a.end > b.start for a, b in pairwise(ordered)):
        return "同一入口的窗口不能重叠"
    return None


def slot_on_day(schedule: EntrySchedule, earliest: datetime) -> datetime | None:
    """
    返回北京时间当日不早于给定整秒的首个预定时刻；调度时刻独立于交易时段，交易日由调用方核验。
    """
    if isinstance(schedule, (ManualSchedule, WatchlistEventSchedule, OrderEventSchedule)):
        return None

    def local(value: str) -> datetime:
        return datetime.combine(earliest.date(), time.fromisoformat(value), BEIJING)

    if isinstance(schedule, DailySchedule):
        for at in sorted({local(value) for value in schedule.times}):
            if at >= earliest:
                return at
        return None
    for window in sorted(schedule.windows, key=lambda window: window.start):
        start, end = local(window.start), local(window.end)
        candidate = max(start, earliest)
        if candidate < end:
            elapsed = int((candidate - start).total_seconds())
            delay = -elapsed % schedule.seconds
            if delay < (end - candidate).total_seconds():
                return candidate + timedelta(seconds=delay)
    return None


def schedule_error(schedule: EntrySchedule) -> str | None:
    """
    拒绝空时刻、反转或相互重叠的窗口；调度时刻独立于交易时段。
    """
    if isinstance(schedule, ManualSchedule):
        return None
    if isinstance(schedule, WatchlistEventSchedule):
        if not schedule.watchlist_id.strip():
            return "须选择监听的目标股票池"
        return _windows_error(schedule.windows)
    if isinstance(schedule, OrderEventSchedule):
        if any(not u.strip() for u in schedule.unit_ids) or len(schedule.unit_ids) != len(set(schedule.unit_ids)):
            return "监听的交易单元标识不能重复或为空"
        if any(not n.strip() for n in schedule.node_ids) or len(schedule.node_ids) != len(set(schedule.node_ids)):
            return "监听的交易节点标识不能重复或为空"
        if schedule.scope == "units":
            if not schedule.unit_ids:
                return "按交易单元监听委托事件时至少选择一个交易单元"
            if schedule.node_ids:
                return "按交易单元跨工作流监听时不能限定来源交易节点"
        return _windows_error(schedule.windows)
    if isinstance(schedule, DailySchedule):
        if not schedule.times:
            return "至少填写一个每日指定时刻"
        return None
    if err := _windows_error(schedule.windows):
        return err
    if slot_on_day(schedule, datetime(2000, 1, 1, tzinfo=BEIJING)) is None:
        return "调度规则须至少包含一个有效预定时刻"
    return None


def next_slot(schedule: EntrySchedule, now: datetime, calendar: MarketData) -> tuple[datetime | None, str | None]:
    """
    只向前查找严格晚于当前整秒的预定时间，日历超界时保留原因。
    """
    if isinstance(schedule, (ManualSchedule, WatchlistEventSchedule, OrderEventSchedule)):
        return None, None
    earliest = now.astimezone(BEIJING).replace(microsecond=0) + timedelta(seconds=1)
    while True:
        state = calendar.trading_day(earliest.date())
        if state == "unknown":
            return None, f"{earliest.date()} 超出沪深交易日历覆盖范围"
        if state == "open" and (candidate := slot_on_day(schedule, earliest)) is not None:
            return candidate, None
        earliest = datetime.combine(earliest.date() + timedelta(days=1), time.min, BEIJING)


__all__ = ["in_schedule_windows", "next_slot", "schedule_error", "slot_on_day"]
