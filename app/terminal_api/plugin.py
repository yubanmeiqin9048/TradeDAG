"""
插件 API 主版本为 7；每次调用使用一个单调时钟截止时间，禁止内部重试发送。
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, Protocol

from .models import (
    AccountPosition,
    ExternalOrderReference,
    FillEvidence,
    OrderEvidence,
    Security,
    SendEvidence,
    Side,
    TerminalCall,
)

if TYPE_CHECKING:
    from .context import CommandContext

API_VERSION = 7
type ConfigValue = str | int | bool
type ResourceScope = Literal["cash"] | Security


class Clock(Protocol):
    """
    宿主注入的时钟，墙钟必须带时区。
    """

    def now(self) -> datetime:
        """
        返回带时区墙钟。
        """
        ...

    def monotonic(self) -> float:
        """
        返回单调时钟秒数。
        """
        ...


class SystemClock:
    """
    独立调用插件时可用的系统时钟。
    """

    def now(self) -> datetime:
        """
        返回 UTC 时点。
        """
        return datetime.now(UTC)

    def monotonic(self) -> float:
        """
        返回单调秒数。
        """
        return time.monotonic()


@dataclass(frozen=True)
class ConfigField:
    """
    有限通用表单类型；首版不采集登录密码。宿主处理类型、必填与默认值。
    """

    key: str
    label: str
    kind: Literal["text", "path", "integer", "boolean", "choice"]
    description: str
    required: bool = True
    choices: tuple[str, ...] = ()
    default: ConfigValue | None = None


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
    # 原活动读取可同时保留当日逐单冻结；空元组表示已核实无冻结，空值表示不可核验。
    freezes: tuple[OrderFreeze, ...] | None = None
    # 历史覆盖失败时可单独提供已核验的当日活动，仅供精确匹配本地当日原单。
    current: ActivityEvidence | None = None


@dataclass(frozen=True)
class CashTransferEvidence:
    """
    银证记录确认的转入资金，金额单位为元；转账身份在同一资金账户内稳定。

    :param occurred_at: 带时区 datetime 表示确切时刻；date 仅证明北京时间自然日，
        不得补成午夜或据此推断与同日成交的先后。
    """

    account_id: str
    transfer_id: str
    occurred_at: datetime | date
    amount: Decimal


@dataclass(frozen=True)
class ReconciliationEvidence:
    """
    同一串行调用中的独立活动和资产证据；任一读取失败时保留另一项，身份失配须抛错。

    :param cash_transfer_error: 资金流水读取失败的中文脱敏原因，不含账户、路径、配置值或原始响应；
        非空时现金不可用于核对，但保留独立的持仓与活动证据。
    :param activity_error: 活动读取失败的中文脱敏原因，不含账户、路径、配置值或原始响应；
        表达可重试的读取失败，区别于覆盖不完整或证据矛盾。
    """

    activity: ActivityEvidence | None
    account: AccountEvidence | None
    cash_transfers: tuple[CashTransferEvidence, ...] = ()
    cash_transfer_error: str | None = None
    activity_error: str | None = None


class TerminalSession(Protocol):
    """
    单调用程序使用的会话；构造不得启动终端、登录或发送。close 不退出终端。
    """

    account_id: str

    def activity(self, start_date: date, end_date: date, call: TerminalCall) -> ActivityEvidence:
        """
        读取账户活动；超出历史能力时报告覆盖缺口，并可提供独立当日证据。
        """
        ...

    def reconciliation(self, start_date: date, end_date: date, call: TerminalCall) -> ReconciliationEvidence:
        """
        在同一终端串行槽内取得完整核对所需证据。
        """
        ...

    def reconciliation_from_activity(self, activity: ActivityEvidence, call: TerminalCall) -> ReconciliationEvidence:
        """
        使用本轮已有的活动证据，只补读资产及可核实的资金流水。
        """
        ...

    def resources(
        self, start_date: date, end_date: date, scope: ResourceScope, call: TerminalCall
    ) -> ReconciliationEvidence:
        """
        在同一串行槽读取活动和现金或指定证券的证据。
        """
        ...

    def account(self, call: TerminalCall) -> AccountEvidence:
        """
        连接已登录终端，核验账户并读取完整资金持仓快照。
        """
        ...

    def send(self, request: OrderRequest, call: TerminalCall) -> SendEvidence:
        """
        单次发送；不能证明未发送时必须返回 unknown，禁止自动补发。
        """
        ...

    def query(self, reference: ExternalOrderReference | None, call: TerminalCall) -> QueryEvidence:
        """
        只按精确身份查询；缺引用时只能取同 request_id 的迟到回报，不能猜配。
        """
        ...

    def cancel(self, request: OrderRequest, reference: ExternalOrderReference, call: TerminalCall) -> SendEvidence:
        """
        核验原单后单次撤单；受理撤单不代表原单余量已撤。
        """
        ...

    def close(self) -> None:
        """
        等待在途调用结束并释放资源，不退出用户终端。
        """
        ...


class TerminalPlugin(ABC):
    """
    目录 __init__.py 以 Plugin 导出的终端适配类；构造只保存配置，不操作终端。
    """

    api_version: int
    plugin_id: str
    name: str
    version: str
    fields: tuple[ConfigField, ...] = ()

    @abstractmethod
    def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
        """
        未实现历史或全表采集的插件必须明确报能力不足。
        """
        raise NotImplementedError("终端未提供完整账户活动采集能力")

    def __init__(self, config: dict[str, ConfigValue], clock: Clock) -> None:
        self.config, self.clock = dict(config), clock

    @classmethod
    def validate(cls, config: dict[str, ConfigValue]) -> None:
        """
        可补充终端专属配置校验；非法时抛 ValueError，不连接终端。
        """
        return

    @property
    @abstractmethod
    def account_id(self) -> str:
        """
        返回用于绑定与核验的完整账户身份。
        """
        ...

    @abstractmethod
    def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
        """
        在同一账户和期限内采集活动与资产，复用当日委托表。部分失败保留已核验的独立证据。
        """
        ...

    def reconciliation_from_activity(
        self, activity: ActivityEvidence, context: CommandContext
    ) -> ReconciliationEvidence:
        """
        只补读资产及可核实的资金流水。若账户查询依赖委托表，应覆盖此方法并复用本轮冻结证据。
        """
        return ReconciliationEvidence(activity, self.account(context))

    @abstractmethod
    def resources(
        self, start_date: date, end_date: date, scope: ResourceScope, context: CommandContext
    ) -> ReconciliationEvidence:
        """
        取得连续活动和指定范围资产，复用当日委托表。未请求字段留空；已请求的零值和空表是成功。
        现金范围包含可用与冻结金额及买单冻结；证券范围只依赖该证券的持仓和卖单冻结。
        身份失配须抛错。持仓允许复制整表后按相关证券校验。
        """
        ...

    @abstractmethod
    def account(self, context: CommandContext) -> AccountEvidence:
        """
        连接人工登录的终端并核验账户，读取失败抛异常，不返回空账户。
        """
        ...

    @abstractmethod
    def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
        """
        单次下单；必须通过 context.before_send(dispatch) 同步提交原生命令，禁止内部重试。
        """
        ...

    @abstractmethod
    def query(self, reference: ExternalOrderReference, context: CommandContext) -> QueryEvidence:
        """
        仅查询精确原单及成交事实；未知结果不猜配，不补发。
        """
        ...

    @abstractmethod
    def cancel(self, request: OrderRequest, reference: ExternalOrderReference, context: CommandContext) -> SendEvidence:
        """
        核对原单后单次撤单；必须通过 context.before_send(dispatch) 同步提交原生命令。
        """
        ...

    @abstractmethod
    def close(self) -> None:
        """
        释放插件资源，不退出用户终端；宿主已等待原生调用退出，可重复调用。
        """
        ...
