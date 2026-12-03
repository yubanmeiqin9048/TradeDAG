"""
按北京时间整秒和本地交易日历解释入口调度，不扫描历史时刻。
"""

from datetime import datetime, time, timedelta, timezone
from itertools import pairwise

from contracts.data import MarketData
from contracts.workflows import DailySchedule, EntrySchedule, IntervalSchedule, ManualSchedule

BEIJING = timezone(timedelta(hours=8))


def slot_on_day(schedule: EntrySchedule, earliest: datetime) -> datetime | None:
    """
    返回北京时间当日不早于给定整秒的首个预定时刻；交易日由调用方核验。
    """
    if isinstance(schedule, ManualSchedule):
        return None

    def local(value: str) -> datetime:
        return datetime.combine(earliest.date(), time.fromisoformat(value), BEIJING)

    lunch_start, lunch_end = local("11:30:00"), local("13:00:00")
    if isinstance(schedule, DailySchedule):
        at = local(schedule.at)
        return at if at >= earliest and not lunch_start <= at < lunch_end else None
    for window in sorted(schedule.windows, key=lambda window: window.start):
        start, end = local(window.start), local(window.end)
        for left, right in ((start, min(end, lunch_start)), (max(start, lunch_end), end)):
            candidate = max(left, earliest)
            if candidate < right:
                elapsed = int((candidate - start).total_seconds())
                delay = -elapsed % schedule.seconds
                if delay < (right - candidate).total_seconds():
                    return candidate + timedelta(seconds=delay)
    return None


def schedule_error(schedule: EntrySchedule) -> str | None:
    """
    拒绝空窗口、相互重叠或没有任何可运行格点的规则。
    """
    if isinstance(schedule, ManualSchedule):
        return None
    if isinstance(schedule, IntervalSchedule):
        windows = sorted(schedule.windows, key=lambda window: window.start)
        if schedule.seconds <= 0 or not windows:
            return "固定间隔须为正整数秒，至少填写一个窗口"
        if any(w.start >= w.end for w in windows):
            return "窗口结束时间须晚于开始时间"
        if any(a.end > b.start for a, b in pairwise(windows)):
            return "同一入口的窗口不能重叠"
    if slot_on_day(schedule, datetime(2000, 1, 1, tzinfo=BEIJING)) is None:
        return "调度规则须有午休以外的预定时刻"
    return None


def next_slot(schedule: EntrySchedule, now: datetime, calendar: MarketData) -> tuple[datetime | None, str | None]:
    """
    只向前查找严格晚于当前整秒的预定时间，日历超界时保留原因。
    """
    if isinstance(schedule, ManualSchedule):
        return None, None
    earliest = now.astimezone(BEIJING).replace(microsecond=0) + timedelta(seconds=1)
    while True:
        state = calendar.trading_day(earliest.date())
        if state == "unknown":
            return None, f"{earliest.date()} 超出沪深交易日历覆盖范围"
        if state == "open" and (candidate := slot_on_day(schedule, earliest)) is not None:
            return candidate, None
        earliest = datetime.combine(earliest.date() + timedelta(days=1), time.min, BEIJING)
