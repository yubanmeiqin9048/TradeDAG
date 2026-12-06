"""
离线工作台场景使用标准终端事实，不依赖具体券商窗口、文本解析或插件安装。
"""

from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar

from app.plugin_api import (
    FRAMEWORK_VERSION,
    Clock,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginContext,
)
from app.plugin_api.terminal import (
    TERMINAL_API_VERSION,
    TERMINAL_CAPABILITY_ID,
    AccountEvidence,
    AccountIdentityError,
    AccountPosition,
    ActivityEvidence,
    BeforeSendError,
    CommandContext,
    Exchange,
    ExternalOrderReference,
    FillEvidence,
    OrderEvidence,
    OrderRequest,
    OrderStatus,
    QueryEvidence,
    ReconciliationEvidence,
    ResourceScope,
    Security,
    SendEvidence,
    SendStatus,
    Side,
    TerminalCapability,
)


class Control:
    """
    外部终端事实替身，测试通过公开字段安排下一次观察结果。
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.account_id = "test"
        self.available_cash = Decimal(60000)
        self.commands: list[str] = []
        self.orders: tuple[OrderEvidence, ...] = ()
        self.fills: tuple[FillEvidence, ...] = ()
        self.holdings: tuple[AccountPosition, ...] = ()
        self.contract = "0007"

    def identity(self, context: CommandContext) -> str:
        """
        返回替身当前呈现的账户身份。
        """
        return self.account_id

    def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
        """
        申请发送许可后返回替身的回显事实。
        """

        def verify_identity() -> None:
            if self.identity(context) != request.account_id:
                raise AccountIdentityError("发送点账户不一致")

        def dispatch() -> None:
            self.commands.append(
                f"{request.side.value} {request.security.code} {request.limit_price:.2f} {request.quantity} -notip"
            )

        context.before_send(dispatch, verify_identity=verify_identity)
        return SendEvidence(
            SendStatus.ECHO, ExternalOrderReference(self.account_id, request.order_date, self.contract), "回显"
        )


class OfflineTerminal(TerminalCapability):
    """
    仅用于离线测试的终端能力替身，供 ManagedSession 与 OfflinePlugin 复用。
    """

    def __init__(self, config: dict[str, ConfigValue], clock: Clock, *, control: Control | None = None) -> None:
        self.config = dict(config)
        self.clock = clock
        self.control = control if control is not None else Control(clock)

    @property
    def account_id(self) -> str:
        """
        返回配置中的预期账户身份。
        """
        return str(self.config["account_id"])

    def account(self, context: CommandContext) -> AccountEvidence:
        """
        核验替身身份并返回安排的账户事实。
        """
        if self.control.identity(context) != self.account_id:
            raise AccountIdentityError("账户不一致")
        return AccountEvidence(
            self.account_id, self.clock.now(), self.control.available_cash, Decimal(0), self.control.holdings, ()
        )

    def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
        """
        离线替身显式提供完整区间；真实窗口能力由独立终端协议测试验证。
        """
        if self.control.identity(context) != self.account_id:
            raise AccountIdentityError("账户不一致")
        return ActivityEvidence(
            self.account_id, start_date, end_date, self.clock.now(), self.control.orders, self.control.fills, True
        )

    def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
        """
        通过同一离线上下文读取活动与资产事实，保留可独立核验的结果。
        """
        try:
            activity = self.activity(start_date, end_date, context)
        except BeforeSendError:
            raise
        except Exception:  # noqa: BLE001 — 活动失败时仍尽量取得独立资产证据，不记录原生异常中的账户数据。
            activity = None
        try:
            account = self.account(context)
        except BeforeSendError:
            raise
        except Exception:  # noqa: BLE001 — 资产失败时保留有效活动证据，不记录原生异常中的账户数据。
            account = None
        return ReconciliationEvidence(activity, account)

    def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
        """
        申请发送许可后返回替身的回显事实。
        """
        if self.control.identity(context) != self.account_id:
            raise AccountIdentityError("账户不一致")
        return self.control.send(request, context)

    def resources(
        self, start_date: date, end_date: date, scope: ResourceScope, context: CommandContext
    ) -> ReconciliationEvidence:
        """
        返回活动和计划所需的资产；身份独立核验。
        """
        activity = self.activity(start_date, end_date, context)
        if self.control.identity(context) != self.account_id:
            raise AccountIdentityError("账户不一致")
        cash = self.control.available_cash if scope == "cash" else None
        positions = None if scope == "cash" else tuple(h for h in self.control.holdings if h.security == scope)
        account = AccountEvidence(
            self.account_id, self.clock.now(), cash, None if cash is None else Decimal(0), positions, ()
        )
        return ReconciliationEvidence(activity, account)

    def query(self, reference: ExternalOrderReference, context: CommandContext) -> QueryEvidence:
        """
        只返回与指定原单身份一致的替身证据。
        """
        if self.control.identity(context) != self.account_id:
            raise AccountIdentityError("账户不一致")
        return QueryEvidence(
            next((o for o in self.control.orders if o.reference == reference), None),
            tuple(f for f in self.control.fills if f.reference == reference),
        )

    def cancel(self, request: OrderRequest, reference: ExternalOrderReference, context: CommandContext) -> SendEvidence:
        """
        申请一次撤单许可并返回原单回显。
        """
        if self.control.identity(context) != self.account_id:
            raise AccountIdentityError("账户不一致")
        context.before_send(lambda: self.control.commands.append(f"cancel -h {reference.contract_number}"))
        return SendEvidence(SendStatus.ECHO, reference, "撤单回显")


class _OfflinePluginTerminal(TerminalCapability):
    """
    将插件容器的终端方法暴露为独立的 TerminalCapability 对象。
    """

    def __init__(self, owner: "OfflinePlugin") -> None:
        self._owner = owner

    @property
    def account_id(self) -> str:
        return self._owner.account_id

    def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
        return self._owner.activity(start_date, end_date, context)

    def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
        return self._owner.reconciliation(start_date, end_date, context)

    def reconciliation_from_activity(
        self, activity: ActivityEvidence, context: CommandContext
    ) -> ReconciliationEvidence:
        return self._owner.reconciliation_from_activity(activity, context)

    def resources(
        self, start_date: date, end_date: date, scope: ResourceScope, context: CommandContext
    ) -> ReconciliationEvidence:
        return self._owner.resources(start_date, end_date, scope, context)

    def account(self, context: CommandContext) -> AccountEvidence:
        return self._owner.account(context)

    def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
        return self._owner.send(request, context)

    def query(self, reference: ExternalOrderReference, context: CommandContext) -> QueryEvidence:
        return self._owner.query(reference, context)

    def cancel(self, request: OrderRequest, reference: ExternalOrderReference, context: CommandContext) -> SendEvidence:
        return self._owner.cancel(request, reference, context)


class OfflinePlugin(Plugin):
    """
    仅用于离线测试的通用插件容器（提供终端能力 v8），不加载窗口驱动。
    """

    plugin_id = "xiadan"
    name = "离线终端替身"
    version = "1.0.0"
    framework_version = FRAMEWORK_VERSION
    capabilities: ClassVar[dict[str, int]] = {TERMINAL_CAPABILITY_ID: TERMINAL_API_VERSION}
    fields: ClassVar[tuple[ConfigField, ...]] = (
        ConfigField("path", "位置", "path", "离线位置"),
        ConfigField("account_id", "账户", "text", "核验身份"),
    )

    def __init__(
        self, config: dict[str, ConfigValue], context: PluginContext, *, control: Control | None = None
    ) -> None:
        super().__init__(config, context)
        self.clock = context.clock
        self.control = control if control is not None else Control(self.clock)
        self._delegate = OfflineTerminal(self.config, self.clock, control=self.control)
        self._terminal: TerminalCapability | None = None

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        """
        返回测试插件声明的配置字段。
        """
        return cls.fields

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        """
        直接返回已校验的配置副本。
        """
        return dict(config)

    def start(self) -> None:
        """
        创建独立的终端能力对象，不连接外部终端。
        """
        self._terminal = _OfflinePluginTerminal(self)

    def capability(self, capability_id: str) -> object | None:
        """
        返回终端能力对象。
        """
        if capability_id == TERMINAL_CAPABILITY_ID:
            return self._terminal
        return None

    @property
    def account_id(self) -> str:
        """
        返回配置中的预期账户身份。
        """
        return self._delegate.account_id

    def account(self, context: CommandContext) -> AccountEvidence:
        return self._delegate.account(context)

    def activity(self, start_date: date, end_date: date, context: CommandContext) -> ActivityEvidence:
        return self._delegate.activity(start_date, end_date, context)

    def reconciliation(self, start_date: date, end_date: date, context: CommandContext) -> ReconciliationEvidence:
        try:
            activity = self.activity(start_date, end_date, context)
        except BeforeSendError:
            raise
        except Exception:  # noqa: BLE001 — 活动失败时仍尽量取得独立资产证据，不记录原生异常中的账户数据。
            activity = None
        try:
            account = self.account(context)
        except BeforeSendError:
            raise
        except Exception:  # noqa: BLE001 — 资产失败时保留有效活动证据，不记录原生异常中的账户数据。
            account = None
        return ReconciliationEvidence(activity, account)

    def reconciliation_from_activity(
        self, activity: ActivityEvidence, context: CommandContext
    ) -> ReconciliationEvidence:
        return ReconciliationEvidence(activity, self.account(context))

    def send(self, request: OrderRequest, context: CommandContext) -> SendEvidence:
        return self._delegate.send(request, context)

    def resources(
        self, start_date: date, end_date: date, scope: ResourceScope, context: CommandContext
    ) -> ReconciliationEvidence:
        activity = self.activity(start_date, end_date, context)
        if self.control.identity(context) != self.account_id:
            raise AccountIdentityError("账户不一致")
        cash = self.control.available_cash if scope == "cash" else None
        positions = None if scope == "cash" else tuple(h for h in self.control.holdings if h.security == scope)
        account = AccountEvidence(
            self.account_id, self.clock.now(), cash, None if cash is None else Decimal(0), positions, ()
        )
        return ReconciliationEvidence(activity, account)

    def query(self, reference: ExternalOrderReference, context: CommandContext) -> QueryEvidence:
        return self._delegate.query(reference, context)

    def cancel(self, request: OrderRequest, reference: ExternalOrderReference, context: CommandContext) -> SendEvidence:
        return self._delegate.cancel(request, reference, context)

    def close(self) -> None:
        """
        释放替身持有的终端能力对象引用。
        """
        self._terminal = None


def order_fact(
    code: str,
    exchange: str,
    side: str,
    contract: str,
    day: str,
    *,
    quantity: str | int,
    filled: str | int,
    price: str | int,
    status: str,
    cancelled: str | int,
    amount: str | int,
) -> OrderEvidence:
    """
    把场景夹具写成原单事实，数量为股、价格与金额为元。
    """
    return OrderEvidence(
        ExternalOrderReference("test", datetime.strptime(day, "%Y%m%d").date(), contract),
        Security(Exchange(exchange), code),
        Side.BUY if side == "买入" else Side.SELL,
        int(quantity),
        Decimal(price),
        int(filled),
        Decimal(amount),
        status == "已成",
        {"已报": OrderStatus.ACCEPTED, "已撤": OrderStatus.CANCELLED, "已成": OrderStatus.FILLED}[status],
        int(cancelled),
    )


def fill_fact(
    code: str,
    exchange: str,
    side: str,
    contract: str,
    day: str,
    *,
    filled_day: str,
    identity: str,
    quantity: str | int,
    amount: str | int,
) -> FillEvidence:
    """
    构造带独立成交身份的固定测试事实，金额不由价格乘数量推算。
    """
    return FillEvidence(
        ExternalOrderReference("test", datetime.strptime(day, "%Y%m%d").date(), contract),
        datetime.strptime(filled_day, "%Y%m%d").date(),
        identity,
        Security(Exchange(exchange), code),
        Side.BUY if side == "买入" else Side.SELL,
        int(quantity),
        Decimal(amount),
        None,
    )


def position_fact(code: str, exchange: str, quantity: str | int, sellable: str | int) -> AccountPosition:
    """
    构造总数量与可卖数量均以股计的测试持仓。
    """
    return AccountPosition(Security(Exchange(exchange), code), int(quantity), int(sellable))
