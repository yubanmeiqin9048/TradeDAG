"""
同一绑定账户的发送、查询与标准化外部证据；回显和受理均不是成交。
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol


class Exchange(StrEnum):
    """
    证券所属交易所，代码本身不能证明市场身份。
    """

    SH = "SH"
    SZ = "SZ"
    BJ = "BJ"


class Side(StrEnum):
    """
    外部委托和成交使用的买卖方向。
    """

    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class Security:
    """
    窗口表中带市场和前导零的原始证券身份。
    """

    exchange: Exchange
    code: str


@dataclass(frozen=True)
class ExternalOrderReference:
    """
    精确外部身份：绑定账户、原委托日与保留原文和前导零的合同号。
    """

    account_id: str
    order_date: date
    contract_number: str


class SendStatus(StrEnum):
    """
    命令证据的确定程度，不用回显推断持仓。
    """

    NOT_SENT = "not_sent"
    UNKNOWN = "unknown"
    ECHO = "echo"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


@dataclass(frozen=True)
class SendEvidence:
    """
    实际获得的发送证据；合同引用可缺失，此时必须待核对。
    """

    status: SendStatus
    reference: ExternalOrderReference | None
    reason: str
    resource_rejected: bool = False


class StopSignal(Protocol):
    """
    只读停止信号；实际发送点之前必须复查。
    """

    def is_set(self) -> bool:
        """
        返回是否已禁止后续发送。
        """
        ...


@dataclass(frozen=True)
class TerminalCall:
    """
    单调时钟绝对截止秒数，包含串行等待及全部底层工作；不逐段重置。

    :param deadline: 单调时钟截止秒数。
    :param stop: 外部停止信号，缺省时仍检查期限及会话关闭。
    :param request_id: 用来关联同一次发送的迟到回报；空值不保存迟到回报。
    :param permit_send: 宿主事务内复核许可并同步调用传入的原生发送操作；拒绝许可时不得调用。
    :param identity_failed: 会话发现身份失配后调用，保存阻断原因。
    :param on_dispatch: 标记可能发送后、调用原生发送前记录时点；只允许本地短操作。
    """

    deadline: float
    stop: StopSignal | None = None
    request_id: str = ""
    permit_send: Callable[[Callable[[], None]], None] | None = None
    identity_failed: Callable[[], None] | None = None
    on_dispatch: Callable[[], None] | None = None


@dataclass(frozen=True)
class AccountPosition:
    """
    外部账户持仓，quantity 和 sellable_quantity 分别为总股数及可卖股数。
    """

    security: Security
    quantity: int
    sellable_quantity: int


@dataclass(frozen=True)
class FillEvidence:
    """
    逐笔成交证据；金额为元，方向须与原单一致。账本不依赖券商费用。
    """

    reference: ExternalOrderReference
    fill_date: date
    fill_id: str
    security: Security
    side: Side | None
    quantity: int
    amount: Decimal
    fee: Decimal | None
    occurred_at: datetime | None = None


class OrderStatus(StrEnum):
    """
    外部原单状态；未知备注不会被提升为受理。
    """

    UNKNOWN = "unknown"
    ACCEPTED = "accepted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


@dataclass(frozen=True)
class OrderEvidence:
    """
    外部原单数量、限价和累计成交用于核对逐笔明细，full_fill 不是回显状态。

    :param filled_amount: 券商累计成交金额（元）；终端未提供该列时为 None，不按均价乘股数补写。
    """

    reference: ExternalOrderReference
    security: Security
    side: Side
    quantity: int
    limit_price: Decimal
    filled_quantity: int
    filled_amount: Decimal | None
    full_fill: bool
    status: OrderStatus = OrderStatus.UNKNOWN
    cancelled_quantity: int = 0
    resource_rejected: bool = False
