"""
终端接入能力 v2 公开契约；插件仅提供外部账户、委托、成交事实及受发送点闸门约束的发撤动作，不持有宿主状态或数据库。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol

from .plugin import StopSignal
from .types import Problem, Rejected, Security, Side

TERMINAL_CAPABILITY_ID = "terminal"
TERMINAL_API_VERSION = 2

type TerminalMarket = Literal["SH", "SZ", "BJ"]
type SendStatus = Literal["not_sent", "unknown", "echo", "accepted", "rejected"]
type OrderStatus = Literal["unknown", "accepted", "partially_filled", "filled", "cancelled", "rejected"]


@dataclass(frozen=True)
class ExternalOrderRef:
    """
    外部原单精确身份：绑定账户、原委托日与保留原文及前导零的合同号。
    """

    account_id: str
    order_date: date
    contract_number: str


@dataclass(frozen=True)
class TerminalSecurity:
    """
    外部终端返回的带交易所与前导零的证券身份；允许表达北交所等非沪深标的以免解析中断。
    名称仅供展示，未知时为 None，不参与身份、去重或发撤单核验。
    """

    market: TerminalMarket
    code: str
    name: str | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if self.name is not None:
            object.__setattr__(self, "name", self.name.strip() or None)


@dataclass(frozen=True)
class SendEvidence:
    """
    发单或撤单实际获得的外部证据；合同引用缺失时必须交由宿主后续核对。
    """

    status: SendStatus
    reference: ExternalOrderRef | None
    reason: str
    resource_rejected: bool = False


@dataclass(frozen=True)
class AccountPosition:
    """
    外部账户持仓；quantity 与 sellable_quantity 分别为总股数和可卖股数。
    """

    security: TerminalSecurity
    quantity: int
    sellable_quantity: int


@dataclass(frozen=True)
class FillEvidence:
    """
    逐笔成交证据；金额为元，数量为股，方向与时间缺失时保持 None 不补造。
    """

    reference: ExternalOrderRef
    fill_date: date
    fill_id: str
    security: TerminalSecurity
    side: Side | None
    quantity: int
    amount: Decimal
    occurred_at: datetime | None = None


@dataclass(frozen=True)
class OrderEvidence:
    """
    外部原单数量、限价和累计成交用于核对逐笔明细。

    :param filled_amount: 券商累计成交金额（元）；终端未提供该列时为 None，不按均价乘股数补写。
    """

    reference: ExternalOrderRef
    security: TerminalSecurity
    side: Side
    quantity: int
    limit_price: Decimal
    filled_quantity: int
    filled_amount: Decimal | None
    status: OrderStatus = "unknown"
    cancelled_quantity: int = 0
    resource_rejected: bool = False


@dataclass(frozen=True)
class OrderRequest:
    """
    固定限价委托参数；数量为股、价格为元，不含调用方计划或交易单元身份。
    """

    account_id: str
    order_date: date
    security: TerminalSecurity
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
    精确外部原单查询结果。

    :param not_found: 已完整核验原委托日的查询范围且无匹配委托；未查、读取失败或覆盖不明不能置真。
    """

    order: OrderEvidence | None = None
    fills: tuple[FillEvidence, ...] = ()
    not_found: bool = False


@dataclass(frozen=True)
class ActivityEvidence:
    """
    全账户委托成交及连续覆盖范围（含首尾日期）。只有完整证据可以推进恢复进度。

    :param observed_at: 取得本份活动的带时区时间。
    :param complete: 请求区间内委托、成交均已证实完整。
    :param reason: 覆盖无法证实时面向用户的脱敏原因。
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
    current: ActivityEvidence | None = None


@dataclass(frozen=True)
class ReconciliationEvidence:
    """
    单次核对取得的活动与资产证据；任一读取失败时保留另一项，身份失配须抛出 `Rejected(Problem("blocked", ...))`。

    :param activity_error: 活动读取失败的中文脱敏原因，表达可重试读取失败，区别于覆盖不完整或证据矛盾。
    """

    activity: ActivityEvidence | None
    account: AccountEvidence | None
    activity_error: str | None = None


class SendGate(Protocol):
    """
    宿主注入发单与撤单调用的发送点闸门。

    插件须在同步提交原生命令前调用 `dispatch()`，由宿主完成只读许可复查与发送点原子标记；
    发送前期限到期、宿主停止或身份核验失败统一通过 `Rejected` 表达。
    """

    @property
    def dispatched(self) -> bool:
        """
        返回本次调用是否已跨过宿主批准的发送点。
        """
        ...

    def remaining(self) -> float:
        """
        返回本次调用剩余单调预算秒数，不延长底层分段等待。
        """
        ...

    def check(self) -> None:
        """
        发送前检查截止时间、停止信号与会话关闭状态；已到期或停止时抛出 `Rejected(Problem("timeout", ...))`。
        """
        ...

    def dispatch[T](self, action: Callable[[], T], *, verify_identity: Callable[[], None] | None = None) -> T:
        """
        在宿主只读许可复查与可选发送前身份核验全部通过后，原子标记发送点并同步执行原生发送动作。

        :param action: 只执行实际发送的同步操作，不等待长时回显或券商异步处理。
        :param verify_identity: 可选发送前账户身份核验回调；身份不符时应抛出 `Rejected(Problem("blocked", ...))`。
        :return: `action()` 的返回值。
        :raises Rejected: 超时、停止、宿主撤销许可或身份核验失败时抛出。
        """
        ...


class TerminalCapability(ABC):
    """
    由插件 `Plugin.capability("terminal")` 返回的终端能力对象契约（v2）。

    只读方法统一接收 `(..., deadline: datetime, *, stop: StopSignal | None = None)`，
    账户身份不符抛出 `Rejected(Problem("blocked", ...))`，超时抛出 `Rejected(Problem("timeout", ...))`，
    短时故障抛出 `Rejected(Problem("read_failed", ...))`，不支持能力抛出 `Rejected(Problem("unsupported", ...))`。
    需要串行访问底层窗口或连接的插件须在内部自行维护串行锁；插件资源关闭由宿主排空后调用 `Plugin.close()` 完成。
    """

    @property
    @abstractmethod
    def account_id(self) -> str:
        """
        返回用于绑定与核验的完整账户身份。
        """
        ...

    @abstractmethod
    def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
        """
        读取当前已核验账户的可用现金、冻结现金、持仓与逐单冻结事实；缺失字段保持 None 不补零。
        """
        ...

    @abstractmethod
    def activity(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ActivityEvidence:
        """
        读取含首尾日期的账户连续委托与成交活动；无法证实完整历史覆盖时须明确标记 `complete=False` 或抛出 `Rejected`。
        """
        ...

    def reconciliation(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ReconciliationEvidence:
        """
        可选优化钩子：在单次核对中采集活动与资产证据；默认依次调用 `activity()` 与 `account()` 并保留部分成功证据。
        需要复用同一原始表格读取的终端插件可覆盖本方法。
        """
        activity: ActivityEvidence | None = None
        activity_error: str | None = None
        try:
            activity = self.activity(start_date, end_date, deadline, stop=stop)
        except Rejected as exc:
            if exc.problem.code in ("blocked", "timeout"):
                raise
            activity_error = exc.problem.message
        account: AccountEvidence | None = None
        try:
            account = self.account(deadline, stop=stop)
        except Rejected as exc:
            if exc.problem.code in ("blocked", "timeout"):
                raise
        return ReconciliationEvidence(activity, account, activity_error)

    @abstractmethod
    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
        """
        单次下单；必须通过 `gate.dispatch(action, verify_identity=verify)` 同步提交原生命令，禁止内部重试。
        """
        ...

    @abstractmethod
    def query(
        self,
        reference: ExternalOrderRef,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> QueryEvidence:
        """
        仅查询精确原单及成交事实；未知结果不猜配、不补发。
        """
        ...

    @abstractmethod
    def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
        """
        单次撤单；须通过 `gate.dispatch(action, verify_identity=verify)` 同步提交，禁止内部重试。
        """
        ...


__all__ = [
    "TERMINAL_API_VERSION",
    "TERMINAL_CAPABILITY_ID",
    "AccountEvidence",
    "AccountPosition",
    "ActivityEvidence",
    "ExternalOrderRef",
    "FillEvidence",
    "OrderEvidence",
    "OrderFreeze",
    "OrderRequest",
    "OrderStatus",
    "Problem",
    "QueryEvidence",
    "ReconciliationEvidence",
    "Rejected",
    "Security",
    "SendEvidence",
    "SendGate",
    "SendStatus",
    "Side",
    "StopSignal",
    "TerminalCapability",
    "TerminalMarket",
    "TerminalSecurity",
]
