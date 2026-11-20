"""
新账户适配器通过假窗口验证真实解析，不调用真实终端。
"""

from contracts.common import Deadline
from terminal.workbench_account import WorkbenchAccountTerminal
from tests.modules.test_terminal import terminal_fixture


def test_account_query_keeps_positions_without_waiting_for_broker_fee() -> None:
    terminal, windows, clock = terminal_fixture()
    # 券商费用未知保留未知；新账本仅按配置规则核算，不用伪造零费用。
    windows.pages["当日成交"] = windows.pages["当日成交"].replace("\t1.00", "\t")
    adapter = WorkbenchAccountTerminal(terminal, clock)
    assets = adapter.query_account(Deadline(clock.monotonic() + 5))
    assert assets.positions[0].quantity == 200
    assert assets.positions[0].sellable_quantity == 100
    assert str(assets.available_cash) == "12345.67"
    assert adapter.close(Deadline(clock.monotonic() + 5))
    assert windows.commands == []
