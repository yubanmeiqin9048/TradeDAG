"""
验证因子批量请求的字段依赖、缓存和失败隔离；所有上游响应均为离线替身。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Literal

import pytest

from contracts.common import Problem, Rejected, Security
from contracts.data import InputSpec, Quote, SecurityFacts
from market.history import SeriesReader
from market.market import EltdxMarket
from market.values import Cache
from tests.test_workbench_data import END, STOCK, Clock
from tests.test_workbench_history import bar, setup
from tests.test_workbench_market import sdk


def _snapshot(code: str, **fields: object) -> SimpleNamespace:
    return SimpleNamespace(
        exchange=code[:2],
        market_id=int(code.startswith("sh")),
        code=code[2:],
        last_price=12,
        pre_close_price=10,
        open_price=11,
        **fields,
    )


def test_quotes_batch_deduplicates_and_avoids_directory_and_depth() -> None:
    clock, client = Clock(), sdk()
    client.quotes.get_snapshots.side_effect = lambda codes, **kw: [_snapshot(code) for code in reversed(codes)]
    market = EltdxMarket(clock, client=client)
    securities = tuple(Security("SZ", f"{i:06d}") for i in range(1, 162))
    result = market.quote_many((*securities, securities[0]), END, fields=("last",))
    assert set(result) == set(securities)
    assert all(isinstance(value, Quote) and value.last == 12 and not value.bids for value in result.values())
    assert [len(call.args[0]) for call in client.quotes.get_snapshots.call_args_list] == [80, 80, 1]
    client.codes.list.assert_not_called()
    client.quotes.get_depth.assert_not_called()
    assert market.quote_many(securities, END, fields=("last",)) == result
    assert client.quotes.get_snapshots.call_count == 3
    clock.at += timedelta(seconds=5, microseconds=1)
    market.quote_many(securities, END, fields=("last",))
    assert client.quotes.get_snapshots.call_count == 6


@pytest.mark.parametrize("problem", ["duplicate", "unexpected", "market"])
def test_batch_response_identity_failure_is_public_and_sanitized(problem: str) -> None:
    client = sdk()
    rows = [_snapshot("sz000001")]
    if problem == "duplicate":
        rows *= 2
    elif problem == "unexpected":
        rows = [_snapshot("sz000002")]
    else:
        rows[0].market_id = 1
    client.quotes.get_snapshots.return_value = rows
    with pytest.raises(Rejected) as caught:
        EltdxMarket(Clock(), client=client).quote_many((STOCK,), END, fields=("last",))
    assert caught.value.problem.code == "read_failed"
    assert "000002" not in caught.value.problem.message


def test_missing_security_is_retained_without_discarding_valid_batch_members() -> None:
    client = sdk()
    other = Security("SZ", "000002")
    result = EltdxMarket(Clock(), client=client).quote_many((STOCK, other), END, fields=("last",))
    assert isinstance(result[STOCK], Quote)
    missing = result[other]
    assert isinstance(missing, Problem) and (missing.code, missing.subject) == ("missing_input", other)


def test_quote_batch_honors_original_deadline_and_does_not_return_prefix() -> None:
    clock, client = Clock(), sdk()
    calls = 0

    def snapshots(codes, **kwargs):
        nonlocal calls
        calls += 1
        clock.at += timedelta(seconds=3)
        return [_snapshot(code) for code in codes]

    client.quotes.get_snapshots.side_effect = snapshots
    securities = tuple(Security("SZ", f"{i:06d}") for i in range(1, 82))
    with pytest.raises(Rejected) as caught:
        EltdxMarket(clock, client=client).quote_many(securities, clock.at + timedelta(seconds=5), fields=("last",))
    assert caught.value.problem.code == "timeout" and calls == 2


def test_quote_batch_transport_error_is_sanitized() -> None:
    client = sdk()
    client.quotes.get_snapshots.side_effect = OSError("secret://private-token")
    with pytest.raises(Rejected) as caught:
        EltdxMarket(Clock(), client=client).quote_many((STOCK,), END, fields=("last",))
    assert caught.value.problem.code == "read_failed"
    assert "secret" not in caught.value.problem.message
    assert client.quotes.get_snapshots.call_count == 2


def test_early_quote_batches_expire_without_restamping() -> None:
    clock, client = Clock(), sdk()
    received = []

    def snapshots(codes, **kwargs):
        clock.at += timedelta(seconds=3)
        received.append(clock.at)
        return [_snapshot(code) for code in codes]

    client.quotes.get_snapshots.side_effect = snapshots
    securities = tuple(Security("SZ", f"{i:06d}") for i in range(1, 162))
    result = EltdxMarket(clock, client=client).quote_many(securities, END, fields=("last",))
    early, last = result[securities[0]], result[securities[-1]]
    assert isinstance(early, Problem) and early.code == "expired"
    assert isinstance(last, Quote) and last.stamp.received_at == received[-1]


def test_factor_quote_does_not_satisfy_execution_book_and_limit_dependencies() -> None:
    clock, client = Clock(), sdk()
    market = EltdxMarket(clock, client=client)
    factor = market.quote_many((STOCK,), END, fields=("last",))[STOCK]
    assert isinstance(factor, Quote) and factor.upper_limit is None and factor.book_stamp is None
    limit = market.quote_many((STOCK,), END, fields=("upper_limit",))[STOCK]
    assert isinstance(limit, Quote) and limit.upper_limit == Decimal("8.8")
    client.quotes.get_depth.assert_not_called()
    execution = market.quote(STOCK, END)
    assert execution.bids and execution.book_stamp
    client.quotes.get_depth.assert_called_once()
    assert factor.upper_limit is None and factor.book_stamp is None


def test_directory_failure_remains_attached_to_required_limit_field() -> None:
    client = sdk()
    client.codes.list.side_effect = OSError("private")
    market = EltdxMarket(Clock(), client=client)
    quote = market.quote_many((STOCK,), END, fields=("upper_limit",))[STOCK]
    assert isinstance(quote, Quote)
    assert {p.field for p in quote.problems} == {"upper_limit", "lower_limit"}
    assert all(p.code == "read_failed" for p in quote.problems)
    assert market.quote_many((STOCK,), END, fields=("upper_limit",))[STOCK] is quote
    simple = market.quote_many((STOCK,), END, fields=("last",))[STOCK]
    assert isinstance(simple, Quote) and simple.last is not None
    client.quotes.get_depth.assert_not_called()


def test_names_and_finance_only_fetch_their_own_dependencies() -> None:
    clock, client = Clock(), sdk()
    market = EltdxMarket(clock, client=client)
    names = market.facts_many((STOCK,), END, fields=("name",))
    named = names[STOCK]
    assert isinstance(named, SecurityFacts) and named.name == "普通股"
    client.quotes.legacy.assert_not_called()
    client.corporate.finance_batch.assert_not_called()
    other = Security("SZ", "000002")
    client.corporate.finance_batch.side_effect = lambda codes, **kw: SimpleNamespace(
        records=[_snapshot(code, circulating_shares=100000, total_shares=200000) for code in codes]
    )
    capital = market.facts_many((STOCK, other), END, fields=("circulating_shares",))
    assert all(isinstance(v, SecurityFacts) and v.circulating_shares == 100000 for v in capital.values())
    client.corporate.finance_batch.assert_called_once_with(["sz000001", "sz000002"], on_missing="skip")
    clock.at += timedelta(seconds=20)
    assert market.facts_many((STOCK, other), END, fields=("circulating_shares",)) == capital
    assert client.corporate.finance_batch.call_count == 1
    client.quotes.legacy.assert_not_called()
    mixed = market.facts_many((STOCK,), END, fields=("name", "circulating_shares"))[STOCK]
    assert isinstance(mixed, SecurityFacts)
    assert mixed.stamp == named.stamp
    financial = capital[STOCK]
    assert isinstance(financial, SecurityFacts) and mixed.finance_stamp == financial.finance_stamp
    assert market.facts_many((STOCK,), END, fields=("name", "circulating_shares"))[STOCK] == mixed
    clock.at += timedelta(days=1)
    market.facts_many((STOCK,), clock.at + timedelta(seconds=10), fields=("total_shares",))
    assert client.corporate.finance_batch.call_count == 2


@pytest.mark.parametrize("adjustment", ["none", "forward", "backward"])
def test_larger_history_window_serves_smaller_window_with_original_evidence(
    adjustment: Literal["none", "forward", "backward"],
) -> None:
    clock, client, bars, calls, _ = setup("5m", adjustment, count=20)
    clock.at = clock.at.replace(hour=11, minute=30)
    bars.extend(bar(clock.at - timedelta(minutes=n * 5)) for n in range(20, 0, -1))
    market = EltdxMarket(clock, client=client)
    spec = InputSpec("5m", adjustment, False, 20)
    big = market.history(STOCK, spec, clock.at, END.replace(hour=15))
    small_spec = replace(spec, window=5)
    small = market.history(STOCK, small_spec, clock.at, END.replace(hour=15))
    assert small.spec == small_spec and small.bars == big.bars[-5:] and small.stamp == big.stamp
    assert len(calls) == 1
    bars[-1].close = 13
    refreshed = market.history(STOCK, small_spec, clock.at, END.replace(hour=15), refresh=True)
    assert refreshed.bars[-1].close == 13 and big.bars[-1].close == 10
    assert refreshed.stamp != big.stamp
    large_again = market.history(STOCK, spec, clock.at, END.replace(hour=15))
    assert large_again.bars[-1].close == 13 and len(calls) == 3


def test_history_budget_retains_more_than_32_securities() -> None:
    clock, client, bars, calls, _ = setup("day", count=1)
    bars.append(bar(clock.at - timedelta(days=1)))
    original = client.bars.get.side_effect

    def page(code, **kwargs):
        result = original("sz000001", **kwargs)
        result.code = code[2:]
        return result

    client.bars.get.side_effect = page
    market = EltdxMarket(clock, client=client)
    market._history = SeriesReader(client, clock, cache_bytes=1024 * 1024)
    spec = InputSpec("day", "none", False, 1)
    securities = tuple(Security("SZ", f"{i:06d}") for i in range(1, 65))
    deadline = clock.at + timedelta(minutes=1)
    first = [market.history(sec, spec, clock.at, deadline) for sec in securities]
    again = [market.history(sec, spec, clock.at, deadline) for sec in securities]
    assert first == again and len(calls) == 64


def test_weighted_cache_evicts_by_budget_and_replacements_release_weight() -> None:
    cache = Cache[str, str](100, max_weight=10, weight=len)
    cache.put("a", "123456")
    cache.put("b", "1234")
    cache.get("a")
    cache.put("c", "12")
    assert cache.get("b") is None
    cache.put("a", "1")
    cache.put("d", "1234567")
    assert cache.get("a") == "1" and cache.get("c") == "12"
    cache.put("large", "x" * 11)
    assert cache.get("large") is None and cache.get("d") == "1234567"
