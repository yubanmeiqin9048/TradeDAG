"""
交易终端边界。生产查询与 Windows 验收未完成前保持关闭。
"""

import re
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from threading import RLock
from typing import Literal, Protocol

from trading.buying import AccountSnapshot
from trading.market_data import SourceError


@dataclass(frozen=True)
class TerminalCapabilities:
    accepted: bool
    message: str


@dataclass(frozen=True)
class PendingOrder:
    order_id: str
    stock_code: str
    trading_date: date
    quantity: int
    price_yuan: Decimal
    contract_no: str | None = None
    side: Literal["buy", "sell"] = "buy"


@dataclass(frozen=True)
class TerminalOrder:
    order_id: str
    stock_code: str
    trading_date: date
    contract_no: str
    quantity: int
    price_yuan: Decimal
    status: Literal["accepted", "partially_filled", "filled", "cancelled", "rejected"]
    filled_quantity: int
    filled_amount_yuan: Decimal


@dataclass(frozen=True)
class TerminalFill:
    trade_id: str
    contract_no: str
    stock_code: str
    trading_date: date
    quantity: int
    amount_yuan: Decimal
    fee_yuan: Decimal
    original_order_date: date
    side: Literal["buy", "sell"] | None = None


@dataclass(frozen=True)
class AccountPosition:
    stock_code: str
    quantity: int
    sellable_quantity: int


@dataclass(frozen=True)
class TerminalSnapshot:
    fetched_at: datetime
    complete: bool
    orders: tuple[TerminalOrder, ...]
    fills: tuple[TerminalFill, ...]
    account: AccountSnapshot
    positions: tuple[AccountPosition, ...]
    message: str
    history_start: date | None = None
    history_end: date | None = None
    history_complete: bool = False


class Terminal(Protocol):
    def capabilities(self) -> TerminalCapabilities: ...
    def submit(self, pending: PendingOrder) -> str: ...
    def cancel(self, pending: PendingOrder) -> str: ...
    def query(self, pending: tuple[PendingOrder, ...]) -> TerminalSnapshot: ...
    def close(self) -> None: ...


class CommandControl(Protocol):
    def send(self, command: str) -> str: ...


class Win32CommandControl:
    def __init__(self, command_hwnd: int, output_hwnd: int) -> None:
        self.command_hwnd, self.output_hwnd = command_hwnd, output_hwnd

    def send(self, command: str) -> str:
        if sys.platform != "win32":
            raise SourceError("terminal_platform", "xiadan 窗口命令仅支持 Windows。")
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        send = user32.SendMessageTimeoutW
        send.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        send.restype = wintypes.LPARAM
        result = ctypes.c_size_t()

        def message(hwnd: int, kind: int, first: int = 0, second: int = 0) -> int:
            if not send(hwnd, kind, first, second, 2, 1000, ctypes.byref(result)):
                raise SourceError(
                    "terminal_timeout", "窗口消息超时；若已尝试发送则须核对，不能重发。"
                )
            return result.value

        def output() -> str:
            length = message(self.output_hwnd, 0x000E)
            if length > 1_000_000:
                raise SourceError("terminal_output_invalid", "终端回显长度异常。")
            buffer = ctypes.create_unicode_buffer(length + 1)
            message(self.output_hwnd, 0x000D, length + 1, ctypes.addressof(buffer))
            return buffer.value

        previous = output()
        text = ctypes.create_unicode_buffer(command)
        message(self.command_hwnd, 0x000C, 0, ctypes.addressof(text))
        message(self.command_hwnd, 0x0100, 13)
        message(self.command_hwnd, 0x0101, 13)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            current = output()
            if current.startswith(previous) and len(current) > len(previous):
                return current[len(previous) :]
            time.sleep(0.05)
        raise SourceError("terminal_timeout", "等待新增回显超时，委托可能已发送。")


class XiadanTerminal:
    def __init__(
        self, path: Path | None, *, control: CommandControl | None = None
    ) -> None:
        self.path, self.control = path, control
        self._lock = RLock()

    def capabilities(self) -> TerminalCapabilities:
        return TerminalCapabilities(
            False, "xiadan 窗口命令、四类账户查询及关联证据尚未通过 Windows 实机验收。"
        )

    @staticmethod
    def window_command(pending: PendingOrder) -> str:
        if (
            not re.fullmatch(r"[0-9]{6}", pending.stock_code)
            or pending.quantity <= 0
            or not pending.price_yuan.is_finite()
            or pending.price_yuan <= 0
            or pending.price_yuan % Decimal("0.01")
        ):
            raise SourceError(
                "terminal_command_invalid",
                "委托必须使用六位证券代码、合法数值限价及整数股数。",
            )
        return (
            f"{pending.side} {pending.stock_code} "
            f"{pending.price_yuan:.2f} {pending.quantity} -notip"
        )

    @staticmethod
    def cancel_command(pending: PendingOrder) -> str:
        if pending.contract_no is None or not re.fullmatch(
            r"[a-zA-Z0-9_-]+", pending.contract_no
        ):
            raise SourceError(
                "terminal_contract_invalid", "撤单需要可关联的完整合同号。"
            )
        return f"cancel -h {pending.contract_no}"

    def _send(self, command: str) -> str:
        with self._lock:
            if self.control is None:
                raise SourceError(
                    "terminal_control_pending", "xiadan 命令和回显控件尚未绑定。"
                )
            return self.control.send(command)

    def submit(self, pending: PendingOrder) -> str:
        raise SourceError("terminal_pending", self.capabilities().message)

    def cancel(self, pending: PendingOrder) -> str:
        raise SourceError("terminal_pending", self.capabilities().message)

    def query(self, pending: tuple[PendingOrder, ...]) -> TerminalSnapshot:
        raise SourceError(
            "terminal_query_pending",
            "委托、成交、持仓与资金查询缺少当前终端的完整性及关联证据。",
        )

    def close(self) -> None:
        pass
