from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar, cast

from app.plugin_api import (
    FRAMEWORK_VERSION,
    Clock,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginManifest,
    Problem,
    Rejected,
)
from app.plugin_api.terminal import (
    TERMINAL_API_VERSION,
    TERMINAL_CAPABILITY_ID,
    AccountEvidence,
    AccountPosition,
    ActivityEvidence,
    ExternalOrderRef,
    FillEvidence,
    OrderEvidence,
    OrderRequest,
    OrderStatus,
    QueryEvidence,
    ReconciliationEvidence,
    SendEvidence,
    SendGate,
    StopSignal,
    TerminalCapability,
    TerminalMarket,
    TerminalSecurity,
)
from contracts.boundaries import capture_untrusted


def _optional_reconciliation_part[T](read: Callable[[], T]) -> T | None:
    outcome = capture_untrusted(read, catch_system_exit=False)
    if outcome.failure is None:
        assert outcome.value is not None
        return outcome.value
    if isinstance(outcome.failure, Rejected) and outcome.failure.problem.code in ("blocked", "timeout"):
        raise outcome.failure
    return None


class Control:
    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.account_id = "test"
        self.available_cash = Decimal(60000)
        self.commands: list[str] = []
        self.orders: tuple[OrderEvidence, ...] = ()
        self.fills: tuple[FillEvidence, ...] = ()
        self.holdings: tuple[AccountPosition, ...] = ()
        self.contract = "0007"

    def identity(self) -> str:
        return self.account_id

    def _send_command(self, command: str) -> str:
        self.commands.append(command)
        return self.contract

    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:

        def verify_identity() -> None:
            if self.identity() != request.account_id:
                raise Rejected(Problem("blocked", "发送点账户不一致"))

        def dispatch() -> str:
            return self._send_command(
                f"{request.side} {request.security.code} {request.limit_price:.2f} {request.quantity} -notip"
            )

        contract = gate.dispatch(dispatch, verify_identity=verify_identity)
        return SendEvidence("echo", ExternalOrderRef(self.account_id, request.order_date, contract), "回显")


class OfflineTerminal(TerminalCapability):
    def __init__(self, config: dict[str, ConfigValue], clock: Clock, *, control: Control | None = None) -> None:
        self.config = dict(config)
        self.clock = clock
        self.control = control if control is not None else Control(clock)

    @property
    def account_id(self) -> str:
        return str(self.config["account_id"])

    def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
        del deadline, stop
        if self.control.identity() != self.account_id:
            raise Rejected(Problem("blocked", "账户不一致"))
        return AccountEvidence(
            self.account_id, self.clock.now(), self.control.available_cash, Decimal(0), self.control.holdings, ()
        )

    def activity(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ActivityEvidence:
        del deadline, stop
        if self.control.identity() != self.account_id:
            raise Rejected(Problem("blocked", "账户不一致"))
        return ActivityEvidence(
            self.account_id, start_date, end_date, self.clock.now(), self.control.orders, self.control.fills, True
        )

    def reconciliation(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ReconciliationEvidence:
        return ReconciliationEvidence(
            _optional_reconciliation_part(lambda: self.activity(start_date, end_date, deadline, stop=stop)),
            _optional_reconciliation_part(lambda: self.account(deadline, stop=stop)),
        )

    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
        if self.control.identity() != self.account_id:
            raise Rejected(Problem("blocked", "账户不一致"))
        return self.control.send(request, gate)

    def query(
        self,
        reference: ExternalOrderRef,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> QueryEvidence:
        del deadline, stop
        if self.control.identity() != self.account_id:
            raise Rejected(Problem("blocked", "账户不一致"))
        return QueryEvidence(
            next((o for o in self.control.orders if o.reference == reference), None),
            tuple(f for f in self.control.fills if f.reference == reference),
        )

    def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
        del request
        if self.control.identity() != self.account_id:
            raise Rejected(Problem("blocked", "账户不一致"))
        gate.dispatch(lambda: self.control.commands.append(f"cancel -h {reference.contract_number}"))
        return SendEvidence("echo", reference, "撤单回显")


class _OfflinePluginTerminal(TerminalCapability):
    def __init__(self, owner: OfflinePlugin) -> None:
        self._owner = owner

    @property
    def account_id(self) -> str:
        return self._owner.account_id

    def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
        return self._owner.account(deadline, stop=stop)

    def activity(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ActivityEvidence:
        return self._owner.activity(start_date, end_date, deadline, stop=stop)

    def reconciliation(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ReconciliationEvidence:
        return self._owner.reconciliation(start_date, end_date, deadline, stop=stop)

    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
        return self._owner.send(request, gate)

    def query(
        self,
        reference: ExternalOrderRef,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> QueryEvidence:
        return self._owner.query(reference, deadline, stop=stop)

    def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
        return self._owner.cancel(request, reference, gate)


class OfflinePlugin(Plugin):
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
        return cls.fields

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        self._terminal = _OfflinePluginTerminal(self)

    def capability(self, capability_id: str) -> object | None:
        if capability_id == TERMINAL_CAPABILITY_ID:
            return self._terminal
        return None

    @property
    def account_id(self) -> str:
        return self._delegate.account_id

    def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
        return self._delegate.account(deadline, stop=stop)

    def activity(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ActivityEvidence:
        return self._delegate.activity(start_date, end_date, deadline, stop=stop)

    def reconciliation(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ReconciliationEvidence:
        return ReconciliationEvidence(
            _optional_reconciliation_part(lambda: self.activity(start_date, end_date, deadline, stop=stop)),
            _optional_reconciliation_part(lambda: self.account(deadline, stop=stop)),
        )

    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
        return self._delegate.send(request, gate)

    def query(
        self,
        reference: ExternalOrderRef,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> QueryEvidence:
        return self._delegate.query(reference, deadline, stop=stop)

    def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
        return self._delegate.cancel(request, reference, gate)

    def close(self) -> None:
        self._terminal = None


def offline_descriptor(
    plugin_cls: type[Plugin] = OfflinePlugin,
    *,
    plugin_id: str = "xiadan",
    name: str = "离线终端替身",
    version: str = "2.0.0",
    framework_version: int = FRAMEWORK_VERSION,
    capabilities: dict[str, int] | None = None,
) -> PluginDescriptor:
    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id=plugin_id,
            name=name,
            version=version,
            framework_version=framework_version,
            requires_python=">=3.14",
            capabilities={TERMINAL_CAPABILITY_ID: TERMINAL_API_VERSION} if capabilities is None else capabilities,
        ),
        plugin_class=plugin_cls,
    )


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
    status_map: dict[str, OrderStatus] = {"已报": "accepted", "已撤": "cancelled", "已成": "filled"}
    return OrderEvidence(
        ExternalOrderRef("test", datetime.strptime(day, "%Y%m%d").date(), contract),
        TerminalSecurity(cast(TerminalMarket, exchange), code),
        "buy" if side == "买入" else "sell",
        int(quantity),
        Decimal(price),
        int(filled),
        Decimal(amount),
        status_map[status],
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
    return FillEvidence(
        ExternalOrderRef("test", datetime.strptime(day, "%Y%m%d").date(), contract),
        datetime.strptime(filled_day, "%Y%m%d").date(),
        identity,
        TerminalSecurity(cast(TerminalMarket, exchange), code),
        "buy" if side == "买入" else "sell",
        int(quantity),
        Decimal(amount),
    )


def position_fact(code: str, exchange: str, quantity: str | int, sellable: str | int) -> AccountPosition:
    return AccountPosition(TerminalSecurity(cast(TerminalMarket, exchange), code), int(quantity), int(sellable))
