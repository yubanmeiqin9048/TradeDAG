from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal
from unittest.mock import Mock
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

from tradedag.formula.engine import evaluate
from tradedag.formula.models import (
    ConstantValue,
    Definition,
    FieldRefValue,
    FormulaInputs,
    FormulaSnapshot,
    FormulaUse,
    KlineInput,
    Output,
)
from tradedag.formula.validation import dependencies, enrich_definition, select
from tradedag.market.service import MarketService
from tradedag.trading.rules import price_at
from tradedag.workflow.models import Pricing, TradeRule
from tradedag.workflow.trial import run_batch_trial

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


class _FakeReader(MarketCapability):
    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.calls: list[tuple[str, object]] = []
        self.closed = False
        self.quotes_fn: Callable[..., dict[Security, Quote | Problem]] | None = None
        self.facts_fn: Callable[..., dict[Security, SecurityFacts | Problem]] | None = None
        self.histories_fn: Callable[..., dict[Security, History | Problem]] | None = None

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
                ordinary=True if need_name else None,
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
        del deadline, stop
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
        del deadline, stop
        return {sec: HistoricalDailyBars(sec, start_date, end_date, _stamp(self.clock), ()) for sec in securities}

    def capital_changes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        del deadline, stop
        return {sec: CapitalChanges(sec, _stamp(self.clock), ()) for sec in securities}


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
    enriched = enrich_definition(definition)
    req = (
        next((o.input_requirement for o in enriched.outputs if o.name == output), enriched.input_requirement)
        if output is not None
        else enriched.input_requirement
    )
    kline = (
        None if req.mode == "none" else KlineInput("1m", "none", False, count if req.uses_recursive_window else None)
    )
    use = FormulaUse(
        definition.formula_id,
        (output,) if output is not None else (),
        {p.name: ConstantValue(p.default) for p in definition.parameters},
        kline,
    )
    return FormulaSnapshot("snap", "run", definition, use), FormulaInputs(
        _STOCK, History(_STOCK, spec, _FIXED_STAMP, bars), None, None
    )


def _expression(text: str, count: int = 3) -> tuple[FormulaSnapshot, FormulaInputs]:
    definition = Definition("f", "试算", text, (), (Output("结果", "number"),))
    return _formula_fixture(definition, "结果", count, volume=125)


def test_xshg_actual_coverage_no_nearest_session_or_weekday_fallback(local_sessions: tuple[date, ...]) -> None:
    del local_sessions
    market = MarketService(_Clock(), reader=None)
    assert market.trading_day(date(1990, 12, 2)) == "unknown"
    assert market.trading_day(date(1990, 12, 3)) == "unknown"
    assert market.trading_day(date(1990, 12, 19)) == "open"
    assert market.trading_day(date(2026, 10, 1)) == "closed"
    assert market.trading_day(date(2026, 11, 21)) == "closed"
    assert market.trading_day(date(2026, 12, 31)) == "open"
    assert market.trading_day(date(2027, 1, 1)) == "unknown"
    assert market.held_days(date(2026, 11, 20), date(2026, 11, 23)) == 1
    assert market.held_days(_START.date(), _START.date()) == 0
    with pytest.raises(Rejected) as exc:
        market.held_days(date(2026, 12, 30), date(2027, 1, 1))
    assert exc.value.problem.code == "missing_input"


def test_factor_quote_does_not_satisfy_execution_book_and_limit_dependencies() -> None:
    clock = _Clock()
    reader = _FakeReader(clock)
    market = MarketService(clock, reader, source="offline_market")

    factor = market.quote_many((_STOCK,), _END, fields=("last",))[_STOCK]
    assert isinstance(factor, Quote) and factor.book_stamp is None

    limit = market.facts_many((_STOCK,), _END, fields=("upper_limit",))[_STOCK]
    assert isinstance(limit, SecurityFacts) and limit.upper_limit == Decimal("8.80")
    assert [name for name, _ in reader.calls] == ["quotes", "facts"]

    execution = market.quote(_STOCK, _END)
    assert execution.bids and execution.book_stamp is not None
    assert [name for name, _ in reader.calls] == ["quotes", "facts", "quotes"]
    assert factor.book_stamp is None


@pytest.mark.parametrize("failure", ["limits_error", "depth", "missing_limit"])
def test_dynainfo_trial_preserves_required_quote_failure_after_cache_reuse(failure: str) -> None:
    clock = _Clock()
    reader = _FakeReader(clock)
    market = MarketService(clock, reader, source="offline_market")
    other = Security("SZ", "000002")

    def read_quotes(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, Quote | Problem]:
        del dl, fields, stop
        out: dict[Security, Quote | Problem] = {}
        for sec in secs:
            if sec == other:
                out[sec] = _quote(clock, sec)
            elif failure == "depth":
                problems = tuple(
                    Problem("read_failed", "五档盘口不可用。", subject=sec, field=field) for field in ("bids", "asks")
                )
                out[sec] = _quote(clock, sec, with_book=False, problems=problems)
            else:
                out[sec] = _quote(clock, sec, with_book=True, problems=())
        return out

    def read_facts(
        secs: tuple[Security, ...], dl: datetime, *, fields: tuple[str, ...], stop: StopSignal | None = None
    ) -> dict[Security, SecurityFacts | Problem]:
        del dl, fields, stop
        out: dict[Security, SecurityFacts | Problem] = {}
        for sec in secs:
            if sec == other or failure == "depth":
                out[sec] = _facts(clock, sec)
            elif failure == "limits_error":
                problems = tuple(
                    Problem("read_failed", "涨跌停边界读取失败。", subject=sec, field=field)
                    for field in ("upper_limit", "lower_limit")
                )
                out[sec] = _facts(clock, sec, upper_limit=None, lower_limit=None, problems=problems)
            else:
                out[sec] = _facts(clock, sec, upper_limit=None, lower_limit=None, problems=())
        return out

    reader.quotes_fn = read_quotes
    reader.facts_fn = read_facts
    first = market.quote(_STOCK, _END)
    market.quote(other, _END)
    if failure != "depth":
        assert market.quote(_STOCK, _END) is first
        assert market.quote(_STOCK, _END).problems == first.problems
    else:
        assert market.quote_many((_STOCK,), _END, fields=("last",))[_STOCK] is first

    def trial(token: str) -> float:
        snapshot, _ = _expression(f"结果:{token};")
        formulas: Any = Mock(evaluate=evaluate, dependencies=lambda d, u: dependencies(select(d, u)))
        outcome = run_batch_trial(
            formulas,
            None,
            market,
            Mock(),
            clock,
            mode="security",
            securities=(_STOCK,),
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
        problem = caught.value.problem
        assert problem.code == ("read_failed" if failure == "limits_error" else "missing_input")
        assert (problem.subject, problem.field, problem.function) == (_STOCK, "upper_limit", "涨停价")
        assert (problem.formula_id, problem.output, problem.line, problem.column) == ("f", "结果", 1, 4)


def test_reference_offset_is_rounded_to_cent_tick_before_price_validation() -> None:
    clock = _Clock()
    reader = _FakeReader(clock)
    market = MarketService(clock, reader, source="offline_market")
    quote = market.quote(_STOCK, _END)
    facts = market.facts(_STOCK, _END)
    res = price_at(
        _STOCK,
        TradeRule(
            1,
            Pricing("value", value=FieldRefValue("market", "open"), offset_mode="ratio", offset_value=Decimal("0.01")),
        ),
        quote,
        facts,
        clock.now(),
    )
    assert res.price == Decimal("8.16")


@pytest.mark.parametrize("name", ["国华退", "退市熊猫", "天龙退"])
def test_delisting_quote_remains_available_but_cannot_price_orders(name: str) -> None:
    clock = _Clock()
    clock.at = datetime(2026, 11, 20, 10, 0, tzinfo=_BJ)
    deadline = clock.now() + timedelta(minutes=3)
    reader = _FakeReader(clock)
    reader.quotes_fn = lambda secs, dl, *, fields, stop=None: {sec: _quote(clock, sec) for sec in secs}
    reader.facts_fn = lambda secs, dl, *, fields, stop=None: {
        sec: _facts(
            clock,
            sec,
            name=name,
            financial=bool(set(fields) & {"circulating_shares", "total_shares"}),
            upper_limit=None,
            lower_limit=None,
        )
        for sec in secs
    }
    market = MarketService(clock, reader, source="offline_market")
    quote = market.quote(_STOCK, deadline)
    facts = market.facts(_STOCK, deadline)
    assert facts.upper_limit is facts.lower_limit is None
    assert (quote.last, quote.open, quote.previous_close) == (Decimal("8.4"), Decimal("8.08"), Decimal(8))
    assert quote.bids and quote.book_stamp and quote.problems == ()
    for pricing in (
        Pricing("value", value=FieldRefValue("market", "lower_limit")),
        Pricing("value", value=ConstantValue(8.0, "yuan")),
        Pricing("same_side", rank=1),
    ):
        with pytest.raises(Rejected) as exc:
            price_at(_STOCK, TradeRule(1, pricing), quote, facts, clock.now())
        assert exc.value.problem.code == "invalid"


@pytest.mark.parametrize("adjustment", ["none", "forward", "backward"])
def test_larger_history_window_serves_smaller_window_with_original_evidence(
    adjustment: Literal["none", "forward", "backward"],
) -> None:
    clock = _Clock()
    clock.at = _START.replace(hour=11, minute=30)
    reader = _FakeReader(clock)
    bars_store = [_bar(clock.at - timedelta(minutes=n * 5), 5) for n in range(20, 0, -1)]
    reader.histories_fn = lambda secs, spec, as_of, dl, *, stop=None: {
        sec: History(sec, spec, _stamp(clock), tuple(bars_store[-spec.window :])) for sec in secs
    }
    market = MarketService(clock, reader, source="offline_market")
    spec = InputSpec("5m", adjustment, False, 20)
    big = market.history(_STOCK, spec, clock.at, _END.replace(hour=15))
    small_spec = replace(spec, window=5)
    small = market.history(_STOCK, small_spec, clock.at, _END.replace(hour=15))
    assert small.spec == small_spec and small.bars == big.bars[-5:] and small.stamp == big.stamp
    assert len(reader.calls) == 1

    bars_store[-1] = replace(bars_store[-1], close=Decimal(13))
    refreshed = market.history(_STOCK, small_spec, clock.at, _END.replace(hour=15), refresh=True)
    assert refreshed.bars[-1].close == Decimal(13) and big.bars[-1].close == Decimal(10)
    assert refreshed.stamp != big.stamp

    large_again = market.history(_STOCK, spec, clock.at, _END.replace(hour=15))
    assert large_again.bars[-1].close == Decimal(13) and len(reader.calls) == 3
