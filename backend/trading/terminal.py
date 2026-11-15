"""
交易终端边界：命令回显只作关联线索，状态以完整查询为准。
"""

import re
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import RLock
from typing import Literal, Protocol

from trading.buying import AccountSnapshot
from trading.market_data import SHANGHAI, Clock, SourceError, utc_now


@dataclass(frozen=True)
class TerminalCapabilities:
    accepted: bool
    message: str


@dataclass(frozen=True)
class TerminalReceipt:
    contract_no: str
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
    def submit(self, pending: PendingOrder) -> str | TerminalReceipt: ...
    def cancel(self, pending: PendingOrder) -> str: ...
    def query(self, pending: tuple[PendingOrder, ...]) -> TerminalSnapshot: ...
    def close(self) -> None: ...


class CommandControl(Protocol):
    def send(self, command: str) -> str: ...


class QueryControl(Protocol):
    def table(self, page: str) -> str: ...
    def balance(self) -> str: ...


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
        self,
        path: Path | None,
        *,
        control: CommandControl | None = None,
        queries: QueryControl | None = None,
        clock: Clock = utc_now,
    ) -> None:
        if path is not None and sys.platform == "win32" and control is None:
            from trading.xiadan_win32 import XiadanWindows

            windows = XiadanWindows(path)
            control, queries = windows, windows
        self.path, self.control, self.queries, self.clock = (
            path,
            control,
            queries,
            clock,
        )
        self._lock = RLock()
        self.last_query: datetime | None = None
        self.last_snapshot: TerminalSnapshot | None = None
        self.last_error = "尚未查询账户，请执行查询账户与成交证据。"

    def capabilities(self) -> TerminalCapabilities:
        available = self.control is not None and self.queries is not None
        return TerminalCapabilities(
            available,
            "终端命令与四类查询已接入；每次交易仍校验新鲜账户、行情及交易条件。"
            if available
            else "未配置 Windows 交易终端，命令及账户查询不可用。",
        )

    def status(self) -> dict[str, object]:
        recent = (
            not self.last_error
            and self.last_query is not None
            and (
                timedelta(0) <= self.clock() - self.last_query <= timedelta(seconds=30)
            )
        )
        return {
            "state": "available"
            if recent
            else "unverified"
            if self.control
            else "unavailable",
            "message": "资金、持仓、当日委托及成交查询正常。"
            if recent
            else self.last_error,
            "last_success": self.last_query.isoformat() if self.last_query else None,
            "available_cash_yuan": str(self.last_snapshot.account.available_cash_yuan)
            if self.last_snapshot
            else None,
            "history": "当前券商不提供历史委托；跨日旧单保留待核对，不自动重发。",
        }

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

    def submit(self, pending: PendingOrder) -> TerminalReceipt:
        raw = self._send(self.window_command(pending))
        contracts = re.findall(
            r"(?:合同编号|合同号|委托编号|委托号)\s*[:：=]?\s*(\d+)", raw
        )
        if len(set(contracts)) != 1 or re.search(r"失败|不足|不允许|未知命令", raw):
            reason = next(
                (
                    message
                    for message in (
                        "请求行情数据超时",
                        "资金不足",
                        "委托失败",
                        "未知命令",
                    )
                    if message in raw
                ),
                "未取得唯一提交合同号",
            )
            raise SourceError(
                "terminal_result_unknown",
                f"{reason}，须查询核对，不能自动重发。",
            )
        return TerminalReceipt(contracts[0], "提交回显已返回合同号，等待独立查询确认。")

    def cancel(self, pending: PendingOrder) -> str:
        self._send(self.cancel_command(pending))
        return "撤单命令已发送，原单在查询确认前仍可能成交。"

    def query(self, pending: tuple[PendingOrder, ...]) -> TerminalSnapshot:
        with self._lock:
            try:
                started = self.clock()
                if self.queries is None:
                    raise SourceError("terminal_query_pending", "未配置终端账户查询。")
                positions = parse_table(
                    self.queries.table("资金股票"), ("证券代码", "股票余额", "可用余额")
                )
                orders = parse_table(
                    self.queries.table("当日委托"),
                    (
                        "证券代码",
                        "操作",
                        "合同编号",
                        "委托数量",
                        "成交数量",
                        "委托价格",
                        "备注",
                        "撤消数量",
                    ),
                )
                fills = parse_table(
                    self.queries.table("当日成交"),
                    (
                        "证券代码",
                        "操作",
                        "合同编号",
                        "成交编号",
                        "成交数量",
                        "成交金额",
                    ),
                )
                cash = number(self.queries.balance())
                now = self.clock()
                if (
                    not timedelta(0) <= now - started <= timedelta(seconds=5)
                    or now.astimezone(SHANGHAI).date()
                    != started.astimezone(SHANGHAI).date()
                ):
                    raise SourceError(
                        "terminal_query_stale",
                        "四类查询超过五秒，保留旧快照并等待重新查询。",
                    )
                day = now.astimezone(SHANGHAI).date()
                snapshot = terminal_snapshot(
                    positions, orders, fills, pending, cash, started, day
                )
                self.last_query, self.last_error, self.last_snapshot = now, "", snapshot
                return snapshot
            except SourceError as exc:
                self.last_error = str(exc)
                raise
            except Exception:
                self.last_error = (
                    "终端查询失败，保留旧记录；请检查登录、弹窗及表格复制。"
                )
                raise SourceError("terminal_query_failed", self.last_error) from None

    def snapshot(self) -> AccountSnapshot:
        return self.query(()).account

    def close(self) -> None:
        pass


def parse_table(text: str, required: tuple[str, ...]) -> list[dict[str, str]]:
    lines = text.strip("\r\n").splitlines()
    if not lines:
        raise SourceError("terminal_table_invalid", "表格没有表头，不能视为空账户。")
    headers = lines[0].split("\t")
    trailing = headers[-1] == ""
    if trailing:
        headers.pop()
    if (
        "" in headers
        or len(headers) != len(set(headers))
        or not set(required).issubset(headers)
    ):
        raise SourceError("terminal_table_invalid", "终端表格字段不完整或重复。")
    rows = []
    for line in lines[1:]:
        if not line.strip():
            continue
        values = line.split("\t")
        if trailing and values[-1] == "":
            values.pop()
        if len(values) != len(headers):
            raise SourceError(
                "terminal_table_invalid", "终端表格行不完整，已丢弃本次查询。"
            )
        rows.append(dict(zip(headers, values, strict=True)))
    return rows


def number(value: str) -> Decimal:
    try:
        result = Decimal(value.replace(",", "").strip())
        if not result.is_finite() or result < 0:
            raise ValueError
        return result
    except (InvalidOperation, ValueError):
        raise SourceError("terminal_number_invalid", "终端数量或金额无效。") from None


def shares(value: str) -> int:
    result = number(value)
    if result != result.to_integral_value():
        raise SourceError("terminal_number_invalid", "终端股数必须为整数。")
    return int(result)


def direction(value: str) -> Literal["buy", "sell"]:
    if value in ("买入", "证券买入"):
        return "buy"
    if value in ("卖出", "证券卖出"):
        return "sell"
    raise SourceError("terminal_side_invalid", "终端操作方向无法确认为普通股票买卖。")


def terminal_snapshot(
    positions: list[dict[str, str]],
    orders: list[dict[str, str]],
    fills: list[dict[str, str]],
    pending: tuple[PendingOrder, ...],
    cash: Decimal,
    now: datetime,
    day: date,
) -> TerminalSnapshot:
    account_positions = []
    for row in positions:
        code = row["证券代码"]
        quantity, sellable = shares(row["股票余额"]), shares(row["可用余额"])
        if not re.fullmatch(r"[0-9]{6}", code) or sellable > quantity:
            raise SourceError(
                "terminal_position_invalid", "持仓证券代码或可卖数量无效。"
            )
        account_positions.append(AccountPosition(code, quantity, sellable))
    if len({row.stock_code for row in account_positions}) != len(account_positions):
        raise SourceError(
            "terminal_position_duplicate", "持仓存在重复证券，不能汇总推定。"
        )
    terminal_fills = []
    for row in fills:
        if (
            not row["成交编号"]
            or not row["合同编号"]
            or not re.fullmatch(r"[0-9]{6}", row["证券代码"])
            or shares(row["成交数量"]) <= 0
            or number(row["成交金额"]) <= 0
        ):
            raise SourceError("terminal_fill_invalid", "成交身份或合同号缺失。")
        if "手续费" not in row:
            raise SourceError(
                "terminal_fee_missing",
                "成交表未提供实际手续费，须结合交割单人工核对，不能按零记账。",
            )
        terminal_fills.append(
            TerminalFill(
                row["成交编号"],
                row["合同编号"],
                row["证券代码"],
                day,
                shares(row["成交数量"]),
                number(row["成交金额"]),
                number(row["手续费"]),
                day,
                direction(row["操作"]),
            )
        )
    if len({(fill.contract_no, fill.trade_id) for fill in terminal_fills}) != len(
        terminal_fills
    ):
        raise SourceError("terminal_fill_duplicate", "成交表包含重复成交身份。")
    if len({row["合同编号"] for row in orders}) != len(orders):
        raise SourceError("terminal_order_duplicate", "当日委托存在重复合同号。")
    terminal_orders = []
    for row in orders:
        contract, code = row["合同编号"], row["证券代码"]
        side = direction(row["操作"])
        matches = [
            item
            for item in pending
            if item.contract_no == contract
            and item.trading_date == day
            and item.stock_code == code
            and item.side == side
        ]
        if len(matches) > 1:
            raise SourceError(
                "terminal_identity_invalid", "合同号不能唯一关联本系统委托。"
            )
        if not matches:
            continue
        item = matches[0]
        quantity, filled = shares(row["委托数量"]), shares(row["成交数量"])
        cancelled = shares(row["撤消数量"])
        price = number(row["委托价格"])
        if (
            quantity != item.quantity
            or price != item.price_yuan
            or filled + cancelled > quantity
        ):
            raise SourceError(
                "terminal_identity_invalid", "终端委托数量、价格或余量与记录不符。"
            )
        note = row["备注"]
        status: Literal[
            "accepted", "partially_filled", "filled", "cancelled", "rejected"
        ]
        if filled == quantity:
            status = "filled"
        elif cancelled == quantity - filled and cancelled > 0:
            status = "cancelled"
        elif "废单" in note or "拒绝" in note:
            status = "rejected"
        elif filled:
            status = "partially_filled"
        elif note in ("已报", "未成交", "已确认", "已受理"):
            status = "accepted"
        else:
            raise SourceError(
                "terminal_order_unknown", "委托状态未确认，继续保留预占。"
            )
        amount = sum(
            (
                fill.amount_yuan
                for fill in terminal_fills
                if fill.contract_no == contract and fill.stock_code == code
            ),
            Decimal(0),
        )
        terminal_orders.append(
            TerminalOrder(
                item.order_id,
                code,
                day,
                contract,
                quantity,
                price,
                status,
                filled,
                amount,
            )
        )
    return TerminalSnapshot(
        now,
        True,
        tuple(terminal_orders),
        tuple(terminal_fills),
        AccountSnapshot(cash, now, True, "终端可用金额查询成功。"),
        tuple(account_positions),
        "四类当日查询完整；历史委托不支持时不推定旧单结果。",
        history_start=day,
        history_end=day,
        history_complete=True,
    )
