"""
按北京时间整秒和本地交易日历解释入口调度，不扫描历史时刻。
"""

from datetime import datetime, time, timedelta
from itertools import pairwise

from contracts.common import BEIJING
from contracts.data import MarketData
from contracts.workflows import (
    DailySchedule,
    EntrySchedule,
    ManualSchedule,
    OrderEventSchedule,
    UnitRiskEventSchedule,
    WatchlistEventSchedule,
)


def slot_on_day(schedule: EntrySchedule, earliest: datetime) -> datetime | None:
    """
    返回北京时间当日不早于给定整秒的首个预定时刻；调度时刻独立于交易时段，交易日由调用方核验。
    """
    if isinstance(schedule, (ManualSchedule, WatchlistEventSchedule, OrderEventSchedule, UnitRiskEventSchedule)):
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
        return None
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
        return None
    if isinstance(schedule, UnitRiskEventSchedule):
        if not schedule.unit_ids:
            return "监听单元风控变化事件时至少选择一个交易单元"
        if any(not u.strip() for u in schedule.unit_ids) or len(schedule.unit_ids) != len(set(schedule.unit_ids)):
            return "监听的交易单元标识不能重复或为空"
        return None
    if isinstance(schedule, DailySchedule):
        if not schedule.times:
            return "至少填写一个每日指定时刻"
        return None
    windows = sorted(schedule.windows, key=lambda window: window.start)
    if any(w.start >= w.end for w in windows):
        return "窗口结束时间须晚于开始时间"
    if any(a.end > b.start for a, b in pairwise(windows)):
        return "同一入口的窗口不能重叠"
    if slot_on_day(schedule, datetime(2000, 1, 1, tzinfo=BEIJING)) is None:
        return "调度规则须至少包含一个有效预定时刻"
    return None


def next_slot(schedule: EntrySchedule, now: datetime, calendar: MarketData) -> tuple[datetime | None, str | None]:
    """
    只向前查找严格晚于当前整秒的预定时间，日历超界时保留原因。
    """
    if isinstance(schedule, (ManualSchedule, WatchlistEventSchedule, OrderEventSchedule, UnitRiskEventSchedule)):
        return None, None
    earliest = now.astimezone(BEIJING).replace(microsecond=0) + timedelta(seconds=1)
    while True:
        state = calendar.trading_day(earliest.date())
        if state == "unknown":
            return None, f"{earliest.date()} 超出沪深交易日历覆盖范围"
        if state == "open" and (candidate := slot_on_day(schedule, earliest)) is not None:
            return candidate, None
        earliest = datetime.combine(earliest.date() + timedelta(days=1), time.min, BEIJING)
