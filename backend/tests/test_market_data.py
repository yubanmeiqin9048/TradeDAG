from datetime import UTC, date, datetime
from pathlib import Path

from trading.config import Settings
from trading.deployment import database_engine, initialize_database
from trading.market_data import CalendarService, CalendarSession


class CalendarSource:
    def query_trade_dates(self, start: date, end: date) -> list[CalendarSession]:
        return [
            CalendarSession(day=date(2026, 1, 1), is_trading_day=False),
            CalendarSession(day=date(2026, 1, 2), is_trading_day=False),
            CalendarSession(day=date(2026, 1, 3), is_trading_day=False),
            CalendarSession(day=date(2026, 1, 4), is_trading_day=False),
            CalendarSession(day=date(2026, 1, 5), is_trading_day=True),
        ]


def test_calendar_uses_shanghai_date_and_never_trades_on_a_holiday(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    engine = database_engine(settings.data_dir)

    def clock() -> datetime:
        return datetime(2026, 1, 4, 16, 1, tzinfo=UTC)

    service = CalendarService(engine, CalendarSource(), clock=clock)
    result = service.calendar(date(2026, 1, 1), date(2026, 1, 5))
    assert result.state == "valid"
    assert service.today() == date(2026, 1, 5)
    assert service.current_trading_date().day == date(2026, 1, 5)
    assert service.current_trading_date(date(2026, 1, 4)).day is None
    assert service.current_trading_date(date(2026, 1, 4)).state == "not_trading_day"
    engine.dispose()


def test_calendar_persists_complete_cache_and_fails_closed_after_24_hours(
    tmp_path: Path,
) -> None:
    from datetime import timedelta

    from trading.market_data import SourceError

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    engine = database_engine(settings.data_dir)
    now = datetime(2026, 1, 5, 1, tzinfo=UTC)
    source = CalendarSource()
    first = CalendarService(engine, source, clock=lambda: now)
    assert first.calendar(date(2026, 1, 1), date(2026, 1, 5)).state == "valid"

    class FailedSource:
        def query_trade_dates(self, start: date, end: date) -> list[CalendarSession]:
            raise SourceError("source_failure", "BaoStock 来源请求失败。")

    restarted = CalendarService(engine, FailedSource(), clock=lambda: now)
    cached = restarted.calendar(date(2026, 1, 1), date(2026, 1, 5))
    assert cached.state == "valid" and cached.cached
    assert (
        restarted.calendar(date(2025, 12, 31), date(2026, 1, 5)).state
        == "missing_dates"
    )
    now += timedelta(hours=24, seconds=1)
    assert restarted.calendar(date(2026, 1, 1), date(2026, 1, 5)).state == "stale"
    engine.dispose()


def test_history_window_and_holding_days_follow_market_days_not_stock_trades(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    engine = database_engine(settings.data_dir)

    class YearBoundarySource:
        def query_trade_dates(self, start: date, end: date) -> list[CalendarSession]:
            from datetime import timedelta

            holidays = {date(2026, 1, 1), date(2026, 1, 2)}
            return [
                CalendarSession(day, day.weekday() < 5 and day not in holidays)
                for i in range((end - start).days + 1)
                if (day := start + timedelta(days=i))
            ]

    service = CalendarService(
        engine, YearBoundarySource(), clock=lambda: datetime(2026, 1, 6, tzinfo=UTC)
    )
    assert service.history_window(3).days == (
        date(2025, 12, 30),
        date(2025, 12, 31),
        date(2026, 1, 5),
    )
    assert service.previous_trading_date().day == date(2026, 1, 5)
    assert service.holding_days(date(2025, 12, 31)).count == 2
    assert service.holding_days(date(2026, 1, 6)).count == 0
    assert service.holding_days(None).count is None
    engine.dispose()


def test_history_is_unadjusted_in_yuan_shares_and_yuan_and_suspension_blocks_window(
    tmp_path: Path,
) -> None:
    from trading.market_data import HistoryService

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    engine = database_engine(settings.data_dir)

    class Source:
        fail = False

        def query_history(
            self, code: str, start: date, end: date
        ) -> list[dict[str, str]]:
            assert not self.fail, "完整缓存不应重复请求"
            return [
                dict(
                    date="2025-12-31",
                    code=code,
                    open="10",
                    high="12",
                    low="9",
                    close="11",
                    preclose="10",
                    volume="123456",
                    amount="1358016",
                    adjustflag="3",
                    tradestatus="1",
                ),
                dict(
                    date="2026-01-05",
                    code=code,
                    open="11",
                    high="11",
                    low="11",
                    close="11",
                    preclose="11",
                    volume="0",
                    amount="0",
                    adjustflag="3",
                    tradestatus="0",
                ),
            ]

    def clock() -> datetime:
        return datetime(2026, 1, 6, tzinfo=UTC)

    calendar = CalendarService(engine, CalendarSource(), clock=clock)
    source = Source()
    history = HistoryService(engine, calendar, source, clock=clock)
    result = history.for_dates("sh.600000", (date(2025, 12, 31), date(2026, 1, 5)))
    assert result.state == "suspended"
    assert result.bars[0].volume == 123456
    assert str(result.bars[0].preclose) == "10"
    assert result.units == {"price": "元", "volume": "股", "amount": "元"}
    source.fail = True
    cached = HistoryService(engine, calendar, source, clock=clock).for_dates(
        "sh.600000", (date(2025, 12, 31),)
    )
    assert cached.state == "valid"
    assert cached.bars[0].source == "BaoStock"
    engine.dispose()


def test_runtime_exposes_source_failure_coverage_and_unverified_acceptance(
    tmp_path: Path,
) -> None:
    from trading.deployment import Runtime
    from trading.market_data import SourceError

    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    engine = database_engine(settings.data_dir)

    class Source(CalendarSource):
        def query_trade_dates(self, start: date, end: date) -> list[CalendarSession]:
            raise SourceError("source_failure", "BaoStock 来源请求失败。")

        def query_history(
            self, code: str, start: date, end: date
        ) -> list[dict[str, str]]:
            return []

        def close(self) -> None:
            pass

    runtime = Runtime(
        settings,
        engine,
        market_source=Source(),
        clock=lambda: datetime(2026, 1, 5, tzinfo=UTC),
    )
    runtime.tasks.wait()
    status = runtime.status()
    assert status["deployment"]["schema_revision"] == "0010_external_reconciliation"
    calendar_status = status["market_data"]["calendar"]
    acceptance = status["market_data"]["acceptance"]
    assert isinstance(calendar_status, dict)
    assert isinstance(acceptance, dict)
    assert calendar_status["state"] == "missing_dates"
    assert calendar_status["error_code"] == "source_failure"
    assert acceptance["state"] == "unverified"
    assert acceptance["available"] is False
    runtime.close()
    engine.dispose()
