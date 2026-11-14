from datetime import date
from decimal import Decimal

import pytest
from trading.market_data import SourceError
from trading.terminal import PendingOrder, XiadanTerminal


class CommandControl:
    def __init__(self) -> None:
        self.commands: list[str] = []

    def send(self, command: str) -> str:
        self.commands.append(command)
        return "测试新增回显"


def test_xiadan_numeric_window_command_keeps_production_pending() -> None:
    control = CommandControl()
    terminal = XiadanTerminal(None, control=control)
    pending = PendingOrder(
        "id", "000001", date(2026, 11, 13), 200, Decimal("10.01"), "000123"
    )
    assert terminal.window_command(pending) == "buy 000001 10.01 200 -notip"
    assert terminal.cancel_command(pending) == "cancel -h 000123"
    assert not terminal.capabilities().accepted
    with pytest.raises(SourceError, match="实机验收"):
        terminal.submit(pending)
    with pytest.raises(SourceError, match="查询"):
        terminal.query((pending,))
    assert control.commands == []
