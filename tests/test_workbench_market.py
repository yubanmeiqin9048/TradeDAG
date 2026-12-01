"""
以原生 SDK 端点替身和离线 XSHG 验证工作台数据约定。
"""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace as Row
from unittest.mock import DEFAULT, Mock

import pytest

from contracts.common import Rejected
from contracts.workflows import Pricing, TradeRule
from execution_rules.rules import price_at
from market.market import EltdxMarket
from tests.test_workbench_data import END, START, STOCK, Clock


def record(**fields):
    return Row(exchange="sz", code="000001", market_id=0, **fields)


def test_xshg_actual_coverage_no_nearest_session_or_weekday_fallback():
    market = EltdxMarket(Clock(), client=object())
    assert market.trading_day(date(1990, 12, 2)) == "unknown"
    assert market.trading_day(date(1990, 12, 3)) == "open"
    assert market.trading_day(date(2026, 10, 1)) == "closed"
    assert market.trading_day(date(2026, 11, 21)) == "closed"
    assert market.trading_day(date(2026, 12, 31)) == "open"
    assert market.trading_day(date(2027, 1, 1)) == "unknown"
    assert market.held_days(date(2026, 11, 20), date(2026, 11, 23)) == 1
    assert market.held_days(START.date(), START.date()) == 0
    with pytest.raises(Rejected) as exc:
        market.held_days(date(2026, 12, 30), date(2027, 1, 1))
    assert exc.value.problem.code == "missing_input"


def sdk():
    client = Mock()
    client.quotes.get_snapshots.return_value = [record(last_price=8.4, pre_close_price=8, open_price=8.08)]
    bids = [Row(price=8.4, volume=1.125), Row(price=0, volume=0), Row(price=8.38, volume=1)]
    client.quotes.get_depth.return_value = Row(records=[record(buy_levels=bids, sell_levels=[])])
    # 证券表只有第 0 页有数据，之后是空页；用例改 return_value 即可替换整表。
    client.codes.list.return_value = [record(name="普通股", category="a_share")]
    client.codes.list.side_effect = lambda market, start=0, limit=1600: [] if start else DEFAULT
    return client


def test_formula_quote_fields_keep_shares_and_yuan_units():
    client = sdk()
    client.quotes.get_snapshots.return_value = [
        record(
            last_price=12,
            pre_close_price=10,
            open_price=10,
            high_price=15,
            low_price=9,
            total_hand=2000,
            amount=2400000,
        )
    ]
    quote = EltdxMarket(Clock(), client=client).quote(STOCK, END)
    assert (quote.high, quote.low, quote.volume_shares, quote.amount) == (15, 9, 200000, 2400000)


@pytest.mark.parametrize("financial", [False, True])
def test_empty_single_security_response_is_scoped_missing_data(financial: bool) -> None:
    client = sdk()
    client.quotes.get_snapshots.return_value = []
    client.quotes.legacy.return_value = [record(trading_status_raw=0)]
    client.corporate.finance_batch.return_value = Row(records=[])
    market = EltdxMarket(Clock(), client=client)
    with pytest.raises(Rejected) as caught:
        if financial:
            market.facts(STOCK, END, financial=True)
        else:
            market.quote(STOCK, END)
    assert (caught.value.problem.code, caught.value.problem.subject) == ("missing_input", STOCK)


def test_duplicate_single_security_response_still_fails() -> None:
    client = sdk()
    client.quotes.get_snapshots.return_value *= 2
    with pytest.raises(Rejected) as caught:
        EltdxMarket(Clock(), client=client).quote(STOCK, END)
    assert caught.value.problem.code == "read_failed"


@pytest.mark.parametrize("value", [None, 0, -1, float("nan"), float("inf")])
def test_quote_low_rejects_missing_or_invalid_prices(value: float | None) -> None:
    client = sdk()
    client.quotes.get_snapshots.return_value = [
        record(last_price=12, pre_close_price=10, open_price=10, low_price=value)
    ]
    market = EltdxMarket(Clock(), client=client)
    if value is None or value == 0:
        assert market.quote(STOCK, END).low is None
    else:
        with pytest.raises(Rejected) as caught:
            market.quote(STOCK, END)
        assert caught.value.problem.code == "read_failed"


def test_quote_low_roundtrips_and_old_snapshots_keep_it_missing() -> None:
    from pydantic import TypeAdapter

    from contracts.data import Quote

    client = sdk()
    client.quotes.get_snapshots.return_value = [record(last_price=12, pre_close_price=10, open_price=10, low_price=9)]
    quote = EltdxMarket(Clock(), client=client).quote(STOCK, END)
    adapter = TypeAdapter(Quote)
    assert adapter.validate_json(adapter.dump_json(quote)) == quote
    old = adapter.dump_python(quote, mode="json")
    old.pop("low")
    assert adapter.validate_python(old).low is None


def test_financial_facts_are_opt_in_cached_and_not_zero_filled():
    client = sdk()
    client.quotes.legacy.return_value = [record(trading_status_raw=0)]
    client.corporate.finance_batch.return_value = Row(records=[record(circulating_shares=120000, total_shares=200000)])
    clock = Clock()
    market = EltdxMarket(clock, client=client)
    assert market.facts(STOCK, END).circulating_shares is None
    client.corporate.finance_batch.assert_not_called()
    first = market.facts(STOCK, END, financial=True)
    assert (first.circulating_shares, first.total_shares) == (120000, 200000)
    assert market.facts(STOCK, END, financial=True).finance_stamp == first.finance_stamp
    client.corporate.finance_batch.assert_called_once_with(["sz000001"])
    clock.at += timedelta(days=3)
    client.corporate.finance_batch.return_value = Row(records=[record(circulating_shares=0, total_shares=0)])
    missing = market.facts(STOCK, clock.at + timedelta(minutes=1), financial=True)
    assert missing.circulating_shares is missing.total_shares is None


def test_financial_response_identity_and_failures_are_checked():
    client = sdk()
    client.quotes.legacy.return_value = [record(trading_status_raw=0)]
    client.corporate.finance_batch.side_effect = OSError("credential-private")
    with pytest.raises(Rejected) as caught:
        EltdxMarket(Clock(), client=client).facts(STOCK, END, financial=True)
    assert caught.value.problem.code == "read_failed" and "credential-private" not in str(caught.value)
    client.corporate.finance_batch.side_effect = None
    client.corporate.finance_batch.return_value = Row(records=[Row(code="600000", exchange="sh", market_id=1)])
    with pytest.raises(Rejected):
        EltdxMarket(Clock(), client=client).facts(STOCK, END, financial=True)


def test_quote_native_responses_have_separate_evidence_units_and_expire_after_five_seconds():
    client = sdk()
    clock = Clock()
    market = EltdxMarket(clock, client=client)
    first = market.quote(STOCK, END)
    assert (first.last, first.open, first.previous_close, first.change_pct) == (Decimal("8.4"), Decimal("8.08"), 8, 5)
    assert (first.upper_limit, first.lower_limit) == (Decimal("8.80"), Decimal("7.20"))
    assert [(b.rank, b.shares) for b in first.bids] == [(1, Decimal("112.5")), (3, 100)]
    assert first.asks == () and first.book_stamp and first.stamp != first.book_stamp
    assert first.stamp.source_time is None and first.stamp.trading_date == START.date()
    clock.at += timedelta(seconds=5)
    assert market.quote(STOCK, END) == first
    assert client.quotes.get_snapshots.call_count == 1
    clock.at += timedelta(microseconds=1)
    client.quotes.get_snapshots.return_value = [record(last_price=9, open_price=0, pre_close_price=0)]
    second = market.quote(STOCK, END)
    assert second.last == 9 and second.open == first.open and second.previous_close == 8
    assert second.stamp != first.stamp and client.codes.list.call_count == 2
    clock.at += timedelta(seconds=6)
    client.quotes.get_snapshots.side_effect = OSError("private")
    with pytest.raises(Rejected) as exc:
        market.quote(STOCK, END)
    assert exc.value.problem.code == "read_failed" and "private" not in str(exc.value)
    assert client.quotes.get_snapshots.call_count == 4


def test_auxiliary_facts_daily_metadata_and_five_second_per_stock_status():
    client = sdk()
    clock = Clock()
    market = EltdxMarket(clock, client=client)
    client.codes.list.return_value = [record(name=" *ST样本", category="a_share")]
    client.quotes.legacy.return_value = [record(trading_status_raw=0x20)]
    result = market.facts(STOCK, END)
    assert (result.name, result.ordinary_a_share, result.st, result.suspended) == ("*ST样本", True, True, True)
    clock.at += timedelta(seconds=5)
    assert market.facts(STOCK, END) == result
    clock.at += timedelta(microseconds=1)
    client.quotes.legacy.return_value = []
    assert market.facts(STOCK, END).suspended is None
    assert client.codes.list.call_count == 2 and client.quotes.legacy.call_count == 2
    clock.at += timedelta(days=3)
    client.codes.list.return_value = []
    client.quotes.legacy.return_value = [record(trading_status_raw=0)]
    unknown = market.facts(STOCK, clock.at + timedelta(minutes=1))
    assert (unknown.name, unknown.ordinary_a_share, unknown.st, unknown.suspended) == (None, None, None, False)


def test_depth_and_limit_outages_do_not_invent_levels_or_block_last_price():
    client = sdk()
    market = EltdxMarket(Clock(), client=client)
    client.quotes.get_depth.side_effect = OSError("private")
    client.codes.list.side_effect = ConnectionError("private")
    value = market.quote(STOCK, END)
    assert value.last == Decimal("8.4") and value.upper_limit is value.lower_limit is None
    assert value.book_stamp is None and value.bids == value.asks == ()
    assert {p.field for p in value.problems} == {"upper_limit", "lower_limit", "bids", "asks"}
    assert market.quote_issues == value.problems
    assert all("private" not in p.message for p in market.quote_issues)


@pytest.mark.parametrize("failure", ["directory", "depth", "missing"])
def test_dynainfo_trial_preserves_required_quote_failure_after_cache_reuse(failure: str) -> None:
    from pydantic import TypeAdapter

    from contracts.common import Security
    from contracts.data import Quote
    from factors.api import trial_formula
    from factors.engine import evaluate
    from management.workbench_forms import Trial
    from tests.test_workbench_formula_engine import expression

    client = sdk()
    clock = Clock()
    market = EltdxMarket(clock, client=client)
    if failure == "directory":
        client.codes.list.side_effect = OSError("private")
    elif failure == "depth":
        client.quotes.get_depth.side_effect = OSError("private")
    else:
        client.codes.list.return_value = []
    first = market.quote(STOCK, END)
    adapter = TypeAdapter(Quote)
    assert adapter.validate_json(adapter.dump_json(first)) == first
    old = adapter.dump_python(first, mode="json")
    old.pop("problems")
    assert adapter.validate_python(old).problems == ()
    # 读取另一只股票后，再命中第一只股票的缓存，错误必须仍属于原快照。
    other = Security("SZ", "000002")
    client.codes.list.side_effect = lambda market, start=0, limit=1600: [] if start else DEFAULT
    client.codes.list.return_value = [Row(exchange="sz", code="000002", market_id=0, name="普通股", category="a_share")]
    client.quotes.get_snapshots.return_value = [
        Row(exchange="sz", code="000002", market_id=0, last_price=8.4, pre_close_price=8, open_price=8.08)
    ]
    client.quotes.get_depth.side_effect = None
    client.quotes.get_depth.return_value = Row(
        records=[Row(exchange="sz", code="000002", market_id=0, buy_levels=[], sell_levels=[])]
    )
    market.quote(other, END)
    if failure != "depth":
        assert market.quote(STOCK, END) is first
        assert market.quote_issues == first.problems
    else:
        # 盘口失败不具备缓存条件，试算直接消费这次固定的报价。
        market = Mock(quote=Mock(return_value=first))

    def trial(code: int) -> float:
        snapshot, _ = expression(f"结果:DYNAINFO({code});")
        return trial_formula(
            Mock(evaluate=evaluate),
            market,
            Mock(),
            clock,
            Trial(definition=snapshot.definition, use=snapshot.use, subject=STOCK),
        ).outputs["结果"]

    assert trial(7) == 8.4
    if failure == "depth":
        assert trial(26) == 8.8
    else:
        with pytest.raises(Rejected) as caught:
            trial(26)
        problem = caught.value.problem
        assert problem.code == ("read_failed" if failure == "directory" else "missing_input")
        assert (problem.subject, problem.field, problem.function) == (STOCK, "upper_limit", "DYNAINFO(26)")
        assert (problem.formula_id, problem.output, problem.line, problem.column) == ("f", "结果", 1, 4)
        assert "private" not in problem.message


@pytest.mark.parametrize("fails", [False, True])
def test_cold_directory_read_does_not_expire_first_quote(fails: bool) -> None:
    client = sdk()
    clock = Clock()

    def directory(market: str, start: int = 0, limit: int = 1600) -> list[Row]:
        clock.at += timedelta(seconds=3)
        if fails:
            raise OSError("private")
        return [] if start else [record(name="普通股", category="a_share")]

    client.codes.list.side_effect = directory
    market = EltdxMarket(clock, client=client)
    quote = market.quote(STOCK, END)
    assert quote.last == Decimal("8.4") and quote.bids
    assert quote.stamp.received_at == clock.now() == START + timedelta(seconds=6)
    assert quote.upper_limit == (None if fails else Decimal("8.80"))
    assert {p.field for p in market.quote_issues} == ({"upper_limit", "lower_limit"} if fails else set())
    assert client.codes.list.call_count == 2
    client.quotes.get_snapshots.assert_called_once()


def test_directory_read_consumes_original_quote_deadline() -> None:
    client = sdk()
    clock = Clock()

    def directory(market: str, start: int = 0, limit: int = 1600) -> list[Row]:
        clock.at += timedelta(seconds=3)
        return [] if start else [record(name="普通股", category="a_share")]

    client.codes.list.side_effect = directory
    with pytest.raises(Rejected) as exc:
        EltdxMarket(clock, client=client).quote(STOCK, START + timedelta(seconds=5))
    assert exc.value.problem.code == "timeout"
    client.quotes.get_snapshots.assert_not_called()
    client.quotes.get_depth.assert_not_called()


def test_security_directory_is_read_once_per_market_and_day_and_partial_reads_are_not_kept():
    from contracts.common import Security

    client = sdk()
    clock = Clock()
    other = Security("SZ", "000002")
    client.codes.list.return_value = [
        record(name="普通股", category="a_share"),
        Row(exchange="sz", code="000002", market_id=0, name="另一股", category="a_share"),
    ]
    market = EltdxMarket(clock, client=client)
    client.codes.list.side_effect = [DEFAULT, OSError("private"), OSError("private")]
    assert market.quote(STOCK, END).upper_limit is None
    clock.at += timedelta(seconds=6)
    client.codes.list.side_effect = lambda market, start=0, limit=1600: [] if start else DEFAULT
    assert market.quote(STOCK, END).upper_limit == Decimal("8.80")
    calls = client.codes.list.call_count
    client.quotes.get_snapshots.return_value = [
        Row(exchange="sz", code="000002", market_id=0, last_price=8.4, pre_close_price=8, open_price=8.08)
    ]
    client.quotes.get_depth.return_value = Row(
        records=[Row(exchange="sz", code="000002", market_id=0, buy_levels=[], sell_levels=[])]
    )
    assert market.quote(other, END).upper_limit == Decimal("8.80")
    assert client.codes.list.call_count == calls


def test_market_pending_native_call_keeps_slot_across_endpoint_types() -> None:
    from threading import Event

    client = sdk()
    market = EltdxMarket(Clock(), client=client)
    release = Event()
    entered = Event()

    def delayed(_):
        entered.set()
        release.wait(2)
        return [record(last_price=88, pre_close_price=8, open_price=8)]

    client.quotes.get_snapshots.side_effect = delayed
    cutoff = START + timedelta(milliseconds=120)
    try:
        for call in (market.quote, market.facts):
            with pytest.raises(Rejected) as exc:
                call(STOCK, cutoff)
            assert exc.value.problem.code == "timeout"
        assert entered.is_set() and client.codes.list.call_count == 2
        assert not client.quotes.legacy.called and not client.quotes.get_depth.called
    finally:
        release.set()
    client.quotes.get_snapshots.side_effect = None
    assert market.quote(STOCK, END).last == Decimal("8.4")


def test_native_socket_attempts_consume_remaining_deadline(monkeypatch):
    from eltdx.transport import SocketTransport

    from market.requests import native_client

    clock = Clock()
    timeouts = []

    def offline(socket, command, payload=None):
        timeouts.append(socket._timeout)
        clock.at += timedelta(milliseconds=30)
        raise OSError("模拟传输失败")

    monkeypatch.setattr(SocketTransport, "execute", offline)
    client = native_client("")
    market = EltdxMarket(clock, client=client)
    try:
        with pytest.raises(Rejected):
            market.facts(STOCK, START + timedelta(milliseconds=100))
        assert len(timeouts) == 2
        assert 0 < timeouts[0] <= 0.1 and 0 < timeouts[1] <= 0.07
    finally:
        market.drain()
        client.close()


@pytest.mark.parametrize("dns_ms", [150, 30])
def test_cold_hostname_spends_request_deadline_before_native_engine(monkeypatch, dns_ms):
    import socket
    from threading import Event
    from uuid import uuid4

    from eltdx.transport.native import native_module

    from market.requests import RequestSlot, native_client

    clock = Clock()
    slot = RequestSlot(clock)
    hostname = f"{uuid4().hex}.invalid"
    entered, release = Event(), Event()
    lookups = []

    def lookup(host, port, **kwargs):
        lookups.append(host)
        entered.set()
        if dns_ms == 150:
            assert release.wait(3)
        clock.at += timedelta(milliseconds=dns_ms)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

    engine = Mock()
    engine.return_value.execute.return_value = ("security_count", 7)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(native_module(), "NativeEngine", engine)
    client = native_client(hostname)

    def read(budget):
        return budget.read(lambda: client.codes.count("sz"))

    try:
        if dns_ms == 150:
            for milliseconds in (100, 50):
                with pytest.raises(Rejected) as exc:
                    slot.run(START + timedelta(milliseconds=milliseconds), read)
                assert exc.value.problem.code == "timeout" and entered.is_set()
            assert lookups == [hostname]
            release.set()
            slot.drain()
            engine.assert_not_called()
            assert slot.run(END, read) == 7
        else:
            monkeypatch.setattr("market.requests.monotonic", clock.monotonic)
            assert slot.run(START + timedelta(milliseconds=100), read) == 7
            assert engine.call_args.kwargs["timeout"] == pytest.approx(0.070)
        assert engine.call_count == 1 and engine.call_args.args == (["127.0.0.1:7709"],)
        engine.return_value.execute.assert_called_once()
    finally:
        release.set()
        slot.drain()
        client.close()


def test_pricing_limits_use_reference_close_and_board_ratio_without_native_table():
    client = sdk()
    clock = Clock()
    market = EltdxMarket(clock, client=client)
    q = market.quote(STOCK, END)
    assert (q.upper_limit, q.lower_limit) == (Decimal("8.80"), Decimal("7.20")) and market.quote_issues == ()
    clock.at += timedelta(seconds=6)
    assert market.quote(STOCK, END).upper_limit == Decimal("8.80")
    assert client.codes.list.call_count == 2
    client.limits.special.assert_not_called()
    client.helpers.daily_price_limits.assert_not_called()


def test_reference_offset_is_rounded_to_cent_tick_before_price_validation():
    client = sdk()
    client.quotes.legacy.return_value = [record(trading_status_raw=0)]
    clock = Clock()
    market = EltdxMarket(clock, client=client)
    quote = market.quote(STOCK, END)
    facts = market.facts(STOCK, END)
    price, _ = price_at(
        STOCK,
        TradeRule(1, Pricing("open", offset_pct=Decimal(1)), pre_submit=True),
        quote,
        facts,
        clock.now(),
    )
    # 8.08 × 1.01 = 8.1608，须取整到合法价位 8.16 后才能通过步长校验。
    assert price == Decimal("8.16")


@pytest.mark.parametrize(
    ("name", "code", "expected"),
    [
        ("普通股", "300001", (Decimal("9.60"), Decimal("6.40"))),
        ("普通股", "688001", (Decimal("9.60"), Decimal("6.40"))),
        ("*ST样本", "000001", (Decimal("8.80"), Decimal("7.20"))),
        ("N新股", "000001", (None, None)),
        ("C新股", "300001", (None, None)),
        ("S佳通", "000001", (None, None)),
        ("", "000001", (None, None)),
    ],
)
def test_board_ratio_and_new_or_unreformed_listings_are_not_inferred(
    name: str, code: str, expected: tuple[Decimal | None, Decimal | None]
) -> None:
    from contracts.common import Security

    client = sdk()
    security = Security("SH" if code.startswith("6") else "SZ", code)
    identity = {"exchange": security.market.lower(), "code": code, "market_id": int(security.market == "SH")}
    rows = [Row(**identity, name=name, category="a_share")]
    client.codes.list.return_value = rows
    client.quotes.get_snapshots.return_value = [Row(**identity, last_price=8.4, pre_close_price=8, open_price=8.08)]
    client.quotes.get_depth.return_value = Row(records=[Row(**identity, buy_levels=[], sell_levels=[])])
    q = EltdxMarket(Clock(), client=client).quote(security, END)
    assert (q.upper_limit, q.lower_limit) == expected


@pytest.mark.parametrize("name", ["国华退", "退市熊猫", "天龙退"])
def test_delisting_quote_remains_available_but_cannot_price_orders(name: str) -> None:
    client = sdk()
    clock = Clock()
    client.codes.list.return_value = [record(name=name, category="a_share")]
    client.quotes.legacy.return_value = [record(trading_status_raw=0)]
    market = EltdxMarket(clock, client=client)
    quote = market.quote(STOCK, END)
    facts = market.facts(STOCK, END)
    assert quote.upper_limit is quote.lower_limit is None
    assert (quote.last, quote.open, quote.previous_close) == (Decimal("8.4"), Decimal("8.08"), Decimal(8))
    assert quote.bids and quote.book_stamp and market.quote_issues == ()
    for pricing in (Pricing("lower_limit"), Pricing("fixed", price=Decimal(8)), Pricing("bid", rank=1)):
        with pytest.raises(Rejected) as exc:
            price_at(STOCK, TradeRule(1, pricing), quote, facts, clock.now())
        assert exc.value.problem.code == "invalid"
    assert client.codes.list.call_count == 2
    client.limits.special.assert_not_called()
    client.helpers.daily_price_limits.assert_not_called()
