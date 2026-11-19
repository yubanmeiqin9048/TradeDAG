"""
通过标准终端合同验证离线命令、完整账户表格及资源生命周期。
"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from threading import Event, Thread
from time import monotonic

import pytest

from contracts.common import Exchange, Security, Side
from contracts.terminal import (
    CancelRequest,
    EvidenceKind,
    ExternalOrderReference,
    QueryRequest,
    SendEvidence,
    SendStatus,
    SubmitRequest,
    TerminalCall,
    TerminalFeature,
)
from terminal.config import XiadanConfig
from terminal.xiadan.adapter import XiadanTerminal
from terminal.xiadan.commands import CommandContext, CommandResponse
from terminal.xiadan.queries import QueryError, orders, positions
from terminal.xiadan.win32 import QueryIdentity
from tests.fakes.scenario import ControlledClock

DAY = date(2026, 11, 16)
ACCOUNT = "offline-account"
POSITIONS = "证券代码\t市场\t股票余额\t可用余额\n000001\t深圳\t200\t100"
ORDERS = (
    "证券代码\t市场\t操作\t合同编号\t委托日期\t委托数量\t成交数量\t委托价格\t备注\t撤消数量\t成交金额\n"
    "000001\t深圳\t买入\t000123\t20261116\t200\t100\t10.01\t部撤\t100\t1000.00"
)
FILLS = (
    "证券代码\t市场\t操作\t合同编号\t委托日期\t成交日期\t成交编号\t成交数量\t成交金额\t手续费\n"
    "000001\t深圳\t买入\t000123\t20261116\t20261116\t00009\t100\t1000.00\t1.00"
)


class OfflineWindows:
    """
    系统边界替身：只使用隔离账户文本，命令仅记入内存。
    """

    def __init__(self) -> None:
        self.pages = {"资金股票": POSITIONS, "当日委托": ORDERS, "当日成交": FILLS}
        self.commands: list[str] = []
        self.closed = 0
        self.identity_value = QueryIdentity(ACCOUNT, DAY)
        self.response: str | CommandResponse = "您的买入委托已成功提交，合同编号：000123。"

    def identity(self, context: CommandContext) -> QueryIdentity:
        return self.identity_value

    def table(self, page: str, context: CommandContext) -> str:
        return self.pages[page]

    def balance(self, context: CommandContext) -> str:
        return "12,345.67"

    def send(self, command: str, call: CommandContext) -> str | CommandResponse:
        call.before_send()
        self.commands.append(command)
        return self.response

    def close(self) -> None:
        self.closed += 1


def terminal_fixture() -> tuple[XiadanTerminal, OfflineWindows, ControlledClock]:
    """
    在统一合同后注入离线系统边界，不创建真实 Windows 对象。
    """
    windows, clock = OfflineWindows(), ControlledClock()
    return XiadanTerminal(XiadanConfig(ACCOUNT), windows=windows, clock=clock), windows, clock


def test_observed_windows_position_export_uses_explicit_trading_market() -> None:
    text = "证券代码\t股票余额\t可用余额\t交易市场\t\r\n601086\t7400\t7300\t上海Ａ股\t"
    result = positions(text)
    assert result[0].security == Security(Exchange.SH, "601086", True)
    assert (result[0].quantity, result[0].sellable_quantity) == (7400, 7300)
    with pytest.raises(QueryError):
        positions(text.replace("交易市场\t", "市场\t交易市场\t"))


def test_observed_order_export_without_original_date_is_not_complete_evidence() -> None:
    text = (
        "委托时间\t证券代码\t操作\t备注\t委托数量\t成交数量\t委托价格\t成交均价\t撤消数量\t合同编号\t交易市场\t\r\n"
        "14:50:26\t601086\t卖出\t全部撤单\t100\t0\t12.000\t0.000\t100\t000123\t上海Ａ股\t"
    )
    with pytest.raises(QueryError):
        orders(text, ACCOUNT, DAY)


def test_four_current_parts_return_all_external_facts_without_pending_orders() -> None:
    terminal, _, _ = terminal_fixture()
    result = terminal.query(QueryRequest(DAY, history_start=date(2026, 11, 13), history_end=DAY))
    assert result.complete
    assert result.account is not None and result.account.available_cash == Decimal("12345.67")
    assert result.positions[0].security == Security(Exchange.SZ, "000001", True)
    assert (result.positions[0].quantity, result.positions[0].sellable_quantity) == (200, 100)
    order, fill = result.orders[0], result.fills[0]
    assert order.reference.contract_number == "000123"
    assert order.reference.order_date == DAY
    assert order.security.code == "000001" and order.side == Side.BUY
    assert (order.quantity, order.limit_price, order.filled_quantity) == (200, Decimal("10.01"), 100)
    assert order.cancelled_quantity == 100 and order.status.value == "cancelled"
    assert fill.fill_id == "00009" and fill.fee == Decimal("1.00")
    assert not hasattr(order, "order_id") and not hasattr(fill, "order_id")
    assert {part.kind for part in result.coverage} == set(EvidenceKind)
    assert all(part.complete and part.trading_date == DAY for part in result.coverage)
    assert result.history is not None and not result.history.complete
    assert result.history.covered_start is None


def test_empty_tables_are_complete_but_failed_part_never_borrows_old_data() -> None:
    terminal, windows, _ = terminal_fixture()
    assert terminal.query(DAY).complete
    windows.pages = {page: text.splitlines()[0] for page, text in windows.pages.items()}
    empty = terminal.query(DAY)
    assert empty.complete and empty.positions == empty.orders == empty.fills == ()
    windows.pages["资金股票"] = ""
    failed = terminal.query(DAY)
    assert not failed.complete and failed.account is not None and not failed.account.complete
    assert not next(part for part in failed.coverage if part.kind == EvidenceKind.POSITIONS).complete
    assert failed.positions == ()
    assert terminal.account(DAY).complete is False


@pytest.mark.parametrize(
    "page,text",
    [
        ("资金股票", "证券代码\t市场\t股票余额\t可用余额\n000001\t深圳\t200\t201"),
        ("资金股票", POSITIONS.replace("深圳", "上海")),
        ("资金股票", POSITIONS.replace("200", "2.5")),
        ("资金股票", POSITIONS.replace("200", "2手")),
        ("资金股票", POSITIONS + "\n000001\t深圳\t200\t100"),
        ("资金股票", "证券代码\t市场\t股票余额\t可用余额\n000001\t深圳\t200"),
        ("资金股票", "证券代码\t证券代码\t市场\t股票余额\t可用余额"),
        ("当日委托", ORDERS.replace("20261116", "20261113")),
        ("当日委托", ORDERS.replace("买入", "融资买入")),
        ("当日委托", ORDERS.replace("10.01", "NaN")),
        ("当日委托", ORDERS.replace("000123", " 000123")),
        ("当日成交", FILLS.replace("20261116\t00009", "20261113\t00009")),
        ("当日成交", FILLS + "\n" + FILLS.splitlines()[1]),
    ],
)
def test_invalid_tables_do_not_claim_complete_account(page: str, text: str) -> None:
    terminal, windows, _ = terminal_fixture()
    windows.pages[page] = text
    assert not terminal.query(DAY).complete


def test_missing_fee_is_unknown_and_original_order_date_is_not_query_date() -> None:
    terminal, windows, _ = terminal_fixture()
    windows.pages["当日成交"] = (
        FILLS.replace("\t手续费", "").replace("\t1.00", "").replace("000123\t20261116", "000123\t20261113")
    )
    result = terminal.query(DAY)
    assert not result.complete
    assert result.fills[0].fee is None
    assert result.fills[0].reference.order_date == date(2026, 11, 13)
    assert result.fills[0].fill_date == DAY
    assert "实际手续费" in result.reason


@pytest.mark.parametrize("account,day", [("another-account", DAY), (ACCOUNT, date(2026, 11, 13))])
def test_identity_mismatch_never_claims_current_account(account: str, day: date) -> None:
    terminal, windows, _ = terminal_fixture()
    windows.identity_value = QueryIdentity(account, day)
    result = terminal.query(DAY)
    assert not result.complete and result.account is not None and result.account.available_cash is None
    assert account not in result.reason and ACCOUNT not in result.reason


@pytest.mark.parametrize("seconds,complete", [(0, True), (5, True), (5.001, False), (-0.001, False)])
def test_query_span_uses_five_second_closed_interval(seconds: float, complete: bool) -> None:
    terminal, windows, clock = terminal_fixture()
    original = windows.balance

    def balance(context: CommandContext) -> str:
        clock.current += timedelta(seconds=seconds)
        clock.seconds += seconds
        return original(context)

    windows.balance = balance
    assert terminal.query(DAY, call=TerminalCall(clock.monotonic() + 10)).complete is complete


def test_query_detects_account_switch_during_read() -> None:
    terminal, windows, _ = terminal_fixture()
    original = windows.balance

    def balance(context: CommandContext) -> str:
        windows.identity_value = QueryIdentity("another-account", DAY)
        return original(context)

    windows.balance = balance
    assert not terminal.query(DAY).complete


def submit_request() -> SubmitRequest:
    return SubmitRequest(
        "local-order", ACCOUNT, Security(Exchange.SZ, "000001", True), Side.BUY, DAY, 200, Decimal("10.01")
    )


def test_submit_echo_cancel_and_independent_broker_result_have_distinct_meanings() -> None:
    terminal, windows, _ = terminal_fixture()
    request = submit_request()
    evidence = terminal.submit(request)
    assert evidence.status == SendStatus.ECHO
    assert evidence.reference == ExternalOrderReference(ACCOUNT, DAY, "000123")
    cancel = CancelRequest(
        "cancel-1", evidence.reference, request.security, request.side, request.quantity, request.limit_price
    )
    assert terminal.cancel(cancel).status == SendStatus.ECHO
    assert windows.commands == ["buy 000001 10.01 200 -notip", "cancel -h 000123"]
    windows.response = CommandResponse(SendStatus.ACCEPTED, evidence.reference, True)
    assert terminal.submit(request).status == SendStatus.ACCEPTED
    windows.response = CommandResponse(SendStatus.REJECTED, evidence.reference, True)
    assert terminal.submit(request).status == SendStatus.REJECTED
    windows.response = CommandResponse(SendStatus.REJECTED, evidence.reference, False)
    assert terminal.submit(request).status == SendStatus.UNKNOWN
    windows.response = "资金不足 委托失败 password=secret 合同编号：000123"
    unknown = terminal.submit(request)
    assert unknown.status == SendStatus.UNKNOWN
    assert "password" not in unknown.reason and "secret" not in unknown.reason
    assert len(windows.commands) == 6


class BarrierWindows(OfflineWindows):
    """
    屏障控制真实调用退出时机；测试不依赖睡眠猜测时序。
    """

    def __init__(self, *, before_send: bool = False) -> None:
        super().__init__()
        self.entered, self.release = Event(), Event()
        self.before_send = before_send
        self.query_entered = Event()

    def send(self, command: str, call: CommandContext) -> str | CommandResponse:
        if not self.before_send:
            call.before_send()
            self.commands.append(command)
        self.entered.set()
        assert self.release.wait(5), "离线屏障未释放"
        if self.before_send:
            call.before_send()
            self.commands.append(command)
        return self.response

    def balance(self, context: CommandContext) -> str:
        self.query_entered.set()
        return super().balance(context)


class BarrierClock(ControlledClock):
    """
    账户日期固定，等待预算使用实际单调时间。
    """

    def monotonic(self) -> float:
        return monotonic()


def test_timed_out_send_keeps_session_until_exit_and_close_is_honest_and_repeatable() -> None:
    windows, clock = BarrierWindows(), BarrierClock()
    terminal = XiadanTerminal(XiadanConfig(ACCOUNT), windows=windows, clock=clock)
    outcomes: list[SendEvidence] = []
    sender = Thread(
        target=lambda: outcomes.append(terminal.submit(submit_request(), call=TerminalCall(monotonic() + 0.1)))
    )
    sender.start()
    try:
        assert windows.entered.wait(2)
        sender.join(2)
        assert not sender.is_alive()
        assert outcomes[0].status == SendStatus.UNKNOWN
        assert not terminal.query(DAY, call=TerminalCall(monotonic() + 0.02)).complete
        assert not windows.query_entered.is_set()
        assert terminal.submit(submit_request(), call=TerminalCall(monotonic() + 0.02)).status == SendStatus.NOT_SENT
        assert len(windows.commands) == 1
        assert not terminal.close(call=TerminalCall(monotonic() + 0.02)).closed
        assert windows.closed == 0
        assert terminal.submit(submit_request()).status == SendStatus.NOT_SENT
    finally:
        windows.release.set()
        sender.join(2)
    assert terminal.close(call=TerminalCall(monotonic() + 2)).closed
    assert terminal.close().closed and windows.closed == 1
    late = terminal.drain_late_evidence()
    assert len(late) == 1 and late[0].request_id == "local-order"
    assert late[0].evidence.status == SendStatus.ECHO
    assert terminal.drain_late_evidence() == ()
    assert all(not feature.available for feature in terminal.capabilities().features)


@pytest.mark.parametrize("stop_before_send", [False, True])
def test_deadline_or_stop_before_actual_send_prevents_late_dispatch(stop_before_send: bool) -> None:
    windows, clock = BarrierWindows(before_send=True), BarrierClock()
    terminal = XiadanTerminal(XiadanConfig(ACCOUNT), windows=windows, clock=clock)
    stop = Event()
    outcomes = []
    call = TerminalCall(monotonic() + (2 if stop_before_send else 0.05), stop)
    sender = Thread(target=lambda: outcomes.append(terminal.submit(submit_request(), call=call)))
    sender.start()
    try:
        assert windows.entered.wait(2)
        if stop_before_send:
            stop.set()
            windows.release.set()
        sender.join(2)
        assert not sender.is_alive()
        assert outcomes[0].status == SendStatus.NOT_SENT
        assert windows.commands == []
    finally:
        windows.release.set()
        sender.join(2)
    assert terminal.close(call=TerminalCall(monotonic() + 2)).closed
    assert windows.commands == []


def test_capabilities_separate_support_availability_and_history() -> None:
    terminal, _, _ = terminal_fixture()
    capabilities = terminal.capabilities()
    assert capabilities.adapter_id == "xiadan" and capabilities.adapter_version
    assert capabilities.account_id == ACCOUNT
    features = {item.feature: item for item in capabilities.features}
    assert features[TerminalFeature.BUY].supported
    assert not features[TerminalFeature.HISTORY].supported
    assert not features[TerminalFeature.HISTORY].available
    assert not hasattr(capabilities, "accepted")


@pytest.mark.parametrize(
    "field,value",
    [
        ("quantity", 100),
        ("limit_price", Decimal("10.02")),
        ("side", Side.SELL),
        ("security", Security(Exchange.SZ, "000002", True)),
    ],
)
def test_cancel_requires_exact_original_order_facts(field: str, value: object) -> None:
    terminal, windows, _ = terminal_fixture()
    request = submit_request()
    cancel = CancelRequest(
        "cancel-1",
        ExternalOrderReference(ACCOUNT, DAY, "000123"),
        request.security,
        request.side,
        request.quantity,
        request.limit_price,
    )
    assert terminal.cancel(replace(cancel, **{field: value})).status == SendStatus.NOT_SENT
    assert windows.commands == []


def test_foreign_account_date_invalid_quantity_and_stop_never_dispatch() -> None:
    terminal, windows, _ = terminal_fixture()
    request = submit_request()
    for invalid in (
        replace(request, account_id="foreign"),
        replace(request, order_date=date(2026, 11, 13)),
        replace(request, quantity=True),
        replace(request, quantity=0),
        replace(request, limit_price=Decimal("10.011")),
        replace(request, security=Security(Exchange.SH, "000001", True)),
    ):
        assert terminal.submit(invalid).status == SendStatus.NOT_SENT
    stop = Event()
    stop.set()
    assert terminal.submit(request, call=TerminalCall(1000, stop)).status == SendStatus.NOT_SENT
    assert windows.commands == []


def test_query_error_output_is_redacted() -> None:
    from terminal.xiadan.queries import QueryError

    terminal, windows, _ = terminal_fixture()

    def balance(context: CommandContext) -> str:
        raise QueryError("password=secret offline-account")

    windows.balance = balance
    result = terminal.query(DAY)
    assert not result.complete
    assert "secret" not in result.reason and "offline-account" not in result.reason


def test_query_cannot_cross_midnight_or_use_naive_wall_clock() -> None:
    terminal, windows, clock = terminal_fixture()
    clock.current = clock.current.replace(hour=23, minute=59, second=59)
    original = windows.balance

    def balance(context: CommandContext) -> str:
        clock.current += timedelta(seconds=2)
        clock.seconds += 2
        return original(context)

    windows.balance = balance
    assert not terminal.query(DAY).complete
    clock.current = clock.current.replace(tzinfo=None)
    assert not terminal.query(DAY).complete


def test_cancel_timeout_preserves_original_reference_without_resending() -> None:
    windows, clock = BarrierWindows(), BarrierClock()
    terminal = XiadanTerminal(XiadanConfig(ACCOUNT), windows=windows, clock=clock)
    request = submit_request()
    cancel = CancelRequest(
        "cancel-1",
        ExternalOrderReference(ACCOUNT, DAY, "000123"),
        request.security,
        request.side,
        request.quantity,
        request.limit_price,
    )
    try:
        evidence = terminal.cancel(cancel, call=TerminalCall(monotonic() + 0.05))
        assert windows.entered.is_set() and evidence.status == SendStatus.UNKNOWN
        assert evidence.reference == cancel.reference
        assert windows.commands == ["cancel -h 000123"]
    finally:
        windows.release.set()
    assert terminal.close(call=TerminalCall(monotonic() + 2)).closed
    assert terminal.drain_late_evidence()[0].request_id == "cancel-1"


def test_close_failure_does_not_mark_resources_closed() -> None:
    terminal, windows, _ = terminal_fixture()

    def close() -> None:
        raise OSError("secret")

    windows.close = close
    assert not terminal.close().closed
    assert not terminal.close().closed
    assert terminal.submit(submit_request()).status == SendStatus.NOT_SENT


def test_capabilities_are_not_available_until_current_identity_is_observed() -> None:
    terminal, windows, clock = terminal_fixture()
    assert all(not feature.available for feature in terminal.capabilities().features)
    assert terminal.query(DAY).complete
    assert next(item for item in terminal.capabilities().features if item.feature == TerminalFeature.FUNDS).available
    windows.identity_value = QueryIdentity("another-account", DAY)
    assert not terminal.query(DAY).complete
    assert all(not feature.available for feature in terminal.capabilities().features)
    windows.identity_value = QueryIdentity(ACCOUNT, DAY)
    assert terminal.query(DAY).complete
    clock.seconds += 5.001
    assert all(not feature.available for feature in terminal.capabilities().features)


def test_session_diagnostics_distinguish_unconfigured_unqueried_failed_stale_and_stopped() -> None:
    unconfigured = XiadanTerminal(XiadanConfig(ACCOUNT))
    assert unconfigured.capabilities().state == "unconfigured"
    terminal, windows, clock = terminal_fixture()
    assert terminal.capabilities().state == "not_queried"
    assert "尚未查询" in terminal.capabilities().message
    assert terminal.query(DAY).complete
    assert terminal.capabilities().state == "available"
    clock.seconds += 5
    assert terminal.capabilities().state == "available"
    clock.seconds += 0.001
    assert terminal.capabilities().state == "stale"
    assert "并不表示连接已断开" in terminal.capabilities().message
    assert terminal.query(DAY).complete
    windows.identity_value = QueryIdentity("another-account", DAY)
    assert not terminal.query(DAY).complete
    assert terminal.capabilities().state == "unavailable"
    assert terminal.close().closed
    assert terminal.capabilities().state == "stopped"


def test_partial_query_explains_missing_feature_without_claiming_stopped_session() -> None:
    terminal, windows, _ = terminal_fixture()
    windows.pages["资金股票"] = ""
    assert not terminal.query(DAY).complete
    capabilities = terminal.capabilities()
    missing = next(item for item in capabilities.features if item.feature == TerminalFeature.POSITIONS)
    assert capabilities.state == "partial"
    assert not missing.available and "校验失败" in missing.reason
    assert next(item for item in capabilities.features if item.feature == TerminalFeature.FUNDS).available


def test_feature_diagnostics_preserve_missing_fee_reason() -> None:
    terminal, windows, _ = terminal_fixture()
    windows.pages["当日成交"] = FILLS.replace("手续费", "其他费用")
    assert not terminal.query(DAY).complete
    missing = next(item for item in terminal.capabilities().features if item.feature == TerminalFeature.FILLS)
    assert not missing.available and "手续费" in missing.reason
