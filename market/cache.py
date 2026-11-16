"""
行情模块内部的只读证据缓存，持久读写仅通过共享合同注入。
"""

from datetime import date

from contracts.common import Security
from contracts.market import (
    CalendarDay,
    CalendarDayStatus,
    CalendarRequest,
    CalendarResult,
    DailyField,
    FieldValue,
    HistoryRequest,
    HistoryResult,
    MarketCacheReader,
    MarketCacheRecords,
    MarketCacheWriter,
)


class MarketCache:
    """
    重建时加载原证据与持续冲突；不把上次进程的单调时钟当作本次时钟。
    """

    def __init__(self, reader: MarketCacheReader | None, writer: MarketCacheWriter | None) -> None:
        records = reader.read_market_cache() if reader is not None else MarketCacheRecords()
        self.writer = writer
        self.calendars: dict[CalendarRequest, CalendarResult] = {result.request: result for result in records.calendars}
        self.calendar_observed: dict[date, CalendarDay] = {}
        self.calendar_conflicts: dict[date, CalendarDay] = {}
        for day in records.calendar_days:
            if day.status == CalendarDayStatus.CONFLICT:
                self.calendar_conflicts[day.trading_date] = day
            elif day.is_trading_day is not None:
                self.calendar_observed[day.trading_date] = day
        self.restored_versions = {
            e.version for result in records.calendars for day in result.days for e in day.evidence
        }
        self.histories: dict[tuple[HistoryRequest, date], HistoryResult] = {
            (result.request, result.cutoff): result for result in records.histories
        }
        self.field_conflicts: dict[tuple[Security, date, DailyField], FieldValue] = {
            (bar.security, bar.trading_date, item.field): item
            for bar in records.history_conflicts
            for item in bar.fields
        }

    def put_calendar(self, result: CalendarResult) -> None:
        """
        先可靠保存再发布缓存；失败不产生可重建的成功承诺。
        """
        if self.writer is not None:
            self.writer.put_calendar_cache(result)
        self.calendars[result.request] = result

    def put_history(self, result: HistoryResult) -> None:
        """
        发布冻结窗口与实际覆盖，提交失败不替换原窗口。
        """
        if self.writer is not None:
            self.writer.put_history_cache(result)
        self.histories[(result.request, result.cutoff)] = result
