from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from trading.market_data import SourceError
from trading.terminal import PendingOrder, XiadanTerminal, parse_table


class CommandControl:
    def __init__(self) -> None:
        self.commands: list[str] = []

    def send(self, command: str) -> str:
        self.commands.append(command)
        return "测试新增回显"


def test_xiadan_commands_require_complete_query_control() -> None:
    control = CommandControl()
    terminal = XiadanTerminal(None, control=control)
    pending = PendingOrder(
        "id", "000001", date(2026, 11, 13), 200, Decimal("10.01"), "000123"
    )
    assert terminal.window_command(pending) == "buy 000001 10.01 200 -notip"
    assert terminal.cancel_command(pending) == "cancel -h 000123"
    assert not terminal.capabilities().accepted
    with pytest.raises(SourceError, match="查询"):
        terminal.query((pending,))
    assert control.commands == []


NOW = datetime(2026, 11, 13, 2, tzinfo=UTC)
POSITIONS = "证券代码\t股票余额\t可用余额\t\r\n000001\t200\t100\t"
ORDER_HEADER = (
    "证券代码\t操作\t合同编号\t委托数量\t成交数量\t委托价格\t备注\t撤消数量\t"
)
FILL_HEADER = "证券代码\t操作\t合同编号\t成交编号\t成交数量\t成交金额\t手续费\t"


class QueryControl:
    def __init__(self, orders: str = ORDER_HEADER, fills: str = FILL_HEADER) -> None:
        self.orders, self.fills = orders, fills

    def table(self, page: str) -> str:
        return {"资金股票": POSITIONS, "当日委托": self.orders, "当日成交": self.fills}[
            page
        ]

    def balance(self) -> str:
        return "12,345.67"


def test_xiadan_four_queries_accept_empty_tables_and_preserve_account_cash() -> None:
    terminal = XiadanTerminal(
        None, control=CommandControl(), queries=QueryControl(), clock=lambda: NOW
    )
    snapshot = terminal.query(())
    assert snapshot.complete
    assert snapshot.account.available_cash_yuan == Decimal("12345.67")
    assert snapshot.positions[0].sellable_quantity == 100
    assert snapshot.orders == snapshot.fills == ()
    assert terminal.status()["state"] == "available"


@pytest.mark.parametrize(
    "text", ["", "证券代码\t证券代码", "证券代码\t股票余额\t可用余额\n000001\t100"]
)
def test_invalid_terminal_table_is_never_an_empty_snapshot(text: str) -> None:
    with pytest.raises(SourceError):
        parse_table(text, ("证券代码", "股票余额", "可用余额"))


def test_xiadan_partial_fill_then_cancelled_remainder_requires_exact_contract() -> None:
    queries = QueryControl(
        ORDER_HEADER + "\r\n000001\t买入\t000123\t200\t100\t10.01\t部撤\t100\t",
        FILL_HEADER + "\r\n000001\t买入\t000123\ttrade1\t100\t1000.00\t1.00\t",
    )
    terminal = XiadanTerminal(
        None, control=CommandControl(), queries=queries, clock=lambda: NOW
    )
    pending = PendingOrder("id", "000001", NOW.date(), 200, Decimal("10.01"), "000123")
    snapshot = terminal.query((pending,))
    assert snapshot.orders[0].status == "cancelled"
    assert snapshot.orders[0].filled_quantity == 100
    assert snapshot.orders[0].filled_amount_yuan == Decimal("1000.00")
    assert snapshot.fills[0].original_order_date == NOW.date()
    unknown = PendingOrder("other", "000001", NOW.date(), 200, Decimal("10.01"))
    assert terminal.query((unknown,)).orders == ()


def test_submit_receipt_never_claims_a_fill_and_unknown_output_is_not_retried() -> None:
    class Receipts(CommandControl):
        def send(self, command: str) -> str:
            self.commands.append(command)
            return "您的买入委托已成功提交，合同编号：000123。"

    control = Receipts()
    terminal = XiadanTerminal(None, control=control, queries=QueryControl())
    pending = PendingOrder("id", "000001", NOW.date(), 100, Decimal("10.01"))
    assert terminal.submit(pending).contract_no == "000123"
    assert control.commands == ["buy 000001 10.01 100 -notip"]
    terminal.control = CommandControl()
    with pytest.raises(SourceError, match="不能自动重发"):
        terminal.submit(pending)
    assert len(terminal.control.commands) == 1


def test_missing_fee_and_slow_query_cannot_create_reliable_account_evidence() -> None:
    queries = QueryControl(
        fills="证券代码\t操作\t合同编号\t成交编号\t成交数量\t成交金额\n"
        "000001\t买入\t123\t1\t100\t1000"
    )
    terminal = XiadanTerminal(
        None, control=CommandControl(), queries=queries, clock=lambda: NOW
    )
    with pytest.raises(SourceError, match="实际手续费"):
        terminal.query(())
    from datetime import timedelta

    moments = iter((NOW, NOW + timedelta(seconds=6)))
    terminal = XiadanTerminal(
        None,
        control=CommandControl(),
        queries=QueryControl(),
        clock=lambda: next(moments),
    )
    with pytest.raises(SourceError, match="五秒"):
        terminal.query(())
