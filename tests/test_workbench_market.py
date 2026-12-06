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


@pytest.mark.parametrize("value", [None, 0])
def test_missing_or_zero_low_price_is_missing(value: float | None) -> None:
    client = sdk()
    client.quotes.get_snapshots.return_value = [
        record(last_price=12, pre_close_price=10, open_price=10, low_price=value)
    ]
    assert EltdxMarket(Clock(), client=client).quote(STOCK, END).low is None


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
    assert caught.value.problem.code == "read_failed"
    client.corporate.finance_batch.side_effect = None
    client.corporate.finance_batch.return_value = Row(records=[Row(code="600000", exchange="sh", market_id=1)])
    with pytest.raises(Rejected) as caught:
        EltdxMarket(Clock(), client=client).facts(STOCK, END, financial=True)
    assert caught.value.problem.code == "read_failed"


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


@pytest.mark.parametrize("failure", ["directory", "depth", "missing"])
def test_dynainfo_trial_preserves_required_quote_failure_after_cache_reuse(failure: str) -> None:
    from contracts.common import Security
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
        assert market.quote(STOCK, END).problems == first.problems
    else:
        # 因子不依赖盘口，盘口失败不妨碍复用仍有效的报价和涨停价。
        assert market.quote_many((STOCK,), END, fields=("last", "upper_limit"))[STOCK] is first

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
    assert {p.field for p in quote.problems} == ({"upper_limit", "lower_limit"} if fails else set())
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
    clock = Clock()
    market = EltdxMarket(clock, client=client)
    release = Event()
    entered = Event()

    def delayed(_):
        entered.set()
        release.wait(2)
        # 原生调用迟迟才返回，期间已越过本次读取的截止时间。
        clock.at += timedelta(seconds=1)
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


def test_pricing_limits_use_reference_close_and_board_ratio_without_native_table():
    client = sdk()
    clock = Clock()
    market = EltdxMarket(clock, client=client)
    q = market.quote(STOCK, END)
    assert (q.upper_limit, q.lower_limit) == (Decimal("8.80"), Decimal("7.20")) and q.problems == ()
    clock.at += timedelta(seconds=6)
    assert market.quote(STOCK, END).upper_limit == Decimal("8.80")
    assert client.codes.list.call_count == 2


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
    assert quote.bids and quote.book_stamp and quote.problems == ()
    for pricing in (Pricing("lower_limit"), Pricing("fixed", price=Decimal(8)), Pricing("bid", rank=1)):
        with pytest.raises(Rejected) as exc:
            price_at(STOCK, TradeRule(1, pricing), quote, facts, clock.now())
        assert exc.value.problem.code == "invalid"
    assert client.codes.list.call_count == 2


def test_cache_hits_bypass_request_slot_and_reuse_single_worker_thread() -> None:
    from threading import Event, Thread, get_ident

    from contracts.common import Security
    from contracts.data import InputSpec
    from tests.test_workbench_history import bar

    client = sdk()
    clock = Clock()
    client.quotes.legacy.return_value = [record(trading_status_raw=0)]
    client.corporate.finance_batch.return_value = Row(records=[record(circulating_shares=120000, total_shares=200000)])
    client.bars.get.return_value = Row(exchange="sz", code="000001", bars=[bar(START - timedelta(days=1))])
    market = EltdxMarket(clock, client=client)
    spec = InputSpec("day", "none", False, 1)

    quote = market.quote(STOCK, END)
    facts = market.facts(STOCK, END)
    many_facts = market.facts_many((STOCK,), END, fields=("name", "circulating_shares"))
    history = market.history(STOCK, spec, START, END)

    seen_threads: list[int] = []
    entered, release = Event(), Event()
    other = Security("SZ", "000002")

    def slow_snapshots(codes, **kwargs):
        seen_threads.append(get_ident())
        if codes == ["sz000002"]:
            entered.set()
            assert release.wait(2)
            return [Row(exchange="sz", code="000002", market_id=0, last_price=9, pre_close_price=8, open_price=8)]
        return [record(last_price=8.4, pre_close_price=8, open_price=8.08)]

    client.quotes.get_snapshots.side_effect = slow_snapshots
    holder = Thread(target=lambda: market.quote_many((other,), END, fields=("last",)))
    holder.start()
    try:
        assert entered.wait(2)
        assert market.quote(STOCK, END) is quote
        assert market.quote_many((STOCK,), END, fields=("last",))[STOCK] is quote
        assert market.facts(STOCK, END) is facts
        assert market.facts_many((STOCK,), END, fields=("name", "circulating_shares")) == many_facts
        assert market.history(STOCK, spec, START, END) is history
    finally:
        release.set()
        holder.join(timeout=2)

    clock.at += timedelta(seconds=6)
    market.quote_many((STOCK,), END, fields=("last",))
    assert len(seen_threads) == 2 and seen_threads[0] == seen_threads[1]
    market.drain()
    assert market._eltdx._slot._worker is None


def test_budget_socket_reuses_connection_and_reconnects_only_on_transport_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import market.requests as req

    resolved: list[tuple[str, ...]] = []
    created: list[Mock] = []

    def fake_resolve(hosts):
        resolved.append(tuple(hosts))
        return [Row(address="127.0.0.1", port=7709)]

    def fake_transport(*, hosts, timeout, heartbeat_interval):
        assert hosts == ["127.0.0.1:7709"] and timeout == 4.0 and heartbeat_interval is None
        sock = Mock()
        sock.execute.return_value = "ok"
        created.append(sock)
        return sock

    monkeypatch.setattr(req, "resolve_hosts", fake_resolve)
    monkeypatch.setattr(req, "SocketTransport", fake_transport)

    socket = req._BudgetSocket("127.0.0.1:7709")
    assert socket.execute(1) == "ok"
    assert socket.execute(2) == "ok"
    assert len(resolved) == 1 and len(created) == 1
    created[0].close.assert_not_called()

    created[0].execute.side_effect = OSError("broken pipe")
    with pytest.raises(OSError):
        socket.execute(3)
    created[0].close.assert_called_once()
    assert socket.execute(4) == "ok"
    assert len(resolved) == 2 and len(created) == 2


def test_budget_socket_aborts_before_transport_when_dns_exhausts_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import market.requests as req

    clock = Clock()
    created: list[Mock] = []

    def slow_resolve(hosts):
        clock.at += timedelta(seconds=2)
        return [Row(address="127.0.0.1", port=7709)]

    def fake_transport(*, hosts, timeout, heartbeat_interval):
        sock = Mock()
        created.append(sock)
        return sock

    monkeypatch.setattr(req, "resolve_hosts", slow_resolve)
    monkeypatch.setattr(req, "SocketTransport", fake_transport)

    slot = req.RequestSlot(clock)
    socket = req._BudgetSocket("127.0.0.1:7709")
    try:
        with pytest.raises(Rejected) as caught:
            slot.run(START + timedelta(seconds=1), lambda budget: budget.read(lambda: socket.execute(1)))
        assert caught.value.problem.code == "timeout"
        assert created == []
    finally:
        slot.drain()


def test_eltdx_reader_contract_units_missing_batch_vs_common_failure_and_stop() -> None:
    from threading import Event

    from contracts.common import Problem, Security
    from contracts.data import Quote
    from market.eltdx import EltdxReader

    clock = Clock()
    client = sdk()
    client.quotes.legacy.return_value = [record(trading_status_raw=0)]
    client.corporate.finance_batch.return_value = Row(records=[record(circulating_shares=0, total_shares=200000)])
    reader = EltdxReader(clock, client=client)
    try:
        assert not hasattr(reader, "trading_day") and not hasattr(reader, "held_days")
        quote = reader.quote(STOCK, END)
        assert quote.last == Decimal("8.4") and quote.bids[0].shares == Decimal("112.5")
        assert quote.book_stamp is not None and quote.stamp != quote.book_stamp

        facts = reader.facts(STOCK, END, financial=True)
        assert facts.circulating_shares is None and facts.total_shares == Decimal(200000)
        assert facts.finance_stamp is not None and facts.finance_stamp != facts.stamp

        other = Security("SZ", "000002")
        batch = reader.quote_many((STOCK, other), END, fields=("last",))
        assert isinstance(batch[STOCK], Quote)
        missing = batch[other]
        assert isinstance(missing, Problem) and (missing.code, missing.subject) == ("missing_input", other)

        client.quotes.get_snapshots.side_effect = OSError("private")
        with pytest.raises(Rejected) as failed:
            reader.quote_many((STOCK, other), END, fields=("last",))
        assert failed.value.problem.code == "read_failed"

        client.quotes.get_snapshots.side_effect = None
        stop = Event()
        stop.set()
        with pytest.raises(Rejected) as stopped:
            reader.quote(STOCK, END, stop=stop)
        assert stopped.value.problem.code == "timeout"
    finally:
        reader.drain()
