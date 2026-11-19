"""
核心只读管理集合与后续自动化接缝；不含 HTTP、实现对象或账户秘密。
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol

from contracts.acceptance import AcceptanceRecord, ImplementationIdentity
from contracts.common import Security
from contracts.configuration import ConfigurationSnapshot
from contracts.core import OrderProgress, TaskProgress
from contracts.factors import FactorCatalog
from contracts.market import CalendarResult, HistoryResult
from contracts.pools import PoolView
from contracts.portfolio import HoldingLot, Ledger
from contracts.recovery import RecoveryState
from contracts.terminal import AccountSnapshot, FillEvidence, TerminalCapabilities


@dataclass(frozen=True)
class BudgetView:
    """
    持续预算本金与费用分别核算；未知账户量为 None，不用账本现金冒充。
    """

    pool_id: str
    configured: Decimal | None
    position_principal: Decimal
    reserved_principal: Decimal
    reserved_fee: Decimal
    remaining: Decimal
    occupied_slots: int
    available_cash: Decimal | None
    unreserved_cash: Decimal | None


@dataclass(frozen=True)
class PositionView:
    """
    本池份额、非含费均价与 T+1 可卖量；日历不足的 lot 持有日数为 None。
    """

    pool_id: str
    security: Security
    quantity: int
    principal: Decimal
    average_price: Decimal
    sellable_quantity: int
    reserved_quantity: int
    lots: tuple[tuple[HoldingLot, int | None], ...]


@dataclass(frozen=True)
class FactorPreset:
    """
    命名因子参数预设；仅作股池配置模板，应用时显式写入，不在运行时被引用。
    """

    preset_id: str
    name: str
    factor_id: str
    parameters: tuple[tuple[str, Decimal], ...]
    note: str = ""
    updated_at: datetime | None = None


@dataclass(frozen=True)
class LocalSettingsUpdate:
    """
    设置页提交的本机配置显式值；秘密字段为 None 表示保留，空字符串表示允许时清除。
    """

    api_key: str | None = field(default=None, repr=False)
    source_timeout_seconds: float = 15.0
    market_host: str | None = None
    market_port: int | None = None
    terminal_configured: bool = False
    terminal_account_id: str | None = field(default=None, repr=False)
    terminal_path: str | None = None
    terminal_timeout_seconds: float = 5.0
    factors_directory: str | None = None
    program_mode: str = "production"
    operation_timeout_seconds: float = 5.0
    port: int = 8765


@dataclass(frozen=True)
class OrderView:
    """
    原单及已核算累计，剩余预占来自可靠账本；任务状态不代替原单状态。
    """

    task: TaskProgress
    order: OrderProgress
    fills: tuple[FillEvidence, ...]
    filled_quantity: int
    filled_amount: Decimal
    filled_fee: Decimal
    reserved_quantity: int
    reserved_principal: Decimal
    reserved_fee: Decimal


@dataclass(frozen=True)
class ManagementState:
    """
    一次查询的可靠核心事实；读取不拉候选、不计算因子、不发送或刷新原证据时间。
    """

    at: datetime
    configuration_version: int
    pools: tuple[PoolView, ...]
    tasks: tuple[TaskProgress, ...]
    ledger: Ledger
    recovery: RecoveryState
    budgets: tuple[BudgetView, ...]
    positions: tuple[PositionView, ...]
    orders: tuple[OrderView, ...]
    account: AccountSnapshot | None
    catalog: FactorCatalog
    acceptance: tuple[AcceptanceRecord, ...]
    terminal: TerminalCapabilities
    calendars: tuple[CalendarResult, ...] = ()
    histories: tuple[HistoryResult, ...] = ()
    acceptance_summary: tuple[tuple[str, bool, str], ...] = ()
    terminal_accepted: bool = False
    time_pauses: tuple[tuple[str, str], ...] = ()


class AcceptanceRecords(Protocol):
    """
    管理证据查询和可靠写入的共享能力；不执行现场验收。
    """

    def records(self) -> tuple[AcceptanceRecord, ...]:
        """
        返回已可靠保存的独立证据。
        """
        ...

    def save_record(self, record: AcceptanceRecord) -> None:
        """
        校验并可靠保存，相同身份不同内容冲突。
        """
        ...

    def public_availability(
        self, identities: tuple[ImplementationIdentity, ...], account_id: str, at: datetime
    ) -> tuple[tuple[str, bool, str], ...]:
        """
        由验收模块汇总实际装配版本、账户和当前日期的独立现场检查项。
        """
        ...


@dataclass(frozen=True)
class AutomationSettings:
    """
    自动卖出频率和独立原单跟踪开关，持久化独立于双侧自动授权。
    """

    sell_interval_seconds: int = 5
    order_tracking: bool = True


@dataclass(frozen=True)
class AutomationChange:
    """
    人工确认当前预览的自动授权请求；关闭不撤销在途委托。
    """

    request_id: str
    side: str
    enabled: bool
    preview_token: str | None = None
    confirmed_pool_ids: tuple[str, ...] = ()
    pool_id: str | None = None
    combination_id: str | None = None


@dataclass(frozen=True)
class AutomationPreview:
    """
    实际确认范围及不可放行原因；token 绑定完整配置、持仓和该侧代次。
    """

    side: str
    enabled: bool
    preview_token: str
    blockers: tuple[str, ...]
    pools: tuple[ConfigurationSnapshot, ...]
    pool_id: str | None = None
    combination_id: str | None = None


@dataclass(frozen=True)
class TimeRecoveryRequest:
    """
    人工核验北京日期和阶段后恢复指定 clock/calendar 范围。
    """

    request_id: str
    scope: str
    confirmed_date: date
    confirmed_phase: str
    source: str


@dataclass(frozen=True)
class CommandResult:
    """
    同步管理命令的结果；pending 明确表示后票尚未接通，不能显示为已成功。
    """

    status: str
    message: str


class AutomationControl(Protocol):
    """
    注入唯一核心的自动授权与时间恢复能力，不得另持执行队列。
    """

    def settings(self) -> AutomationSettings:
        """
        查询已保存的独立跟踪设置。
        """
        ...

    def preview(self, side: str, pool_id: str | None = None, combination_id: str | None = None) -> AutomationPreview:
        """
        查询当前版本及份额范围。
        """
        ...

    def change(self, request: AutomationChange) -> CommandResult:
        """
        幂等复核预览及授权范围后保存。
        """
        ...

    def save_settings(self, settings: AutomationSettings) -> AutomationSettings:
        """
        可靠保存跟踪及频率，不改变自动授权。
        """
        ...

    def recover_time(self, request: TimeRecoveryRequest) -> CommandResult:
        """
        只解指定时间范围，不开自动、不复活旧任务。
        """
        ...
