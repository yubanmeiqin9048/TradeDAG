import ast
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, Thread
from unittest.mock import Mock
from uuid import uuid4

import pytest
from tradedag_sdk.data import (
    Bar,
    BookLevel,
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
    History,
    InputSpec,
    LimitBasis,
    LimitEvent,
    LimitEvents,
    Quote,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.market import MarketCapability, StopSignal

from tests.unit.test_strategy_catalog import END, START, STOCK, Clock
from tradedag.kernel.types import BEIJING, Problem, Rejected, Security
from tradedag.market.service import MarketService


def _stamp(clock: Clock, *, source: str = "raw", source_time: datetime | None = None) -> Stamp:
    now = clock.now()
    return Stamp(uuid4().hex, now, source_time, now.astimezone(BEIJING).date(), source)


def _quote(
    clock: Clock,
    security: Security = STOCK,
    *,
    last: Decimal | None = Decimal("8.4"),
    opening: Decimal | None = Decimal("8.08"),
    previous_close: Decimal | None = Decimal(8),
    with_book: bool = True,
    problems: tuple[Problem, ...] = (),
    source: str = "raw",
) -> Quote:
    evidence = _stamp(clock, source=source)
    book_stamp = _stamp(clock, source=source) if with_book else None
    bids = (BookLevel(1, Decimal("8.4"), Decimal(100)),) if with_book else ()
    rate = last / previous_close - 1 if last is not None and previous_close else None
    return Quote(
        security=security,
        stamp=evidence,
        last=last,
        open=opening,
        previous_close=previous_close,
        change_rate=rate,
        bids=bids,
        asks=(),
        book_stamp=book_stamp,
        high=Decimal("8.5"),
        volume_shares=Decimal(200000),
        amount=Decimal(1680000),
        low=Decimal("8.0"),
        problems=problems,
    )


def _facts(
    clock: Clock,
    security: Security = STOCK,
    *,
    name: str | None = "普通股",
    ordinary: bool | None = True,
    etf: bool | None = False,
    t_plus_zero: bool | None = False,
    st: bool | None = False,
    suspended: bool | None = False,
    financial: bool = False,
    circulating: Decimal | None = Decimal(120000),
    total: Decimal | None = Decimal(200000),
    upper_limit: Decimal | None = Decimal("8.80"),
    lower_limit: Decimal | None = Decimal("7.20"),
    problems: tuple[Problem, ...] = (),
    source: str = "raw",
) -> SecurityFacts:
    evidence = _stamp(clock, source=source)
    fin_stamp = _stamp(clock, source=source) if financial else None
    return SecurityFacts(
        security=replace(security, name=name),
        stamp=evidence,
        ordinary_a_share=ordinary,
        st=st,
        suspended=suspended,
        circulating_shares=circulating if financial else None,
        total_shares=total if financial else None,
        finance_stamp=fin_stamp,
        exchange_traded_etf=etf,
        t_plus_zero=t_plus_zero,
        upper_limit=upper_limit,
        lower_limit=lower_limit,
        problems=problems,
    )


def _bar(start: datetime, minutes: int | None = None, *, close: Decimal = Decimal(10), complete: bool = True) -> Bar:
    if minutes is None:
        s = start.replace(hour=9, minute=30, second=0, microsecond=0)
        e = start.replace(hour=15, minute=0, second=0, microsecond=0)
    else:
        s = start
        e = start + timedelta(minutes=minutes)
    return Bar(s, e, complete, Decimal(10), Decimal(15), Decimal(6), close, Decimal(100), Decimal(1000))


def test_board_cache_reuses_published_days_and_retries_unknown() -> None:
    clock = Clock()
    reader = Mock(spec=MarketCapability)
    service = MarketService(clock, reader, source="sample")
    first = START.date() - timedelta(days=2)
    second = START.date() - timedelta(days=1)
    reader.dragon_board.side_effect = [
        DragonBoard(_stamp(clock), first, frozenset({STOCK})),
        DragonBoard(_stamp(clock), second, None),
        DragonBoard(_stamp(clock), second, frozenset({STOCK})),
    ]
    assert service.dragon_boards((first, second), START, END)[1].members is None
    assert service.dragon_boards((first, second), START, END)[1].members == {STOCK}
    assert service.dragon_boards((second,), START, END)[0].stamp.source == "sample"
    assert reader.dragon_board.call_count == 3


def test_only_uncovered_security_days_are_supplemented_and_cached() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    market = MarketService(clock, reader, source="sample")
    days = market.previous_trading_days(START.date() - timedelta(days=1), 4)
    sealed = LimitEvent(STOCK, days[0], "sealed", Decimal(500), 2)
    broken = LimitEvent(STOCK, days[1], "broken", None, 1)
    other = LimitEvent(Security("SH", "600000"), days[3], "sealed")
    original = LimitEvents(_stamp(clock), frozenset({days[2]}), (sealed, broken, other), days)
    etf = Security("SH", "510300")
    star = Security("SH", "688001")

    def read_facts(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, SecurityFacts | Problem]:
        del dl, fields, stop
        out: dict[Security, SecurityFacts | Problem] = {}
        for sec in secs:
            out[sec] = SecurityFacts(
                security=replace(sec, name="科创龙头" if sec == star else "普通股"),
                stamp=_stamp(clock),
                ordinary_a_share=True,
                st=False,
                suspended=False,
                finance_stamp=_stamp(clock),
                listing_date=date(2020, 1, 2),
            )
        return out

    def read_daily(
        secs: tuple[Security, ...],
        start_date: date,
        end_date: date,
        dl: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyBars | Problem]:
        del dl, stop
        out: dict[Security, HistoricalDailyBars | Problem] = {}
        for sec in secs:
            if sec == STOCK:
                bars = (
                    HistoricalDailyBar(
                        days[2],
                        Decimal("10.00"),
                        Decimal("10.20"),
                        Decimal("9.90"),
                        Decimal("10.00"),
                        Decimal(10000),
                        Decimal(100000),
                    ),
                    HistoricalDailyBar(
                        days[3],
                        Decimal("10.00"),
                        Decimal("10.50"),
                        Decimal("9.80"),
                        Decimal("10.00"),
                        Decimal(10000),
                        Decimal(100000),
                    ),
                )
            else:
                bars = (
                    HistoricalDailyBar(
                        days[2],
                        Decimal("10.00"),
                        Decimal("10.00"),
                        Decimal("10.00"),
                        Decimal("10.00"),
                        Decimal(10000),
                        Decimal(100000),
                    ),
                    HistoricalDailyBar(
                        days[3],
                        Decimal("11.00"),
                        Decimal("11.40"),
                        Decimal("10.50"),
                        Decimal("11.40"),
                        Decimal(10000),
                        Decimal(110000),
                    ),
                )
            out[sec] = HistoricalDailyBars(sec, start_date, end_date, _stamp(clock), bars)
        return out

    def read_caps(
        secs: tuple[Security, ...], dl: datetime, *, stop: StopSignal | None = None
    ) -> dict[Security, CapitalChanges | Problem]:
        del dl, stop
        return {
            sec: CapitalChanges(
                sec,
                _stamp(clock),
                (CorporateAction(ex_date=days[3], cash_dividend_per_10=Decimal("5.00")),) if sec == star else (),
            )
            for sec in secs
        }

    reader.facts_fn = read_facts
    reader.daily_bars_range_fn = read_daily
    reader.capital_changes_fn = read_caps

    result = market.supplement_limit_events(STOCK, original, START, END)
    expected_basis = LimitBasis(
        STOCK, days[3], None, None, None, None, Decimal("10.00"), False, "below_high", Decimal("10.50")
    )
    expected_event = LimitEvent(replace(STOCK, name="普通股"), days[3], "unsealed")
    assert result.events == (sealed, broken, expected_event)
    assert result.stamp.source == "sample" and result.stamp.limit_basis == (expected_basis,)
    assert result.complete_days == original.complete_days
    assert market.supplement_limit_events(STOCK, result, START, END) is result

    calls_before = len(reader.calls)
    reused = market.supplement_limit_events(STOCK, original, START, END)
    assert reused.events == (sealed, broken, expected_event)
    assert reused.stamp.limit_basis == (expected_basis,)
    assert len(reader.calls) == calls_before

    batch = market.supplement_limit_events_many((STOCK, star, etf), original, START, END)
    assert batch[etf] is original
    star_res = batch[star]
    assert len(star_res.events) == 1
    assert star_res.events[0].status == "sealed"
    assert star_res.stamp.limit_basis[0].reference == Decimal("9.50")
    assert star_res.stamp.limit_basis[0].upper_limit == Decimal("11.40")
    assert star_res.stamp.limit_basis[0].adjusted is True

    calls_after_batch = len(reader.calls)
    assert market.supplement_limit_events(etf, original, START, END) is original
    assert market.supplement_limit_events(star, original, START, END).events == star_res.events
    assert reader.calls[calls_after_batch:] == [
        ("daily_bars_range", ((star,), market.previous_trading_days(days[0], 2)[0], days[1]))
    ]

    pre_reform_days = market.previous_trading_days(date(2026, 6, 12), 2)
    pre_events = LimitEvents(_stamp(clock), frozenset(), (), pre_reform_days)
    pre_res = market.supplement_limit_events(STOCK, pre_events, START, END)
    assert not pre_res.events
    assert len(pre_res.closing_problems) == 2
    assert all("不复权日线" in problem.message for _, problem in pre_res.closing_problems)

    bad_calendar = LimitEvents(_stamp(clock), frozenset(), (), (days[0], days[3]))
    with pytest.raises(Rejected, match="交易日历不一致"):
        market.supplement_limit_events(STOCK, bad_calendar, START, END)


class FakeReader(MarketCapability):
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.calls: list[tuple[str, object]] = []
        self.closed = False
        self.quotes_fn = None
        self.facts_fn = None
        self.histories_fn = None
        self.intraday_bars_fn = None
        self.daily_bars_range_fn = None
        self.capital_changes_fn = None
        self.daily_money_flows_fn = None
        self.opening_auctions_fn = None

    def close(self) -> None:
        self.closed = True

    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        self.calls.append(("quotes", (securities, fields)))
        if self.quotes_fn is not None:
            return self.quotes_fn(securities, deadline, fields=fields, stop=stop)
        want_book = "book" in fields
        return {
            sec: _quote(
                self.clock,
                sec,
                with_book=want_book,
            )
            for sec in securities
        }

    def facts(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        self.calls.append(("facts", (securities, fields)))
        if self.facts_fn is not None:
            return self.facts_fn(securities, deadline, fields=fields, stop=stop)
        financial = bool(set(fields) & {"circulating_shares", "total_shares"})
        need_name = "name" in fields
        need_limits = bool(set(fields) & {"upper_limit", "lower_limit"})
        return {
            sec: _facts(
                self.clock,
                sec,
                name="普通股" if need_name else None,
                ordinary=True if need_name or "ordinary_a_share" in fields else None,
                etf=False if "exchange_traded_etf" in fields else None,
                t_plus_zero=False if "t_plus_zero" in fields else None,
                st=False if "st" in fields else None,
                suspended=False if "suspended" in fields else None,
                financial=financial,
                upper_limit=Decimal("8.80") if need_limits else None,
                lower_limit=Decimal("7.20") if need_limits else None,
            )
            for sec in securities
        }

    def histories(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, History | Problem]:
        self.calls.append(("histories", (securities, spec, as_of)))
        if self.histories_fn is not None:
            return self.histories_fn(securities, spec, as_of, deadline, stop=stop)
        bars = tuple(_bar(as_of - timedelta(days=n)) for n in range(spec.window, 0, -1))
        return {sec: History(sec, spec, _stamp(self.clock), bars) for sec in securities}

    def intraday_bars(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalIntraday | Problem]:
        self.calls.append(("intraday_bars", (securities, trading_date)))
        if self.intraday_bars_fn is not None:
            return self.intraday_bars_fn(securities, trading_date, deadline, stop=stop)
        return {
            sec: HistoricalIntraday(sec, trading_date, _stamp(self.clock), "ohlc", None, None, ()) for sec in securities
        }

    def daily_bars_range(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyBars | Problem]:
        self.calls.append(("daily_bars_range", (securities, start_date, end_date)))
        if self.daily_bars_range_fn is not None:
            return self.daily_bars_range_fn(securities, start_date, end_date, deadline, stop=stop)
        return {sec: HistoricalDailyBars(sec, start_date, end_date, _stamp(self.clock), ()) for sec in securities}

    def capital_changes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        self.calls.append(("capital_changes", securities))
        if self.capital_changes_fn is not None:
            return self.capital_changes_fn(securities, deadline, stop=stop)
        return {sec: CapitalChanges(sec, _stamp(self.clock), ()) for sec in securities}

    def daily_money_flows(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyMoneyFlows | Problem]:
        self.calls.append(("daily_money_flows", (securities, start_date, end_date)))
        if self.daily_money_flows_fn is not None:
            return self.daily_money_flows_fn(securities, start_date, end_date, deadline, stop=stop)
        return {}

    def opening_auctions(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalOpeningAuction | Problem]:
        self.calls.append(("opening_auctions", (securities, trading_date)))
        if self.opening_auctions_fn is not None:
            return self.opening_auctions_fn(securities, trading_date, deadline, stop=stop)
        return {}


def test_calendar_comes_from_cached_xshg_sessions_without_reader(local_sessions: tuple[date, ...]) -> None:
    service = MarketService(Clock(), reader=None)
    assert service.trading_day(date(1990, 12, 2)) == "unknown"
    assert service.trading_day(date(1990, 12, 3)) == "unknown"
    assert service.trading_day(date(1990, 12, 19)) == "open"
    assert service.trading_day(date(2026, 10, 1)) == "closed"
    assert service.trading_day(date(2026, 11, 21)) == "closed"
    assert service.trading_day(date(2026, 12, 31)) == "open"
    assert service.trading_day(date(2027, 1, 1)) == "unknown"
    assert service.held_days(date(2026, 11, 20), date(2026, 11, 23)) == 1
    assert service.held_days(START.date(), START.date()) == 0
    with pytest.raises(Rejected) as exc:
        service.held_days(date(2026, 12, 30), date(2027, 1, 1))
    assert exc.value.problem.code == "missing_input"
    with pytest.raises(Rejected) as invalid:
        service.held_days(date(2026, 11, 23), date(2026, 11, 20))
    assert invalid.value.problem.code == "invalid"
    assert service.cached_name(STOCK) is None


def test_missing_reader_rejects_data_reads_without_zero_fill() -> None:
    service = MarketService(Clock(), reader=None)
    spec = InputSpec("day", "none", False, 1)
    for call in (
        lambda: service.quote(STOCK, END),
        lambda: service.quote_many((STOCK,), END, fields=("last",)),
        lambda: service.facts(STOCK, END),
        lambda: service.facts_many((STOCK,), END, fields=("name",)),
        lambda: service.history(STOCK, spec, START, END),
    ):
        with pytest.raises(Rejected) as exc:
            call()
        assert exc.value.problem.code == "read_failed"
    assert service.quote_many((), END, fields=("last",)) == {}
    assert service.facts_many((), END, fields=("name",)) == {}
    service.close()


def test_unsupported_security_rejected_before_calling_reader() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    bad = Security("SH", "510301")
    for call in (
        lambda: service.quote(bad, END),
        lambda: service.quote_many((bad,), END, fields=("last",)),
        lambda: service.facts(bad, END),
        lambda: service.facts_many((bad,), END, fields=("name",)),
        lambda: service.history(bad, InputSpec("day", "none", False, 1), START, END),
    ):
        with pytest.raises(Rejected) as exc:
            call()
        assert (exc.value.problem.code, exc.value.problem.subject) == ("unsupported", bad)
    assert reader.calls == []


def test_quote_freshness_fixed_prices_and_pre_open_rule() -> None:
    clock = Clock()
    clock.at = START.replace(hour=9, minute=20)
    reader = FakeReader(clock)
    service = MarketService(clock, reader, source="test_market")

    pre_open = service.quote(STOCK, clock.at + timedelta(minutes=20))
    assert pre_open.open is None and pre_open.previous_close == Decimal(8)

    clock.at = START
    first = service.quote(STOCK, END)
    assert first.open == Decimal("8.08") and first.previous_close == Decimal(8)
    assert (
        first.stamp.source == "test_market"
        and first.book_stamp is not None
        and first.book_stamp.source == "test_market"
    )

    clock.at += timedelta(seconds=5)
    assert service.quote(STOCK, END) is first
    assert len(reader.calls) == 2

    clock.at += timedelta(microseconds=1)
    reader.quotes_fn = lambda secs, dl, *, fields, stop=None: {
        sec: _quote(clock, sec, last=Decimal(9), opening=None, previous_close=None) for sec in secs
    }
    second = service.quote(STOCK, END)
    assert second.last == Decimal(9)
    assert second.open == Decimal("8.08") and second.previous_close == Decimal(8)
    assert second.change_rate == Decimal("0.125")
    assert second.stamp != first.stamp


def test_quote_rejects_expired_stamp_or_book_stamp_from_slow_reader() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)

    def slow_depth(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        quote_stamp = _stamp(clock)
        clock.at += timedelta(seconds=6)
        book_stamp = _stamp(clock)
        return {sec: replace(_quote(clock, sec), stamp=quote_stamp, book_stamp=book_stamp) for sec in secs}

    reader.quotes_fn = slow_depth
    with pytest.raises(Rejected) as exc:
        service.quote(STOCK, END)
    assert exc.value.problem.code == "expired"
    assert service.observation is not None and service.observation[1] is False


@pytest.mark.parametrize("failure", ["limits", "depth"])
def test_dynainfo_trial_preserves_quote_failures_after_cache_reuse(failure: str) -> None:
    from tests.unit.test_formula_engine import expression
    from tradedag.formula.engine import evaluate
    from tradedag.formula.validation import dependencies, select
    from tradedag.workflow.trial import run_batch_trial

    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    if failure == "limits":
        problems = tuple(
            Problem("read_failed", "涨跌停边界读取失败。", subject=STOCK, field=f)
            for f in ("upper_limit", "lower_limit")
        )
        reader.facts_fn = lambda secs, dl, *, fields, stop=None: {
            sec: _facts(clock, sec, upper_limit=None, lower_limit=None, problems=problems) for sec in secs
        }
    else:
        problems = tuple(Problem("read_failed", "五档盘口不可用。", subject=STOCK, field=f) for f in ("bids", "asks"))
        reader.quotes_fn = lambda secs, dl, *, fields, stop=None: {
            sec: _quote(clock, sec, with_book=False, problems=problems) for sec in secs
        }

    first = service.quote(STOCK, END)
    if failure == "limits":
        assert service.quote(STOCK, END) is first
    else:
        assert service.quote_many((STOCK,), END, fields=("last",))[STOCK] is first

    def trial(token: str) -> float:
        snapshot, _ = expression(f"结果:{token};")
        formulas = Mock(evaluate=evaluate, dependencies=lambda d, u: dependencies(select(d, u)))
        outcome = run_batch_trial(
            formulas,
            None,
            service,
            Mock(),
            clock,
            mode="security",
            securities=(STOCK,),
            definition=snapshot.definition,
            use=snapshot.use,
        )
        (item,) = outcome.items
        if item.problem is not None:
            raise Rejected(item.problem)
        return item.outputs["结果"]

    assert trial("DYNAINFO(7)") == 8.4
    if failure == "depth":
        assert trial("涨停价") == 8.8
    else:
        with pytest.raises(Rejected) as caught:
            trial("涨停价")
        assert (caught.value.problem.code, caught.value.problem.field) == ("read_failed", "upper_limit")


def test_quote_many_dedup_partial_cache_member_problem_and_expiry() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    other = Security("SZ", "000002")

    first = service.quote_many((STOCK, STOCK), END, fields=("last",))
    assert isinstance(first[STOCK], Quote)
    assert reader.calls == [("quotes", ((STOCK,), ("last",)))]

    def second_batch(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        return {secs[0]: Problem("missing_input", "来源未返回该证券的数据。", subject=secs[0])}

    reader.quotes_fn = second_batch
    mixed = service.quote_many((STOCK, other), END, fields=("last",))
    assert mixed[STOCK] is first[STOCK]
    missing_other = mixed[other]
    assert isinstance(missing_other, Problem) and missing_other.code == "missing_input"
    assert reader.calls[-1] == ("quotes", ((other,), ("last",)))

    reader.quotes_fn = None
    with_limits = service.facts_many((STOCK,), END, fields=("upper_limit",))[STOCK]
    assert isinstance(with_limits, SecurityFacts) and with_limits.upper_limit == Decimal("8.80")

    clock.at += timedelta(seconds=6)
    s1, s2 = STOCK, other

    def slow_multi(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        q1 = _quote(clock, s1, with_book=False)
        clock.at += timedelta(seconds=6)
        q2 = _quote(clock, s2, with_book=False)
        return {s1: q1, s2: q2}

    reader.quotes_fn = slow_multi
    expired_batch = service.quote_many((s1, s2), END, fields=("last",))
    first_item = expired_batch[s1]
    assert isinstance(first_item, Problem) and first_item.code == "expired"
    assert isinstance(expired_batch[s2], Quote)


def test_facts_five_second_and_daily_financial_and_cached_name() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    other = Security("SZ", "000002")

    basic_fields = (
        "name",
        "ordinary_a_share",
        "exchange_traded_etf",
        "t_plus_zero",
        "st",
        "suspended",
        "upper_limit",
        "lower_limit",
    )
    fin_fields = (*basic_fields, "circulating_shares", "total_shares", "listing_date")

    basic = service.facts(STOCK, END)
    assert basic.circulating_shares is None and service.cached_name(STOCK) == "普通股"
    assert (basic.upper_limit, basic.lower_limit) == (Decimal("8.80"), Decimal("7.20"))
    assert reader.calls == [("facts", ((STOCK,), basic_fields))]

    clock.at += timedelta(seconds=5)
    assert service.facts(STOCK, END) is basic
    assert len(reader.calls) == 1

    fin = service.facts(STOCK, END, financial=True)
    assert fin.circulating_shares == Decimal(120000) and fin.finance_stamp is not None
    assert reader.calls[-1] == ("facts", ((STOCK,), ("circulating_shares", "total_shares", "listing_date")))

    clock.at += timedelta(seconds=6)
    reused_fin = service.facts(STOCK, END, financial=True)
    assert reused_fin.finance_stamp == fin.finance_stamp
    assert (reused_fin.upper_limit, reused_fin.lower_limit) == (Decimal("8.80"), Decimal("7.20"))
    assert reader.calls[-1] == ("facts", ((STOCK,), ("suspended",)))

    clock.at += timedelta(days=1)
    assert service.cached_name(STOCK) is None
    next_day = service.facts(STOCK, clock.at + timedelta(minutes=1), financial=True)
    assert next_day.finance_stamp != fin.finance_stamp
    assert reader.calls[-1] == ("facts", ((STOCK,), fin_fields))

    names = service.facts_many((other,), clock.at + timedelta(minutes=1), fields=("name",))
    assert isinstance(names[other], SecurityFacts) and service.cached_name(other) == "普通股"
    count_before = len(reader.calls)
    assert service.cached_name(other) == "普通股"
    assert len(reader.calls) == count_before

    capital = service.facts_many((STOCK, other), clock.at + timedelta(minutes=1), fields=("circulating_shares",))
    stock_cap = capital[STOCK]
    assert isinstance(stock_cap, SecurityFacts) and stock_cap.finance_stamp == next_day.finance_stamp
    assert reader.calls[-1] == ("facts", ((other,), ("circulating_shares",)))


def test_facts_limits_daily_cache_pre_open_none_and_problem_retry() -> None:
    clock = Clock()
    clock.at = START.replace(hour=9, minute=10)
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    no_limit_stock = Security("SH", "688815")
    dl = lambda: clock.at + timedelta(minutes=1)

    reader.facts_fn = lambda secs, *_a, **_kw: {
        sec: _facts(clock, sec, upper_limit=None, lower_limit=None) for sec in secs
    }
    pre_open = service.facts_many((no_limit_stock,), dl(), fields=("upper_limit", "lower_limit"))[no_limit_stock]
    assert isinstance(pre_open, SecurityFacts) and pre_open.upper_limit is None
    assert len(reader.calls) == 1

    clock.at = START.replace(hour=9, minute=20)
    post_open_none = service.facts_many((no_limit_stock,), dl(), fields=("upper_limit", "lower_limit"))[no_limit_stock]
    assert isinstance(post_open_none, SecurityFacts) and post_open_none.upper_limit is None
    assert len(reader.calls) == 2

    clock.at = START.replace(hour=10, minute=0)
    cached_none = service.facts_many((no_limit_stock,), dl(), fields=("upper_limit", "lower_limit"))[no_limit_stock]
    assert isinstance(cached_none, SecurityFacts) and cached_none.upper_limit is None
    assert len(reader.calls) == 2

    problem = Problem("read_failed", "涨跌停读取失败", subject=STOCK, field="upper_limit")
    reader.facts_fn = lambda secs, *_a, **_kw: {
        sec: _facts(clock, sec, upper_limit=None, lower_limit=None, problems=(problem,)) for sec in secs
    }
    failed = service.facts_many((STOCK,), dl(), fields=("upper_limit", "lower_limit"))[STOCK]
    assert isinstance(failed, SecurityFacts) and failed.problems == (problem,)
    calls_after_fail = len(reader.calls)

    reader.facts_fn = lambda secs, *_a, **_kw: {
        sec: _facts(clock, sec, upper_limit=Decimal("11.00"), lower_limit=Decimal("9.00")) for sec in secs
    }
    recovered = service.facts_many((STOCK,), dl(), fields=("upper_limit", "lower_limit"))[STOCK]
    assert isinstance(recovered, SecurityFacts)
    assert (recovered.upper_limit, recovered.lower_limit) == (Decimal("11.00"), Decimal("9.00"))
    assert len(reader.calls) == calls_after_fail + 1
    assert reader.calls[-1] == ("facts", ((STOCK,), ("upper_limit", "lower_limit")))

    clock.at = START.replace(hour=14, minute=30)
    cached_ok = service.facts_many((STOCK,), dl(), fields=("upper_limit", "lower_limit"))[STOCK]
    assert isinstance(cached_ok, SecurityFacts) and cached_ok.upper_limit == Decimal("11.00")
    assert len(reader.calls) == calls_after_fail + 1


@pytest.mark.parametrize("prefetch", [(), ("name",), ("total_shares",)])
def test_batch_facts_merge_observed_name_with_finance_and_reuse_by_identity(prefetch: tuple[str, ...]) -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    request = replace(STOCK, name="旧名称")
    if prefetch:
        service.facts_many((request,), END, fields=prefetch)
    fields = ("name", "total_shares")
    result = service.facts_many((request,), END, fields=fields)[STOCK]
    assert isinstance(result, SecurityFacts) and result.security.name == "普通股"
    assert result.total_shares == Decimal(200000)
    count = len(reader.calls)
    cached = service.facts_many((STOCK,), END, fields=fields)[request]
    assert isinstance(cached, SecurityFacts) and cached.security.name == "普通股"
    assert service.cached_name(request) == "普通股" and len(reader.calls) == count
    clock.at += timedelta(days=1)
    assert service.cached_name(request) is None


def test_batch_names_survive_eviction_before_delivery() -> None:
    clock = Clock()
    service = MarketService(clock, FakeReader(clock))
    securities = tuple(Security("SZ", f"{index:06d}", name="旧名称") for index in range(1, 2050))
    result = service.facts_many(securities, END, fields=("name",))
    assert len(result) == len(securities)
    assert all(isinstance(entry, SecurityFacts) and entry.security.name == "普通股" for entry in result.values())


def test_missing_market_name_never_uses_request_name() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    request = replace(STOCK, name="昔日名称")
    reader.facts_fn = lambda secs, *args, **kwargs: {
        sec: SecurityFacts(sec, _stamp(clock), None, None, None) for sec in secs
    }
    assert service.facts(request, END).security.name is None
    for fields in ((), ("name",), ("total_shares", "name")):
        result = service.facts_many((request,), END, fields=fields)[STOCK]
        assert isinstance(result, SecurityFacts) and result.security.name is None
    assert service.cached_name(request) is None


def test_history_caching_window_slicing_incremental_delta_and_in_progress_ttl() -> None:
    clock = Clock()
    clock.at = START.replace(hour=10, minute=0)
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    spec_big = InputSpec("5m", "none", False, 4)

    bars_store = [
        _bar(clock.at - timedelta(minutes=20), 5, close=Decimal(10)),
        _bar(clock.at - timedelta(minutes=15), 5, close=Decimal(11)),
        _bar(clock.at - timedelta(minutes=10), 5, close=Decimal(12)),
        _bar(clock.at - timedelta(minutes=5), 5, close=Decimal(13)),
    ]

    def read_histories(
        secs: tuple[Security, ...], spec: InputSpec, as_of: datetime, dl: datetime, *, stop: StopSignal | None = None
    ) -> dict[Security, History | Problem]:
        selected = tuple(
            b for b in bars_store if b.end <= as_of or (spec.include_in_progress and b.start <= as_of < b.end)
        )
        return {
            sec: History(replace(sec, name="今日名称"), spec, _stamp(clock), selected[-spec.window :]) for sec in secs
        }

    reader.histories_fn = read_histories
    big = service.history(STOCK, spec_big, clock.at, clock.at + timedelta(minutes=1))
    assert [b.close for b in big.bars] == [Decimal(10), Decimal(11), Decimal(12), Decimal(13)]

    small_spec = replace(spec_big, window=2)
    small = service.history(STOCK, small_spec, clock.at, clock.at + timedelta(minutes=1))
    assert small.bars == big.bars[-2:] and small.stamp == big.stamp and len(reader.calls) == 1

    bars_store[-1] = replace(bars_store[-1], close=Decimal(99))
    bars_store.append(_bar(clock.at, 5, close=Decimal(14)))
    clock.at += timedelta(minutes=5)
    incremental = service.history(STOCK, spec_big, clock.at, clock.at + timedelta(minutes=1))
    assert incremental.security.name == "今日名称"
    assert [b.close for b in incremental.bars] == [Decimal(11), Decimal(12), Decimal(13), Decimal(14)]
    assert reader.calls[-1] == ("histories", ((STOCK,), replace(spec_big, window=1), clock.at))

    refreshed = service.history(STOCK, spec_big, clock.at, clock.at + timedelta(minutes=1), refresh=True)
    assert refreshed.bars[-2].close == Decimal(99) and refreshed.stamp != incremental.stamp

    live_spec = InputSpec("1m", "forward", True, 1)
    live_bar = _bar(clock.at, 1, close=Decimal(20), complete=False)
    reader.histories_fn = lambda secs, spec, as_of, dl, *, stop=None: {
        sec: History(sec, spec, _stamp(clock), (live_bar,)) for sec in secs
    }
    first_live = service.history(STOCK, live_spec, clock.at, clock.at + timedelta(minutes=1))
    count_before = len(reader.calls)
    clock.at += timedelta(seconds=5)
    assert service.history(STOCK, live_spec, clock.at, clock.at + timedelta(minutes=1)) is first_live
    assert len(reader.calls) == count_before

    clock.at += timedelta(microseconds=1)
    service.history(STOCK, live_spec, clock.at, clock.at + timedelta(minutes=1))
    assert len(reader.calls) == count_before + 1

    def stale_live(
        secs: tuple[Security, ...], spec: InputSpec, as_of: datetime, dl: datetime, *, stop: StopSignal | None = None
    ) -> dict[Security, History | Problem]:
        old_stamp = _stamp(clock)
        clock.at += timedelta(seconds=6)
        return {sec: History(sec, spec, old_stamp, (live_bar,)) for sec in secs}

    reader.histories_fn = stale_live
    clock.at += timedelta(seconds=6)
    with pytest.raises(Rejected) as expired:
        service.history(STOCK, live_spec, clock.at, clock.at + timedelta(minutes=1))
    assert expired.value.problem.code == "expired"


def test_configurable_source_label_applied_to_all_stamps() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader, source="custom_plugin")

    quote = service.quote(STOCK, END)
    assert quote.stamp.source == "custom_plugin"
    assert quote.book_stamp is not None and quote.book_stamp.source == "custom_plugin"

    facts = service.facts(STOCK, END, financial=True)
    assert facts.stamp.source == "custom_plugin"
    assert facts.finance_stamp is not None and facts.finance_stamp.source == "custom_plugin"

    history = service.history(STOCK, InputSpec("day", "none", False, 1), START, END)
    assert history.stamp.source == "custom_plugin"


def test_deadline_enforcement_and_exception_sanitization() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)

    with pytest.raises(Rejected) as expired:
        service.quote(STOCK, START)
    assert expired.value.problem.code == "timeout" and reader.calls == []

    def slow_clock_reader(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        clock.at += timedelta(seconds=10)
        return {sec: _quote(clock, sec) for sec in secs}

    reader.quotes_fn = slow_clock_reader
    with pytest.raises(Rejected) as late:
        service.quote(STOCK, START + timedelta(seconds=5))
    assert late.value.problem.code == "timeout"

    def broken(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        raise RuntimeError("secret-token-and-host:7709")

    reader.quotes_fn = broken
    with pytest.raises(Rejected) as failed:
        service.quote(STOCK, clock.at + timedelta(seconds=10))
    assert failed.value.problem.code == "read_failed"
    assert "secret-token" not in failed.value.problem.message
    assert service.observation is not None and service.observation[1] is False


def test_caller_timeout_keeps_in_flight_counted_and_close_drains_it() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    other = Security("SZ", "000002")

    cached_quote = service.quote(STOCK, END)
    entered, release, stop_seen = Event(), Event(), Event()

    def blocked_quote(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        entered.set()
        release.wait(5)
        if stop is not None and stop.is_set():
            stop_seen.set()
        return {sec: _quote(clock, sec) for sec in secs}

    reader.quotes_fn = blocked_quote
    with pytest.raises(Rejected) as timed_out:
        service.quote(other, START + timedelta(milliseconds=80))
    assert timed_out.value.problem.code == "timeout"
    assert entered.wait(2)
    assert service.in_flight == 1
    assert service.quote(STOCK, END) is cached_quote

    close_done = Event()
    closer = Thread(target=lambda: (service.close(), close_done.set()))
    closer.start()
    try:
        assert not close_done.wait(0.1)
        with pytest.raises(Rejected) as closed_err:
            service.facts(other, END)
        assert closed_err.value.problem.code == "read_failed"
    finally:
        release.set()
        closer.join(timeout=2)

    assert close_done.is_set()
    assert stop_seen.is_set()
    assert service.in_flight == 0
    assert reader.closed is False


def test_quote_many_and_facts_many_cache_checks_field_coverage() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    other = Security("SZ", "000002")
    quote_step = [0]

    def partial_quotes(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        quote_step[0] += 1
        wanted = set(fields)
        if other in secs and "last" in wanted:
            raise Rejected(Problem("read_failed", "该证券不支持读取现价。"))
        last_price = Decimal("8.4") if quote_step[0] == 1 else Decimal("8.5")
        return {
            sec: Quote(
                security=sec,
                stamp=_stamp(clock),
                last=last_price if "last" in wanted else None,
                open=Decimal("8.08") if "open" in wanted else None,
                previous_close=Decimal("8.0") if "previous_close" in wanted else None,
                change_rate=Decimal("0.05") if "change_rate" in wanted else None,
                bids=(),
                asks=(),
                book_stamp=None,
                high=Decimal("8.6") if "high" in wanted else None,
                volume_shares=Decimal(200000) if "volume_shares" in wanted else None,
                amount=Decimal(1680000) if "amount" in wanted else None,
                low=Decimal("8.0") if "low" in wanted else None,
                problems=(),
            )
            for sec in secs
        }

    reader.quotes_fn = partial_quotes
    t1 = clock.now()
    first_q = service.quote_many((STOCK,), END, fields=("last",))[STOCK]
    assert isinstance(first_q, Quote) and first_q.last == Decimal("8.4")
    assert first_q.stamp.received_at == t1

    clock.at += timedelta(seconds=2)
    t2 = clock.now()
    second_batch = service.quote_many((STOCK, other), END, fields=("high",))
    assert isinstance(high_other := second_batch[other], Quote) and high_other.high == Decimal("8.6")
    second_q = second_batch[STOCK]
    assert isinstance(second_q, Quote) and second_q.high == Decimal("8.6")
    assert second_q.stamp != first_q.stamp
    assert second_q.stamp.received_at == t2
    assert second_q.last is None
    assert reader.calls[-1] == ("quotes", ((STOCK, other), ("high",)))

    clock.at += timedelta(seconds=1)
    both_q = service.quote_many((STOCK,), END, fields=("last", "high"))[STOCK]
    assert isinstance(both_q, Quote)
    assert both_q.last == Decimal("8.5") and both_q.high == Decimal("8.6")
    assert both_q.stamp.received_at == clock.now()
    assert reader.calls[-1] == ("quotes", ((STOCK,), ("last", "high")))
    assert service.quote_many((STOCK,), END, fields=("high",))[STOCK] is both_q
    assert len(reader.calls) == 3

    facts_step = [0]

    def partial_facts(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, SecurityFacts | Problem]:
        facts_step[0] += 1
        wanted = set(fields)
        if other in secs and wanted == {"circulating_shares"}:
            raise Rejected(Problem("read_failed", "该证券不支持读取流通股本。"))
        fin_stamp = _stamp(clock) if wanted & {"circulating_shares", "total_shares"} else None
        circ = Decimal(120000) if facts_step[0] == 1 else Decimal(125000)
        return {
            sec: SecurityFacts(
                security=replace(sec, name="普通股" if "name" in wanted else None),
                stamp=_stamp(clock),
                ordinary_a_share=True if "name" in wanted else None,
                st=None,
                suspended=None,
                circulating_shares=circ if "circulating_shares" in wanted else None,
                total_shares=Decimal(200000) if "total_shares" in wanted else None,
                finance_stamp=fin_stamp,
            )
            for sec in secs
        }

    reader.facts_fn = partial_facts
    t3 = clock.now()
    first_f = service.facts_many((STOCK,), END, fields=("circulating_shares",))[STOCK]
    assert isinstance(first_f, SecurityFacts) and first_f.circulating_shares == Decimal(120000)
    assert first_f.finance_stamp is not None and first_f.finance_stamp.received_at == t3

    clock.at += timedelta(seconds=2)
    t4 = clock.now()
    facts_batch = service.facts_many((STOCK, other), END, fields=("total_shares",))
    assert isinstance(total_other := facts_batch[other], SecurityFacts) and total_other.total_shares == Decimal(200000)
    second_f = facts_batch[STOCK]
    assert isinstance(second_f, SecurityFacts) and second_f.total_shares == Decimal(200000)
    assert second_f.finance_stamp is not None and second_f.finance_stamp.received_at == t4
    assert second_f.circulating_shares == Decimal(120000)
    assert reader.calls[-1] == ("facts", ((STOCK, other), ("total_shares",)))

    single_f = service.facts(other, END, financial=True)
    assert single_f.circulating_shares == Decimal(125000) and single_f.total_shares == Decimal(200000)
    assert reader.calls[-1] == (
        "facts",
        (
            (other,),
            (
                "name",
                "ordinary_a_share",
                "exchange_traded_etf",
                "t_plus_zero",
                "st",
                "suspended",
                "upper_limit",
                "lower_limit",
                "circulating_shares",
                "listing_date",
            ),
        ),
    )

    clock.at += timedelta(seconds=1)
    both_f = service.facts_many((STOCK,), END, fields=("circulating_shares", "total_shares"))[STOCK]
    assert isinstance(both_f, SecurityFacts)
    assert both_f.circulating_shares == Decimal(120000) and both_f.total_shares == Decimal(200000)
    assert both_f.finance_stamp is not None and both_f.finance_stamp.received_at == t4
    assert service.facts_many((STOCK,), END, fields=("circulating_shares",))[STOCK] is both_f
    assert len(reader.calls) == 6


def test_fixed_previous_close_recomputes_change_pct_and_dynainfo_14() -> None:
    from tests.unit.test_formula_engine import expression
    from tradedag.formula.engine import evaluate
    from tradedag.formula.validation import dependencies, select
    from tradedag.workflow.trial import run_batch_trial

    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)

    first = service.quote(STOCK, END)
    assert first.previous_close == Decimal(8)

    clock.at += timedelta(seconds=6)
    reader.quotes_fn = lambda secs, dl, *, fields, stop=None: {
        sec: replace(_quote(clock, sec, last=Decimal("8.4"), previous_close=Decimal(7)), change_rate=Decimal("0.20"))
        for sec in secs
    }
    second = service.quote(STOCK, END)
    assert second.previous_close == Decimal(8)
    assert second.change_rate == Decimal("0.05")

    snapshot, _ = expression("结果:DYNAINFO(14);")
    formulas = Mock(evaluate=evaluate, dependencies=lambda d, u: dependencies(select(d, u)))
    outcome = run_batch_trial(
        formulas,
        None,
        service,
        Mock(),
        clock,
        mode="security",
        securities=(STOCK,),
        definition=snapshot.definition,
        use=snapshot.use,
    )
    assert outcome.items[0].outputs["结果"] == 0.05


def test_facts_does_not_backfill_previous_trading_day_finance_when_today_missing() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)

    day1 = service.facts(STOCK, END, financial=True)
    assert day1.circulating_shares == Decimal(120000)
    assert day1.total_shares == Decimal(200000)
    assert day1.finance_stamp is not None

    clock.at += timedelta(days=1)
    reader.facts_fn = lambda secs, dl, *, fields, stop=None: {sec: _facts(clock, sec, financial=False) for sec in secs}
    day2 = service.facts(STOCK, clock.at + timedelta(minutes=1), financial=True)
    assert day2.circulating_shares is None
    assert day2.total_shares is None
    assert day2.finance_stamp is None


def test_market_reader_system_exit_returns_sanitized_read_failed_and_does_not_hang() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)

    def exiting_quote(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        raise SystemExit("CANARY_MARKET_SYSTEM_EXIT")

    reader.quotes_fn = exiting_quote
    with pytest.raises(Rejected) as exc:
        service.quote(STOCK, clock.now() + timedelta(seconds=1))
    assert exc.value.problem.code == "read_failed"
    assert "CANARY_MARKET_SYSTEM_EXIT" not in exc.value.problem.message
    service.drain()
    assert service.in_flight == 0


def test_host_market_modules_do_not_import_eltdx() -> None:
    root = Path(__file__).resolve().parents[1] / "market"
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert "eltdx" not in imported, f"{path.name} 不应导入 eltdx"


def test_market_service_allows_index_reference_securities_for_quotes_history_and_facts() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    hs300 = Security("SH", "000300")
    chinext = Security("SZ", "399006")
    spec = InputSpec("day", "none", False, 2)

    q = service.quote(hs300, END)
    assert q.security == hs300
    many = service.quote_many((STOCK, hs300, chinext), END, fields=("last", "change_pct"))
    assert isinstance(many[hs300], Quote)
    assert isinstance(many[chinext], Quote)
    hist = service.history(hs300, spec, clock.now(), END)
    assert hist.security == hs300
    facts_map = service.facts_many((hs300,), END, fields=("name",))
    assert isinstance(facts_map[hs300], SecurityFacts)

    with pytest.raises(Rejected) as auction_err:
        service.auction(hs300, clock.now().date(), "open", END)
    assert auction_err.value.problem.code == "unsupported"
    with pytest.raises(Rejected) as bad_err:
        service.quote(Security("SH", "510301"), END)
    assert bad_err.value.problem.code == "unsupported"


def test_facts_merge_preserves_name_industry_and_listing_date_without_overwrite() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    listing = date(2005, 4, 3)

    def partial_facts(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, SecurityFacts | Problem]:
        wanted = set(fields)
        fin = bool(wanted & {"circulating_shares", "total_shares", "listing_date"})
        return {
            sec: SecurityFacts(
                security=replace(sec, name="平安银行" if "name" in wanted else None),
                stamp=_stamp(clock),
                ordinary_a_share=True if "name" in wanted else None,
                st=None,
                suspended=None,
                circulating_shares=Decimal(100000) if "circulating_shares" in wanted else None,
                total_shares=Decimal(200000) if "total_shares" in wanted else None,
                finance_stamp=_stamp(clock) if fin else None,
                listing_date=listing if "listing_date" in wanted else None,
                industry="银行" if "industry" in wanted else None,
                blocks=frozenset({"银行", "深股通"}) if "blocks" in wanted else None,
            )
            for sec in secs
        }

    reader.facts_fn = partial_facts
    named = service.facts_many((STOCK,), END, fields=("name",))[STOCK]
    assert isinstance(named, SecurityFacts) and named.security.name == "平安银行"

    with_industry = service.facts_many((STOCK,), END, fields=("industry",))[STOCK]
    assert isinstance(with_industry, SecurityFacts)
    assert with_industry.security.name == "平安银行" and with_industry.industry == "银行"
    assert service.cached_name(STOCK) == "平安银行"

    both_dir = service.facts_many((STOCK,), END, fields=("name", "industry"))[STOCK]
    assert isinstance(both_dir, SecurityFacts)
    assert both_dir.security.name == "平安银行" and both_dir.industry == "银行"
    assert len(reader.calls) == 2

    with_blocks = service.facts_many((STOCK,), END, fields=("blocks",))[STOCK]
    assert isinstance(with_blocks, SecurityFacts)
    assert with_blocks.blocks == frozenset({"银行", "深股通"})
    assert with_blocks.security.name == "平安银行" and with_blocks.industry == "银行"
    cached_blocks = service.facts_many((STOCK,), END, fields=("name", "blocks"))[STOCK]
    assert isinstance(cached_blocks, SecurityFacts) and cached_blocks.blocks == frozenset({"银行", "深股通"})
    assert len(reader.calls) == 3

    service.facts_many((STOCK,), END, fields=("listing_date",))
    service.facts(STOCK, END, financial=True)
    merged_fin = service.facts_many((STOCK,), END, fields=("circulating_shares", "total_shares", "listing_date"))[STOCK]
    assert isinstance(merged_fin, SecurityFacts)
    assert merged_fin.listing_date == listing
    assert merged_fin.circulating_shares == Decimal(100000)
    assert merged_fin.total_shares == Decimal(200000)
    assert len(reader.calls) == 5


def test_quote_orthogonal_merge_and_large_fixed_price_capacity() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)

    first_book = service.quote(STOCK, END)
    assert first_book.book_stamp is not None

    def inflow_only(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        flow_s = _stamp(clock)
        return {
            sec: replace(
                _quote(clock, sec, with_book=False),
                last=None,
                open=None,
                previous_close=None,
                change_rate=None,
                main_net_inflow=Decimal(123456),
                flow_stamp=flow_s,
            )
            for sec in secs
        }

    reader.quotes_fn = inflow_only
    inflow = service.quote_many((STOCK,), END, fields=("main_net_inflow",))[STOCK]
    assert isinstance(inflow, Quote) and inflow.main_net_inflow == Decimal(123456)
    assert service.quote(STOCK, END) is first_book

    combined = service.quote_many((STOCK,), END, fields=("last", "main_net_inflow"))[STOCK]
    assert isinstance(combined, Quote)
    assert combined.last == Decimal("8.4") and combined.main_net_inflow == Decimal(123456)
    assert len(reader.calls) == 2

    reader.quotes_fn = None
    many_secs = tuple(Security("SZ", f"{idx:06d}") for idx in range(1, 301))
    service.quote_many(many_secs, END, fields=("open", "previous_close"))
    clock.at += timedelta(seconds=6)
    reader.quotes_fn = lambda secs, dl, *, fields, stop=None: {
        sec: replace(_quote(clock, sec, with_book=False), open=Decimal("9.99"), previous_close=Decimal("9.00"))
        for sec in secs
    }
    pinned = service.quote_many((many_secs[0],), END, fields=("open", "previous_close"))[many_secs[0]]
    assert isinstance(pinned, Quote)
    assert pinned.open == Decimal("8.08") and pinned.previous_close == Decimal("8.0")


def test_overlapping_quote_many_and_dragon_boards_coalesce_without_deadlock() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    service = MarketService(clock, reader)
    sec_a, sec_b, sec_c = Security("SZ", "000001"), Security("SZ", "000002"), Security("SZ", "000004")
    first_entered = Event()
    release_first = Event()
    seen_batches: list[tuple[Security, ...]] = []

    def staged_quotes(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        seen_batches.append(secs)
        if sec_a in secs:
            first_entered.set()
            assert release_first.wait(timeout=5)
        return {sec: _quote(clock, sec, with_book=False) for sec in secs}

    reader.quotes_fn = staged_quotes
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(service.quote_many, (sec_a, sec_b), END, fields=("last",))
        assert first_entered.wait(timeout=5)
        f2 = pool.submit(service.quote_many, (sec_b, sec_c), END, fields=("last",))
        release_first.set()
        r1 = f1.result(timeout=5)
        r2 = f2.result(timeout=5)
    assert isinstance(r1[sec_b], Quote) and isinstance(r2[sec_b], Quote)
    assert r2[sec_b] is r1[sec_b]
    assert sum(1 for batch in seen_batches for s in batch if s == sec_b) == 1

    day1 = START.date() - timedelta(days=2)
    day2 = START.date() - timedelta(days=1)
    board_reader = Mock(spec=MarketCapability)
    board_service = MarketService(clock, board_reader, source="sample")
    both_entered = Event()
    entered_count = 0

    def parallel_board(day: date, as_of: datetime, dl: datetime, *, stop: StopSignal | None = None) -> DragonBoard:
        nonlocal entered_count
        entered_count += 1
        if entered_count == 2:
            both_entered.set()
        assert both_entered.wait(timeout=5)
        return DragonBoard(_stamp(clock), day, frozenset({STOCK}))

    board_reader.dragon_board.side_effect = parallel_board
    with ThreadPoolExecutor(max_workers=2) as pool:
        b1 = pool.submit(board_service.dragon_boards, (day1,), START, END)
        b2 = pool.submit(board_service.dragon_boards, (day2,), START, END)
        assert b1.result(timeout=5)[0].members == {STOCK}
        assert b2.result(timeout=5)[0].members == {STOCK}


def test_closed_day_limit_events_caching_respects_historical_and_today_rules() -> None:
    clock = Clock()
    clock.at = datetime(2026, 11, 20, 15, 5, tzinfo=BEIJING)
    reader = Mock(spec=MarketCapability)
    service = MarketService(clock, reader, source="sample")
    today = clock.now().date()
    yesterday = service.previous_trading_days(today, 2)[0]
    ev_y = LimitEvent(STOCK, yesterday, "sealed", Decimal(100), 0)
    ev_t = LimitEvent(STOCK, today, "broken", None, 1)

    reader.limit_events.side_effect = [
        LimitEvents(_stamp(clock), frozenset(), (ev_y,)),
        LimitEvents(_stamp(clock), frozenset(), ()),
        LimitEvents(_stamp(clock), frozenset(), (ev_t,)),
    ]
    dl = clock.now() + timedelta(minutes=1)
    first = service.limit_events((yesterday, today), clock.now(), dl)
    assert first.events == (ev_y,)
    assert reader.limit_events.call_count == 1

    second = service.limit_events((yesterday, today), clock.now(), dl)
    assert reader.limit_events.call_args.args[0] == (today,)
    assert second.events == (ev_y,)

    third = service.limit_events((yesterday, today), clock.now(), dl)
    assert reader.limit_events.call_args.args[0] == (today,)
    assert third.events == (ev_y, ev_t)

    fourth = service.limit_events((yesterday, today), clock.now(), dl)
    assert fourth.events == (ev_y, ev_t)
    assert reader.limit_events.call_count == 3

    morning = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    historical_only = service.limit_events((yesterday, today), morning, dl)
    assert historical_only.events == (ev_y,)
    assert reader.limit_events.call_count == 3


def test_market_service_v6_batch_primitives_history_many_facts_and_ranges() -> None:
    clock = Clock()
    clock.at = START.replace(hour=10, minute=0)
    reader = FakeReader(clock)
    service = MarketService(clock, reader, source="v6_src")
    sec_a = STOCK
    sec_b = Security("SZ", "000002")
    sec_short = Security("SH", "600000")
    dl = clock.at + timedelta(minutes=1)

    q_book = service.quote(sec_a, dl)
    assert q_book.book_stamp is not None
    assert reader.calls[-1] == ("quotes", ((sec_a,), ("book",)))

    f_batch = service.facts_many((sec_a, sec_b), dl, fields=("st", "suspended"))
    assert reader.calls[-1] == ("facts", ((sec_a, sec_b), ("st", "suspended")))
    f_a = f_batch[sec_a]
    assert isinstance(f_a, SecurityFacts)
    assert f_a.st is False and f_a.suspended is False
    reader.calls.clear()
    f_cached = service.facts_many((sec_a, sec_b), dl, fields=("st", "suspended"))
    assert isinstance(f_cached[sec_a], SecurityFacts)
    assert reader.calls == []
    clock.at += timedelta(seconds=6)
    dl = clock.at + timedelta(minutes=1)
    service.facts_many((sec_a,), dl, fields=("st", "suspended"))
    assert reader.calls[-1] == ("facts", ((sec_a,), ("suspended",)))

    spec = InputSpec("5m", "none", False, 3)
    base_bars = {
        sec_a: [
            _bar(clock.at - timedelta(minutes=15), 5, close=Decimal(10)),
            _bar(clock.at - timedelta(minutes=10), 5, close=Decimal(11)),
            _bar(clock.at - timedelta(minutes=5), 5, close=Decimal(12)),
        ],
        sec_b: [
            _bar(clock.at - timedelta(minutes=15), 5, close=Decimal(20)),
            _bar(clock.at - timedelta(minutes=10), 5, close=Decimal(21)),
            _bar(clock.at - timedelta(minutes=5), 5, close=Decimal(22)),
        ],
    }

    def read_histories(
        secs: tuple[Security, ...],
        req_spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, History | Problem]:
        del deadline, stop
        out: dict[Security, History | Problem] = {}
        for sec in secs:
            if sec == sec_short:
                out[sec] = Problem("history_short", "实际 K 线根数不足。", subject=sec)
                continue
            rows = tuple(b for b in base_bars[sec] if b.end <= as_of)[-req_spec.window :]
            out[sec] = History(sec, req_spec, _stamp(clock), rows)
        return out

    reader.calls.clear()
    reader.histories_fn = read_histories
    first_hist = service.history_many((sec_a, sec_short), spec, clock.at, dl)
    hist_a = first_hist[sec_a]
    hist_short = first_hist[sec_short]
    assert isinstance(hist_a, History) and len(hist_a.bars) == 3
    assert isinstance(hist_short, Problem) and hist_short.code == "history_short"

    base_bars[sec_a].append(_bar(clock.at, 5, close=Decimal(13)))
    base_bars[sec_b].append(_bar(clock.at, 5, close=Decimal(23)))
    clock.at += timedelta(minutes=5)
    dl = clock.at + timedelta(minutes=1)
    reader.calls.clear()
    grouped = service.history_many((sec_a, sec_b), spec, clock.at, dl)
    grouped_a, grouped_b = grouped[sec_a], grouped[sec_b]
    assert isinstance(grouped_a, History)
    assert isinstance(grouped_b, History)
    assert [b.close for b in grouped_a.bars] == [Decimal(11), Decimal(12), Decimal(13)]
    assert [b.close for b in grouped_b.bars] == [Decimal(21), Decimal(22), Decimal(23)]
    hist_calls = [c for c in reader.calls if c[0] == "histories"]
    assert len(hist_calls) == 2
    specs_seen = {
        c[1][1].window: c[1][0] for c in hist_calls if isinstance(c[1], tuple) and isinstance(c[1][1], InputSpec)
    }
    assert specs_seen == {1: (sec_a,), 3: (sec_b,)}

    def fail_timeout(
        secs: tuple[Security, ...],
        req_spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, History | Problem]:
        del secs, req_spec, as_of, deadline, stop
        raise Rejected(Problem("timeout", "公共超时"))

    reader.histories_fn = fail_timeout
    with pytest.raises(Rejected) as timeout_exc:
        service.history_many((sec_short,), spec, clock.at, dl)
    assert timeout_exc.value.problem.code == "timeout"

    d1, d2 = date(2026, 11, 18), date(2026, 11, 19)
    daily_got = service.daily_bars_range_many((sec_a, sec_b), d1, d2, dl)
    daily_a = daily_got[sec_a]
    assert set(daily_got) == {sec_a, sec_b}
    assert isinstance(daily_a, HistoricalDailyBars) and daily_a.stamp.source == "v6_src"
    caps_got = service.capital_changes_many((sec_a, sec_b), dl)
    caps_b = caps_got[sec_b]
    assert set(caps_got) == {sec_a, sec_b}
    assert isinstance(caps_b, CapitalChanges) and caps_b.stamp.source == "v6_src"


def test_historical_price_limits_validate_identity_date_prices_and_pre_market_evidence() -> None:
    clock = Clock()
    day = date(2026, 11, 19)
    previous = day - timedelta(days=1)
    stamp = replace(_stamp(clock), trading_date=day)
    limits = HistoricalPriceLimits(STOCK, day, stamp, Decimal("11.00"), Decimal("9.00"), st=False)
    basis = LimitBasis(STOCK, day, previous, Decimal(10), Decimal("0.1"), Decimal(11), Decimal(11), False)

    class LimitReader(FakeReader):
        response = limits

        def historical_price_limits(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, HistoricalPriceLimits | Problem]:
            self.calls.append(("historical_price_limits", securities))
            return {STOCK: self.response}

    reader = LimitReader(clock)
    service = MarketService(clock, reader, source="bound")
    try:
        with pytest.raises(Rejected) as unsupported:
            service.historical_price_limits_many((Security("SZ", "600000"),), day, END)
        assert unsupported.value.problem.code == "unsupported"
        with pytest.raises(Rejected) as timeout:
            service.historical_price_limits_many((STOCK,), day, clock.now())
        assert timeout.value.problem.code == "timeout"
        assert reader.calls == []

        reader.response = HistoricalPriceLimits(STOCK, day, stamp)
        assert service.historical_price_limits_many((STOCK,), day, END) == {}
        for invalid in (
            replace(limits, security=Security("SH", "600000")),
            replace(limits, trading_date=previous),
            replace(limits, stamp=replace(stamp, trading_date=previous)),
            replace(limits, stamp=replace(stamp, limit_basis=(basis,))),
            replace(limits, upper_limit=Decimal("NaN")),
            replace(limits, lower_limit=Decimal("Infinity")),
            replace(limits, upper_limit=Decimal(0)),
            replace(limits, lower_limit=Decimal(-1)),
            replace(limits, upper_limit=Decimal("11.001")),
            replace(limits, lower_limit=Decimal(12)),
            replace(limits, upper_limit=None, unrestricted=True),
            replace(limits, lower_limit=None, unrestricted=True),
        ):
            reader.response = invalid
            with pytest.raises(Rejected) as rejected:
                service.historical_price_limits_many((STOCK,), day, END)
            assert rejected.value.problem.code == "invalid"
            assert rejected.value.problem.subject == STOCK
    finally:
        service.close()


def test_market_service_v9_historical_coalescing_validation_and_optional_primitives() -> None:
    clock = Clock()
    clock.at = START.replace(hour=10, minute=0)
    reader = FakeReader(clock)
    service = MarketService(clock, reader, source="v9_src")
    sec_a = STOCK
    sec_b = Security("SZ", "000002")
    sec_c = Security("SH", "600000")
    d1, d2 = date(2026, 11, 18), date(2026, 11, 19)
    dl = clock.at + timedelta(minutes=1)

    assert service.daily_money_flows_range_many((sec_a,), d1, d2, dl) == {}
    assert service.daily_money_flows_range(sec_a, d1, d2, dl) is None
    assert service.opening_auctions_many((sec_a,), d2, dl) == {}
    assert service.opening_auction(sec_a, d2, dl) is None

    reader.daily_money_flows_fn = lambda secs, s, e, _dl, *, stop=None: {
        sec: HistoricalDailyMoneyFlows(
            sec,
            s - timedelta(days=1),
            e,
            _stamp(clock),
            (HistoricalDailyMoneyFlow(d2, Decimal("12345.67")),),
            exhausted_start=True,
        )
        for sec in secs
    }
    flows = service.daily_money_flows_range_many((sec_a,), d1, d2, dl)
    flow_a = flows[sec_a]
    assert isinstance(flow_a, HistoricalDailyMoneyFlows)
    assert flow_a.stamp.source == "v9_src" and flow_a.exhausted_start is True

    reader.daily_bars_range_fn = lambda secs, s, e, _dl, *, stop=None: {
        sec: HistoricalDailyBars(sec, e, e, _stamp(clock), ()) for sec in secs
    }
    with pytest.raises(Rejected) as invalid_range:
        service.daily_bars_range_many((sec_a,), d1, d2, dl)
    assert invalid_range.value.problem.code == "invalid"

    reader.opening_auctions_fn = lambda secs, day, _dl, *, stop=None: {
        sec: HistoricalOpeningAuction(sec, day, _stamp(clock), Decimal("10.10"), 5000, -100, Decimal("-1010.00"))
        for sec in secs
    }
    auction_a = service.opening_auction(sec_a, d2, dl)
    assert auction_a is not None and auction_a.stamp.source == "v9_src" and auction_a.matched_shares == 5000

    entered = Event()
    release = Event()
    seen_intraday: list[tuple[Security, ...]] = []

    def staged_intraday(
        secs: tuple[Security, ...], day: date, _dl: datetime, *, stop: StopSignal | None = None
    ) -> dict[Security, HistoricalIntraday | Problem]:
        del stop
        seen_intraday.append(secs)
        if sec_a in secs:
            entered.set()
            assert release.wait(timeout=5)
        extra = HistoricalIntraday(
            sec_b,
            d1,
            _stamp(clock),
            "ohlc",
            Decimal("10.00"),
            Decimal("10.10"),
            (
                HistoricalMinuteBar(
                    datetime(2026, 11, 18, 9, 30, tzinfo=BEIJING),
                    datetime(2026, 11, 18, 9, 31, tzinfo=BEIJING),
                    Decimal("10.10"),
                    Decimal("10.20"),
                    Decimal("10.00"),
                    Decimal("10.15"),
                    Decimal(1000),
                    Decimal(10150),
                ),
            ),
        )
        return {
            sec: HistoricalIntraday(
                sec,
                day,
                _stamp(clock),
                "ohlc",
                Decimal("10.15"),
                Decimal("10.20"),
                (),
                extra_days=(extra,) if sec == sec_b else (),
            )
            for sec in secs
        }

    reader.intraday_bars_fn = staged_intraday
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(service.intraday_bars_many, (sec_a, sec_b), d2, dl)
        assert entered.wait(timeout=5)
        f2 = pool.submit(service.intraday_bars_many, (sec_b, sec_c), d2, dl)
        release.set()
        r1 = f1.result(timeout=5)
        r2 = f2.result(timeout=5)

    assert sum(1 for batch in seen_intraday for sec in batch if sec == sec_b) == 1
    entry_b1, entry_b2 = r1[sec_b], r2[sec_b]
    assert isinstance(entry_b1, HistoricalIntraday) and isinstance(entry_b2, HistoricalIntraday)
    assert entry_b1 is entry_b2
    assert entry_b1.stamp.source == "v9_src"
    assert len(entry_b1.extra_days) == 1 and entry_b1.extra_days[0].stamp.source == "v9_src"
