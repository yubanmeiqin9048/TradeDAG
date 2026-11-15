"""
同一绑定账户的发送、查询与标准化外部证据；回显和受理均不是成交。
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from contracts.common import Security, Side


@dataclass(frozen=True)
class ExternalOrderReference:
    """
    精确外部身份：绑定账户、原委托日与保留原文和前导零的合同号。
    """

    account_id: str
    order_date: date
    contract_number: str


@dataclass(frozen=True)
class SubmitRequest:
    """
    本地执行身份仅供关联，不表示券商提供防重；数量为股，限价为元。
    """

    order_id: str
    account_id: str
    security: Security
    side: Side
    order_date: date
    quantity: int
    limit_price: Decimal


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


@dataclass(frozen=True)
class AccountSnapshot:
    """
    本次资金查询证据；完整性、查询跨度与日期需独立核验，现金为元。
    """

    account_id: str
    trading_date: date
    started_at: datetime
    completed_at: datetime
    available_cash: Decimal | None
    complete: bool
    reason: str = ""


@dataclass(frozen=True)
class FillEvidence:
    """
    逐笔成交事实；金额和实际费用为元，缺费用不允许按零核算。
    """

    reference: ExternalOrderReference
    fill_date: date
    fill_id: str
    security: Security
    side: Side
    quantity: int
    amount: Decimal
    fee: Decimal | None


@dataclass(frozen=True)
class OrderEvidence:
    """
    外部原单数量、限价和累计成交用于核对逐笔明细，full_fill 不是回显状态。
    """

    reference: ExternalOrderReference
    security: Security
    side: Side
    quantity: int
    limit_price: Decimal
    filled_quantity: int
    filled_amount: Decimal
    full_fill: bool


@dataclass(frozen=True)
class QueryResult:
    """
    原委托日的实际覆盖及外部事实；完整空结果不证明未发送。
    """

    account_id: str
    order_date: date
    complete: bool
    orders: tuple[OrderEvidence, ...]
    fills: tuple[FillEvidence, ...]
    reason: str = ""


class Terminal(Protocol):
    """
    同一账户串行的最小终端合同；外部调用不占用业务写事务。
    """

    @property
    def account_id(self) -> str:
        """
        返回会话绑定账户身份。
        """
        ...

    def account(self, trading_date: date) -> AccountSnapshot:
        """
        查询当前账户证据，失败不使用旧快照冒充成功。
        """
        ...

    def submit(self, request: SubmitRequest) -> SendEvidence:
        """
        单次提交，不自动重发；发送后异常保留不确定性。
        """
        ...

    def query(self, order_date: date) -> QueryResult:
        """
        返回指定原委托日外部事实，不填写本地 order_id 或猜测归属。
        """
        ...
