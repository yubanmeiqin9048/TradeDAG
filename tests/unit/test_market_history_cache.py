from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import FRAMEWORK_VERSION, ConfigField, ConfigValue, Plugin, PluginDescriptor, PluginManifest
from tradedag_sdk.data import (
    CapitalChanges,
    CorporateAction,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalDailyMoneyFlow,
    HistoricalDailyMoneyFlows,
    HistoricalIntraday,
    HistoricalMinuteBar,
    HistoricalOpeningAuction,
    HistoricalPriceLimits,
    HistoricalTrades,
    HistoricalTradeTick,
    History,
    InputSpec,
    LimitEvent,
    LimitEvents,
    Quote,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.market import MARKET_API_VERSION, MARKET_CAPABILITY_ID, MarketCapability, StopSignal

from tradedag.kernel.types import BEIJING, Problem, Rejected, Security
from tradedag.market._sql import (
    HISTORY_CACHE_DATABASE_NAME,
    MarketHistoryCacheStore,
    StoredLimitDay,
)
from tradedag.market.historical_cache import HistoricalMarketCache, is_closed_trading_day
from tradedag.market.service import MarketRouter, MarketService
from tradedag.platform.db.cluster import FormatError
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS as SCHEMA_COMPONENTS
from tradedag.runtime.workbench import open_workbench

SH600519 = Security("SH", "600519", "贵州茅台")
SZ000001 = Security("SZ", "000001", "平安银行")
SH510300 = Security("SH", "510300", "沪深300ETF")
SH688001 = Security("SH", "688001", "华兴源创")


def _stamp(day: date, *, source: str = "demo_market", hour: int = 15, minute: int = 10) -> Stamp:
    at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=BEIJING)
    return Stamp(f"in-{day.isoformat()}-{source}", at, at, day, source)


def test_history_cache_store_is_independent_wal_db_and_roundtrips_all_entities(tmp_path: Path) -> None:
    assert all("market_history" not in component.name for component in SCHEMA_COMPONENTS)

    store = MarketHistoryCacheStore(tmp_path)
    try:
        db_path = tmp_path / HISTORY_CACHE_DATABASE_NAME
        assert db_path.exists()
        with closing(sqlite3.connect(db_path)) as check_conn:
            assert check_conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
            assert check_conn.execute("PRAGMA user_version").fetchone() == (3,)

        empty_status = store.status()
        assert empty_status.security_count == 0
        assert empty_status.day_count == 0
        assert empty_status.min_trading_date is None
        assert empty_status.max_trading_date is None
        assert empty_status.size_bytes > 0

        d1 = date(2026, 7, 13)
        d2 = date(2026, 7, 14)
        d3 = date(2026, 7, 15)

        intraday = HistoricalIntraday(
            security=SH600519,
            trading_date=d1,
            stamp=_stamp(d1),
            series_kind="ohlc",
            previous_close=Decimal("1500.00"),
            open_price=Decimal("1505.00"),
            bars=(
                HistoricalMinuteBar(
                    start=datetime(2026, 7, 13, 9, 30, tzinfo=BEIJING),
                    end=datetime(2026, 7, 13, 9, 31, tzinfo=BEIJING),
                    open=Decimal("1505.00"),
                    high=Decimal("1510.00"),
                    low=Decimal("1504.00"),
                    close=Decimal("1508.50"),
                    volume_shares=Decimal(12000),
                    amount=Decimal("18090000.00"),
                ),
            ),
        )
        store.put_intraday_bars("demo_market", MARKET_API_VERSION, intraday)
        assert store.get_intraday_bars("demo_market", MARKET_API_VERSION, Security("SH", "600519"), d1) == intraday
        assert store.get_intraday_bars("other_market", MARKET_API_VERSION, SH600519, d1) is None
        assert store.get_intraday_bars("demo_market", MARKET_API_VERSION + 1, SH600519, d1) is None

        daily = HistoricalDailyBars(
            security=SH510300,
            start_date=d1,
            end_date=d3,
            stamp=_stamp(d3),
            bars=(
                HistoricalDailyBar(
                    d1, Decimal("3.810"), Decimal("3.850"), Decimal("3.800"), Decimal("3.840"), Decimal(1000), None
                ),
                HistoricalDailyBar(
                    d2, Decimal("3.840"), Decimal("3.890"), Decimal("3.830"), Decimal("3.880"), Decimal(2000), None
                ),
                HistoricalDailyBar(
                    d3, Decimal("3.880"), Decimal("3.900"), Decimal("3.860"), Decimal("3.875"), Decimal(1500), None
                ),
            ),
            delisted=False,
        )
        store.put_daily_bars_range("demo_market", MARKET_API_VERSION, daily)
        assert store.get_daily_bars_range("demo_market", MARKET_API_VERSION, Security("SH", "510300"), d1, d3) == daily
        sub = store.get_daily_bars_range("demo_market", MARKET_API_VERSION, Security("SH", "510300"), d2, d3)
        assert sub is not None
        assert sub.start_date == d2
        assert sub.end_date == d3
        assert tuple(b.trading_date for b in sub.bars) == (d2, d3)
        assert store.get_daily_bars_range("demo_market", MARKET_API_VERSION, SH510300, date(2026, 7, 10), d3) is None

        money_flows = HistoricalDailyMoneyFlows(
            security=Security("SZ", "000001"),
            start_date=d1,
            end_date=d3,
            stamp=_stamp(d3),
            flows=(
                HistoricalDailyMoneyFlow(d1, Decimal("123456.78")),
                HistoricalDailyMoneyFlow(d3, Decimal("-98765.43")),
            ),
        )
        store.put_daily_money_flows_range("demo_market", MARKET_API_VERSION, money_flows)
        assert store.get_daily_money_flows_range("demo_market", MARKET_API_VERSION, SZ000001, d1, d3) == money_flows
        sub_flows = store.get_daily_money_flows_range("demo_market", MARKET_API_VERSION, SZ000001, d2, d3)
        assert sub_flows is not None and tuple(f.trading_date for f in sub_flows.flows) == (d3,)

        auction = HistoricalOpeningAuction(
            security=Security("SZ", "000001"),
            trading_date=d2,
            stamp=_stamp(d2),
            price=Decimal("10.55"),
            matched_shares=5000,
            unmatched_shares=200,
            unmatched_amount=Decimal("2110.00"),
        )
        empty_auction = HistoricalOpeningAuction(security=Security("SH", "510300"), trading_date=d2, stamp=_stamp(d2))
        store.put_opening_auctions_many("demo_market", MARKET_API_VERSION, (auction, empty_auction))
        assert store.get_opening_auctions_many(
            "demo_market", MARKET_API_VERSION, (SZ000001, SH510300, SH600519), d2
        ) == {
            Security("SZ", "000001"): auction,
            Security("SH", "510300"): empty_auction,
        }

        cap = CapitalChanges(
            security=SH600519,
            stamp=_stamp(d3),
            actions=(
                CorporateAction(
                    ex_date=date(2026, 7, 10),
                    cash_dividend_per_10=Decimal("25.00"),
                    bonus_shares_per_10=Decimal(0),
                ),
            ),
        )
        store.put_capital_changes("demo_market", MARKET_API_VERSION, cap, covered_through=d3)
        stored_cap = store.get_capital_changes("demo_market", MARKET_API_VERSION, Security("SH", "600519"))
        assert stored_cap is not None
        assert stored_cap.value == cap
        assert stored_cap.covered_through == d3

        trades = HistoricalTrades(
            security=SZ000001,
            trading_date=d2,
            stamp=_stamp(d2),
            previous_close=Decimal("10.50"),
            ticks=(
                HistoricalTradeTick(
                    index=0,
                    timestamp=datetime(2026, 7, 14, 9, 25, tzinfo=BEIJING),
                    price=Decimal("10.55"),
                    shares=5000,
                    side="neutral",
                    kind="opening_match",
                ),
            ),
        )
        store.put_historical_trades("demo_market", MARKET_API_VERSION, trades)
        assert store.get_historical_trades("demo_market", MARKET_API_VERSION, Security("SZ", "000001"), d2) == trades

        limit_day = StoredLimitDay(
            trading_date=d2,
            stamp=_stamp(d2),
            complete=True,
            events=(LimitEvent(SZ000001, d2, "sealed", Decimal(50000000), 0),),
        )
        store.put_limit_day("demo_market", MARKET_API_VERSION, limit_day)
        assert store.get_limit_days("demo_market", MARKET_API_VERSION, (d1, d2)) == {d2: limit_day}

        price_limits = HistoricalPriceLimits(SH600519, d1, _stamp(d1), Decimal("1650.00"), Decimal("1350.00"), False)
        store.put_historical_price_limits_many("demo_market", MARKET_API_VERSION, (price_limits,))
        assert store.get_historical_price_limits_many("demo_market", MARKET_API_VERSION, (SH600519,), d1) == {
            SH600519: price_limits,
        }

        board = DragonBoard(stamp=_stamp(d3), trading_date=d3, members=frozenset({SZ000001}))
        store.put_dragon_board("demo_market", MARKET_API_VERSION, board)
        assert store.get_dragon_boards("demo_market", MARKET_API_VERSION, (d2, d3)) == {d3: board}

        populated = store.status()
        assert populated.security_count == 3
        assert populated.day_count == 3
        assert populated.min_trading_date == d1
        assert populated.max_trading_date == d3
        assert populated.size_bytes > 0

        cleared = store.clear()
        assert cleared.security_count == 0
        assert cleared.day_count == 0
        assert cleared.min_trading_date is None
        assert cleared.max_trading_date is None
        assert store.get_intraday_bars("demo_market", MARKET_API_VERSION, SH600519, d1) is None
        assert store.get_daily_bars_range("demo_market", MARKET_API_VERSION, SH510300, d1, d3) is None
        assert store.get_daily_money_flows_range("demo_market", MARKET_API_VERSION, SZ000001, d1, d3) is None
        assert store.get_opening_auctions_many("demo_market", MARKET_API_VERSION, (SZ000001,), d2) == {}
        assert store.get_capital_changes("demo_market", MARKET_API_VERSION, SH600519) is None
        assert store.get_historical_trades("demo_market", MARKET_API_VERSION, SZ000001, d2) is None
        assert store.get_limit_days("demo_market", MARKET_API_VERSION, (d2,)) == {}
        assert store.get_historical_price_limits_many("demo_market", MARKET_API_VERSION, (SH600519,), d1) == {}
        assert store.get_dragon_boards("demo_market", MARKET_API_VERSION, (d3,)) == {}
    finally:
        store.close()


class _MutableClock:
    def __init__(self, current: datetime) -> None:
        self._now = current

    def set(self, current: datetime) -> None:
        self._now = current

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._now.timestamp()


class _CountingMarketCapability(MarketCapability):
    def __init__(self, clock: _MutableClock, *, source: str = "demo_market") -> None:
        self.clock = clock
        self.source = source
        self.calls: dict[str, int] = {
            "facts": 0,
            "intraday_bars": 0,
            "daily_bars_range": 0,
            "daily_money_flows": 0,
            "opening_auctions": 0,
            "capital_changes": 0,
            "historical_trades": 0,
            "limit_events": 0,
            "dragon_board": 0,
        }
        self.fail_with: dict[str, Problem] = {}
        self.suspended_intraday_days: set[tuple[Security, date]] = set()
        self.opening_auction_problems: dict[tuple[Security, date], Problem] = {}
        self.money_flow_problems: dict[Security, Problem] = {}
        self.facts_problems: dict[Security, Problem] = {}
        self.listing_dates: dict[Security, date | None] = {}
        self.daily_close_override: dict[tuple[Security, date], Decimal] = {}
        self.intraday_bars_handler: (
            Callable[
                [tuple[Security, ...], date, datetime, StopSignal | None], dict[Security, HistoricalIntraday | Problem]
            ]
            | None
        ) = None
        self.daily_bars_range_handler: (
            Callable[
                [tuple[Security, ...], date, date, datetime, StopSignal | None],
                dict[Security, HistoricalDailyBars | Problem],
            ]
            | None
        ) = None
        self.daily_money_flows_handler: (
            Callable[
                [tuple[Security, ...], date, date, datetime, StopSignal | None],
                dict[Security, HistoricalDailyMoneyFlows | Problem],
            ]
            | None
        ) = None
        self.opening_auctions_handler: (
            Callable[
                [tuple[Security, ...], date, datetime, StopSignal | None],
                dict[Security, HistoricalOpeningAuction | Problem],
            ]
            | None
        ) = None
        self.daily_bars_range_batches: list[tuple[Security, ...]] = []
        self.capital_changes_batches: list[tuple[Security, ...]] = []

    def _stamp(self, day: date) -> Stamp:
        now = self.clock.now()
        return Stamp(f"in-{self.source}-{day.isoformat()}", now, now, day, self.source)

    def _maybe_fail(self, method: str) -> None:
        problem = self.fail_with.get(method)
        if problem is not None:
            raise Rejected(problem)

    def quotes(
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
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        del deadline, fields, stop
        self.calls["facts"] += 1
        self._maybe_fail("facts")
        today = self.clock.now().astimezone(BEIJING).date()
        out: dict[Security, SecurityFacts | Problem] = {}
        for sec in securities:
            ident = Security(sec.market, sec.code)
            problem = self.facts_problems.get(ident)
            if problem is not None:
                out[sec] = problem
                continue
            is_etf = sec.code.startswith(("51", "15"))
            listing = self.listing_dates.get(ident, date(2020, 1, 2))
            stamp = self._stamp(today)
            out[sec] = SecurityFacts(
                security=Security(sec.market, sec.code, "沪深300ETF" if is_etf else "普通股"),
                stamp=stamp,
                ordinary_a_share=not is_etf,
                st=False,
                suspended=False,
                finance_stamp=stamp,
                listing_date=listing,
                exchange_traded_etf=is_etf,
            )
        return out

    def histories(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, History | Problem]:
        raise NotImplementedError

    def intraday_bars(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalIntraday | Problem]:
        if self.intraday_bars_handler is not None:
            return self.intraday_bars_handler(securities, trading_date, deadline, stop)
        del deadline, stop
        self.calls["intraday_bars"] += 1
        self._maybe_fail("intraday_bars")
        out: dict[Security, HistoricalIntraday | Problem] = {}
        for security in securities:
            ident = Security(security.market, security.code)
            if (ident, trading_date) in self.suspended_intraday_days:
                out[security] = HistoricalIntraday(
                    security=security,
                    trading_date=trading_date,
                    stamp=self._stamp(trading_date),
                    series_kind="ohlc",
                    previous_close=Decimal("10.00"),
                    open_price=None,
                    bars=(),
                )
                continue
            out[security] = HistoricalIntraday(
                security=security,
                trading_date=trading_date,
                stamp=self._stamp(trading_date),
                series_kind="ohlc",
                previous_close=Decimal("10.00"),
                open_price=Decimal("10.10"),
                bars=(
                    HistoricalMinuteBar(
                        start=datetime(trading_date.year, trading_date.month, trading_date.day, 9, 30, tzinfo=BEIJING),
                        end=datetime(trading_date.year, trading_date.month, trading_date.day, 9, 31, tzinfo=BEIJING),
                        open=Decimal("10.10"),
                        high=Decimal("10.20"),
                        low=Decimal("10.05"),
                        close=Decimal("10.15"),
                        volume_shares=Decimal(1000),
                        amount=Decimal("10150.00"),
                    ),
                ),
            )
        return out

    def daily_bars_range(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyBars | Problem]:
        self.daily_bars_range_batches.append(securities)
        if self.daily_bars_range_handler is not None:
            return self.daily_bars_range_handler(securities, start_date, end_date, deadline, stop)
        del deadline, stop
        self.calls["daily_bars_range"] += 1
        self._maybe_fail("daily_bars_range")
        result: dict[Security, HistoricalDailyBars | Problem] = {}
        for security in securities:
            ident = Security(security.market, security.code)
            bars: list[HistoricalDailyBar] = []
            cursor = start_date
            while cursor <= end_date:
                if cursor.weekday() < 5:
                    close = self.daily_close_override.get((ident, cursor), Decimal("10.00"))
                    high = max(close, Decimal("10.20"))
                    low = min(close, Decimal("9.90"))
                    bars.append(
                        HistoricalDailyBar(
                            trading_date=cursor,
                            open=Decimal("10.00"),
                            high=high,
                            low=low,
                            close=close,
                            volume_shares=Decimal(50000),
                            amount=Decimal("510000.00"),
                        )
                    )
                cursor += timedelta(days=1)
            result[security] = HistoricalDailyBars(
                security=security,
                start_date=start_date,
                end_date=end_date,
                stamp=self._stamp(end_date),
                bars=tuple(bars),
                delisted=False,
            )
        return result

    def daily_money_flows(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyMoneyFlows | Problem]:
        if self.daily_money_flows_handler is not None:
            return self.daily_money_flows_handler(securities, start_date, end_date, deadline, stop)
        del deadline, stop
        self.calls["daily_money_flows"] += 1
        self._maybe_fail("daily_money_flows")
        result: dict[Security, HistoricalDailyMoneyFlows | Problem] = {}
        for sec in securities:
            ident = Security(sec.market, sec.code)
            problem = self.money_flow_problems.get(ident)
            if problem is not None:
                result[sec] = problem
                continue
            flows: list[HistoricalDailyMoneyFlow] = []
            cursor = start_date
            while cursor <= end_date:
                if cursor.weekday() < 5:
                    flows.append(HistoricalDailyMoneyFlow(cursor, Decimal("50000.00")))
                cursor += timedelta(days=1)
            result[sec] = HistoricalDailyMoneyFlows(sec, start_date, end_date, self._stamp(end_date), tuple(flows))
        return result

    def opening_auctions(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalOpeningAuction | Problem]:
        if self.opening_auctions_handler is not None:
            return self.opening_auctions_handler(securities, trading_date, deadline, stop)
        del deadline, stop
        self.calls["opening_auctions"] += 1
        self._maybe_fail("opening_auctions")
        result: dict[Security, HistoricalOpeningAuction | Problem] = {}
        for sec in securities:
            ident = Security(sec.market, sec.code)
            problem = self.opening_auction_problems.get((ident, trading_date))
            if problem is not None:
                result[sec] = problem
                continue
            result[sec] = HistoricalOpeningAuction(
                security=sec,
                trading_date=trading_date,
                stamp=self._stamp(trading_date),
                price=Decimal("10.10"),
                matched_shares=2000,
                unmatched_shares=100,
                unmatched_amount=Decimal("1010.00"),
            )
        return result

    def capital_changes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        self.capital_changes_batches.append(securities)
        del deadline, stop
        self.calls["capital_changes"] += 1
        self._maybe_fail("capital_changes")
        today = self.clock.now().astimezone(BEIJING).date()
        return {
            security: CapitalChanges(
                security=security,
                stamp=self._stamp(today),
                actions=(CorporateAction(ex_date=date(2026, 5, 10), cash_dividend_per_10=Decimal("5.00")),),
            )
            for security in securities
        }

    def historical_trades(
        self,
        security: Security,
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalTrades:
        del deadline, stop
        self.calls["historical_trades"] += 1
        self._maybe_fail("historical_trades")
        return HistoricalTrades(
            security=security,
            trading_date=trading_date,
            stamp=self._stamp(trading_date),
            previous_close=Decimal("10.00"),
            ticks=(
                HistoricalTradeTick(
                    index=0,
                    timestamp=datetime(trading_date.year, trading_date.month, trading_date.day, 9, 25, tzinfo=BEIJING),
                    price=Decimal("10.10"),
                    shares=2000,
                    side="buy",
                    kind="opening_match",
                ),
            ),
        )

    def limit_events(
        self,
        days: tuple[date, ...],
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> LimitEvents:
        del as_of, deadline, stop
        self.calls["limit_events"] += 1
        self._maybe_fail("limit_events")
        events = tuple(LimitEvent(SZ000001, day, "sealed", Decimal(10000000), 0) for day in days)
        return LimitEvents(self._stamp(days[-1]), frozenset(days), events, days)

    def dragon_board(
        self,
        day: date,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> DragonBoard:
        del as_of, deadline, stop
        self.calls["dragon_board"] += 1
        self._maybe_fail("dragon_board")
        return DragonBoard(stamp=self._stamp(day), trading_date=day, members=frozenset({SZ000001}))


def test_historical_market_cache_closed_day_gate_zero_repeat_and_no_error_caching(tmp_path: Path) -> None:
    live_day = date(2026, 7, 15)
    closed_day = date(2026, 7, 14)
    earlier_day = date(2026, 7, 13)
    clock = _MutableClock(datetime(2026, 7, 15, 15, 4, 59, tzinfo=BEIJING))

    assert is_closed_trading_day(closed_day, clock.now()) is True
    assert is_closed_trading_day(live_day, clock.now()) is False
    assert is_closed_trading_day(live_day, datetime(2026, 7, 15, 15, 5, 0, tzinfo=BEIJING)) is True

    reader = _CountingMarketCapability(clock, source="plugin_a")
    reader.suspended_intraday_days.add((Security("SH", "510300"), closed_day))
    reader.opening_auction_problems[(Security("SH", "510300"), closed_day)] = Problem("missing_input", "无数据")

    store = MarketHistoryCacheStore(tmp_path)
    try:
        svc = MarketService(clock, reader, source="plugin_a")
        router = MarketRouter(svc)
        cache = HistoricalMarketCache(router, store, clock)
        deadline = clock.now() + timedelta(seconds=30)

        first_intraday = cache.intraday_bars(SH600519, closed_day, deadline)
        assert reader.calls["intraday_bars"] == 1
        suspended_intraday = cache.intraday_bars(SH510300, closed_day, deadline)
        assert suspended_intraday.bars == ()
        assert reader.calls["intraday_bars"] == 2

        unclosed_intraday = cache.intraday_bars(SH600519, live_day, deadline)
        assert unclosed_intraday.trading_date == live_day
        assert reader.calls["intraday_bars"] == 3
        cache.intraday_bars(SH600519, live_day, deadline)
        assert reader.calls["intraday_bars"] == 4

        clock.set(datetime(2026, 7, 15, 15, 5, 0, tzinfo=BEIJING))
        deadline = clock.now() + timedelta(seconds=30)
        cache.intraday_bars(SH600519, live_day, deadline)
        assert reader.calls["intraday_bars"] == 5
        cache.intraday_bars(SH600519, live_day, deadline)
        assert reader.calls["intraday_bars"] == 5

        first_daily = cache.daily_bars_range(SH600519, earlier_day, closed_day, deadline)
        assert reader.calls["daily_bars_range"] == 1
        sub_daily = cache.daily_bars_range(SH600519, closed_day, closed_day, deadline)
        assert tuple(b.trading_date for b in sub_daily.bars) == (closed_day,)
        assert reader.calls["daily_bars_range"] == 1
        assert (
            cache.cached_daily_bars_for((SH600519,), earlier_day, closed_day)[Security("SH", "600519")].bars
            == first_daily.bars
        )

        first_flows = cache.daily_money_flows_range(SH600519, earlier_day, closed_day, deadline)
        assert first_flows is not None and len(first_flows.flows) == 2
        assert reader.calls["daily_money_flows"] == 1
        assert cache.daily_money_flows_range(SH600519, closed_day, closed_day, deadline) is not None
        assert reader.calls["daily_money_flows"] == 1

        first_cap = cache.capital_changes(SH600519, deadline)
        assert reader.calls["capital_changes"] == 1
        assert cache.capital_changes(SH600519, deadline) == first_cap
        assert reader.calls["capital_changes"] == 1

        first_trades = cache.historical_trades(SZ000001, closed_day, deadline)
        assert reader.calls["historical_trades"] == 1
        assert cache.historical_trades(SZ000001, closed_day, deadline) == first_trades
        assert reader.calls["historical_trades"] == 1

        auctions_first = cache.opening_auctions_many((SH600519, SH510300), closed_day, deadline)
        assert isinstance(auctions_first[Security("SH", "600519")], HistoricalOpeningAuction)
        assert isinstance(auctions_first[Security("SH", "510300")], Problem)
        assert reader.calls["opening_auctions"] == 1
        auctions_second = cache.opening_auctions_many((SH600519,), closed_day, deadline)
        assert isinstance(auctions_second[Security("SH", "600519")], HistoricalOpeningAuction)
        assert reader.calls["opening_auctions"] == 1
        reader.opening_auction_problems.pop((Security("SH", "510300"), closed_day))
        auctions_retry = cache.opening_auctions_many((SH510300,), closed_day, deadline)
        assert isinstance(auctions_retry[Security("SH", "510300")], HistoricalOpeningAuction)
        assert reader.calls["opening_auctions"] == 2

        as_of = clock.now()
        limits_first = cache.limit_events((earlier_day, closed_day), as_of, deadline)
        assert reader.calls["limit_events"] == 1
        empty_limits = LimitEvents(_stamp(closed_day, source="plugin_a"), frozenset(), (), (earlier_day, closed_day))
        supp_first = cache.supplement_limit_events(SH600519, empty_limits, as_of, deadline)
        assert len(supp_first.events) == 2
        assert len(supp_first.stamp.limit_basis) == 2
        boards_first = cache.dragon_boards((closed_day,), as_of, deadline)
        assert len(boards_first) == 1
        assert reader.calls["dragon_board"] == 1

        reader.fail_with["intraday_bars"] = Problem("read_failed", "上游断开")
        with pytest.raises(Rejected) as exc_info:
            cache.intraday_bars(SZ000001, earlier_day, deadline)
        assert exc_info.value.problem.code == "read_failed"
        reader.fail_with.pop("intraday_bars")
        recovered = cache.intraday_bars(SZ000001, earlier_day, deadline)
        assert recovered.trading_date == earlier_day

        fresh_svc = MarketService(clock, reader, source="plugin_a")
        fresh_cache = HistoricalMarketCache(MarketRouter(fresh_svc), store, clock)
        before_calls = dict(reader.calls)
        assert fresh_cache.intraday_bars(SH600519, closed_day, deadline) == first_intraday
        assert fresh_cache.intraday_bars(SH510300, closed_day, deadline).bars == ()
        assert fresh_cache.daily_bars_range(SH600519, earlier_day, closed_day, deadline) == first_daily
        assert fresh_cache.daily_money_flows_range(SH600519, earlier_day, closed_day, deadline) == first_flows
        assert fresh_cache.capital_changes(SH600519, deadline) == first_cap
        assert fresh_cache.historical_trades(SZ000001, closed_day, deadline) == first_trades
        assert fresh_cache.opening_auctions_many((SH600519, SH510300), closed_day, deadline)
        assert (
            fresh_cache.limit_events((earlier_day, closed_day), as_of, deadline).complete_days
            == limits_first.complete_days
        )
        supp_cached = fresh_cache.supplement_limit_events(SH600519, empty_limits, as_of, deadline)
        assert len(supp_cached.events) == 2
        assert len(supp_cached.stamp.limit_basis) == 2
        assert fresh_cache.dragon_boards((closed_day,), as_of, deadline) == boards_first
        assert reader.calls == before_calls

        other_reader = _CountingMarketCapability(clock, source="plugin_b")
        router.swap(MarketService(clock, other_reader, source="plugin_b"))
        cache.intraday_bars(SH600519, closed_day, deadline)
        assert other_reader.calls["intraday_bars"] == 1
    finally:
        store.close()


def test_merged_intervals_anti_poisoning_extra_days_and_chunked_persistence(tmp_path: Path) -> None:
    d1, d2, d3, d4, live_day = (
        date(2026, 7, 13),
        date(2026, 7, 14),
        date(2026, 7, 15),
        date(2026, 7, 16),
        date(2026, 7, 17),
    )
    clock = _MutableClock(datetime(2026, 7, 17, 10, 30, tzinfo=BEIJING))
    reader = _CountingMarketCapability(clock, source="v9_mkt")
    store = MarketHistoryCacheStore(tmp_path)
    try:
        svc = MarketService(clock, reader, source="v9_mkt")
        cache = HistoricalMarketCache(svc, store, clock)
        dl = clock.now() + timedelta(seconds=30)

        def wider_daily(
            securities: tuple[Security, ...],
            start_date: date,
            end_date: date,
            deadline: datetime,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalDailyBars | Problem]:
            del start_date, end_date, deadline, stop
            reader.calls["daily_bars_range"] += 1
            bars = tuple(
                HistoricalDailyBar(
                    day, Decimal("10.00"), Decimal("10.20"), Decimal("9.90"), Decimal("10.10"), Decimal(1000), None
                )
                for day in (d1, d2, d3, d4, live_day)
            )
            return {
                sec: HistoricalDailyBars(
                    sec, d1, live_day, _stamp(live_day, source="v9_mkt"), bars, exhausted_start=True
                )
                for sec in securities
            }

        reader.daily_bars_range_handler = wider_daily
        live_slice = cache.daily_bars_range(SH600519, d3, live_day, dl)
        assert tuple(b.trading_date for b in live_slice.bars) == (d3, d4, live_day)
        assert live_slice.exhausted_start is False
        assert store.get_daily_bars_range("v9_mkt", MARKET_API_VERSION, SH600519, d4, live_day) is None

        cached_earlier = cache.daily_bars_range(SH600519, date(2000, 1, 3), d4, dl)
        assert cached_earlier.exhausted_start is True
        assert tuple(b.trading_date for b in cached_earlier.bars) == (d1, d2, d3, d4)
        assert reader.calls["daily_bars_range"] == 1

        with closing(sqlite3.connect(tmp_path / HISTORY_CACHE_DATABASE_NAME)) as raw_conn:
            rows = raw_conn.execute("SELECT start_date, end_date FROM daily_bars_ranges WHERE code='600519'").fetchall()
            assert rows == [("1990-12-19", d4.isoformat())]

        store.put_daily_bars_range(
            "v9_mkt",
            MARKET_API_VERSION,
            HistoricalDailyBars(SZ000001, d1, d2, _stamp(d2), (), delisted=False),
        )
        store.put_daily_bars_range(
            "v9_mkt",
            MARKET_API_VERSION,
            HistoricalDailyBars(SZ000001, d3, d4, _stamp(d4), (), delisted=True),
        )
        with closing(sqlite3.connect(tmp_path / HISTORY_CACHE_DATABASE_NAME)) as raw_conn:
            merged_rows = raw_conn.execute(
                "SELECT start_date, end_date, delisted FROM daily_bars_ranges WHERE code='000001'"
            ).fetchall()
            assert merged_rows == [(d1.isoformat(), d4.isoformat(), 1)]

        def wider_flows(
            securities: tuple[Security, ...],
            start_date: date,
            end_date: date,
            deadline: datetime,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalDailyMoneyFlows | Problem]:
            del start_date, end_date, deadline, stop
            reader.calls["daily_money_flows"] += 1
            flows = tuple(HistoricalDailyMoneyFlow(day, Decimal("100.00")) for day in (d2, d3, d4, live_day))
            return {
                sec: HistoricalDailyMoneyFlows(
                    sec, d2, live_day, _stamp(live_day, source="v9_mkt"), flows, exhausted_start=True
                )
                for sec in securities
            }

        reader.daily_money_flows_handler = wider_flows
        live_flows = cache.daily_money_flows_range(SH600519, d3, live_day, dl)
        assert live_flows is not None and tuple(f.trading_date for f in live_flows.flows) == (d3, d4, live_day)
        assert live_flows.exhausted_start is False
        assert store.get_daily_money_flows_range("v9_mkt", MARKET_API_VERSION, SH600519, d4, live_day) is None
        cached_flows = cache.daily_money_flows_range(SH600519, date(2005, 1, 4), d4, dl)
        assert cached_flows is not None and tuple(f.trading_date for f in cached_flows.flows) == (d2, d3, d4)
        assert cached_flows.exhausted_start is True
        assert reader.calls["daily_money_flows"] == 1

        def intraday_with_extras(
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalIntraday | Problem]:
            del deadline, stop
            reader.calls["intraday_bars"] += 1
            out: dict[Security, HistoricalIntraday | Problem] = {}
            for sec in securities:
                extra_closed = HistoricalIntraday(
                    sec, d3, _stamp(d3, source="v9_mkt"), "ohlc", Decimal("10.00"), Decimal("10.05"), ()
                )
                extra_today = HistoricalIntraday(
                    sec, live_day, _stamp(live_day, source="v9_mkt"), "ohlc", Decimal("10.10"), Decimal("10.20"), ()
                )
                out[sec] = HistoricalIntraday(
                    sec,
                    trading_date,
                    _stamp(trading_date, source="v9_mkt"),
                    "ohlc",
                    Decimal("10.05"),
                    Decimal("10.10"),
                    (),
                    extra_days=(extra_closed, extra_today),
                )
            return out

        reader.intraday_bars_handler = intraday_with_extras
        primary = cache.intraday_bars(SH600519, d4, dl)
        assert primary.extra_days == ()
        assert store.get_intraday_bars("v9_mkt", MARKET_API_VERSION, SH600519, d3) is not None
        assert store.get_intraday_bars("v9_mkt", MARKET_API_VERSION, SH600519, live_day) is None
        assert cache.intraday_bars(SH600519, d3, dl).trading_date == d3
        assert reader.calls["intraday_bars"] == 1

        chunk_secs = tuple(Security("SH", f"601{i:03d}") for i in range(100))
        chunk_calls = 0

        def fail_second_chunk(
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalOpeningAuction | Problem]:
            nonlocal chunk_calls
            del deadline, stop
            chunk_calls += 1
            if chunk_calls == 2:
                raise Rejected(Problem("timeout", "第二片超时"))
            return {
                sec: HistoricalOpeningAuction(sec, trading_date, _stamp(trading_date, source="v9_mkt"))
                for sec in securities
            }

        reader.opening_auctions_handler = fail_second_chunk
        with pytest.raises(Rejected) as timeout_err:
            cache.opening_auctions_many(chunk_secs, d4, dl)
        assert timeout_err.value.problem.code == "timeout"

        persisted_first_chunk = store.get_opening_auctions_many("v9_mkt", MARKET_API_VERSION, chunk_secs, d4)
        assert len(persisted_first_chunk) == 80

        retry_batches: list[int] = []

        def recover_second_chunk(
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalOpeningAuction | Problem]:
            del deadline, stop
            retry_batches.append(len(securities))
            return {
                sec: HistoricalOpeningAuction(sec, trading_date, _stamp(trading_date, source="v9_mkt"))
                for sec in securities
            }

        reader.opening_auctions_handler = recover_second_chunk
        recovered = cache.opening_auctions_many(chunk_secs, d4, dl)
        assert len(recovered) == 100
        assert retry_batches == [20]
    finally:
        store.close()


def test_closing_limits_derive_from_cached_facts_and_retry_missing_facts(tmp_path: Path) -> None:
    d_target = date(2026, 7, 15)
    clock = _MutableClock(datetime(2026, 7, 16, 10, 0, tzinfo=BEIJING))
    reader = _CountingMarketCapability(clock, source="cl_mkt")
    ipo_stock = Security("SH", "600001")
    reader.listing_dates[ipo_stock] = date(2026, 7, 13)
    for sec in (ipo_stock, SZ000001):
        reader.daily_close_override[(sec, d_target)] = Decimal("11.00")
    reader.daily_close_override[(Security("SH", "688001"), d_target)] = Decimal("12.00")
    reader.facts_problems[Security("SZ", "000001")] = Problem("read_failed", "临时目录失败")

    store = MarketHistoryCacheStore(tmp_path)
    try:
        svc = MarketService(clock, reader, source="cl_mkt")
        cache = HistoricalMarketCache(svc, store, clock)
        dl = clock.now() + timedelta(seconds=30)
        as_of = clock.now()
        events = LimitEvents(_stamp(d_target, source="cl_mkt"), frozenset(), (), (d_target,))

        batch = cache.supplement_limit_events_many((SH688001, SH510300, ipo_stock, SZ000001), events, as_of, dl)
        star_res = batch[Security("SH", "688001")]
        assert len(star_res.events) == 1 and star_res.events[0].status == "sealed"
        assert star_res.stamp.limit_basis[0].ratio == Decimal("0.20")
        assert batch[Security("SH", "510300")] is events
        assert batch[ipo_stock].events[0].status == "unsealed"
        assert batch[ipo_stock].stamp.limit_basis[0].method == "unrestricted"
        assert batch[SZ000001].events == ()
        assert "临时目录失败" in batch[SZ000001].closing_problems[0][1].message

        fresh_cache = HistoricalMarketCache(MarketService(clock, reader, source="cl_mkt"), store, clock)
        before = dict(reader.calls)
        cached_batch = fresh_cache.supplement_limit_events_many((SH688001, SH510300, ipo_stock), events, as_of, dl)
        assert cached_batch[Security("SH", "688001")].events == star_res.events
        assert cached_batch[Security("SH", "510300")] is events
        assert cached_batch[ipo_stock].events == batch[ipo_stock].events
        assert reader.calls == before

        reader.facts_problems.pop(Security("SZ", "000001"))
        recovered_sz = fresh_cache.supplement_limit_events(SZ000001, events, as_of, dl)
        assert len(recovered_sz.events) == 1 and recovered_sz.events[0].status == "sealed"
    finally:
        store.close()


def _make_market_plugin_descriptor(plugin_id: str, reader: _CountingMarketCapability) -> PluginDescriptor:
    class _MemoryMarketPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return {}

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return reader if capability_id == MARKET_CAPABILITY_ID else None

        def close(self) -> None:
            return None

    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id=plugin_id,
            name="历史缓存测试行情插件",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={MARKET_CAPABILITY_ID: MARKET_API_VERSION},
        ),
        plugin_class=_MemoryMarketPlugin,
    )


def _http_client(app, *, port: int = 9001) -> TestClient:
    base = f"http://127.0.0.1:{port}"
    return TestClient(
        app,
        base_url=base,
        client=("127.0.0.1", 3222),
        headers={"Origin": base},
    )


def test_host_http_history_cache_status_clear_and_zero_repeat_across_restart(tmp_path: Path) -> None:
    d1 = date(2026, 7, 13)
    d2 = date(2026, 7, 14)
    d3 = date(2026, 7, 15)
    clock = _MutableClock(datetime(2026, 7, 16, 10, 0, tzinfo=BEIJING))
    reader1 = _CountingMarketCapability(clock, source="hist_market")
    plugin1 = _make_market_plugin_descriptor("hist_market", reader1)

    with (
        open_workbench(tmp_path, port=9001, clock=clock, plugins=(plugin1,), synchronous="OFF") as app,
        _http_client(app) as http,
    ):
        select_resp = http.put(
            "/api/workbench/plugins/capabilities/market",
            json={"plugin_id": "hist_market"},
        )
        assert select_resp.status_code == 200

        initial = http.get("/api/workbench/market/history-cache")
        assert initial.status_code == 200
        initial_body = initial.json()
        assert initial_body["security_count"] == 0
        assert initial_body["day_count"] == 0
        assert initial_body["min_trading_date"] is None
        assert initial_body["max_trading_date"] is None
        assert initial_body["size_bytes"] > 0

        cache: HistoricalMarketCache = app.state.market_history_cache
        deadline = clock.now() + timedelta(seconds=30)
        as_of = clock.now()
        cache.intraday_bars(SH600519, d1, deadline)
        cache.daily_bars_range(SH510300, d1, d3, deadline)
        cache.daily_money_flows_range(SH600519, d1, d3, deadline)
        cache.opening_auctions_many((SH600519, SZ000001), d2, deadline)
        cache.capital_changes(SH600519, deadline)
        cache.historical_trades(SZ000001, d2, deadline)
        cache.limit_events((d1, d2), as_of, deadline)
        cache.dragon_boards((d3,), as_of, deadline)

        populated = http.get("/api/workbench/market/history-cache")
        assert populated.status_code == 200
        pop_body = populated.json()
        assert pop_body["security_count"] == 3
        assert pop_body["day_count"] == 3
        assert pop_body["min_trading_date"] == "2026-07-13"
        assert pop_body["max_trading_date"] == "2026-07-15"
        assert pop_body["size_bytes"] > 0

    reader2 = _CountingMarketCapability(clock, source="hist_market")
    plugin2 = _make_market_plugin_descriptor("hist_market", reader2)
    with (
        open_workbench(tmp_path, port=9001, clock=clock, plugins=(plugin2,), synchronous="OFF") as app,
        _http_client(app) as http,
    ):
        cache = app.state.market_history_cache
        deadline = clock.now() + timedelta(seconds=30)
        as_of = clock.now()
        assert cache.intraday_bars(SH600519, d1, deadline).trading_date == d1
        assert len(cache.daily_bars_range(SH510300, d1, d3, deadline).bars) == 3
        flows = cache.daily_money_flows_range(SH600519, d1, d3, deadline)
        assert flows is not None and len(flows.flows) == 3
        assert Security("SH", "600519") in cache.opening_auctions_many((SH600519, SZ000001), d2, deadline)
        assert len(cache.capital_changes(SH600519, deadline).actions) == 1
        assert len(cache.historical_trades(SZ000001, d2, deadline).ticks) == 1
        assert cache.limit_events((d1, d2), as_of, deadline).complete_days == frozenset({d1, d2})
        assert len(cache.dragon_boards((d3,), as_of, deadline)) == 1
        assert all(count == 0 for count in reader2.calls.values())

        missing_key = http.delete("/api/workbench/market/history-cache")
        assert missing_key.status_code == 422

        cleared = http.delete(
            "/api/workbench/market/history-cache",
            headers={"Idempotency-Key": "clear-key-1"},
        )
        assert cleared.status_code == 200
        cleared_body = cleared.json()
        assert cleared_body["security_count"] == 0
        assert cleared_body["day_count"] == 0
        assert cleared_body["min_trading_date"] is None
        assert cleared_body["max_trading_date"] is None

        cache.intraday_bars(SH600519, d1, deadline)
        assert reader2.calls["intraday_bars"] == 1
        rebuilt = http.get("/api/workbench/market/history-cache").json()
        assert rebuilt["security_count"] == 1
        assert rebuilt["day_count"] == 1

        replay = http.delete(
            "/api/workbench/market/history-cache",
            headers={"Idempotency-Key": "clear-key-1"},
        )
        assert replay.status_code == 200
        assert replay.json() == cleared_body
        still_rebuilt = http.get("/api/workbench/market/history-cache").json()
        assert still_rebuilt["security_count"] == 1

        cleared_again = http.delete(
            "/api/workbench/market/history-cache",
            headers={"Idempotency-Key": "clear-key-2"},
        )
        assert cleared_again.status_code == 200
        assert cleared_again.json()["security_count"] == 0


def test_backups_exclude_history_cache_and_restore_auto_recreates_it(tmp_path: Path) -> None:
    live_dir = tmp_path / "live"
    restored_dir = tmp_path / "restored"
    clock = _MutableClock(datetime(2026, 7, 16, 10, 0, tzinfo=BEIJING))
    reader = _CountingMarketCapability(clock, source="hist_market")
    plugin = _make_market_plugin_descriptor("hist_market", reader)

    with (
        open_workbench(live_dir, port=9001, clock=clock, plugins=(plugin,), synchronous="OFF") as app,
        _http_client(app) as http,
    ):
        assert (
            http.put("/api/workbench/plugins/capabilities/market", json={"plugin_id": "hist_market"}).status_code == 200
        )
        cache: HistoricalMarketCache = app.state.market_history_cache
        cache.intraday_bars(SH600519, date(2026, 7, 14), clock.now() + timedelta(seconds=30))
        assert (live_dir / HISTORY_CACHE_DATABASE_NAME).exists()

        created = http.post("/api/workbench/backups")
        assert created.status_code == 200
        backup_id = created.json()["backup_id"]

        backup_folder = live_dir / "backups" / backup_id
        backup_files = {p.name for p in backup_folder.iterdir()}
        assert backup_files == {"workbench.json", "workbench.sqlite3", "manifest.json"}
        manifest = json.loads((backup_folder / "manifest.json").read_text(encoding="utf-8"))
        assert set(manifest["sha256"].keys()) == {"workbench.json", "workbench.sqlite3"}

        assert http.post(f"/api/workbench/backups/{backup_id}/verify").status_code == 200
        restored = http.post(f"/api/workbench/backups/{backup_id}/restore", json={"directory": str(restored_dir)})
        assert restored.status_code == 200

        restored_files = {p.name for p in restored_dir.iterdir()}
        assert restored_files == {"workbench.json", "workbench.sqlite3"}
        assert not (restored_dir / HISTORY_CACHE_DATABASE_NAME).exists()

    with (
        open_workbench(restored_dir, port=9002, clock=clock, plugins=(), synchronous="OFF") as restored_app,
        _http_client(restored_app, port=9002) as http,
    ):
        assert (restored_dir / HISTORY_CACHE_DATABASE_NAME).exists()
        status = http.get("/api/workbench/market/history-cache")
        assert status.status_code == 200
        body = status.json()
        assert body["security_count"] == 0
        assert body["day_count"] == 0
        assert body["min_trading_date"] is None
        assert body["max_trading_date"] is None


def test_open_workbench_does_not_create_history_cache_when_main_db_invalid(tmp_path: Path) -> None:
    bad_dir = tmp_path / "broken"
    bad_dir.mkdir()
    (bad_dir / "workbench.json").write_text('{"format": "broken"}', encoding="utf-8")

    with pytest.raises(FormatError), open_workbench(bad_dir, port=9003, plugins=(), synchronous="OFF"):
        pass

    assert not (bad_dir / HISTORY_CACHE_DATABASE_NAME).exists()


def test_history_cache_store_batch_queries_across_chunk_boundary(tmp_path: Path) -> None:
    day = date(2026, 7, 14)
    other_day = date(2026, 7, 13)
    securities = tuple(Security("SH", f"600{i:03d}") for i in range(455))
    missing = tuple(Security("SZ", f"000{i:03d}") for i in range(5))
    intraday_values = [
        HistoricalIntraday(
            security=sec,
            trading_date=day,
            stamp=_stamp(day),
            series_kind="ohlc",
            previous_close=Decimal("10.00"),
            open_price=Decimal("10.10"),
            bars=(),
        )
        for sec in securities
    ]
    auction_values = [
        HistoricalOpeningAuction(
            security=sec,
            trading_date=day,
            stamp=_stamp(day),
            price=Decimal(f"{11 + (idx % 5)}.00"),
            matched_shares=1000,
        )
        for idx, sec in enumerate(securities)
    ]

    store = MarketHistoryCacheStore(tmp_path)
    try:
        store.put_intraday_bars_many("demo_market", MARKET_API_VERSION, intraday_values)
        store.put_intraday_bars_many(
            "demo_market",
            MARKET_API_VERSION,
            (
                HistoricalIntraday(
                    security=missing[0],
                    trading_date=other_day,
                    stamp=_stamp(other_day),
                    series_kind="ohlc",
                    previous_close=Decimal("10.00"),
                    open_price=None,
                    bars=(),
                ),
            ),
        )
        store.put_intraday_bars_many(
            "other_market",
            MARKET_API_VERSION,
            (
                HistoricalIntraday(
                    security=missing[1],
                    trading_date=day,
                    stamp=_stamp(day, source="other_market"),
                    series_kind="ohlc",
                    previous_close=Decimal("10.00"),
                    open_price=None,
                    bars=(),
                ),
            ),
        )
        store.put_opening_auctions_many("demo_market", MARKET_API_VERSION, auction_values)

        query = (*securities, securities[0], *missing)
        got_intraday = store.get_intraday_bars_many("demo_market", MARKET_API_VERSION, query, day)
        assert got_intraday == {item.security: item for item in intraday_values}

        got_auctions = store.get_opening_auctions_many("demo_market", MARKET_API_VERSION, query, day)
        assert got_auctions == {item.security: item for item in auction_values}

        assert store.get_intraday_bars_many("demo_market", MARKET_API_VERSION, (securities[0],), day) == {
            securities[0]: intraday_values[0]
        }
        assert store.get_opening_auctions_many("demo_market", MARKET_API_VERSION, (securities[-1],), day) == {
            securities[-1]: auction_values[-1]
        }
    finally:
        store.close()


def test_historical_cache_daily_bars_range_many_and_capital_changes_many(tmp_path: Path) -> None:
    d1, d2 = date(2026, 7, 13), date(2026, 7, 14)
    clock = _MutableClock(datetime(2026, 7, 15, 10, 0, tzinfo=BEIJING))
    reader = _CountingMarketCapability(clock, source="batch_mkt")
    store = MarketHistoryCacheStore(tmp_path)
    svc = MarketService(clock, reader, source="batch_mkt")
    cache = HistoricalMarketCache(svc, store, clock)
    dl = clock.now() + timedelta(seconds=30)
    try:
        first_daily = cache.daily_bars_range_many((SH600519,), d1, d2, dl)
        assert isinstance(first_daily[Security("SH", "600519")], HistoricalDailyBars)
        second_daily = cache.daily_bars_range_many((SH600519, SZ000001), d1, d2, dl)
        assert isinstance(second_daily[Security("SZ", "000001")], HistoricalDailyBars)
        assert reader.daily_bars_range_batches == [(Security("SH", "600519"),), (Security("SZ", "000001"),)]
        assert cache.daily_bars_range_many((SH600519, SZ000001), d2, d2, dl)
        assert len(reader.daily_bars_range_batches) == 2

        first_cap = cache.capital_changes_many((SH600519,), dl)
        assert isinstance(first_cap[Security("SH", "600519")], CapitalChanges)
        second_cap = cache.capital_changes_many((SH600519, SZ000001), dl)
        assert isinstance(second_cap[Security("SZ", "000001")], CapitalChanges)
        assert reader.capital_changes_batches == [(Security("SH", "600519"),), (Security("SZ", "000001"),)]

        chunk_secs = tuple(Security("SH", f"600{i:03d}") for i in range(455))
        daily_values = [
            HistoricalDailyBars(
                sec,
                d1,
                d2,
                _stamp(d2, source="batch_mkt"),
                (
                    HistoricalDailyBar(
                        d1, Decimal("10.00"), Decimal("10.50"), Decimal("9.80"), Decimal("10.20"), Decimal(1000), None
                    ),
                ),
            )
            for sec in chunk_secs
        ]
        cap_values = [CapitalChanges(sec, _stamp(d2, source="batch_mkt"), ()) for sec in chunk_secs]
        store.put_daily_bars_range_many("batch_mkt", MARKET_API_VERSION, daily_values)
        store.put_capital_changes_many("batch_mkt", MARKET_API_VERSION, cap_values, covered_through=d2)
        got_daily = store.get_daily_bars_range_many("batch_mkt", MARKET_API_VERSION, chunk_secs, d1, d2)
        got_cap = store.get_capital_changes_many("batch_mkt", MARKET_API_VERSION, chunk_secs)
        assert len(got_daily) == 455
        assert len(got_cap) == 455
        assert got_daily[chunk_secs[-1]].bars[0].close == Decimal("10.20")
        assert got_cap[chunk_secs[0]].covered_through == d2
    finally:
        svc.close()
        store.close()


def test_history_cache_store_roundtrips_trade_precision_and_rebuilds_on_schema_mismatch(tmp_path: Path) -> None:
    d1 = date(2026, 7, 13)
    d2 = date(2026, 7, 14)
    intraday = HistoricalIntraday(
        security=SH600519,
        trading_date=d1,
        stamp=_stamp(d1),
        series_kind="ohlc",
        previous_close=Decimal("1500.00"),
        open_price=Decimal("1505.00"),
        bars=(
            HistoricalMinuteBar(
                start=datetime(2026, 7, 13, 9, 30, tzinfo=BEIJING),
                end=datetime(2026, 7, 13, 9, 31, tzinfo=BEIJING),
                open=Decimal("1505.00"),
                high=Decimal("1510.00"),
                low=Decimal("1504.00"),
                close=Decimal("1508.50"),
                volume_shares=Decimal(12000),
                amount=Decimal("18090000.00"),
            ),
        ),
    )
    minute_trades = HistoricalTrades(
        security=SZ000001,
        trading_date=d2,
        stamp=_stamp(d2),
        previous_close=Decimal("10.50"),
        ticks=(
            HistoricalTradeTick(
                index=0,
                timestamp=datetime(2026, 7, 14, 9, 30, tzinfo=BEIJING),
                price=Decimal("10.55"),
                shares=5000,
                side="buy",
                kind="continuous",
            ),
        ),
        timestamp_precision="minute",
    )

    store = MarketHistoryCacheStore(tmp_path)
    try:
        store.put_intraday_bars("demo_market", MARKET_API_VERSION, intraday)
        store.put_historical_trades("demo_market", MARKET_API_VERSION, minute_trades)
        loaded = store.get_historical_trades("demo_market", MARKET_API_VERSION, Security("SZ", "000001"), d2)
        assert loaded == minute_trades
        assert loaded is not None
        assert loaded.timestamp_precision == "minute"
    finally:
        store.close()

    db_path = tmp_path / HISTORY_CACHE_DATABASE_NAME
    with closing(sqlite3.connect(db_path)) as raw_conn:
        assert raw_conn.execute("PRAGMA user_version").fetchone() == (3,)
        raw_conn.execute('CREATE TABLE "obsolete""table" (id INTEGER PRIMARY KEY)')
        raw_conn.execute("DROP TABLE historical_price_limits")
        raw_conn.execute("PRAGMA user_version=2")
        raw_conn.commit()

    rebuilt = MarketHistoryCacheStore(tmp_path)
    try:
        assert rebuilt.get_historical_trades("demo_market", MARKET_API_VERSION, SZ000001, d2) is None
        assert rebuilt.get_intraday_bars("demo_market", MARKET_API_VERSION, SH600519, d1) is None
        rebuilt.put_historical_trades("demo_market", MARKET_API_VERSION, minute_trades)
    finally:
        rebuilt.close()

    with closing(sqlite3.connect(db_path)) as check_conn:
        assert check_conn.execute("PRAGMA user_version").fetchone() == (3,)
        tables = {row[0] for row in check_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert 'obsolete"table' not in tables
        assert {
            "daily_money_flows",
            "daily_money_flows_ranges",
            "opening_auctions",
            "historical_price_limits",
        } <= tables

    reopened = MarketHistoryCacheStore(tmp_path)
    try:
        persisted = reopened.get_historical_trades("demo_market", MARKET_API_VERSION, SZ000001, d2)
        assert persisted == minute_trades
        assert persisted is not None
        assert persisted.timestamp_precision == "minute"
    finally:
        reopened.close()


def test_store_sliced_reads_only_mark_exhausted_start_when_no_earlier_rows(tmp_path: Path) -> None:
    d1 = date(2026, 9, 11)
    d2 = date(2026, 9, 14)
    d3 = date(2026, 9, 15)
    d4 = date(2026, 9, 16)
    sec_ipo = Security("SH", "688801")
    sec_empty = Security("SH", "510300")
    bars = tuple(
        HistoricalDailyBar(
            day, Decimal("10.00"), Decimal("10.20"), Decimal("9.90"), Decimal("10.10"), Decimal(1000), None
        )
        for day in (d1, d2, d3, d4)
    )
    flows = tuple(HistoricalDailyMoneyFlow(day, Decimal("500.00")) for day in (d2, d3, d4))

    store = MarketHistoryCacheStore(tmp_path, synchronous="OFF")
    try:
        store.put_daily_bars_range(
            "v9_mkt",
            MARKET_API_VERSION,
            HistoricalDailyBars(sec_ipo, d1, d4, _stamp(d4, source="v9_mkt"), bars, exhausted_start=True),
        )
        store.put_daily_bars_range(
            "v9_mkt",
            MARKET_API_VERSION,
            HistoricalDailyBars(sec_empty, d1, d4, _stamp(d4, source="v9_mkt"), (), exhausted_start=True),
        )
        store.put_daily_money_flows_range(
            "v9_mkt",
            MARKET_API_VERSION,
            HistoricalDailyMoneyFlows(sec_ipo, d2, d4, _stamp(d4, source="v9_mkt"), flows, exhausted_start=True),
        )
        store.put_daily_money_flows_range(
            "v9_mkt",
            MARKET_API_VERSION,
            HistoricalDailyMoneyFlows(sec_empty, d2, d4, _stamp(d4, source="v9_mkt"), (), exhausted_start=True),
        )

        single_day = store.get_daily_bars_range("v9_mkt", MARKET_API_VERSION, sec_ipo, d4, d4)
        assert single_day is not None
        assert tuple(b.trading_date for b in single_day.bars) == (d4,)
        assert single_day.exhausted_start is False

        mid_slice = store.get_daily_bars_range("v9_mkt", MARKET_API_VERSION, sec_ipo, d3, d4)
        assert mid_slice is not None
        assert tuple(b.trading_date for b in mid_slice.bars) == (d3, d4)
        assert mid_slice.exhausted_start is False

        at_ipo = store.get_daily_bars_range("v9_mkt", MARKET_API_VERSION, sec_ipo, d1, d3)
        assert at_ipo is not None
        assert tuple(b.trading_date for b in at_ipo.bars) == (d1, d2, d3)
        assert at_ipo.exhausted_start is True

        before_ipo = store.get_daily_bars_range("v9_mkt", MARKET_API_VERSION, sec_ipo, date(2026, 8, 1), d2)
        assert before_ipo is not None
        assert tuple(b.trading_date for b in before_ipo.bars) == (d1, d2)
        assert before_ipo.exhausted_start is True

        pre_listing_empty = store.get_daily_bars_range(
            "v9_mkt", MARKET_API_VERSION, sec_ipo, date(2026, 7, 1), date(2026, 8, 1)
        )
        assert pre_listing_empty is not None
        assert pre_listing_empty.bars == ()
        assert pre_listing_empty.exhausted_start is True

        always_empty = store.get_daily_bars_range("v9_mkt", MARKET_API_VERSION, sec_empty, d4, d4)
        assert always_empty is not None
        assert always_empty.bars == ()
        assert always_empty.exhausted_start is True

        flow_single = store.get_daily_money_flows_range("v9_mkt", MARKET_API_VERSION, sec_ipo, d4, d4)
        assert flow_single is not None
        assert tuple(f.trading_date for f in flow_single.flows) == (d4,)
        assert flow_single.exhausted_start is False

        flow_at_start = store.get_daily_money_flows_range("v9_mkt", MARKET_API_VERSION, sec_ipo, d2, d3)
        assert flow_at_start is not None
        assert tuple(f.trading_date for f in flow_at_start.flows) == (d2, d3)
        assert flow_at_start.exhausted_start is True

        flow_empty = store.get_daily_money_flows_range("v9_mkt", MARKET_API_VERSION, sec_empty, d4, d4)
        assert flow_empty is not None
        assert flow_empty.flows == ()
        assert flow_empty.exhausted_start is True
    finally:
        store.close()
