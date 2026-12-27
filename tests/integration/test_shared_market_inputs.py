from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from threading import Event
from typing import Any
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from tradedag_sdk import (
    BEIJING,
    Bar,
    BookLevel,
    CapitalChanges,
    HistoricalDailyBars,
    HistoricalIntraday,
    History,
    InputSpec,
    Problem,
    Quote,
    Rejected,
    Security,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.market import MarketCapability, StopSignal

from tradedag.formula import service as formulas
from tradedag.formula.models import (
    ConstantValue,
    Definition,
    FormulaInputs,
    FormulaSnapshot,
    FormulaUse,
    Output,
    Parameter,
)
from tradedag.formula.service import FormulaService
from tradedag.market.service import MarketService

_BJ = timezone(timedelta(hours=8))
_START = datetime(2026, 11, 20, 9, 27, tzinfo=_BJ)
_END = _START + timedelta(minutes=3)
_STOCK = Security("SZ", "000001")
_NOW = datetime(2026, 11, 20, 8, tzinfo=UTC)
_FIXED_STAMP = Stamp("bars", _NOW, None, _NOW.date(), "固定输入")


class _Clock:
    def __init__(self) -> None:
        self.at = _START

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return (self.at - _START).total_seconds()


def _stamp(clock: _Clock, *, source: str = "raw", source_time: datetime | None = None) -> Stamp:
    now = clock.now()
    return Stamp(uuid4().hex, now, source_time, now.astimezone(BEIJING).date(), source)


def _quote(
    clock: _Clock,
    security: Security = _STOCK,
    *,
    last: Decimal | None = Decimal("8.4"),
    opening: Decimal | None = Decimal("8.08"),
    previous_close: Decimal | None = Decimal(8),
    upper_limit: Decimal | None = Decimal("8.80"),
    lower_limit: Decimal | None = Decimal("7.20"),
    with_book: bool = True,
    problems: tuple[Problem, ...] = (),
    source: str = "raw",
) -> Quote:
    evidence = _stamp(clock, source=source)
    book_stamp = _stamp(clock, source=source) if with_book else None
    bids = (BookLevel(1, Decimal("8.4"), Decimal(100)),) if with_book else ()
    pct = (last / previous_close - 1) * 100 if last is not None and previous_close else None
    return Quote(
        security=security,
        stamp=evidence,
        last=last,
        open=opening,
        previous_close=previous_close,
        change_pct=pct,
        upper_limit=upper_limit,
        lower_limit=lower_limit,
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
    clock: _Clock,
    security: Security = _STOCK,
    *,
    name: str | None = "普通股",
    ordinary: bool | None = True,
    st: bool | None = False,
    suspended: bool | None = False,
    financial: bool = False,
    circulating: Decimal | None = Decimal(120000),
    total: Decimal | None = Decimal(200000),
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
    )


def _bar(start: datetime, minutes: int | None = None, *, close: Decimal = Decimal(10), complete: bool = True) -> Bar:
    if minutes is None:
        s = start.replace(hour=9, minute=30, second=0, microsecond=0)
        e = start.replace(hour=15, minute=0, second=0, microsecond=0)
    else:
        s = start
        e = start + timedelta(minutes=minutes)
    return Bar(s, e, complete, Decimal(10), Decimal(15), Decimal(6), close, Decimal(100), Decimal(1000))


class _FakeReader(MarketCapability):
    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.calls: list[tuple[str, object]] = []
        self.closed = False
        self.quote_fn: Callable[..., Quote] | None = None
        self.quote_many_fn: Callable[..., dict[Security, Quote | Problem]] | None = None
        self.facts_fn: Callable[..., SecurityFacts] | None = None
        self.facts_many_fn: Callable[..., dict[Security, SecurityFacts | Problem]] | None = None
        self.history_fn: Callable[..., History] | None = None

    def close(self) -> None:
        self.closed = True

    def quote(self, security: Security, deadline: datetime, *, stop: StopSignal | None = None) -> Quote:
        self.calls.append(("quote", security))
        if self.quote_fn is not None:
            return self.quote_fn(security, deadline, stop=stop)
        return _quote(self.clock, security)

    def quote_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        self.calls.append(("quote_many", (securities, fields)))
        if self.quote_many_fn is not None:
            return self.quote_many_fn(securities, deadline, fields=fields, stop=stop)
        limits = "upper_limit" in fields
        return {
            sec: _quote(
                self.clock,
                sec,
                upper_limit=Decimal("8.80") if limits else None,
                lower_limit=Decimal("7.20") if limits else None,
                with_book=False,
            )
            for sec in securities
        }

    def facts(
        self,
        security: Security,
        deadline: datetime,
        *,
        financial: bool = False,
        stop: StopSignal | None = None,
    ) -> SecurityFacts:
        self.calls.append(("facts", (security, financial)))
        if self.facts_fn is not None:
            return self.facts_fn(security, deadline, financial=financial, stop=stop)
        return _facts(self.clock, security, financial=financial)

    def facts_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        self.calls.append(("facts_many", (securities, fields)))
        if self.facts_many_fn is not None:
            return self.facts_many_fn(securities, deadline, fields=fields, stop=stop)
        financial = bool(set(fields) & {"circulating_shares", "total_shares"})
        need_name = "name" in fields
        return {
            sec: _facts(
                self.clock,
                sec,
                name="普通股" if need_name else None,
                ordinary=True if need_name else None,
                st=None,
                suspended=None,
                financial=financial,
            )
            for sec in securities
        }

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> History:
        self.calls.append(("history", (security, spec, as_of)))
        if self.history_fn is not None:
            return self.history_fn(security, spec, as_of, deadline, stop=stop)
        bars = tuple(_bar(as_of - timedelta(days=n)) for n in range(spec.window, 0, -1))
        return History(security, spec, _stamp(self.clock), bars)

    def intraday_bars(
        self,
        security: Security,
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalIntraday:
        del deadline, stop
        return HistoricalIntraday(security, trading_date, _stamp(self.clock), "ohlc", None, None, ())

    def daily_bars_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalDailyBars:
        del deadline, stop
        return HistoricalDailyBars(security, start_date, end_date, _stamp(self.clock), ())

    def capital_changes(
        self,
        security: Security,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> CapitalChanges:
        del deadline, stop
        return CapitalChanges(security, _stamp(self.clock), ())


def _formula_fixture(
    definition: Definition, output: str | None, count: int, close: int = 12, volume: int = 30000
) -> tuple[FormulaSnapshot, FormulaInputs]:
    spec = InputSpec("1m", "none", False, count)
    starts = [
        datetime(2026, 11, day, 1, 30, tzinfo=UTC) + timedelta(minutes=i + (90 if i >= 120 else 0))
        for day in (18, 19, 20)
        for i in range(240)
    ][-count:]
    prices = [10] * (count - 1) + [close]
    bars = tuple(
        Bar(
            starts[i],
            starts[i] + timedelta(minutes=1),
            True,
            Decimal(10),
            Decimal(12 if definition.formula_id == "builtin-kdj" or i == count - 1 else 11),
            Decimal(8),
            Decimal(price),
            Decimal(volume if i == count - 1 else 10000),
            Decimal((volume if i == count - 1 else 10000) * price),
        )
        for i, price in enumerate(prices)
    )
    use = FormulaUse(
        definition.formula_id,
        (output,) if output is not None else (),
        {p.name: ConstantValue(p.default) for p in definition.parameters},
        spec,
    )
    return FormulaSnapshot("snap", "run", definition, use), FormulaInputs(
        _STOCK, History(_STOCK, spec, _FIXED_STAMP, bars), None, None
    )


@pytest.mark.parametrize("method", ["history", "quote_many", "facts_many"])
def test_same_read_waits_with_independent_deadline_and_reuses_success(method: str) -> None:
    clock = _Clock()
    reader = _FakeReader(clock)
    market = MarketService(clock, reader)
    entered, release = Event(), Event()
    original = getattr(reader, method)

    def blocked(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    def request(deadline: datetime) -> Any:
        if method == "history":
            return market.history(_STOCK, InputSpec("day", "none", False, 3), clock.now(), deadline)
        if method == "quote_many":
            quote = market.quote_many((_STOCK,), deadline, fields=("last",))[_STOCK]
            assert not isinstance(quote, Problem)
            return quote.stamp
        facts = market.facts_many((_STOCK,), deadline, fields=("total_shares",))[_STOCK]
        assert not isinstance(facts, Problem) and facts.finance_stamp is not None
        return facts.finance_stamp

    with patch.object(reader, method, side_effect=blocked) as reads, ThreadPoolExecutor(2) as pool:
        first = pool.submit(request, _END)
        try:
            assert entered.wait(5)
            with pytest.raises(Rejected) as failure:
                request(clock.now() + timedelta(milliseconds=10))
            assert failure.value.problem.code == "timeout"
            assert reads.call_count == 1
            second = pool.submit(request, _END)
        finally:
            release.set()
        assert first.result() == second.result()
        assert reads.call_count == 1


def test_history_refresh_and_failures_do_not_poison_following_reads() -> None:
    clock = _Clock()
    reader = _FakeReader(clock)
    market = MarketService(clock, reader)
    spec = InputSpec("day", "none", False, 5)
    with (
        patch.object(reader, "history", side_effect=Rejected(Problem("read_failed", "离线失败"))),
        pytest.raises(Rejected),
    ):
        market.history(_STOCK, spec, clock.now(), _END)
    full = market.history(_STOCK, spec, clock.now(), _END)
    short = market.history(_STOCK, replace(spec, window=2), clock.now(), _END)
    assert short.stamp == full.stamp and short.bars == full.bars[-2:]
    refreshed = market.history(_STOCK, spec, clock.now(), _END, refresh=True)
    assert refreshed.stamp != full.stamp
    assert market.history(_STOCK, spec, clock.now(), _END) == refreshed
    assert len(reader.calls) == 2


def test_history_factor_reuse_requires_same_definition_parameters_and_evidence() -> None:
    service = FormulaService(Mock(), Mock())
    definition = Definition("price", "价格", "X:C+N;", (Parameter("N", "integer", 1, 1, 5),), (Output("X", "number"),))
    snapshot, inputs = _formula_fixture(definition, "X", 3)
    next_run = replace(snapshot, run_id="next", snapshot_id="second")
    assert inputs.history is not None
    history = inputs.history
    with patch.object(formulas, "evaluate", wraps=formulas.evaluate) as compute:
        service.evaluate(snapshot, inputs)["X"] = 0
        assert service.evaluate(next_run, inputs) == {"X": 13}
        assert compute.call_count == 1
        changed = replace(snapshot, use=replace(snapshot.use, parameters={"N": ConstantValue(2)}))
        assert service.evaluate(changed, inputs) == {"X": 14}
        edited = replace(snapshot, definition=replace(definition, text="X:C-N;"))
        assert service.evaluate(edited, inputs) == {"X": 11}
        refreshed = replace(history, stamp=replace(history.stamp, input_id="refresh"))
        service.evaluate(snapshot, replace(inputs, history=refreshed))
        assert compute.call_count == 4
        live = replace(inputs, current=_quote(_Clock()))
        service.evaluate(snapshot, live)
        service.evaluate(snapshot, live)
        assert compute.call_count == 6


def test_history_filter_caches_false_but_not_in_progress_or_failed_inputs() -> None:
    service = FormulaService(Mock(), Mock())
    snapshot, inputs = _formula_fixture(Definition("signal", "判断", "C<1;", (), ()), None, 3)
    assert inputs.history is not None
    live_spec = replace(snapshot.use.inputs, include_in_progress=True)
    live = replace(snapshot, use=replace(snapshot.use, inputs=live_spec))
    with patch.object(formulas, "matches", wraps=formulas.matches) as compute:
        for _ in range(2):
            assert not service.matches(snapshot, inputs)
            assert not service.matches(live, replace(inputs, history=replace(inputs.history, spec=live_spec)))
            with pytest.raises(Rejected):
                service.matches(snapshot, replace(inputs, history=replace(inputs.history, bars=())))
        assert compute.call_count == 5
