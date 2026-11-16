"""
共用日历实际覆盖、刷新期限和冲突的合同消费方测试。
"""

from datetime import date, timedelta
from types import SimpleNamespace

from contracts.common import Deadline, Exchange
from contracts.market import CalendarRequest, ResultStatus
from market.adapters.baostock import BaoStockAdapter
from market.adapters.eltdx import EltdxAdapter
from market.service import MarketService
from tests.modules.market.test_history import BaoSDK, Clock, Result, TdxSDK


class CalendarBao(BaoSDK):
    def __init__(self) -> None:
        self.rows = [["2026-11-13", "1"], ["2026-11-14", "0"], ["2026-11-15", "0"]]
        self.failed = False

    def query_trade_dates(self, start_date: str, end_date: str) -> Result:
        if self.failed:
            raise RuntimeError("token=secret")
        return Result(["calendar_date", "is_trading_day"], self.rows)


class EmptyTdx(TdxSDK):
    def get(self, code: str, **kwargs: object) -> SimpleNamespace:
        result = super().get(code, **kwargs)
        result.bars, result.count = (), 0
        return result


def test_absent_index_and_empty_or_outside_explicit_calendar_cannot_prove_holiday() -> None:
    clock = Clock()
    sdk = CalendarBao()
    sdk.rows = [["2026-11-14", ""], ["2027-01-01", "0"]]
    market = MarketService(EltdxAdapter(EmptyTdx(), clock), BaoStockAdapter(sdk, clock), clock)
    result = market.calendar(CalendarRequest(Exchange.BJ, date(2026, 11, 13), date(2026, 11, 15)), Deadline(110))
    assert result.status == ResultStatus.UNAVAILABLE
    assert result.coverage == ()
    assert all(day.is_trading_day is None for day in result.days)
    assert "上交所" in result.calendar_basis and "共用" in result.calendar_basis


def test_index_only_proves_present_trading_day() -> None:
    clock = Clock()
    sdk = CalendarBao()
    sdk.rows = []
    market = MarketService(EltdxAdapter(TdxSDK(), clock), BaoStockAdapter(sdk, clock), clock)
    result = market.calendar(CalendarRequest(Exchange.SH, date(2026, 11, 13), date(2026, 11, 15)), Deadline(110))
    assert result.status == ResultStatus.PARTIAL
    assert [day.is_trading_day for day in result.days] == [True, None, None]
    assert result.coverage == (date(2026, 11, 13),)


def test_daily_refresh_failure_preserves_original_time_only_through_24_hours() -> None:
    clock = Clock()
    sdk = CalendarBao()
    market = MarketService(EltdxAdapter(EmptyTdx(), clock), BaoStockAdapter(sdk, clock), clock)
    request = CalendarRequest(Exchange.SZ, date(2026, 11, 13), date(2026, 11, 15))
    first = market.calendar(request, Deadline(110))
    sdk.failed = True
    clock.current += timedelta(hours=14)
    clock.seconds += 14 * 3600
    cached = market.calendar(request, Deadline(clock.seconds + 10))
    assert cached.status == ResultStatus.AVAILABLE
    assert cached.days == first.days
    assert any(item.code == "source_failure" for item in cached.issues)
    clock.current += timedelta(hours=10, seconds=1)
    clock.seconds += 10 * 3600 + 1
    expired = market.calendar(request, Deadline(clock.seconds + 10))
    assert expired.status == ResultStatus.UNAVAILABLE
    assert all(day.is_trading_day is None for day in expired.days)


def test_known_calendar_conflict_persists_across_refresh_and_overlapping_cache() -> None:
    clock = Clock()
    sdk = CalendarBao()
    market = MarketService(EltdxAdapter(TdxSDK(), clock), BaoStockAdapter(sdk, clock), clock)
    single = CalendarRequest(Exchange.SH, date(2026, 11, 13), date(2026, 11, 13))
    old = market.calendar(single, Deadline(110))
    assert old.days[0].is_trading_day is True
    sdk.rows = [["2026-11-13", "0"]]
    wide = market.calendar(CalendarRequest(Exchange.SZ, date(2026, 11, 13), date(2026, 11, 15)), Deadline(110))
    assert wide.days[0].is_trading_day is None
    sdk.rows = [["2026-11-13", "1"]]
    cached = market.calendar(single, Deadline(110))
    assert cached.days[0].is_trading_day is None
    refreshed = market.calendar(single, Deadline(110), refresh=True)
    assert refreshed.days[0].is_trading_day is None
    assert {item.source_id for item in refreshed.days[0].evidence} == {"eltdx", "baostock"}
    assert old.days[0].is_trading_day is True


def test_calendar_revision_cannot_erase_previously_observed_opposite_date() -> None:
    clock = Clock()
    sdk = CalendarBao()
    market = MarketService(EltdxAdapter(EmptyTdx(), clock), BaoStockAdapter(sdk, clock), clock)
    request = CalendarRequest(Exchange.SH, date(2026, 11, 13), date(2026, 11, 13))
    first = market.calendar(request, Deadline(110))
    sdk.rows = [["2026-11-13", "0"]]
    revised = market.calendar(request, Deadline(110), refresh=True)
    assert first.days[0].is_trading_day is True
    assert revised.days[0].is_trading_day is None
    assert len(revised.days[0].evidence) == 2
    assert any(issue.code == "conflict" for issue in revised.issues)
