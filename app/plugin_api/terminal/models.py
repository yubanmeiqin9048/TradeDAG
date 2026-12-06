"""
终端能力 v8 使用的外部账户、委托、成交与发送证据模型；保留原始精度，不补造缺失事实。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal, Protocol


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


type ResourceScope = Literal["cash"] | Security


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
    :param permit_send: 发送前由宿主在只读事务内复核提交许可，不包裹原生发送；拒绝许可时抛出 BeforeSendError。
    :param identity_failed: 会话发现身份失配后调用，保存阻断原因。
    :param on_dispatch: 标记可能发送后、调用原生发送前记录时点；只允许本地短操作。
    """

    deadline: float
    stop: StopSignal | None = None
    request_id: str = ""
    permit_send: Callable[[], None] | None = None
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


@dataclass(frozen=True)
class OrderRequest:
    """
    固定限价委托；数量为股、价格为元，不含调用方计划或单元身份。
    """

    account_id: str
    order_date: date
    security: Security
    side: Side
    limit_price: Decimal
    quantity: int


@dataclass(frozen=True)
class OrderFreeze:
    """
    终端逐单冻结事实；资金为元，数量为股，尚未关联本地委托。
    """

    order: OrderEvidence
    cash: Decimal
    quantity: int


@dataclass(frozen=True)
class AccountEvidence:
    """
    同一已核验账户快照；现金读取失败时两个金额同时为空，持仓或冻结未知时对应字段为空。
    """

    account_id: str
    observed_at: datetime
    available_cash: Decimal | None
    frozen_cash: Decimal | None
    positions: tuple[AccountPosition, ...] | None
    freezes: tuple[OrderFreeze, ...] | None


@dataclass(frozen=True)
class QueryEvidence:
    """
    精确外部身份的查询；late_send 是同一不透明请求标识的迟到发送回报。

    :param not_found: 已完整核验原委托日的查询范围且无匹配委托；未查、读取失败或覆盖不明不能置真。
    """

    order: OrderEvidence | None = None
    fills: tuple[FillEvidence, ...] = ()
    late_send: SendEvidence | None = None
    not_found: bool = False


@dataclass(frozen=True)
class ActivityEvidence:
    """
    全账户委托成交及连续覆盖范围（含首尾日期）。只有完整证据可以推进恢复进度。

    :param observed_at: 取得本份活动的带时区时间。
    :param complete: 请求区间内委托、成交均已证实完整。
    :param reason: 覆盖无法证实时面向用户的脱敏原因。
    :param freezes: 当日逐单冻结；空元组表示已核实无冻结，空值表示不可核验。
    :param current: 历史覆盖失败时可提供独立核验的单日证据，仅供精确匹配当日原单。
    """

    account_id: str
    start_date: date
    end_date: date
    observed_at: datetime
    orders: tuple[OrderEvidence, ...]
    fills: tuple[FillEvidence, ...]
    complete: bool
    reason: str | None = None
    freezes: tuple[OrderFreeze, ...] | None = None
    current: ActivityEvidence | None = None


@dataclass(frozen=True)
class ReconciliationEvidence:
    """
    同一串行调用中的独立活动和资产证据；任一读取失败时保留另一项，身份失配须抛错。

    :param activity_error: 活动读取失败的中文脱敏原因，不含账户、路径、配置值或原始响应；
        表达可重试的读取失败，区别于覆盖不完整或证据矛盾。
    """

    activity: ActivityEvidence | None
    account: AccountEvidence | None
    activity_error: str | None = None
