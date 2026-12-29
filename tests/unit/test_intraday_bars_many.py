from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from tradedag_sdk.data import (
    CapitalChanges,
    HistoricalDailyBars,
    HistoricalIntraday,
    HistoricalMinuteBar,
    History,
    InputSpec,
    Quote,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.market import MarketCapability, StopSignal
from tradedag_sdk.types import Problem, Rejected, Security

from tradedag.kernel.calendar import XshgCalendar
from tradedag.kernel.types import BEIJING
from tradedag.market._sql import MarketHistoryCacheStore
from tradedag.market.historical_cache import HistoricalMarketCache
from tradedag.market.point_in_time import HistoricalApproximations, PointInTimeMarketData
from tradedag.market.service import MarketRouter, MarketService
from tradedag.plugin_host import ManagedMarketReader


class _FixedClock:
    def __init__(self, at: datetime) -> None:
        self._at = at

    def now(self) -> datetime:
        return self._at

    def monotonic(self) -> float:
        return 0.0


class _MinimalMarket(MarketCapability):
    def __init__(self, clock: _FixedClock) -> None:
        self._clock = clock

    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        raise NotImplementedError

    def quote_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        raise NotImplementedError

    def facts(
        self,
        security: Security,
        deadline: datetime,
        *,
        financial: bool = False,
        stop: StopSignal | None = None,
    ) -> SecurityFacts:
        raise NotImplementedError

    def facts_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        raise NotImplementedError

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> History:
        raise NotImplementedError

    def intraday_bars(
        self,
        security: Security,
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalIntraday:
        raise NotImplementedError

    def daily_bars_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalDailyBars:
        raise NotImplementedError

    def capital_changes(
        self,
        security: Security,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> CapitalChanges:
        return CapitalChanges(
            Security(security.market, security.code), Stamp("cap", self._clock.now(), None, date(2026, 6, 9), "mem"), ()
        )


def _intraday(sec: Security, day: date, clock: _FixedClock, base: Decimal) -> HistoricalIntraday:
    bars = tuple(
        HistoricalMinuteBar(
            start=datetime.combine(day, time(9, 30), BEIJING) + timedelta(minutes=i),
            end=datetime.combine(day, time(9, 31), BEIJING) + timedelta(minutes=i),
            open=base + Decimal(i) * Decimal("0.01"),
            high=base + Decimal(i) * Decimal("0.01") + Decimal("0.05"),
            low=base + Decimal(i) * Decimal("0.01") - Decimal("0.03"),
            close=base + Decimal(i) * Decimal("0.01") + Decimal("0.02"),
            volume_shares=Decimal(1000),
            amount=Decimal(10000),
        )
        for i in range(240)
    )
    return HistoricalIntraday(
        security=sec,
        trading_date=day,
        stamp=Stamp("st", clock.now(), None, day, "mem"),
        series_kind="ohlc",
        previous_close=base,
        open_price=base,
        bars=bars,
    )


def test_intraday_bars_many_default_fallback_and_managed_service_router() -> None:
    sec1 = Security("SH", "600000")
    sec2 = Security("SZ", "000001")
    day = date(2026, 6, 9)
    now = datetime(2026, 6, 10, 10, 0, tzinfo=BEIJING)
    deadline = now + timedelta(seconds=30)
    clock = _FixedClock(now)
    calls: list[Security] = []

    class _FallbackMarket(_MinimalMarket):
        def intraday_bars(
            self,
            security: Security,
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> HistoricalIntraday:
            ident = Security(security.market, security.code)
            calls.append(ident)
            if ident == sec2:
                raise Rejected(Problem("missing_input", "无分时", subject=ident))
            return _intraday(ident, trading_date, clock, Decimal("10.00"))

    cap = _FallbackMarket(clock)
    assert "intraday_bars_many" not in MarketCapability.__abstractmethods__
    managed = ManagedMarketReader("demo_mkt", cap)
    service = MarketService(clock, managed, source="demo_mkt")
    router = MarketRouter(service)
    try:
        got = router.intraday_bars_many((sec1, sec2), day, deadline)
        assert set(got) == {sec1, sec2}
        first = got[sec1]
        assert isinstance(first, HistoricalIntraday)
        assert first.stamp.source == "demo_mkt"
        second = got[sec2]
        assert isinstance(second, Problem) and second.code == "missing_input"
        assert calls == [sec1, sec2]
    finally:
        router.close()
        managed.drain()

    with pytest.raises(Rejected):
        managed.intraday_bars_many((sec1,), day, deadline)


def test_historical_cache_intraday_bars_many_hits_sqlite_and_stores_only_new(tmp_path: Path) -> None:
    day = date(2026, 6, 9)
    now = datetime(2026, 6, 10, 10, 0, tzinfo=BEIJING)
    clock = _FixedClock(now)
    sec1 = Security("SH", "600000")
    sec2 = Security("SZ", "000001")
    fetched_sets: list[tuple[Security, ...]] = []

    class _BatchMarket(_MinimalMarket):
        def intraday_bars_many(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            fetched_sets.append(securities)
            return {sec: _intraday(sec, trading_date, clock, Decimal(10)) for sec in securities}

    store = MarketHistoryCacheStore(tmp_path)
    svc = MarketService(clock, _BatchMarket(clock), source="demo_mkt")
    cache = HistoricalMarketCache(svc, store, clock)
    try:
        first = cache.intraday_bars_many((sec1,), day, now + timedelta(seconds=20))
        assert isinstance(first[sec1], HistoricalIntraday)
        second = cache.intraday_bars_many((sec1, sec2), day, now + timedelta(seconds=20))
        assert len(fetched_sets) == 2
        assert fetched_sets[1] == (sec2,)
        assert isinstance(second[sec2], HistoricalIntraday)
        third = cache.intraday_bars_many((sec1, sec2), day, now + timedelta(seconds=20))
        assert third == second
        assert len(fetched_sets) == 2
    finally:
        svc.close()
        store.close()


def test_point_in_time_quote_many_matches_quote_and_prefetches_batch(tmp_path: Path) -> None:
    from tradedag_sdk.data import HistoricalDayFacts

    day = date(2026, 6, 9)
    real_now = datetime(2026, 6, 9, 16, 0, tzinfo=BEIJING)
    clock = _FixedClock(real_now)
    sec1 = Security("SH", "600000")
    sec2 = Security("SZ", "000001")
    batch_calls: list[tuple[Security, ...]] = []
    single_calls: list[Security] = []

    class _BatchMarket(_MinimalMarket):
        def intraday_bars(
            self,
            security: Security,
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> HistoricalIntraday:
            single_calls.append(Security(security.market, security.code))
            return _intraday(Security(security.market, security.code), trading_date, clock, Decimal(10))

        def intraday_bars_many(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            batch_calls.append(securities)
            return {
                sec: _intraday(Security(sec.market, sec.code), trading_date, clock, Decimal(10)) for sec in securities
            }

        def capital_changes(
            self,
            security: Security,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> CapitalChanges:
            return CapitalChanges(
                Security(security.market, security.code), Stamp("cap", clock.now(), None, day, "mem"), ()
            )

        def historical_day_facts(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalDayFacts | Problem]:
            return {
                sec: HistoricalDayFacts(
                    security=Security(sec.market, sec.code),
                    trading_date=trading_date,
                    stamp=Stamp("f", clock.now(), None, trading_date, "mem"),
                    opening_auction_price=Decimal("10.00"),
                    opening_auction_shares=5000,
                    st=False,
                )
                for sec in securities
            }

    store = MarketHistoryCacheStore(tmp_path)
    svc = MarketService(clock, _BatchMarket(clock), source="demo_mkt")
    cache = HistoricalMarketCache(svc, store, clock)
    t_at = datetime.combine(day, time(10, 15), BEIJING)
    pit = PointInTimeMarketData(
        cache,
        as_of=t_at,
        approximations=HistoricalApproximations(static_facts=False),
        calendar=XshgCalendar(),
    )
    try:
        got_many = pit.quote_many((sec1, sec2), t_at + timedelta(seconds=10), fields=("last",))
        q1 = pit.quote(sec1, t_at + timedelta(seconds=10))
        q2 = pit.quote(sec2, t_at + timedelta(seconds=10))
        m1 = got_many[sec1]
        m2 = got_many[sec2]
        assert isinstance(m1, Quote) and isinstance(m2, Quote)
        assert replace(m1, stamp=q1.stamp) == q1
        assert replace(m2, stamp=q2.stamp) == q2
        assert len(batch_calls) == 1
        assert single_calls == []
    finally:
        svc.close()
        store.close()
