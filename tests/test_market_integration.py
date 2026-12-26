from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Literal
from unittest.mock import Mock

import pytest

from app.plugin_api.market import StopSignal
from contracts.common import Problem, Rejected, Security
from contracts.data import History, InputSpec, Quote
from contracts.workflows import Pricing, TradeRule
from execution_rules.rules import price_at
from market.service import MarketService
from tests.test_market_service import FakeReader, _bar, _facts, _quote, _stamp
from tests.test_strategy_catalog import END, START, STOCK, Clock


def test_xshg_actual_coverage_no_nearest_session_or_weekday_fallback(local_sessions: tuple[date, ...]) -> None:
    market = MarketService(Clock(), reader=None)
    assert market.trading_day(date(1990, 12, 2)) == "unknown"
    assert market.trading_day(date(1990, 12, 3)) == "unknown"
    assert market.trading_day(date(1990, 12, 19)) == "open"
    assert market.trading_day(date(2026, 10, 1)) == "closed"
    assert market.trading_day(date(2026, 11, 21)) == "closed"
    assert market.trading_day(date(2026, 12, 31)) == "open"
    assert market.trading_day(date(2027, 1, 1)) == "unknown"
    assert market.held_days(date(2026, 11, 20), date(2026, 11, 23)) == 1
    assert market.held_days(START.date(), START.date()) == 0
    with pytest.raises(Rejected) as exc:
        market.held_days(date(2026, 12, 30), date(2027, 1, 1))
    assert exc.value.problem.code == "missing_input"


def test_factor_quote_does_not_satisfy_execution_book_and_limit_dependencies() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    market = MarketService(clock, reader, source="offline_market")

    factor = market.quote_many((STOCK,), END, fields=("last",))[STOCK]
    assert isinstance(factor, Quote) and factor.upper_limit is None and factor.book_stamp is None

    limit = market.quote_many((STOCK,), END, fields=("upper_limit",))[STOCK]
    assert isinstance(limit, Quote) and limit.upper_limit == Decimal("8.80")
    assert [name for name, _ in reader.calls] == ["quote_many", "quote_many"]

    execution = market.quote(STOCK, END)
    assert execution.bids and execution.book_stamp is not None
    assert [name for name, _ in reader.calls] == ["quote_many", "quote_many", "quote"]
    assert factor.upper_limit is None and factor.book_stamp is None


@pytest.mark.parametrize("failure", ["limits_error", "depth", "missing_limit"])
def test_dynainfo_trial_preserves_required_quote_failure_after_cache_reuse(failure: str) -> None:
    from factors.engine import evaluate
    from factors.validation import dependencies, select
    from scheduler.trial import run_batch_trial
    from tests.test_formula_engine import expression

    clock = Clock()
    reader = FakeReader(clock)
    market = MarketService(clock, reader, source="offline_market")
    other = Security("SZ", "000002")

    def read_quote(sec: Security, dl: datetime, *, stop: StopSignal | None = None) -> Quote:
        if sec == other:
            return _quote(clock, sec)
        if failure == "limits_error":
            problems = tuple(
                Problem("read_failed", "涨跌停边界读取失败。", subject=sec, field=field)
                for field in ("upper_limit", "lower_limit")
            )
            return _quote(clock, sec, upper_limit=None, lower_limit=None, with_book=True, problems=problems)
        if failure == "depth":
            problems = tuple(
                Problem("read_failed", "五档盘口不可用。", subject=sec, field=field) for field in ("bids", "asks")
            )
            return _quote(clock, sec, with_book=False, problems=problems)
        return _quote(clock, sec, upper_limit=None, lower_limit=None, with_book=True, problems=())

    reader.quote_fn = read_quote
    first = market.quote(STOCK, END)
    market.quote(other, END)
    if failure != "depth":
        assert market.quote(STOCK, END) is first
        assert market.quote(STOCK, END).problems == first.problems
    else:
        assert market.quote_many((STOCK,), END, fields=("last", "upper_limit"))[STOCK] is first

    def trial(token: str) -> float:
        snapshot, _ = expression(f"结果:{token};")
        formulas = Mock(evaluate=evaluate, dependencies=lambda d, u: dependencies(select(d, u)))
        outcome = run_batch_trial(
            formulas,
            None,
            market,
            Mock(),
            clock,
            mode="security",
            security=STOCK,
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
        assert (problem.subject, problem.field, problem.function) == (STOCK, "upper_limit", "涨停价")
        assert (problem.formula_id, problem.output, problem.line, problem.column) == ("f", "结果", 1, 4)


def test_reference_offset_is_rounded_to_cent_tick_before_price_validation() -> None:
    clock = Clock()
    reader = FakeReader(clock)
    market = MarketService(clock, reader, source="offline_market")
    quote = market.quote(STOCK, END)
    facts = market.facts(STOCK, END)
    res = price_at(
        STOCK,
        TradeRule(1, Pricing("open", offset_mode="pct", offset_value=Decimal("0.01")), pre_submit=True),
        quote,
        facts,
        clock.now(),
    )
    assert res.price == Decimal("8.16")


@pytest.mark.parametrize("name", ["国华退", "退市熊猫", "天龙退"])
def test_delisting_quote_remains_available_but_cannot_price_orders(name: str) -> None:
    clock = Clock()
    reader = FakeReader(clock)
    reader.quote_fn = lambda sec, dl, *, stop=None: _quote(clock, sec, upper_limit=None, lower_limit=None)
    reader.facts_fn = lambda sec, dl, *, financial=False, stop=None: _facts(clock, sec, name=name, financial=financial)
    market = MarketService(clock, reader, source="offline_market")
    quote = market.quote(STOCK, END)
    facts = market.facts(STOCK, END)
    assert quote.upper_limit is quote.lower_limit is None
    assert (quote.last, quote.open, quote.previous_close) == (Decimal("8.4"), Decimal("8.08"), Decimal(8))
    assert quote.bids and quote.book_stamp and quote.problems == ()
    for pricing in (Pricing("lower_limit"), Pricing("fixed", price=Decimal(8)), Pricing("bid", rank=1)):
        with pytest.raises(Rejected) as exc:
            price_at(STOCK, TradeRule(1, pricing), quote, facts, clock.now())
        assert exc.value.problem.code == "invalid"


@pytest.mark.parametrize("adjustment", ["none", "forward", "backward"])
def test_larger_history_window_serves_smaller_window_with_original_evidence(
    adjustment: Literal["none", "forward", "backward"],
) -> None:
    clock = Clock()
    clock.at = START.replace(hour=11, minute=30)
    reader = FakeReader(clock)
    bars_store = [_bar(clock.at - timedelta(minutes=n * 5), 5) for n in range(20, 0, -1)]
    reader.history_fn = lambda sec, spec, as_of, dl, *, stop=None: History(
        sec, spec, _stamp(clock), tuple(bars_store[-spec.window :])
    )
    market = MarketService(clock, reader, source="offline_market")
    spec = InputSpec("5m", adjustment, False, 20)
    big = market.history(STOCK, spec, clock.at, END.replace(hour=15))
    small_spec = replace(spec, window=5)
    small = market.history(STOCK, small_spec, clock.at, END.replace(hour=15))
    assert small.spec == small_spec and small.bars == big.bars[-5:] and small.stamp == big.stamp
    assert len(reader.calls) == 1

    bars_store[-1] = replace(bars_store[-1], close=Decimal(13))
    refreshed = market.history(STOCK, small_spec, clock.at, END.replace(hour=15), refresh=True)
    assert refreshed.bars[-1].close == Decimal(13) and big.bars[-1].close == Decimal(10)
    assert refreshed.stamp != big.stamp

    large_again = market.history(STOCK, spec, clock.at, END.replace(hour=15))
    assert large_again.bars[-1].close == Decimal(13) and len(reader.calls) == 3
