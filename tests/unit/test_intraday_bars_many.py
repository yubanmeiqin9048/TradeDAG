from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from tradedag_sdk.data import (
    CapitalChanges,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalDayFacts,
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


def test_intraday_bars_many_default_fallback_isolates_member_read_failed_only() -> None:
    sec1 = Security("SH", "600000")
    sec2 = Security("SZ", "000001")
    sec3 = Security("SZ", "000002")
    day = date(2026, 6, 9)
    now = datetime(2026, 6, 10, 10, 0, tzinfo=BEIJING)
    deadline = now + timedelta(seconds=30)
    clock = _FixedClock(now)
    failures: dict[Security, Problem] = {
        sec2: Problem("read_failed", "单只读取失败", subject=Security("SZ", "000001", "平安银行"))
    }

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
            problem = failures.get(ident)
            if problem is not None:
                raise Rejected(problem)
            return _intraday(ident, trading_date, clock, Decimal("10.00"))

    cap = _FallbackMarket(clock)
    got = cap.intraday_bars_many((sec1, sec2), day, deadline)
    assert isinstance(got[sec1], HistoricalIntraday)
    isolated = got[sec2]
    assert isinstance(isolated, Problem)
    assert isolated.code == "read_failed"
    assert isolated.subject == sec2

    failures[sec2] = Problem("read_failed", "公共连接断开")
    with pytest.raises(Rejected) as public_exc:
        cap.intraday_bars_many((sec1, sec2), day, deadline)
    assert public_exc.value.problem.code == "read_failed"
    assert public_exc.value.problem.subject is None

    failures[sec2] = Problem("read_failed", "subject 不匹配", subject=sec3)
    with pytest.raises(Rejected) as mismatch_exc:
        cap.intraday_bars_many((sec1, sec2), day, deadline)
    assert mismatch_exc.value.problem.code == "read_failed"
    assert mismatch_exc.value.problem.subject == sec3


def test_point_in_time_quote_many_isolates_member_read_failed_and_raises_timeout(tmp_path: Path) -> None:
    day = date(2026, 6, 9)
    real_now = datetime(2026, 6, 9, 16, 0, tzinfo=BEIJING)
    clock = _FixedClock(real_now)
    sec1 = Security("SH", "600000")
    sec2 = Security("SZ", "000001")
    preload_error: dict[Security, Problem] = {sec2: Problem("read_failed", "单只分时失败", subject=sec2)}
    day_facts_calls: list[tuple[Security, ...]] = []

    class _BatchMarket(_MinimalMarket):
        def intraday_bars_many(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            out: dict[Security, HistoricalIntraday | Problem] = {}
            for sec in securities:
                problem = preload_error.get(sec)
                out[sec] = problem if problem is not None else _intraday(sec, trading_date, clock, Decimal(10))
            return out

        def historical_day_facts(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalDayFacts | Problem]:
            day_facts_calls.append(securities)
            return {
                sec: HistoricalDayFacts(
                    security=sec,
                    trading_date=trading_date,
                    stamp=Stamp("f", clock.now(), None, trading_date, "mem"),
                    upper_limit=Decimal("11.00"),
                    lower_limit=Decimal("9.00"),
                )
                for sec in securities
            }

    store = MarketHistoryCacheStore(tmp_path)
    svc = MarketService(clock, _BatchMarket(clock), source="demo_mkt")
    cache = HistoricalMarketCache(svc, store, clock)
    t_at = datetime.combine(day, time(10, 15), BEIJING)
    pit = PointInTimeMarketData(cache, as_of=t_at, calendar=XshgCalendar())
    try:
        got = pit.quote_many((sec1, sec2), t_at + timedelta(seconds=10), fields=("last",))
        assert isinstance(got[sec1], Quote)
        err = got[sec2]
        assert isinstance(err, Problem)
        assert err.code == "read_failed"
        assert err.subject == sec2
        assert len(day_facts_calls) == 1

        preload_error[sec2] = Problem("timeout", "公共超时", subject=sec2)
        with pytest.raises(Rejected) as exc_info:
            pit.quote_many((sec1, sec2), t_at + timedelta(seconds=10), fields=("last",))
        assert exc_info.value.problem.code == "timeout"
    finally:
        svc.close()
        store.close()


def test_point_in_time_facts_many_suspended_uses_intraday_batch(tmp_path: Path) -> None:
    day = date(2026, 6, 9)
    real_now = datetime(2026, 6, 10, 10, 0, tzinfo=BEIJING)
    clock = _FixedClock(real_now)
    sec_auction = Security("SH", "600000")
    sec_daily = Security("SH", "600004")
    sec_open = Security("SZ", "000001")
    sec_susp = Security("SZ", "000002")
    sec_miss = Security("SZ", "000004")
    batch_calls: list[tuple[Security, ...]] = []
    single_calls: list[Security] = []
    intraday_override: dict[Security, HistoricalIntraday | Problem] = {
        sec_open: _intraday(sec_open, day, clock, Decimal(10)),
        sec_susp: HistoricalIntraday(
            security=sec_susp,
            trading_date=day,
            stamp=Stamp("st", clock.now(), None, day, "mem"),
            series_kind="ohlc",
            previous_close=Decimal(10),
            open_price=None,
            bars=(),
        ),
        sec_miss: Problem("missing_input", "无分时", subject=sec_miss),
    }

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
            raise AssertionError("不应退化为逐只 intraday_bars")

        def intraday_bars_many(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            batch_calls.append(securities)
            return {sec: intraday_override[sec] for sec in securities}

        def historical_day_facts(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalDayFacts | Problem]:
            return {
                sec_auction: HistoricalDayFacts(
                    security=sec_auction,
                    trading_date=trading_date,
                    stamp=Stamp("f", clock.now(), None, trading_date, "mem"),
                    opening_auction_price=Decimal("10.00"),
                    opening_auction_shares=0,
                )
            }

    store = MarketHistoryCacheStore(tmp_path)
    store.put_daily_bars_range(
        "demo_mkt",
        5,
        HistoricalDailyBars(
            security=sec_daily,
            start_date=day,
            end_date=day,
            stamp=Stamp("d", clock.now(), None, day, "mem"),
            bars=(
                HistoricalDailyBar(
                    day,
                    Decimal("10.00"),
                    Decimal("10.20"),
                    Decimal("9.90"),
                    Decimal("10.10"),
                    Decimal(1000),
                    Decimal(10000),
                ),
            ),
        ),
    )
    svc = MarketService(clock, _BatchMarket(clock), source="demo_mkt")
    cache = HistoricalMarketCache(svc, store, clock)
    t_at = datetime.combine(day, time(10, 15), BEIJING)
    pit = PointInTimeMarketData(cache, as_of=t_at, calendar=XshgCalendar())
    try:
        got = pit.facts_many(
            (sec_auction, sec_daily, sec_open, sec_susp, sec_miss),
            t_at + timedelta(seconds=10),
            fields=("suspended",),
        )
        assert batch_calls == [(sec_open, sec_susp, sec_miss)]
        assert single_calls == []
        for sec, expected in (
            (sec_auction, False),
            (sec_daily, False),
            (sec_open, False),
            (sec_susp, True),
            (sec_miss, None),
        ):
            entry = got[sec]
            assert isinstance(entry, SecurityFacts)
            assert entry.suspended is expected

        sec_err = Security("SZ", "000005")
        intraday_override[sec_err] = Problem("read_failed", "分时读取失败", subject=sec_err)
        with pytest.raises(Rejected) as exc_info:
            pit.facts_many((sec_err,), t_at + timedelta(seconds=10), fields=("suspended",))
        assert exc_info.value.problem.code == "read_failed"
    finally:
        svc.close()
        store.close()


def test_point_in_time_quote_many_prefetches_limit_static_facts_batch(tmp_path: Path) -> None:
    day = date(2026, 6, 9)
    real_now = datetime(2026, 6, 9, 16, 0, tzinfo=BEIJING)
    clock = _FixedClock(real_now)
    sec1 = Security("SH", "600000")
    sec2 = Security("SZ", "000001")
    sec_has_limit = Security("SH", "600004")
    facts_many_calls: list[tuple[tuple[Security, ...], tuple[str, ...]]] = []
    facts_many_error: Problem | None = None

    class _BatchMarket(_MinimalMarket):
        def intraday_bars_many(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            return {sec: _intraday(sec, trading_date, clock, Decimal("10.00")) for sec in securities}

        def historical_day_facts(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalDayFacts | Problem]:
            return {
                sec1: HistoricalDayFacts(
                    security=sec1,
                    trading_date=trading_date,
                    stamp=Stamp("f", clock.now(), None, trading_date, "mem"),
                    st=False,
                ),
                sec2: HistoricalDayFacts(
                    security=sec2,
                    trading_date=trading_date,
                    stamp=Stamp("f", clock.now(), None, trading_date, "mem"),
                    st=False,
                ),
                sec_has_limit: HistoricalDayFacts(
                    security=sec_has_limit,
                    trading_date=trading_date,
                    stamp=Stamp("f", clock.now(), None, trading_date, "mem"),
                    upper_limit=Decimal("11.00"),
                    lower_limit=Decimal("9.00"),
                ),
            }

        def facts_many(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, SecurityFacts | Problem]:
            facts_many_calls.append((securities, fields))
            if facts_many_error is not None:
                raise Rejected(facts_many_error)
            return {
                sec: SecurityFacts(
                    security=sec,
                    stamp=Stamp("sf", clock.now(), None, day, "mem"),
                    ordinary_a_share=True,
                    st=False,
                    suspended=False,
                    finance_stamp=Stamp("fn", clock.now(), None, day, "mem"),
                    listing_date=date(2010, 1, 1),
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
        got = pit.quote_many((sec1, sec2, sec_has_limit), t_at + timedelta(seconds=10), fields=("last",))
        assert facts_many_calls == [((sec1, sec2), ("listing_date",))]
        q1, q2, q3 = got[sec1], got[sec2], got[sec_has_limit]
        assert isinstance(q1, Quote) and q1.upper_limit == Decimal("11.00")
        assert isinstance(q2, Quote) and q2.lower_limit == Decimal("9.00")
        assert isinstance(q3, Quote) and q3.upper_limit == Decimal("11.00")
    finally:
        svc.close()
        store.close()

    store2 = MarketHistoryCacheStore(tmp_path / "tolerate")
    svc2 = MarketService(clock, _BatchMarket(clock), source="demo_mkt2")
    cache2 = HistoricalMarketCache(svc2, store2, clock)
    pit2 = PointInTimeMarketData(
        cache2,
        as_of=t_at,
        approximations=HistoricalApproximations(static_facts=False),
        calendar=XshgCalendar(),
    )
    try:
        facts_many_calls.clear()
        facts_many_error = Problem("read_failed", "静态事实暂不可用")
        got2 = pit2.quote_many((sec1, sec2), t_at + timedelta(seconds=10), fields=("last",))
        assert facts_many_calls == [((sec1, sec2), ("listing_date",))]
        t1, t2 = got2[sec1], got2[sec2]
        assert isinstance(t1, Quote) and t1.upper_limit == Decimal("11.00")
        assert isinstance(t2, Quote) and t2.lower_limit == Decimal("9.00")

        facts_many_error = Problem("timeout", "静态事实超时")
        with pytest.raises(Rejected) as exc_info:
            pit2.quote_many((sec1, sec2), t_at + timedelta(seconds=10), fields=("last",))
        assert exc_info.value.problem.code == "timeout"
    finally:
        svc2.close()
        store2.close()
