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
    """

    deadline: float
    stop: StopSignal | None = None
    request_id: str = ""


@dataclass(frozen=True)
class CancelRequest:
    """
    撤单动作关联原单完整身份；撤单受理并不证明原单余量已撤。
    """

    action_id: str
    reference: ExternalOrderReference
    security: Security
    side: Side
    quantity: int
    limit_price: Decimal


class EvidenceKind(StrEnum):
    """
    当前账户四类证据，分别声明完整性和时间。
    """

    FUNDS = "funds"
    POSITIONS = "positions"
    ORDERS = "orders"
    FILLS = "fills"


@dataclass(frozen=True)
class QueryCoverage:
    """
    本次实际读取范围；完整空表与失败的空数据通过 complete 区分。
    """

    kind: EvidenceKind
    trading_date: date
    started_at: datetime
    completed_at: datetime
    complete: bool
    reason: str = ""


@dataclass(frozen=True)
class HistoryCoverage:
    """
    历史请求和实际覆盖独立于当前账户完整性；未知覆盖使用空值。
    """

    requested_start: date
    requested_end: date
    covered_start: date | None
    covered_end: date | None
    complete: bool
    reason: str = ""


@dataclass(frozen=True)
class QueryRequest:
    """
    查询当前四类账户事实，可同时声明历史范围；不接收本地未决委托。
    """

    trading_date: date
    history_start: date | None = None
    history_end: date | None = None
    request_id: str = ""


@dataclass(frozen=True)
class AccountPosition:
    """
    外部账户持仓，quantity 和 sellable_quantity 分别为总股数及可卖股数。
    """

    security: Security
    quantity: int
    sellable_quantity: int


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
    positions: tuple[AccountPosition, ...] = ()


@dataclass(frozen=True)
class FillEvidence:
    """
    逐笔成交证据；金额和实际费用为元，缺方向或费用只保留原证据，不允许核算。
    """

    reference: ExternalOrderReference
    fill_date: date
    fill_id: str
    security: Security
    side: Side | None
    quantity: int
    amount: Decimal
    fee: Decimal | None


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
    """

    reference: ExternalOrderReference
    security: Security
    side: Side
    quantity: int
    limit_price: Decimal
    filled_quantity: int
    filled_amount: Decimal
    full_fill: bool
    status: OrderStatus = OrderStatus.UNKNOWN
    cancelled_quantity: int = 0


@dataclass(frozen=True)
class QueryResult:
    """
    order_date 是本次当前证据适用日；原单日期保留在各自 reference，历史覆盖独立声明。
    完整空结果不证明未发送，account、positions 及各类 coverage 不得以旧快照补齐。
    """

    account_id: str
    order_date: date
    complete: bool
    orders: tuple[OrderEvidence, ...]
    fills: tuple[FillEvidence, ...]
    reason: str = ""
    account: AccountSnapshot | None = None
    positions: tuple[AccountPosition, ...] = ()
    coverage: tuple[QueryCoverage, ...] = ()
    history: HistoryCoverage | None = None


class TerminalFeature(StrEnum):
    """
    支持能力与当前可用性分别表达，不构成实机交易资格。
    """

    BUY = "buy"
    SELL = "sell"
    CANCEL = "cancel"
    FUNDS = "funds"
    POSITIONS = "positions"
    ORDERS = "orders"
    FILLS = "fills"
    HISTORY = "history"


@dataclass(frozen=True)
class FeatureAvailability:
    """
    单项能力的协议支持和会话运行状态。
    """

    feature: TerminalFeature
    supported: bool
    available: bool
    reason: str = ""


@dataclass(frozen=True)
class TerminalCapabilities:
    """
    实现身份、版本及各能力状态；装配显式决定真实或模拟模式。
    """

    adapter_id: str
    adapter_version: str
    account_id: str
    features: tuple[FeatureAvailability, ...]
    # 只读会话诊断；unknown 表示实现未提供细分原因，不代表已探测连接。
    state: str = "unknown"
    message: str = ""


@dataclass(frozen=True)
class CloseResult:
    """
    closed 为真才表示底层资源已退出，超时和清理失败都不能假报关闭。
    """

    closed: bool
    reason: str = ""


@dataclass(frozen=True)
class LateEvidence:
    """
    超时之后取得的原请求证据；仅供托管者保存，不触发后续发送。
    """

    operation: str
    request_id: str
    evidence: SendEvidence | QueryResult


class Terminal(Protocol):
    """
    同一账户串行的终端合同；外部调用不占用业务写事务。
    """

    @property
    def account_id(self) -> str:
        """
        返回会话绑定账户身份。
        """
        ...

    def account(self, trading_date: date, *, call: TerminalCall | None = None) -> AccountSnapshot:
        """
        查询当前账户证据，失败不使用旧快照冒充成功。
        """
        ...

    def submit(self, request: SubmitRequest, *, call: TerminalCall | None = None) -> SendEvidence:
        """
        单次提交，不自动重发；发送后异常保留不确定性。
        """
        ...

    def query(self, order_date: date | QueryRequest, *, call: TerminalCall | None = None) -> QueryResult:
        """
        返回指定原委托日外部事实，不填写本地 order_id 或猜测归属。
        """
        ...

    def cancel(self, request: CancelRequest, *, call: TerminalCall | None = None) -> SendEvidence:
        """
        按原委托日及原文合同号撤单，不自动重发。
        """
        ...

    def capabilities(self) -> TerminalCapabilities:
        """
        返回协议支持与当前可用性，不执行窗口探测或宣称交易资格。
        """
        ...

    def close(self, *, call: TerminalCall | None = None) -> CloseResult:
        """
        停止新调用并等待在途退出；重复调用无副作用。
        """
        ...

    def drain_late_evidence(self) -> tuple[LateEvidence, ...]:
        """
        取走迟到原请求证据，关闭时仍须由入口保存。
        """
        ...
