from __future__ import annotations

import copy
import hashlib
import importlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from threading import Condition, Event, Lock, RLock, Thread
from typing import Any, Literal, Protocol, TypedDict, Unpack

from tradedag_sdk import (
    BEIJING,
    Clock,
    ConfigField,
    ConfigValue,
    History,
    InputSpec,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginIncompatibleError,
    PluginLoadError,
    PluginManifest,
    Problem,
    Quote,
    Rejected,
    Security,
    SecurityFacts,
    StopSignal,
    cleanup_plugin_modules,
    format_plugin_failure,
    load_plugin_descriptor,
    load_plugin_manifest,
    logger,
    normalize_config,
    validate_capability_signature,
    validate_config_fields,
    validate_manifest,
)
from tradedag_sdk.advice import (
    ADVICE_API_VERSION,
    ADVICE_CAPABILITY_ID,
    AdviceCapability,
    AdviceReadMode,
    PositionAdviceObservation,
)
from tradedag_sdk.market import (
    MARKET_API_VERSION,
    MARKET_CAPABILITY_ID,
    AuctionResult,
    AuctionSession,
    CapitalChanges,
    DragonBoard,
    HistoricalDailyBars,
    HistoricalDailyMoneyFlows,
    HistoricalIntraday,
    HistoricalOpeningAuction,
    HistoricalPriceLimits,
    HistoricalTrades,
    LimitEvents,
    MarketCapability,
)
from tradedag_sdk.sources import (
    SOURCES_API_VERSION,
    SOURCES_CAPABILITY_ID,
    ObservedMember,
    SourceObservation,
    SourceReadMode,
    SourcesCapability,
    SourceStrategy,
)
from tradedag_sdk.terminal import (
    TERMINAL_API_VERSION,
    TERMINAL_CAPABILITY_ID,
    AccountEvidence,
    ActivityEvidence,
    ExternalOrderRef,
    OrderRequest,
    QueryEvidence,
    ReconciliationEvidence,
    SendEvidence,
    SendGate,
    TerminalCapability,
)

from tradedag.kernel.errors import UntrustedBoundary, UntrustedFailure, capture_untrusted

from .deps import DependencyManager, DependencyPlan
from .packages import (
    DiscoveredPackage,
    LocalInstallPreview,
    ManagedInstallSource,
    PendingPluginUpgrade,
    PluginPackageBackend,
    PluginPackageStore,
    UpgradeNotice,
    default_plugin_state_root,
)
from .sources import (
    GitRunner,
    GitUpdateInfo,
    SubprocessGitRunner,
    decode_zip_base64,
    find_latest_git_update,
    materialize_git,
    materialize_zip,
    sanitize_repo_url,
    validate_git_ref,
    validate_git_repo_url,
)


def _exception_recorder(event: str, **fields: object) -> Callable[[UntrustedFailure], None]:
    def record(_: UntrustedFailure) -> None:
        logger.exception(event, **fields)

    return record


type PluginState = Literal[
    "discovered",
    "incompatible",
    "unselected",
    "load_failed",
    "pending_config",
    "invalid_config",
    "start_failed",
    "available",
    "close_failed",
    "not_found",
]

type CapabilityState = Literal[
    "discovered",
    "incompatible",
    "unselected",
    "unavailable",
    "available",
]

type SelectionPolicy = Literal["single", "multiple"]


@dataclass(frozen=True)
class ManagedCapability[T]:
    """
    受管能力包装结果；drain 仅排空在途调用，不关闭底层插件实例。
    """

    value: T
    drain: Callable[[], None]
    revoke: Callable[[], None] | None = None
    has_in_flight: Callable[[], bool] | None = None


@dataclass(frozen=True)
class CapabilitySpec[T]:
    """
    宿主注册的一类插件能力定义；新增能力类型无需修改通用插件管理器。
    """

    capability_id: str
    name: str
    api_version: int
    selection: SelectionPolicy
    interface: type[Any]
    wrap: Callable[[str, Any, Clock], ManagedCapability[T]]


@dataclass(frozen=True)
class CapabilityStatus:
    """
    单个插件某项能力的兼容与启用状态快照。
    """

    capability_id: str
    declared_version: int | None
    state: CapabilityState
    selected: bool
    reason: str | None = None


@dataclass(frozen=True)
class PluginRecord:
    """
    单个插件的发现、兼容、配置与生命周期状态快照；对外原因全部脱敏。
    """

    plugin_id: str
    name: str
    version: str | None
    framework_version: int | None
    state: PluginState
    reason: str | None
    dependencies: tuple[str, ...]
    fields: tuple[ConfigField, ...]
    capabilities: dict[str, CapabilityStatus]
    requires_python: str | None = None


@dataclass(frozen=True)
class PluginOperationOutcome:
    """
    统一插件安装、升级或回退操作的结果快照。
    """

    status: Literal["installed", "upgraded", "rolled_back", "restart_required"]
    plugin: PluginRecord | None
    pending_upgrade: PendingPluginUpgrade | None
    installed_dependencies: tuple[str, ...]
    message: str


@dataclass(frozen=True)
class PluginSwitchPlan:
    """
    插件切换或撤销的变更计划，供宿主在原子切换前执行能力校验并在切换后同步运行态代理。
    """

    replaced_plugins: tuple[str, ...] = ()
    removed_capabilities: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    attached_capabilities: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    revoked_plugins: tuple[str, ...] = ()


class PluginSettingsStore(Protocol):
    """
    插件管理器依赖的配置持久化边界，由宿主 `Settings` 实现。
    """

    def plugin_config(self, plugin_id: str) -> Any: ...
    def save_plugin_config(self, plugin_id: str, values: dict[str, ConfigValue]) -> dict[str, ConfigValue]: ...
    def update_plugin_config(
        self,
        plugin_id: str,
        updater: Callable[[Any], dict[str, ConfigValue]],
    ) -> dict[str, ConfigValue]: ...
    def remove_plugin_config_key(self, plugin_id: str, key: str) -> bool: ...
    def delete_plugin_config(self, plugin_id: str) -> bool: ...
    def single_selection(self, capability_id: str) -> str | None: ...
    def multiple_selection(self, capability_id: str) -> tuple[str, ...]: ...
    def set_single_selection(self, capability_id: str, plugin_id: str | None) -> str | None: ...
    def update_multiple_selection(
        self, capability_id: str, updater: Callable[[tuple[str, ...]], Sequence[str]]
    ) -> tuple[str, ...]: ...


class CapabilityRegistry:
    """
    宿主已注册的能力类型集合；插件不能自行注册能力类型。
    """

    def __init__(self, specs: Sequence[CapabilitySpec[Any]] = ()) -> None:
        self._specs: dict[str, CapabilitySpec[Any]] = {}
        for spec in specs:
            self.register(spec)

    def register(self, spec: CapabilitySpec[Any]) -> None:
        """
        注册一项能力类型定义；重复能力标识立即拒绝。

        :param spec: 能力类型定义。
        :raises ValueError: 能力标识为空或重复时抛出。
        """
        if not spec.capability_id or spec.capability_id in self._specs:
            raise ValueError(f"能力标识无效或重复：{spec.capability_id}")
        self._specs[spec.capability_id] = spec

    def get(self, capability_id: str) -> CapabilitySpec[Any] | None:
        """
        按标识读取能力类型定义；未注册返回 None。
        """
        return self._specs.get(capability_id)

    def all(self) -> tuple[CapabilitySpec[Any], ...]:
        """
        按注册顺序返回全部能力类型定义。
        """
        return tuple(self._specs.values())


class _CompositeStop:
    def __init__(self, first: StopSignal, second: StopSignal) -> None:
        self._first = first
        self._second = second

    def is_set(self) -> bool:
        return self._first.is_set() or self._second.is_set()


class _CompositeGate:
    def __init__(self, gate: SendGate, stop: StopSignal) -> None:
        self._gate = gate
        self._stop = stop

    @property
    def dispatched(self) -> bool:
        return self._gate.dispatched

    def remaining(self) -> float:
        return self._gate.remaining()

    def _check_stop(self) -> None:
        if self._stop.is_set():
            raise Rejected(Problem("timeout", "终端插件已关闭，尚未发送。"))

    def check(self) -> None:
        self._check_stop()
        self._gate.check()

    def dispatch[T](self, action: Callable[[], T], *, verify_identity: Callable[[], None] | None = None) -> T:
        self._check_stop()

        def verify() -> None:
            self._check_stop()
            if verify_identity is not None:
                verify_identity()
            self._check_stop()

        return self._gate.dispatch(action, verify_identity=verify)


class ManagedTerminalReader(TerminalCapability):
    """
    终端接入能力受管包装：登记在途外部调用并在关闭阶段协作通知并等待排空，不关闭插件容器。
    """

    def __init__(self, capability: TerminalCapability) -> None:
        self._capability = capability
        self._cond = Condition()
        self._in_flight = 0
        self._in_flight_trades = 0
        self._paused = False
        self._closed = False
        self._stop = Event()

    @property
    def account_id(self) -> str:
        return self._capability.account_id

    @property
    def has_in_flight(self) -> bool:
        with self._cond:
            return self._in_flight > 0

    @property
    def has_in_flight_trade(self) -> bool:
        with self._cond:
            return self._in_flight_trades > 0

    def pause_new_calls(self) -> None:
        """
        暂停接收新的终端调用；已进入执行的在途调用不受影响。
        """
        with self._cond:
            self._paused = True

    def resume_new_calls(self) -> None:
        """
        恢复接收新的终端调用；已关闭的受管包装不会重新打开。
        """
        with self._cond:
            self._paused = False
            self._cond.notify_all()

    def _run_read[T](self, stop: StopSignal | None, work: Callable[[StopSignal], T]) -> T:
        with self._cond:
            if self._closed:
                raise Rejected(Problem("read_failed", "终端插件已关闭或凭据已清空。"))
            if self._paused:
                raise Rejected(Problem("busy", "终端正在切换，请稍后重试。"))
            self._in_flight += 1
        combined: StopSignal = _CompositeStop(self._stop, stop) if stop is not None else self._stop
        try:
            return work(combined)
        finally:
            with self._cond:
                self._in_flight -= 1
                if self._in_flight == 0:
                    self._cond.notify_all()

    def _run_write[T](self, gate: SendGate, work: Callable[[SendGate], T]) -> T:
        with self._cond:
            if self._closed:
                raise Rejected(Problem("timeout", "终端插件已关闭或凭据已清空，尚未发送。"))
            if self._paused:
                raise Rejected(Problem("timeout", "终端正在切换，尚未发送。"))
            self._in_flight += 1
            self._in_flight_trades += 1
        try:
            return work(_CompositeGate(gate, self._stop))
        finally:
            with self._cond:
                self._in_flight -= 1
                self._in_flight_trades -= 1
                if self._in_flight == 0 or self._in_flight_trades == 0:
                    self._cond.notify_all()

    def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
        return self._run_read(stop, lambda signal: self._capability.account(deadline, stop=signal))

    def activity(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ActivityEvidence:
        return self._run_read(
            stop,
            lambda signal: self._capability.activity(start_date, end_date, deadline, stop=signal),
        )

    def reconciliation(
        self,
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> ReconciliationEvidence:
        return self._run_read(
            stop,
            lambda signal: self._capability.reconciliation(start_date, end_date, deadline, stop=signal),
        )

    def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
        return self._run_write(gate, lambda wrapped: self._capability.send(request, wrapped))

    def query(
        self,
        reference: ExternalOrderRef,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> QueryEvidence:
        return self._run_read(stop, lambda signal: self._capability.query(reference, deadline, stop=signal))

    def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
        return self._run_write(gate, lambda wrapped: self._capability.cancel(request, reference, wrapped))

    def revoke(self) -> None:
        """
        立即阻止新调用并置位协作停止信号，不阻塞等待在途调用结束。
        """
        with self._cond:
            self._closed = True
            self._stop.set()

    def drain(self) -> None:
        """
        阻止新调用、置位协作停止信号并等待全部在途终端调用结束；不调用插件容器的 `close()`。
        """
        with self._cond:
            self._closed = True
            self._stop.set()
            while self._in_flight > 0:
                self._cond.wait()


class ManagedSourceReader:
    """
    选股来源能力受管包装：登记在途外部读取并在关闭阶段协作通知并等待排空，不关闭插件容器。
    """

    def __init__(self, capability: SourcesCapability) -> None:
        self._capability = capability
        self._cond = Condition()
        self._in_flight = 0
        self._closed = False
        self._stop = Event()

    @property
    def has_in_flight(self) -> bool:
        with self._cond:
            return self._in_flight > 0

    def strategies(self) -> tuple[SourceStrategy, ...]:
        """
        返回受管来源能力声明的策略目录。

        :return: 策略条目元组。
        """
        return self._capability.strategies()

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
        mode: SourceReadMode = "live",
    ) -> SourceObservation:
        """
        在受管计数保护下转发一次原始观测读取；已排空关闭时立即拒绝。

        :param strategy_id: 策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param as_of: 业务评估时点（带时区北京时间）。
        :param deadline: 宿主允许本次读取的最晚墙钟截止时刻。
        :param observed: 先前累计观测成员。
        :param mode: 读取模式，`"live"` 为实时/试运行，`"replay"` 为回测/画布回放。
        :return: 单次原始观测结果。
        :raises Rejected: 受管包装已关闭或凭据已清空时抛出。
        """
        with self._cond:
            if self._closed:
                raise Rejected(Problem("read_failed", "选股来源插件已关闭或凭据已清空。"))
            self._in_flight += 1
        try:
            return self._capability.read(
                strategy_id,
                trading_date,
                as_of,
                deadline,
                observed=observed,
                mode=mode,
                stop=self._stop,
            )
        finally:
            with self._cond:
                self._in_flight -= 1
                if self._in_flight == 0:
                    self._cond.notify_all()

    def request_stop(self) -> None:
        """
        阻止新读取并置位协作停止信号，不阻塞等待在途调用结束。
        """
        with self._cond:
            self._closed = True
            self._stop.set()

    def drain(self) -> None:
        """
        阻止新读取、置位协作停止信号并等待全部在途读取结束；不调用插件容器的 `close()`。
        """
        with self._cond:
            self._closed = True
            self._stop.set()
            while self._in_flight > 0:
                self._cond.wait()


def terminal_capability_spec() -> CapabilitySpec[ManagedTerminalReader]:
    """
    构造终端接入能力 v2 的标准注册定义；受管包装排空仅等待在途调用，不关闭插件实例。

    :return: 单选终端能力类型定义。
    """

    def wrap(
        _plugin_id: str, capability: TerminalCapability, _clock: Clock
    ) -> ManagedCapability[ManagedTerminalReader]:
        reader = ManagedTerminalReader(capability)
        return ManagedCapability(
            value=reader,
            drain=reader.drain,
            revoke=reader.revoke,
            has_in_flight=lambda: reader.has_in_flight,
        )

    return CapabilitySpec(
        capability_id=TERMINAL_CAPABILITY_ID,
        name="终端接入",
        api_version=TERMINAL_API_VERSION,
        selection="single",
        interface=TerminalCapability,
        wrap=wrap,
    )


def sources_capability_spec() -> CapabilitySpec[ManagedSourceReader]:
    """
    构造选股来源能力 v2 的标准注册定义。

    :return: 多选选股来源能力类型定义。
    """

    def wrap(_plugin_id: str, capability: SourcesCapability, _clock: Clock) -> ManagedCapability[ManagedSourceReader]:
        reader = ManagedSourceReader(capability)
        return ManagedCapability(
            value=reader,
            drain=reader.drain,
            revoke=reader.request_stop,
            has_in_flight=lambda: reader.has_in_flight,
        )

    return CapabilitySpec(
        capability_id=SOURCES_CAPABILITY_ID,
        name="选股来源",
        api_version=SOURCES_API_VERSION,
        selection="multiple",
        interface=SourcesCapability,
        wrap=wrap,
    )


class ManagedMarketReader(MarketCapability):
    """
    行情来源能力受管包装：登记在途外部读取并在关闭阶段协作通知并等待排空，不关闭插件容器。
    """

    def __init__(self, plugin_id: str, capability: MarketCapability) -> None:
        self.plugin_id = plugin_id
        self._capability = capability
        self._cond = Condition()
        self._in_flight = 0
        self._closed = False
        self._stop = Event()

    @property
    def has_in_flight(self) -> bool:
        with self._cond:
            return self._in_flight > 0

    def _run[T](self, stop: StopSignal | None, work: Callable[[StopSignal], T]) -> T:
        with self._cond:
            if self._closed:
                raise Rejected(Problem("read_failed", "行情来源插件已关闭或凭据已清空。"))
            self._in_flight += 1
        combined: StopSignal = _CompositeStop(self._stop, stop) if stop is not None else self._stop
        try:
            return work(combined)
        finally:
            with self._cond:
                self._in_flight -= 1
                if self._in_flight == 0:
                    self._cond.notify_all()

    def auction(
        self,
        security: Security,
        day: date,
        session: AuctionSession,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> AuctionResult:
        return self._run(stop, lambda signal: self._capability.auction(security, day, session, deadline, stop=signal))

    def dragon_board(
        self, day: date, as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> DragonBoard:
        return self._run(stop, lambda signal: self._capability.dragon_board(day, as_of, deadline, stop=signal))

    def limit_events(
        self, days: tuple[date, ...], as_of: datetime, deadline: datetime, *, stop: StopSignal | None = None
    ) -> LimitEvents:
        return self._run(stop, lambda signal: self._capability.limit_events(days, as_of, deadline, stop=signal))

    def quotes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, Quote | Problem]:
        return self._run(
            stop,
            lambda signal: self._capability.quotes(securities, deadline, fields=fields, stop=signal),
        )

    def facts(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        fields: tuple[str, ...],
        stop: StopSignal | None = None,
    ) -> dict[Security, SecurityFacts | Problem]:
        return self._run(
            stop,
            lambda signal: self._capability.facts(securities, deadline, fields=fields, stop=signal),
        )

    def histories(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, History | Problem]:
        return self._run(
            stop,
            lambda signal: self._capability.histories(securities, spec, as_of, deadline, stop=signal),
        )

    def intraday_bars(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalIntraday | Problem]:
        return self._run(
            stop,
            lambda signal: self._capability.intraday_bars(securities, trading_date, deadline, stop=signal),
        )

    def daily_bars_range(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyBars | Problem]:
        return self._run(
            stop,
            lambda signal: self._capability.daily_bars_range(securities, start_date, end_date, deadline, stop=signal),
        )

    def capital_changes(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        return self._run(
            stop,
            lambda signal: self._capability.capital_changes(securities, deadline, stop=signal),
        )

    def historical_trades(
        self,
        security: Security,
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> HistoricalTrades:
        return self._run(
            stop,
            lambda signal: self._capability.historical_trades(security, trading_date, deadline, stop=signal),
        )

    def daily_money_flows(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalDailyMoneyFlows | Problem]:
        return self._run(
            stop,
            lambda signal: self._capability.daily_money_flows(securities, start_date, end_date, deadline, stop=signal),
        )

    def opening_auctions(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalOpeningAuction | Problem]:
        return self._run(
            stop,
            lambda signal: self._capability.opening_auctions(securities, trading_date, deadline, stop=signal),
        )

    @property
    def supports_historical_price_limits(self) -> bool:
        return self._capability.supports_historical_price_limits

    def historical_price_limits(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
        *,
        stop: StopSignal | None = None,
    ) -> dict[Security, HistoricalPriceLimits | Problem]:
        return self._run(
            stop,
            lambda signal: self._capability.historical_price_limits(securities, trading_date, deadline, stop=signal),
        )

    def revoke(self) -> None:
        """
        立即阻止新读取并置位协作停止信号，不阻塞等待在途调用结束。
        """
        with self._cond:
            self._closed = True
            self._stop.set()

    def drain(self) -> None:
        """
        阻止新读取、置位协作停止信号并等待全部在途读取结束；不调用插件容器的 `close()`。
        """
        with self._cond:
            self._closed = True
            self._stop.set()
            while self._in_flight > 0:
                self._cond.wait()


def market_capability_spec() -> CapabilitySpec[ManagedMarketReader]:
    """
    构造行情来源能力 v9 的标准注册定义；受管包装排空仅等待在途调用，不关闭插件实例。

    :return: 单选行情能力类型定义。
    """

    def wrap(plugin_id: str, capability: MarketCapability, _clock: Clock) -> ManagedCapability[ManagedMarketReader]:
        reader = ManagedMarketReader(plugin_id, capability)
        return ManagedCapability(
            value=reader,
            drain=reader.drain,
            revoke=reader.revoke,
            has_in_flight=lambda: reader.has_in_flight,
        )

    return CapabilitySpec(
        capability_id=MARKET_CAPABILITY_ID,
        name="行情来源",
        api_version=MARKET_API_VERSION,
        selection="single",
        interface=MarketCapability,
        wrap=wrap,
    )


_ADVICE_PCT_MIN = Decimal(0)
_ADVICE_PCT_MAX = Decimal(1)


class ManagedAdviceReader(AdviceCapability):
    """
    仓位建议能力受管包装：登记在途外部读取、捕获非信任异常并脱敏、校验完整响应边界，
    并在关闭阶段协作通知并等待排空，不关闭插件容器。
    """

    def __init__(self, plugin_id: str, capability: AdviceCapability, clock: Clock) -> None:
        self.plugin_id = plugin_id
        self._capability = capability
        self._clock = clock
        self._cond = Condition()
        self._in_flight = 0
        self._closed = False
        self._stop = Event()

    @property
    def has_in_flight(self) -> bool:
        with self._cond:
            return self._in_flight > 0

    @property
    def point_in_time(self) -> bool:
        outcome = capture_untrusted(
            lambda: self._capability.point_in_time,
            on_failure=_exception_recorder("advice.point_in_time_failed", plugin_id=self.plugin_id),
        )
        if outcome.failure is not None or type(outcome.value) is not bool:
            return False
        return outcome.value

    def _sanitize_observation(
        self,
        raw: object,
        trading_date: date,
        now: datetime,
    ) -> PositionAdviceObservation:
        if not isinstance(raw, PositionAdviceObservation):
            return PositionAdviceObservation(
                status="failed",
                received_at=now,
                problem=Problem("invalid", "仓位建议响应格式无效"),
            )
        if raw.status not in ("complete", "pending", "failed"):
            return PositionAdviceObservation(
                status="failed",
                received_at=now,
                problem=Problem("invalid", "仓位建议响应状态无效"),
            )
        if raw.received_at is not None and (
            not isinstance(raw.received_at, datetime) or raw.received_at.tzinfo is None
        ):
            return PositionAdviceObservation(
                status="failed",
                received_at=now,
                problem=Problem("invalid", "仓位建议接收时刻须包含时区"),
            )
        if raw.next_check_at is not None and (
            not isinstance(raw.next_check_at, datetime) or raw.next_check_at.tzinfo is None
        ):
            return PositionAdviceObservation(
                status="failed",
                received_at=now,
                problem=Problem("invalid", "仓位建议下次检查时刻须包含时区"),
            )
        if raw.cutoff is not None and (not isinstance(raw.cutoff, datetime) or raw.cutoff.tzinfo is None):
            return PositionAdviceObservation(
                status="failed",
                received_at=now,
                problem=Problem("invalid", "仓位建议截止时刻须包含时区"),
            )
        if raw.problem is not None and not isinstance(raw.problem, Problem):
            return PositionAdviceObservation(
                status="failed",
                received_at=now,
                problem=Problem("invalid", "仓位建议错误信息格式无效"),
            )
        if raw.status == "complete":
            pct = raw.position_pct
            if not isinstance(pct, Decimal) or not pct.is_finite() or not (_ADVICE_PCT_MIN <= pct <= _ADVICE_PCT_MAX):
                return PositionAdviceObservation(
                    status="failed",
                    received_at=now,
                    next_check_at=raw.next_check_at,
                    cutoff=raw.cutoff,
                    problem=Problem("invalid", "仓位建议比例须为 0 至 1 之间的有限十进制数"),
                )
            avail = raw.available_at
            if (
                not isinstance(avail, datetime)
                or avail.tzinfo is None
                or avail.astimezone(BEIJING).date() > trading_date
            ):
                return PositionAdviceObservation(
                    status="failed",
                    received_at=now,
                    next_check_at=raw.next_check_at,
                    cutoff=raw.cutoff,
                    problem=Problem("invalid", "仓位建议生效时刻须包含时区且不晚于交易日"),
                )
            return raw
        if raw.status == "failed" and raw.problem is None:
            return PositionAdviceObservation(
                status="failed",
                received_at=raw.received_at or now,
                next_check_at=raw.next_check_at,
                cutoff=raw.cutoff,
                problem=Problem("read_failed", "仓位建议读取失败"),
            )
        return raw

    def read(
        self,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        mode: AdviceReadMode = "live",
        stop: StopSignal | None = None,
    ) -> PositionAdviceObservation:
        """
        在受管计数与异常脱敏边界内转发一次仓位建议读取；已排空或撤销时立即拒绝。

        :param trading_date: 本次交易日（北京时间自然日）。
        :param as_of: 业务评估时点（带时区北京时间）。
        :param deadline: 宿主允许本次读取的最晚墙钟截止时刻。
        :param mode: 读取模式，`"live"` 为实时/试运行，`"replay"` 为回测/画布回放。
        :param stop: 可选协作停止信号。
        :return: 经宿主边界校验与脱敏的单次仓位建议观测。
        :raises Rejected: 受管包装已关闭或凭据已清空时抛出。
        """
        with self._cond:
            if self._closed:
                raise Rejected(Problem("read_failed", "仓位建议插件已关闭或凭据已清空。"))
            self._in_flight += 1
        combined: StopSignal = _CompositeStop(self._stop, stop) if stop is not None else self._stop
        try:
            outcome = capture_untrusted(
                lambda: self._capability.read(
                    trading_date,
                    as_of,
                    deadline,
                    mode=mode,
                    stop=combined,
                ),
                on_failure=_exception_recorder("advice.read_failed", plugin_id=self.plugin_id),
            )
            now = self._clock.now()
            if outcome.failure is not None:
                return PositionAdviceObservation(
                    status="failed",
                    received_at=now,
                    problem=Problem("read_failed", "仓位建议读取失败"),
                )
            return self._sanitize_observation(outcome.value, trading_date, now)
        finally:
            with self._cond:
                self._in_flight -= 1
                if self._in_flight == 0:
                    self._cond.notify_all()

    def revoke(self) -> None:
        """
        立即阻止新读取并置位协作停止信号，不阻塞等待在途调用结束。
        """
        with self._cond:
            self._closed = True
            self._stop.set()

    def request_stop(self) -> None:
        """
        阻止新读取并置位协作停止信号，不阻塞等待在途调用结束。
        """
        self.revoke()

    def drain(self) -> None:
        """
        阻止新读取、置位协作停止信号并等待全部在途读取结束；不调用插件容器的 `close()`。
        """
        with self._cond:
            self._closed = True
            self._stop.set()
            while self._in_flight > 0:
                self._cond.wait()


def advice_capability_spec() -> CapabilitySpec[ManagedAdviceReader]:
    """
    构造仓位建议能力 v1 的标准注册定义；受管包装排空仅等待在途调用，不关闭插件实例。

    :return: 单选仓位建议能力类型定义。
    """

    def wrap(plugin_id: str, capability: AdviceCapability, clock: Clock) -> ManagedCapability[ManagedAdviceReader]:
        reader = ManagedAdviceReader(plugin_id, capability, clock)
        return ManagedCapability(
            value=reader,
            drain=reader.drain,
            revoke=reader.revoke,
            has_in_flight=lambda: reader.has_in_flight,
        )

    return CapabilitySpec(
        capability_id=ADVICE_CAPABILITY_ID,
        name="仓位建议",
        api_version=ADVICE_API_VERSION,
        selection="single",
        interface=AdviceCapability,
        wrap=wrap,
    )


def default_capability_registry() -> CapabilityRegistry:
    """
    返回宿主默认能力注册表，注册终端接入 v2、选股来源 v3、行情来源 v8 与仓位建议 v1。
    """
    return CapabilityRegistry(
        (
            terminal_capability_spec(),
            sources_capability_spec(),
            market_capability_spec(),
            advice_capability_spec(),
        )
    )


def _is_valid_public_field_value(field: ConfigField, value: Any) -> bool:
    if field.kind == "boolean":
        return type(value) is bool
    if field.kind == "integer":
        return type(value) is int
    if field.kind == "choice":
        return type(value) is str and value in field.choices
    return type(value) is str


def _config_digest(
    version: str | None,
    epoch: int,
    fields: tuple[ConfigField, ...],
    config: Mapping[str, ConfigValue],
) -> str:
    payload: list[list[Any]] = []
    for item in sorted(fields, key=lambda entry: entry.key):
        if item.key not in config:
            continue
        value = config[item.key]
        if item.kind == "secret":
            hashed = hashlib.sha256(f"secret:{item.key}:{value}".encode()).hexdigest()
            payload.append([item.key, "secret", hashed])
        else:
            payload.append([item.key, item.kind, value])
    canonical = json.dumps(
        {"version": version or "", "epoch": epoch, "fields": payload},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(f"v2:{canonical}".encode()).hexdigest()


def _module_prefix_for(plugin_cls: type[Plugin]) -> str | None:
    prefix = plugin_cls.__module__.split(".")[0]
    return prefix if prefix.startswith("_plugin_") else None


def _is_missing_required_secret(fields: tuple[ConfigField, ...], raw: Any) -> bool:
    if not isinstance(raw, Mapping):
        return False
    for item in fields:
        if item.kind == "secret" and item.required:
            value = raw.get(item.key)
            if type(value) is not str or not value.strip():
                return True
    return False


@dataclass
class _PluginGeneration:
    generation_id: int
    plugin_id: str
    version: str
    epoch: int
    config_digest: str
    raw_config: Any
    normalized_config: dict[str, ConfigValue]
    instance: Plugin
    module_prefix: str | None
    attached: dict[str, ManagedCapability[Any]]
    selected_capabilities: tuple[str, ...]
    manager: PluginManager
    lock: Lock = field(default_factory=Lock)
    refs: int = 1
    retired: bool = False
    revoked: bool = False
    drained: bool = False
    closed: bool = False
    resource_drains: list[Callable[[], None]] = field(default_factory=list)
    resource_in_flight: list[Callable[[], bool]] = field(default_factory=list)
    resource_revokes: list[Callable[[], None]] = field(default_factory=list)


class PluginGenerationHandle:
    """
    单个运行代次插件实例的受控租约句柄，供宿主路由在轮次与实时调用期间固定旧实例。
    """

    def __init__(self, generation: _PluginGeneration) -> None:
        self._generation = generation

    @property
    def generation_id(self) -> int:
        return self._generation.generation_id

    @property
    def plugin_id(self) -> str:
        return self._generation.plugin_id

    @property
    def version(self) -> str:
        return self._generation.version

    @property
    def config_digest(self) -> str:
        return self._generation.config_digest

    def capability(self, capability_id: str) -> Any | None:
        """
        返回该代次插件实例已接入的受管能力包装值。
        """
        wrapper = self._generation.attached.get(capability_id)
        return wrapper.value if wrapper is not None else None

    def add_resource_hooks(
        self,
        *,
        drain: Callable[[], None] | None = None,
        has_in_flight: Callable[[], bool] | None = None,
        revoke: Callable[[], None] | None = None,
    ) -> None:
        """
        登记宿主围绕该代次能力包装创建的缓存服务排空、在途查询与撤销回调。
        """
        with self._generation.lock:
            if drain is not None:
                self._generation.resource_drains.append(drain)
            if has_in_flight is not None:
                self._generation.resource_in_flight.append(has_in_flight)
            if revoke is not None:
                self._generation.resource_revokes.append(revoke)

    def acquire(self) -> Callable[[], None]:
        """
        增加一次引用计数，返回一个幂等释放回调，防止旧实例在使用期间被排空关闭。
        """
        self._generation.manager._acquire_generation(self._generation)
        released = False
        release_lock = Lock()

        def release() -> None:
            nonlocal released
            with release_lock:
                if released:
                    return
                released = True
            self._generation.manager._release_generation(self._generation)

        return release


class _CandidateBuildFailure(RuntimeError):
    def __init__(self, state: PluginState, reason: str, capability_statuses: dict[str, CapabilityStatus]) -> None:
        super().__init__(reason)
        self.state: PluginState = state
        self.reason = reason
        self.capability_statuses = capability_statuses


class _SourceOptions(TypedDict, total=False):
    filename: str | None
    content_base64: str | None
    repo_url: str | None
    ref: str | None


class PluginManager:
    """
    通用插件管理器：以标准 Python 包（`pyproject.toml` + `entry_points`）为唯一发现与声明来源，
    支持整个插件为最小单位的原子热重载。

    同一插件即使同时提供多种能力也只构造一次、启动一次并在排空全部能力包装与租约后关闭一次；
    关闭失败的实例按代次继续由管理器持有并标记为 `close_failed`。
    """

    def __init__(
        self,
        settings: PluginSettingsStore,
        clock: Clock,
        *,
        capabilities: CapabilityRegistry | None = None,
        plugins: tuple[PluginDescriptor, ...] | None = None,
        state_root: Path | None = None,
        package_backend: PluginPackageBackend | None = None,
        dependency_manager: DependencyManager | None = None,
        git_runner: GitRunner | None = None,
        on_restart_requested: Callable[[], None] | None = None,
        auto_start: bool = True,
    ) -> None:
        self.settings = settings
        self.clock = clock
        self.capabilities = capabilities if capabilities is not None else default_capability_registry()
        self.directory_error: str | None = None
        if plugins is None:
            self.store: PluginPackageStore | None = PluginPackageStore(
                state_root=state_root or default_plugin_state_root(),
                backend=package_backend,
                clock=clock,
            )
        elif state_root is not None or package_backend is not None:
            self.store = PluginPackageStore(
                state_root=state_root or default_plugin_state_root(),
                backend=package_backend,
                clock=clock,
            )
        else:
            self.store = None
        self._dependency_manager: DependencyManager | None = (
            dependency_manager
            if dependency_manager is not None
            else (DependencyManager() if self.store is not None else None)
        )
        self._git_runner: GitRunner = git_runner if git_runner is not None else SubprocessGitRunner()
        self._on_restart_requested: Callable[[], None] | None = on_restart_requested
        self._is_memory_injected = plugins is not None
        self._lock = RLock()
        self._mutation_lock = RLock()
        self._records: dict[str, PluginRecord] = {}
        self._discovered_packages: dict[str, DiscoveredPackage] = {}
        self._classes: dict[str, type[Plugin]] = {}
        self._epochs: dict[str, int] = {}
        self._active_selections: dict[str, str | None | tuple[str, ...]] = {}
        self._active_configs: dict[str, Any] = {}
        self._normalized_configs: dict[str, dict[str, ConfigValue]] = {}
        self._generations: dict[str, _PluginGeneration] = {}
        self._retiring_generations: dict[int, _PluginGeneration] = {}
        self._retiring_threads: list[Thread] = []
        self._next_generation_id = 1
        self._held_close_failed: dict[int, tuple[str, Plugin]] = {}
        self._attached: dict[str, dict[str, ManagedCapability[Any]]] = {
            spec.capability_id: {} for spec in self.capabilities.all()
        }
        self._drained_wrappers: set[int] = set()
        self._started = False
        self._closing = False
        self._before_switch: Callable[[PluginSwitchPlan], None] | None = None
        self._on_switch: Callable[[PluginSwitchPlan], None] | None = None
        self._on_switch_abort: Callable[[PluginSwitchPlan], None] | None = None

        self._discover(plugins=plugins)
        if auto_start:
            self.start()

    def set_restart_handler(self, handler: Callable[[], None] | None) -> None:
        """
        注册用户确认重启工作台以完成依赖替换时的退出回调。
        """
        with self._lock:
            self._on_restart_requested = handler

    def set_switch_hooks(
        self,
        *,
        before_switch: Callable[[PluginSwitchPlan], None] | None = None,
        on_switch: Callable[[PluginSwitchPlan], None] | None = None,
        on_switch_abort: Callable[[PluginSwitchPlan], None] | None = None,
    ) -> None:
        """
        注册插件切换前校验钩子、切换后同步钩子与切换中止恢复钩子；切换前抛出 `Rejected` 会中止切换并清理候选实例。
        """
        with self._lock:
            self._before_switch = before_switch
            self._on_switch = on_switch
            self._on_switch_abort = on_switch_abort

    def _capability_versions(self) -> dict[str, int]:
        return {spec.capability_id: spec.api_version for spec in self.capabilities.all()}

    def _existing_installed_versions(self) -> dict[str, str | None]:
        with self._lock:
            return {
                plugin_id: record.version for plugin_id, record in self._records.items() if record.state != "not_found"
            }

    def _discover_package(self, pkg: DiscoveredPackage) -> None:
        key = pkg.plugin_id
        self._discovered_packages[key] = pkg
        if pkg.load_error is not None or pkg.manifest is None:
            self._records[key] = PluginRecord(
                plugin_id=key,
                name=pkg.package_name or key,
                version=pkg.distribution.version,
                framework_version=None,
                state="load_failed",
                reason=f"{pkg.package_name}：{pkg.load_error or '无法读取 pyproject.toml 插件声明'}",
                dependencies=(),
                fields=(),
                capabilities={},
                requires_python=None,
            )
            return
        manifest = pkg.manifest
        env_check = capture_untrusted(
            partial(validate_manifest, manifest),
            on_failure=_exception_recorder("plugin.manifest_incompatible", plugin_id=key),
        )
        if env_check.failure is not None:
            is_incompat = isinstance(env_check.failure, PluginIncompatibleError)
            state: PluginState = "incompatible" if is_incompat else "load_failed"
            reason = format_plugin_failure(env_check.failure)
            cap_statuses = {
                cap_id: CapabilityStatus(
                    capability_id=cap_id,
                    declared_version=cap_ver,
                    state="incompatible",
                    selected=False,
                    reason=reason,
                )
                for cap_id, cap_ver in manifest.capabilities.items()
            }
            self._records[key] = PluginRecord(
                plugin_id=manifest.plugin_id,
                name=manifest.name,
                version=manifest.version,
                framework_version=manifest.framework_version,
                state=state,
                reason=f"{pkg.package_name}：{reason}",
                dependencies=manifest.dependencies,
                fields=(),
                capabilities=cap_statuses if is_incompat else {},
                requires_python=manifest.requires_python,
            )
            return

        cap_versions = self._capability_versions()
        if not any(cap_versions.get(cap_id) == cap_ver for cap_id, cap_ver in manifest.capabilities.items()):
            cap_statuses = {}
            first_reason = "存在宿主未注册的能力声明"
            has_first = False
            for cap_id, cap_ver in manifest.capabilities.items():
                expected_ver = cap_versions.get(cap_id)
                cap_reason = "声明了宿主未注册的能力类型" if expected_ver is None else "能力接口主版本不兼容"
                if not has_first:
                    first_reason = cap_reason
                    has_first = True
                cap_statuses[cap_id] = CapabilityStatus(
                    capability_id=cap_id,
                    declared_version=cap_ver,
                    state="incompatible",
                    selected=False,
                    reason=cap_reason,
                )
            self._records[key] = PluginRecord(
                plugin_id=manifest.plugin_id,
                name=manifest.name,
                version=manifest.version,
                framework_version=manifest.framework_version,
                state="incompatible",
                reason=f"{pkg.package_name}：{first_reason}",
                dependencies=manifest.dependencies,
                fields=(),
                capabilities=cap_statuses,
                requires_python=manifest.requires_python,
            )
            return

        assert self.store is not None
        loaded = capture_untrusted(
            partial(self.store.load_descriptor_for_package, pkg),
            on_failure=_exception_recorder("plugin.load_failed", plugin_id=key),
        )
        if loaded.failure is not None:
            is_incompat = isinstance(loaded.failure, PluginIncompatibleError)
            reason = format_plugin_failure(loaded.failure)
            cap_statuses = (
                {
                    cap_id: CapabilityStatus(
                        capability_id=cap_id,
                        declared_version=cap_ver,
                        state="incompatible",
                        selected=False,
                        reason=reason,
                    )
                    for cap_id, cap_ver in manifest.capabilities.items()
                }
                if is_incompat
                else {}
            )
            self._records[key] = PluginRecord(
                plugin_id=manifest.plugin_id,
                name=manifest.name,
                version=manifest.version,
                framework_version=manifest.framework_version,
                state="incompatible" if is_incompat else "load_failed",
                reason=f"{pkg.package_name}：{reason}",
                dependencies=manifest.dependencies,
                fields=(),
                capabilities=cap_statuses,
                requires_python=manifest.requires_python,
            )
            return
        descriptor = loaded.value
        assert descriptor is not None
        self._register_descriptor(descriptor)

    def _discover(self, *, plugins: tuple[PluginDescriptor, ...] | None) -> None:
        if plugins is None:
            assert self.store is not None
            try:
                packages = self.store.discover()
            except OSError:
                self.directory_error = "无法扫描已安装的 Python 插件包，请检查虚拟环境权限"
                return
            for pkg in packages:
                self._discover_package(pkg)
        else:
            for descriptor in plugins:
                if not isinstance(descriptor, PluginDescriptor):
                    raise TypeError("注入项须为 PluginDescriptor")
                if not isinstance(descriptor.plugin_class, type) or not issubclass(descriptor.plugin_class, Plugin):
                    raise TypeError("注入项须包含 Plugin 子类")
                manifest = descriptor.manifest
                if manifest.plugin_id in self._records:
                    raise ValueError(f"插件身份重复：{manifest.plugin_id}")
                self._register_descriptor(descriptor)

    def _register_descriptor(self, descriptor: PluginDescriptor, *, state: PluginState = "discovered") -> PluginRecord:
        manifest: PluginManifest = descriptor.manifest
        plugin_cls = descriptor.plugin_class
        identity = manifest.plugin_id
        env_check = capture_untrusted(partial(validate_manifest, manifest))
        if env_check.failure is not None:
            is_incompat = isinstance(env_check.failure, PluginIncompatibleError)
            reason = format_plugin_failure(env_check.failure)
            cap_statuses = {
                cap_id: CapabilityStatus(
                    capability_id=cap_id,
                    declared_version=cap_ver,
                    state="incompatible",
                    selected=False,
                    reason=reason,
                )
                for cap_id, cap_ver in manifest.capabilities.items()
            }
            record = PluginRecord(
                plugin_id=identity,
                name=manifest.name,
                version=manifest.version,
                framework_version=manifest.framework_version,
                state="incompatible" if is_incompat else "load_failed",
                reason=f"{manifest.package_name or identity}：{reason}",
                dependencies=manifest.dependencies,
                fields=(),
                capabilities=cap_statuses if is_incompat else {},
                requires_python=manifest.requires_python,
            )
            self._records[identity] = record
            return record
        fields_outcome = capture_untrusted(lambda: validate_config_fields(plugin_cls.config_fields()))
        if fields_outcome.failure is not None:
            record = PluginRecord(
                plugin_id=identity,
                name=manifest.name,
                version=manifest.version,
                framework_version=manifest.framework_version,
                state="load_failed",
                reason=f"{manifest.package_name or identity}：插件配置字段声明无效",
                dependencies=manifest.dependencies,
                fields=(),
                capabilities={},
                requires_python=manifest.requires_python,
            )
            self._records[identity] = record
            return record
        fields = fields_outcome.value
        assert fields is not None
        cap_statuses = {}
        for cap_id, cap_ver in manifest.capabilities.items():
            spec = self.capabilities.get(cap_id)
            if spec is None:
                cap_statuses[cap_id] = CapabilityStatus(
                    capability_id=cap_id,
                    declared_version=cap_ver,
                    state="incompatible",
                    selected=False,
                    reason="声明了宿主未注册的能力类型",
                )
            elif cap_ver != spec.api_version:
                cap_statuses[cap_id] = CapabilityStatus(
                    capability_id=cap_id,
                    declared_version=cap_ver,
                    state="incompatible",
                    selected=False,
                    reason="能力接口主版本不兼容",
                )
            else:
                cap_statuses[cap_id] = CapabilityStatus(
                    capability_id=cap_id,
                    declared_version=cap_ver,
                    state="unselected" if state == "unselected" else "discovered",
                    selected=False,
                    reason=None,
                )
        self._classes[identity] = plugin_cls
        record = PluginRecord(
            plugin_id=identity,
            name=manifest.name,
            version=manifest.version,
            framework_version=manifest.framework_version,
            state=state,
            reason="已安装，尚未启用；请按需配置并在能力选用中启用" if state == "unselected" else None,
            dependencies=manifest.dependencies,
            fields=fields,
            capabilities=cap_statuses,
            requires_python=manifest.requires_python,
        )
        self._records[identity] = record
        return record

    def _require_store(self) -> PluginPackageStore:
        if self.store is None:
            raise Rejected(Problem("unsupported", "当前运行环境未启用 Python 插件包管理"))
        return self.store

    def _collect_plugin_dependencies(
        self,
        *,
        replace_plugin_id: str | None = None,
        candidate_deps: Sequence[str] | None = None,
    ) -> dict[str, Sequence[str]]:
        deps_map: dict[str, Sequence[str]] = {}
        with self._lock:
            for plugin_id, record in self._records.items():
                if record.state == "not_found":
                    continue
                if replace_plugin_id is not None and plugin_id == replace_plugin_id:
                    continue
                if record.dependencies:
                    deps_map[plugin_id] = record.dependencies
        if replace_plugin_id is not None and candidate_deps is not None:
            deps_map[replace_plugin_id] = tuple(candidate_deps)
        return deps_map

    def _plan_dependencies(self, plugin_id: str, candidate_deps: Sequence[str]) -> DependencyPlan | None:
        if self._dependency_manager is None:
            return None
        deps_map = self._collect_plugin_dependencies(replace_plugin_id=plugin_id, candidate_deps=candidate_deps)
        return self._dependency_manager.plan(deps_map)

    def _materialize_source(
        self,
        source_kind: ManagedInstallSource,
        *,
        staging_root: Path,
        **source: Unpack[_SourceOptions],
    ) -> tuple[Path, str | None, str | None, str | None]:
        if source_kind == "zip":
            filename = source.get("filename")
            content_base64 = source.get("content_base64")
            if not content_base64:
                raise Rejected(Problem("invalid", "ZIP 安装包内容不能为空"))
            raw_zip = decode_zip_base64(content_base64)
            staged = materialize_zip(raw_zip, staging_root)
            safe_name = Path(filename).name if filename else None
            return staged, safe_name, None, None
        if source_kind == "git":
            repo_url = source.get("repo_url")
            ref = source.get("ref")
            if not repo_url or not repo_url.strip():
                raise Rejected(Problem("invalid", "Git 仓库地址不能为空"))
            if not ref or not ref.strip():
                raise Rejected(Problem("invalid", "Git 分支或标签名称不能为空"))
            validated_url = validate_git_repo_url(repo_url)
            validated_ref = validate_git_ref(ref)
            staged, commit = materialize_git(self._git_runner, validated_url, validated_ref, staging_root)
            return staged, sanitize_repo_url(validated_url), validated_ref, commit
        raise Rejected(Problem("invalid", "不支持的插件安装来源"))

    def preview_install_source(
        self,
        source_kind: ManagedInstallSource,
        *,
        upgrade_target: str | None = None,
        **source: Unpack[_SourceOptions],
    ) -> LocalInstallPreview:
        """
        统一预览 ZIP 或 Git 来源的 `pyproject.toml` 清单、兼容性、依赖冲突与重复安装状态；不修改虚拟环境。
        """
        store = self._require_store()
        existing_deps = {pid: tuple(deps) for pid, deps in self._collect_plugin_dependencies().items()}
        with store.staging_area() as staging_root:
            staged, _, _, _ = self._materialize_source(
                source_kind,
                staging_root=staging_root,
                **source,
            )
            preview, _ = store.preview_source(
                staged,
                source_kind=source_kind,
                capability_versions=self._capability_versions(),
                dependency_manager=self._dependency_manager,
                existing_dependencies=existing_deps,
                upgrade_target=upgrade_target,
            )
            return preview

    def install_from_source(
        self,
        source_kind: ManagedInstallSource,
        **source: Unpack[_SourceOptions],
    ) -> PluginOperationOutcome:
        """
        通过标准 Python 包流程从 ZIP 或 Git 首次安装插件；不自动选用能力，已加载依赖需替换时等待重启。
        """
        store = self._require_store()
        with self._mutation_lock, store.staging_area() as staging_root:
            staged, source_location, source_ref, commit = self._materialize_source(
                source_kind,
                staging_root=staging_root,
                **source,
            )
            existing_deps = {pid: tuple(deps) for pid, deps in self._collect_plugin_dependencies().items()}
            preview, dep_plan = store.preview_source(
                staged,
                source_kind=source_kind,
                capability_versions=self._capability_versions(),
                dependency_manager=self._dependency_manager,
                existing_dependencies=existing_deps,
            )
            if preview.already_installed:
                raise Rejected(Problem("reference_conflict", "插件已安装，请通过同 ID 升级流程更新版本"))
            if preview.dependency_conflicts:
                raise Rejected(Problem("reference_conflict", "；".join(preview.dependency_conflicts)))
            if not preview.compatible:
                raise Rejected(Problem("invalid", preview.reason or "插件与当前宿主环境不兼容"))

            manifest = load_plugin_manifest(staged)
            if dep_plan is not None and dep_plan.restart_required:
                pending = store.stage_pending_upgrade(
                    plugin_id=manifest.plugin_id,
                    operation="install",
                    manifest=manifest,
                    staged_directory=staged,
                    source_kind=source_kind,
                    source_location=source_location,
                    source_ref=source_ref,
                    installed_commit=commit,
                    dep_plan=dep_plan,
                )
                joined = "、".join(dep_plan.restart_required)
                return PluginOperationOutcome(
                    status="restart_required",
                    plugin=None,
                    pending_upgrade=pending,
                    installed_dependencies=(),
                    message=f"需要替换已加载的共享依赖（{joined}），已暂存安装包，请点击「重启并完成升级」",
                )

            applied_deps: tuple[str, ...] = ()
            if dep_plan is not None and self._dependency_manager is not None:
                applied_deps = self._dependency_manager.apply_plan(dep_plan)

            try:
                installed_pkg = store.install_new(
                    staged,
                    source_kind=source_kind,
                    source_location=source_location,
                    source_ref=source_ref,
                    installed_commit=commit,
                    capability_versions=self._capability_versions(),
                )
                descriptor = store.load_descriptor_for_package(
                    installed_pkg,
                    capability_versions=self._capability_versions(),
                    fresh_source=True,
                )
                with self._lock:
                    self._discovered_packages[installed_pkg.plugin_id] = installed_pkg
                    record = self._register_descriptor(descriptor, state="unselected")
            except BaseException:
                if applied_deps and dep_plan is not None and self._dependency_manager is not None:
                    self._dependency_manager.rollback_plan(dep_plan)
                raise
            return PluginOperationOutcome(
                status="installed",
                plugin=record,
                pending_upgrade=None,
                installed_dependencies=applied_deps,
                message=f"已安装 {record.name} {record.version}，请按需配置并选用能力",
            )

    def _validate_candidate_config(
        self,
        plugin_id: str,
        plugin_cls: type[Plugin],
        fields: tuple[ConfigField, ...],
        requested_caps: tuple[str, ...],
    ) -> tuple[bool, bool, dict[str, ConfigValue] | None]:
        saved = self.settings.plugin_config(plugin_id)
        if not requested_caps and (not isinstance(saved, Mapping) or not saved):
            return True, False, None
        outcome = capture_untrusted(lambda: normalize_config(plugin_cls, saved))
        if outcome.failure is None and outcome.value is not None:
            return True, False, dict(outcome.value)
        if _is_missing_required_secret(fields, saved):
            if requested_caps and plugin_id in self._generations:
                return False, True, None
            return True, True, None
        return False, False, None

    def _swap_descriptor_and_restart(
        self,
        plugin_id: str,
        new_descriptor: PluginDescriptor,
        *,
        commit: Callable[[int], None],
        switch_already_paused: bool = False,
    ) -> tuple[PluginRecord, _PluginGeneration | None]:
        with self._lock:
            prev_record = self._records.get(plugin_id)
            prev_class = self._classes.get(plugin_id)
            prev_epoch = self._epochs.get(plugin_id, 0)
            prev_generation = self._generations.get(plugin_id)
            next_epoch = prev_epoch + 1
            self._epochs[plugin_id] = next_epoch
            new_record = self._register_descriptor(new_descriptor, state="discovered")

        def restore_prev_metadata() -> None:
            with self._lock:
                if prev_class is not None:
                    self._classes[plugin_id] = prev_class
                if prev_record is not None:
                    self._records[plugin_id] = prev_record
                self._epochs[plugin_id] = prev_epoch

        def commit_switch() -> None:
            try:
                commit(next_epoch)
            except BaseException:
                restore_prev_metadata()
                raise

        requested_caps = self._selected_capabilities_for(plugin_id)
        if not requested_caps:
            commit_switch()
            unselected_caps = {
                cap_id: (
                    replace(status, state="unselected", selected=False, reason=None)
                    if status.state != "incompatible"
                    else status
                )
                for cap_id, status in new_record.capabilities.items()
            }
            with self._lock:
                final_record = replace(
                    new_record,
                    state="unselected",
                    reason="当前未被任何能力选用",
                    capabilities=unselected_caps,
                )
                self._records[plugin_id] = final_record
            return final_record, None

        saved = self.settings.plugin_config(plugin_id)
        config_ok, missing_secret, normalized = self._validate_candidate_config(
            plugin_id,
            new_descriptor.plugin_class,
            new_record.fields,
            requested_caps,
        )
        if not config_ok:
            restore_prev_metadata()
            raise Rejected(Problem("invalid", "现有插件配置与目标版本不兼容，已保留原版本"))

        if missing_secret:
            plan = PluginSwitchPlan(
                replaced_plugins=(plugin_id,),
                removed_capabilities={cap_id: (plugin_id,) for cap_id in requested_caps},
            )
            if not switch_already_paused:
                try:
                    self._run_before_switch(plan)
                except BaseException:
                    restore_prev_metadata()
                    raise
            commit_switch()
            cap_statuses = dict(new_record.capabilities)
            for cap_id in requested_caps:
                existing_cap = cap_statuses.get(cap_id)
                if existing_cap is not None:
                    cap_statuses[cap_id] = replace(
                        existing_cap,
                        state="unavailable",
                        selected=True,
                        reason="缺少必需凭据，已进入待配置",
                    )
            with self._lock:
                self._generations.pop(plugin_id, None)
                self._normalized_configs.pop(plugin_id, None)
                if prev_generation is not None:
                    for cap_id in prev_generation.attached:
                        if self._attached.get(cap_id, {}).get(plugin_id) is prev_generation.attached[cap_id]:
                            self._attached[cap_id].pop(plugin_id, None)
                pending_record = replace(
                    new_record,
                    state="pending_config",
                    reason="缺少必需凭据，已进入待配置；请补全并保存后自动恢复",
                    capabilities=cap_statuses,
                )
                self._records[plugin_id] = pending_record
            self._run_on_switch(plan)
            return pending_record, prev_generation

        plan = PluginSwitchPlan(
            replaced_plugins=(plugin_id,),
            attached_capabilities={cap_id: (plugin_id,) for cap_id in requested_caps},
        )
        paused_here = False
        if not switch_already_paused:
            try:
                self._run_before_switch(plan)
                paused_here = True
            except BaseException:
                restore_prev_metadata()
                raise

        try:
            candidate, cap_statuses = self._build_candidate(
                plugin_id,
                new_record,
                requested_caps,
                saved,
                pre_normalized=normalized,
            )
        except _CandidateBuildFailure as exc:
            if paused_here:
                self._run_on_switch_abort(plan)
            restore_prev_metadata()
            raise Rejected(Problem("read_failed", exc.reason)) from exc
        except BaseException:
            if paused_here:
                self._run_on_switch_abort(plan)
            restore_prev_metadata()
            raise

        final_plan = PluginSwitchPlan(
            replaced_plugins=(plugin_id,),
            attached_capabilities={cap_id: (plugin_id,) for cap_id in candidate.selected_capabilities},
        )
        try:
            commit_switch()
        except BaseException:
            self._discard_candidate(candidate)
            if paused_here:
                self._run_on_switch_abort(plan)
            raise
        promoted_prev = self._promote_generation(candidate, cap_statuses)
        self._run_on_switch(final_plan)
        with self._lock:
            return self._records[plugin_id], promoted_prev

    def upgrade_plugin(
        self,
        plugin_id: str,
        source_kind: ManagedInstallSource,
        **source: Unpack[_SourceOptions],
    ) -> PluginOperationOutcome:
        """
        以同 `plugin_id` 升级已安装插件包；校验配置与选用，失败自动恢复原版本，成功保留单步回退快照。
        """
        store = self._require_store()
        with self._mutation_lock:
            with self._lock:
                current_record = self._records.get(plugin_id)
                current_pkg = self._discovered_packages.get(plugin_id)
            if current_record is None or current_pkg is None:
                raise Rejected(Problem("not_found", "未找到指定插件"))
            if current_pkg.editable:
                raise Rejected(
                    Problem(
                        "unsupported", "可编辑本地源码插件不支持覆盖升级，请更新源码后手动重载，或先卸载再安装托管包"
                    )
                )

            with store.staging_area() as staging_root:
                staged, source_location, source_ref, commit = self._materialize_source(
                    source_kind,
                    staging_root=staging_root,
                    **source,
                )
                staged_probe = capture_untrusted(
                    lambda: load_plugin_descriptor(
                        staged,
                        capability_versions=self._capability_versions(),
                        fresh_source=True,
                    )
                )
                if staged_probe.failure is not None:
                    raise Rejected(Problem("invalid", format_plugin_failure(staged_probe.failure)))
                staged_descriptor = staged_probe.value
                assert staged_descriptor is not None
                manifest = staged_descriptor.manifest
                if manifest.plugin_id != plugin_id:
                    staged_prefix = _module_prefix_for(staged_descriptor.plugin_class)
                    if staged_prefix:
                        cleanup_plugin_modules(staged_prefix)
                    raise Rejected(Problem("reference_conflict", "升级包的 plugin_id 与目标插件不一致"))

                requested_caps = self._selected_capabilities_for(plugin_id)
                missing_caps = [cap_id for cap_id in requested_caps if cap_id not in manifest.capabilities]
                staged_prefix = _module_prefix_for(staged_descriptor.plugin_class)
                if missing_caps:
                    if staged_prefix:
                        cleanup_plugin_modules(staged_prefix)
                    raise Rejected(
                        Problem("invalid", f"新版本移除了当前已选用的能力（{'、'.join(missing_caps)}），已保留原版本")
                    )

                config_ok, _, _ = self._validate_candidate_config(
                    plugin_id,
                    staged_descriptor.plugin_class,
                    validate_config_fields(staged_descriptor.plugin_class.config_fields()),
                    requested_caps,
                )
                if staged_prefix:
                    cleanup_plugin_modules(staged_prefix)
                if not config_ok:
                    raise Rejected(Problem("invalid", "现有插件配置与新版本不兼容，已保留原版本"))

                dep_plan = self._plan_dependencies(plugin_id, manifest.dependencies)
                if dep_plan is not None and dep_plan.conflicts:
                    raise Rejected(
                        Problem("reference_conflict", "；".join(item.message for item in dep_plan.conflicts))
                    )
                if dep_plan is not None and dep_plan.restart_required:
                    pending = store.stage_pending_upgrade(
                        plugin_id=plugin_id,
                        operation="upgrade",
                        manifest=manifest,
                        staged_directory=staged,
                        source_kind=source_kind,
                        source_location=source_location,
                        source_ref=source_ref,
                        installed_commit=commit,
                        dep_plan=dep_plan,
                    )
                    joined = "、".join(dep_plan.restart_required)
                    return PluginOperationOutcome(
                        status="restart_required",
                        plugin=None,
                        pending_upgrade=pending,
                        installed_dependencies=(),
                        message=f"需要替换已加载的共享依赖（{joined}），当前版本继续运行，请点击「重启并完成升级」",
                    )

                plan = PluginSwitchPlan(
                    replaced_plugins=(plugin_id,),
                    attached_capabilities={cap_id: (plugin_id,) for cap_id in requested_caps},
                )
                switch_paused = False
                applied_deps: tuple[str, ...] = ()
                final_descriptor: PluginDescriptor | None = None
                try:
                    if requested_caps:
                        self._run_before_switch(plan)
                        switch_paused = True

                    if dep_plan is not None and self._dependency_manager is not None:
                        applied_deps = self._dependency_manager.apply_plan(dep_plan)

                    with store.upgrade_installed(
                        plugin_id,
                        staged,
                        source_kind=source_kind,
                        source_location=source_location,
                        source_ref=source_ref,
                        installed_commit=commit,
                        capability_versions=self._capability_versions(),
                    ) as upgraded_pkg:
                        final_descriptor = store.load_descriptor_for_package(
                            upgraded_pkg,
                            capability_versions=self._capability_versions(),
                            fresh_source=True,
                        )
                        updated_record, prev_generation = self._swap_descriptor_and_restart(
                            plugin_id,
                            final_descriptor,
                            commit=lambda _epoch: None,
                            switch_already_paused=switch_paused,
                        )
                        with self._lock:
                            self._discovered_packages[plugin_id] = upgraded_pkg
                except BaseException:
                    if final_descriptor is not None:
                        prefix = _module_prefix_for(final_descriptor.plugin_class)
                        if prefix:
                            cleanup_plugin_modules(prefix)
                    if applied_deps and dep_plan is not None and self._dependency_manager is not None:
                        self._dependency_manager.rollback_plan(dep_plan)
                    if switch_paused:
                        self._run_on_switch_abort(plan)
                    raise
            if prev_generation is not None:
                self._retire_generation(prev_generation)
        return PluginOperationOutcome(
            status="upgraded",
            plugin=updated_record,
            pending_upgrade=None,
            installed_dependencies=applied_deps,
            message=f"已升级 {updated_record.name} 至 {updated_record.version}，已保留上一可用版本供回退",
        )

    def rollback_plugin(self, plugin_id: str) -> PluginOperationOutcome:
        """
        手动回退插件包至保留的上一可用版本快照；沿用当前有效凭据，绝不恢复用户已删除的敏感项。
        """
        store = self._require_store()
        with self._mutation_lock:
            final_descriptor: PluginDescriptor | None = None
            with store.rollback_installed(plugin_id) as rolled_pkg:
                try:
                    final_descriptor = store.load_descriptor_for_package(
                        rolled_pkg,
                        capability_versions=self._capability_versions(),
                        fresh_source=True,
                    )
                    updated_record, prev_generation = self._swap_descriptor_and_restart(
                        plugin_id,
                        final_descriptor,
                        commit=lambda _epoch: None,
                    )
                    with self._lock:
                        self._discovered_packages[plugin_id] = rolled_pkg
                except BaseException:
                    if final_descriptor is not None:
                        prefix = _module_prefix_for(final_descriptor.plugin_class)
                        if prefix:
                            cleanup_plugin_modules(prefix)
                    raise
            if prev_generation is not None:
                self._retire_generation(prev_generation)
        return PluginOperationOutcome(
            status="rolled_back",
            plugin=updated_record,
            pending_upgrade=None,
            installed_dependencies=(),
            message=f"已回退 {updated_record.name} 至 {updated_record.version}，已沿用当前凭据状态",
        )

    def uninstall_plugin(self, plugin_id: str, *, delete_config: bool = False) -> tuple[bool, tuple[str, ...], bool]:
        """
        卸载插件包：停用相关能力、从虚拟环境卸载包并按需删除配置，保留工作流引用。
        对可编辑本地源码链接仅移除虚拟环境链接，绝不删除原源码目录。
        """
        store = self._require_store()
        prev_generation: _PluginGeneration | None = None
        with self._mutation_lock:
            with self._lock:
                record = self._records.get(plugin_id)
                has_pkg = plugin_id in self._discovered_packages
            if record is None and not has_pkg and store.discover_one(plugin_id) is None:
                raise Rejected(Problem("not_found", "未找到指定插件"))

            selected_caps = self._selected_capabilities_for(plugin_id)
            plan = PluginSwitchPlan(
                removed_capabilities={cap_id: (plugin_id,) for cap_id in selected_caps},
                revoked_plugins=(plugin_id,) if selected_caps else (),
            )
            if selected_caps:
                self._run_before_switch(plan)

            for cap_id in selected_caps:
                spec = self.capabilities.get(cap_id)
                if spec is None:
                    continue
                if spec.selection == "single":
                    self.settings.set_single_selection(cap_id, None)
                    with self._lock:
                        self._active_selections[cap_id] = None
                else:
                    remaining = self.settings.update_multiple_selection(
                        cap_id,
                        lambda cur, target=plugin_id: tuple(pid for pid in cur if pid != target),
                    )
                    with self._lock:
                        self._active_selections[cap_id] = remaining

            config_deleted = self.settings.delete_plugin_config(plugin_id) if delete_config else False
            self._revoke_retiring_generations(plugin_id)

            with self._lock:
                prev_generation = self._generations.pop(plugin_id, None)
                if prev_generation is not None:
                    for cap_id in prev_generation.attached:
                        if self._attached.get(cap_id, {}).get(plugin_id) is prev_generation.attached[cap_id]:
                            self._attached[cap_id].pop(plugin_id, None)
                self._records.pop(plugin_id, None)
                self._discovered_packages.pop(plugin_id, None)
                self._classes.pop(plugin_id, None)
                self._epochs.pop(plugin_id, None)
                self._active_configs.pop(plugin_id, None)
                self._normalized_configs.pop(plugin_id, None)

            removed, was_managed = store.uninstall_installed(plugin_id)
            if selected_caps:
                self._run_on_switch(plan)
            if prev_generation is not None:
                self._retire_generation(prev_generation, revoke=True)
        return config_deleted, selected_caps, (removed and was_managed)

    def developer_mode(self) -> bool:
        """
        返回工作台级开发者模式开关状态。
        """
        return self.store.developer_mode() if self.store is not None else False

    def set_developer_mode(self, enabled: bool) -> bool:
        """
        开启或关闭工作台级开发者模式开关。
        """
        return self._require_store().set_developer_mode(enabled)

    def preview_developer_source(self, source_directory: Path) -> LocalInstallPreview:
        """
        开发者模式下预览本机插件源码目录的 `pyproject.toml` 清单、兼容性与联合依赖冲突；不修改虚拟环境。
        """
        store = self._require_store()
        if not store.developer_mode():
            raise Rejected(Problem("unsupported", "请先开启开发者模式后再预览或链接本地源码"))
        try:
            resolved = source_directory.expanduser().resolve()
            is_dir = resolved.is_dir()
        except OSError as exc:
            raise Rejected(Problem("invalid", "插件源码目录不存在或无法访问")) from exc
        if not is_dir:
            raise Rejected(Problem("invalid", "插件源码目录不存在或不是有效目录"))
        existing_deps = {pid: tuple(deps) for pid, deps in self._collect_plugin_dependencies().items()}
        preview, _ = store.preview_source(
            resolved,
            source_kind="editable",
            capability_versions=self._capability_versions(),
            dependency_manager=self._dependency_manager,
            existing_dependencies=existing_deps,
        )
        return preview

    def load_developer_source(self, source_directory: Path) -> PluginRecord:
        """
        开发者模式下以标准可编辑方式（`pip install -e`）链接本机源码目录，不复制或修改原目录。
        """
        store = self._require_store()
        if not store.developer_mode():
            raise Rejected(Problem("unsupported", "请先开启开发者模式后再链接本地源码"))
        with self._mutation_lock:
            installed_pkg = store.install_editable(
                source_directory,
                capability_versions=self._capability_versions(),
            )
            descriptor = store.load_descriptor_for_package(
                installed_pkg,
                capability_versions=self._capability_versions(),
                fresh_source=True,
            )
            with self._lock:
                self._discovered_packages[installed_pkg.plugin_id] = installed_pkg
                return self._register_descriptor(descriptor, state="unselected")

    def reload_plugin_sources(self, plugin_id: str) -> PluginRecord:
        """
        开发者模式下重新读取 `pyproject.toml` 并以全新模块命名空间重载源码与资源，即使版本号相同也生效。
        """
        store = self._require_store()
        if not store.developer_mode():
            raise Rejected(Problem("unsupported", "请先开启开发者模式后再执行手动重载"))
        with self._mutation_lock:
            importlib.invalidate_caches()
            pkg = store.discover_one(plugin_id)
            if pkg is None:
                raise Rejected(Problem("not_found", "未找到可重载的已安装插件包"))
            new_descriptor = store.load_descriptor_for_package(
                pkg,
                capability_versions=self._capability_versions(),
                fresh_source=True,
            )
            try:
                updated_record, prev_generation = self._swap_descriptor_and_restart(
                    plugin_id,
                    new_descriptor,
                    commit=lambda _epoch: None,
                )
                with self._lock:
                    self._discovered_packages[plugin_id] = pkg
            except BaseException:
                prefix = _module_prefix_for(new_descriptor.plugin_class)
                if prefix:
                    cleanup_plugin_modules(prefix)
                raise
            if prev_generation is not None:
                self._retire_generation(prev_generation)
        return updated_record

    def check_git_updates(self) -> dict[str, GitUpdateInfo | None]:
        """
        检查全部绑定了上游 Git 仓库地址的已安装插件的新版本标签；仅记录更新提示，不自动升级。
        """
        store = self._require_store()
        results: dict[str, GitUpdateInfo | None] = {}
        packages = store.discover()
        for pkg in packages:
            if not pkg.repository_url:
                continue
            current_version = pkg.manifest.version if pkg.manifest is not None else pkg.distribution.version

            def record_failure(failure: UntrustedFailure, *, plugin_id: str = pkg.plugin_id) -> None:
                if isinstance(failure, Rejected):
                    logger.warning(
                        "plugin.git_update_check_failed",
                        plugin_id=plugin_id,
                        error_code=failure.problem.code,
                    )
                else:
                    logger.exception("plugin.git_update_check_failed", plugin_id=plugin_id)

            outcome = capture_untrusted(
                lambda url=pkg.repository_url, ver=current_version: find_latest_git_update(self._git_runner, url, ver),
                on_failure=record_failure,
            )
            if outcome.failure is not None:
                results[pkg.plugin_id] = None
                continue
            store.record_git_update(pkg.plugin_id, outcome.value)
            results[pkg.plugin_id] = outcome.value
        refreshed = {pkg.plugin_id: pkg for pkg in store.discover()}
        with self._lock:
            self._discovered_packages.update(refreshed)
        return results

    def discovered_package(self, plugin_id: str) -> DiscoveredPackage | None:
        """
        返回指定插件的已安装 Python 包发现信息；内存替身模式返回 None。
        """
        with self._lock:
            return self._discovered_packages.get(plugin_id)

    def has_rollback(self, plugin_id: str) -> bool:
        """
        判断指定插件是否存在可回退的上一可用版本快照。
        """
        return self.store.has_rollback(plugin_id) if self.store is not None else False

    def pending_upgrades(self) -> tuple[PendingPluginUpgrade, ...]:
        """
        返回待重启应用的共享依赖更新队列。
        """
        return self.store.pending_upgrades() if self.store is not None else ()

    def upgrade_notices(self) -> tuple[UpgradeNotice, ...]:
        """
        返回重启后升级或回退核验产生的脱敏通知。
        """
        return self.store.upgrade_notices() if self.store is not None else ()

    def clear_upgrade_notices(self) -> None:
        """
        清空重启依赖更新或自动回退产生的通知。
        """
        self._require_store().clear_upgrade_notices()

    def reload_epoch(self, plugin_id: str) -> int:
        """
        返回指定插件当前的手动重载计数。
        """
        with self._lock:
            return self._epochs.get(plugin_id, 0)

    def request_restart(self) -> int:
        """
        在存在待重启依赖替换项时触发宿主重启回调，返回待应用升级数。
        """
        pending = self.pending_upgrades()
        if not pending:
            raise Rejected(Problem("invalid", "当前没有待重启完成的插件升级"))
        with self._lock:
            handler = self._on_restart_requested
        if handler is None:
            raise Rejected(Problem("unsupported", "当前运行模式不支持自动发起重启，请手动重启工作台"))
        handler()
        return len(pending)

    def start(self) -> None:
        """
        根据当前保存的能力选择与插件配置启动被选中的插件，并接入对应受管能力包装。

        重复调用为幂等操作。
        """
        with self._mutation_lock:
            if self._started:
                return
            self._started = True

            selected_by_plugin: dict[str, list[str]] = {}
            for spec in self.capabilities.all():
                if spec.selection == "single":
                    chosen = self.settings.single_selection(spec.capability_id)
                    self._active_selections[spec.capability_id] = chosen
                    ids: tuple[str, ...] = (chosen,) if chosen is not None else ()
                else:
                    ids = self.settings.multiple_selection(spec.capability_id)
                    self._active_selections[spec.capability_id] = ids
                for plugin_id in ids:
                    selected_by_plugin.setdefault(plugin_id, []).append(spec.capability_id)

            for plugin_id, cap_ids in selected_by_plugin.items():
                self._active_configs[plugin_id] = self.settings.plugin_config(plugin_id)
                if plugin_id not in self._records:
                    self._records[plugin_id] = PluginRecord(
                        plugin_id=plugin_id,
                        name=plugin_id,
                        version=None,
                        framework_version=None,
                        state="not_found",
                        reason=f"未找到已选用的插件 {plugin_id}，请确认工作台已安装该插件",
                        dependencies=(),
                        fields=(),
                        capabilities={
                            cap_id: CapabilityStatus(
                                capability_id=cap_id,
                                declared_version=None,
                                state="unavailable",
                                selected=True,
                                reason=f"未找到已选用的插件 {plugin_id}",
                            )
                            for cap_id in cap_ids
                        },
                    )

            for plugin_id in tuple(self._records):
                record = self._records[plugin_id]
                requested = selected_by_plugin.get(plugin_id, [])
                if record.state in ("load_failed", "incompatible"):
                    if requested:
                        updated_caps = dict(record.capabilities)
                        for cap_id in requested:
                            existing = updated_caps.get(cap_id)
                            if existing is not None:
                                updated_caps[cap_id] = replace(existing, selected=True)
                            else:
                                updated_caps[cap_id] = CapabilityStatus(
                                    capability_id=cap_id,
                                    declared_version=None,
                                    state="incompatible" if record.state == "incompatible" else "unavailable",
                                    selected=True,
                                    reason=record.reason,
                                )
                        self._records[plugin_id] = replace(record, capabilities=updated_caps)
                    continue
                if record.state != "discovered":
                    continue

                if not requested:
                    unselected_caps = {
                        cap_id: (
                            replace(status, state="unselected", selected=False)
                            if status.state == "discovered"
                            else status
                        )
                        for cap_id, status in record.capabilities.items()
                    }
                    self._records[plugin_id] = replace(
                        record,
                        state="unselected",
                        reason="当前未被任何能力选用",
                        capabilities=unselected_caps,
                    )
                    continue

                with logger.bind(plugin_id=plugin_id):
                    self._activate_plugin_on_start(plugin_id, record, tuple(requested))
                    logger.info("plugin.activated", status=self._records[plugin_id].state)

    def _build_candidate(
        self,
        plugin_id: str,
        record: PluginRecord,
        requested: tuple[str, ...],
        raw_config: Any,
        *,
        pre_normalized: dict[str, ConfigValue] | None = None,
    ) -> tuple[_PluginGeneration, dict[str, CapabilityStatus]]:
        cap_statuses = dict(record.capabilities)
        eligible: list[str] = []
        for cap_id in requested:
            existing = cap_statuses.get(cap_id)
            if existing is None:
                cap_statuses[cap_id] = CapabilityStatus(
                    capability_id=cap_id,
                    declared_version=None,
                    state="incompatible",
                    selected=True,
                    reason="插件未声明该能力",
                )
            elif existing.state == "incompatible":
                cap_statuses[cap_id] = replace(existing, selected=True)
            else:
                eligible.append(cap_id)

        for cap_id, status in tuple(cap_statuses.items()):
            if cap_id not in requested and status.state in ("discovered", "available", "unavailable"):
                cap_statuses[cap_id] = replace(status, state="unselected", selected=False, reason=None)

        if not eligible:
            raise _CandidateBuildFailure("incompatible", "所选能力与当前宿主不兼容或未声明", cap_statuses)

        plugin_cls = self._classes[plugin_id]
        if pre_normalized is not None:
            normalized = dict(pre_normalized)
        else:
            normalized_outcome = capture_untrusted(
                lambda: normalize_config(plugin_cls, raw_config),
                on_failure=_exception_recorder("plugin.config_failed", plugin_id=plugin_id),
            )
            if normalized_outcome.failure is not None:
                missing_secret = _is_missing_required_secret(record.fields, raw_config)
                cap_reason = "缺少必需凭据，已进入待配置" if missing_secret else "插件配置无效或不完整"
                fail_state: PluginState = "pending_config" if missing_secret else "invalid_config"
                fail_reason = (
                    "缺少必需凭据，已进入待配置；请补全并保存后自动恢复"
                    if missing_secret
                    else "插件配置无效或不完整，请修正并保存后自动恢复"
                )
                for cap_id in eligible:
                    cap_statuses[cap_id] = replace(
                        cap_statuses[cap_id],
                        state="unavailable",
                        selected=True,
                        reason=cap_reason,
                    )
                raise _CandidateBuildFailure(fail_state, fail_reason, cap_statuses)
            assert normalized_outcome.value is not None
            normalized = dict(normalized_outcome.value)

        constructed = capture_untrusted(
            lambda: plugin_cls(dict(normalized), PluginContext(clock=self.clock)),
            on_failure=_exception_recorder("plugin.construct_failed", plugin_id=plugin_id),
        )
        if constructed.failure is not None:
            for cap_id in eligible:
                cap_statuses[cap_id] = replace(
                    cap_statuses[cap_id],
                    state="unavailable",
                    selected=True,
                    reason="插件构造或启动失败",
                )
            raise _CandidateBuildFailure("start_failed", "插件启动失败，请检查依赖和配置后重试", cap_statuses)
        instance = constructed.value
        assert instance is not None

        started = capture_untrusted(
            instance.start,
            on_failure=_exception_recorder("plugin.start_failed", plugin_id=plugin_id),
        )
        if started.failure is not None:
            closed_ok = self._close_instance_object(plugin_id, instance)
            cap_reason = "插件启动失败" if closed_ok else "插件启动失败且清理关闭失败"
            for cap_id in eligible:
                cap_statuses[cap_id] = replace(
                    cap_statuses[cap_id],
                    state="unavailable",
                    selected=True,
                    reason=cap_reason,
                )
            raise _CandidateBuildFailure(
                "start_failed" if closed_ok else "close_failed",
                (
                    "插件启动失败，请检查依赖和配置后重试"
                    if closed_ok
                    else "插件启动失败且清理关闭失败，部分外部资源可能尚未释放"
                ),
                cap_statuses,
            )

        created: dict[str, ManagedCapability[Any]] = {}
        fatal = False
        for cap_id in eligible:
            spec = self.capabilities.get(cap_id)
            assert spec is not None
            capability_outcome = capture_untrusted(
                partial(instance.capability, cap_id),
                on_failure=_exception_recorder("plugin.capability_failed", plugin_id=plugin_id, operation=cap_id),
            )
            if capability_outcome.failure is not None:
                fatal = True
                break
            cap_obj = capability_outcome.value
            signature_ok = False
            if cap_obj is not None and isinstance(cap_obj, spec.interface):
                if cap_id in (SOURCES_CAPABILITY_ID, MARKET_CAPABILITY_ID) and issubclass(
                    type(cap_obj), spec.interface
                ):
                    try:
                        validate_capability_signature(type(cap_obj), spec.interface)
                        signature_ok = True
                    except PluginIncompatibleError, PluginLoadError:
                        signature_ok = False
                else:
                    signature_ok = True
            if not signature_ok:
                cap_statuses[cap_id] = replace(
                    cap_statuses[cap_id],
                    state="incompatible",
                    selected=True,
                    reason="插件声明了该能力，但未提供兼容的能力对象",
                )
                continue
            wrapped_outcome = capture_untrusted(
                partial(spec.wrap, plugin_id, cap_obj, self.clock),
                on_failure=_exception_recorder("plugin.wrap_failed", plugin_id=plugin_id, operation=cap_id),
            )
            if wrapped_outcome.failure is not None:
                fatal = True
                break
            wrapped = wrapped_outcome.value
            assert wrapped is not None
            created[cap_id] = wrapped
            cap_statuses[cap_id] = replace(
                cap_statuses[cap_id],
                state="available",
                selected=True,
                reason=None,
            )

        if fatal:
            for wrapper in created.values():
                self._drain_wrapper(wrapper)
            closed_ok = self._close_instance_object(plugin_id, instance)
            cap_reason = "插件获取能力对象失败" if closed_ok else "插件获取能力对象失败且清理关闭失败"
            for cap_id in eligible:
                cap_statuses[cap_id] = replace(
                    cap_statuses[cap_id],
                    state="unavailable",
                    selected=True,
                    reason=cap_reason,
                )
            raise _CandidateBuildFailure(
                "start_failed" if closed_ok else "close_failed",
                (
                    "插件启动或获取能力对象失败，请检查依赖和配置后重试"
                    if closed_ok
                    else "插件启动或获取能力对象失败且清理关闭失败，部分外部资源可能尚未释放"
                ),
                cap_statuses,
            )

        if not created:
            closed_ok = self._close_instance_object(plugin_id, instance)
            raise _CandidateBuildFailure(
                "incompatible" if closed_ok else "close_failed",
                (
                    "插件未提供所选能力的兼容对象"
                    if closed_ok
                    else "插件未提供所选能力的兼容对象且清理关闭失败，部分外部资源可能尚未释放"
                ),
                cap_statuses,
            )

        with self._lock:
            generation_id = self._next_generation_id
            self._next_generation_id += 1
            epoch = self._epochs.get(plugin_id, 0)
        digest = _config_digest(record.version, epoch, record.fields, normalized)
        generation = _PluginGeneration(
            generation_id=generation_id,
            plugin_id=plugin_id,
            version=record.version or "",
            epoch=epoch,
            config_digest=digest,
            raw_config=copy.deepcopy(raw_config),
            normalized_config=dict(normalized),
            instance=instance,
            module_prefix=_module_prefix_for(plugin_cls),
            attached=created,
            selected_capabilities=tuple(created.keys()),
            manager=self,
        )
        return generation, cap_statuses

    def _activate_plugin_on_start(self, plugin_id: str, record: PluginRecord, requested: tuple[str, ...]) -> None:
        saved = self.settings.plugin_config(plugin_id)
        self._active_configs[plugin_id] = copy.deepcopy(saved)
        try:
            generation, cap_statuses = self._build_candidate(plugin_id, record, requested, saved)
        except _CandidateBuildFailure as exc:
            self._records[plugin_id] = replace(
                record,
                state=exc.state,
                reason=exc.reason,
                capabilities=exc.capability_statuses,
            )
            return
        self._promote_generation(generation, cap_statuses)

    def _promote_generation(
        self,
        generation: _PluginGeneration,
        cap_statuses: dict[str, CapabilityStatus],
    ) -> _PluginGeneration | None:
        with self._lock:
            plugin_id = generation.plugin_id
            previous = self._generations.get(plugin_id)
            if previous is not None:
                for cap_id in previous.attached:
                    if self._attached.get(cap_id, {}).get(plugin_id) is previous.attached[cap_id]:
                        self._attached[cap_id].pop(plugin_id, None)
            self._generations[plugin_id] = generation
            self._active_configs[plugin_id] = copy.deepcopy(generation.raw_config)
            self._normalized_configs[plugin_id] = dict(generation.normalized_config)
            for cap_id, wrapper in generation.attached.items():
                self._attached[cap_id][plugin_id] = wrapper
            record = self._records[plugin_id]
            self._records[plugin_id] = replace(
                record,
                state="available",
                reason=None,
                capabilities=cap_statuses,
            )
            return previous

    def _discard_candidate(self, generation: _PluginGeneration) -> None:
        for wrapper in generation.attached.values():
            self._drain_wrapper(wrapper)
        self._close_generation_instance(generation)

    def _drain_wrapper(self, wrapper: ManagedCapability[Any]) -> None:
        token = id(wrapper)
        with self._lock:
            if token in self._drained_wrappers:
                return
            self._drained_wrappers.add(token)
        with UntrustedBoundary(on_failure=_exception_recorder("plugin.drain_failed"), catch_system_exit=False):
            wrapper.drain()

    def _revoke_wrapper(self, wrapper: ManagedCapability[Any]) -> None:
        if wrapper.revoke is not None:
            with UntrustedBoundary(on_failure=_exception_recorder("plugin.revoke_failed"), catch_system_exit=False):
                wrapper.revoke()
            return
        self._drain_wrapper(wrapper)

    def _close_instance_object(self, plugin_id: str, instance: Plugin) -> bool:
        closed = capture_untrusted(
            instance.close,
            on_failure=_exception_recorder("plugin.close_failed", plugin_id=plugin_id),
        )
        if closed.failure is not None:
            with self._lock:
                self._held_close_failed[id(instance)] = (plugin_id, instance)
            return False
        return True

    def _close_generation_instance(self, generation: _PluginGeneration) -> bool:
        with generation.lock:
            if generation.closed:
                return True
            generation.closed = True
        ok = self._close_instance_object(generation.plugin_id, generation.instance)
        self._cleanup_unused_prefix(generation.module_prefix)
        return ok

    def _generation_has_in_flight(self, generation: _PluginGeneration) -> bool:
        with generation.lock:
            resource_checks = tuple(generation.resource_in_flight)
            wrappers = tuple(generation.attached.values())
        for check in resource_checks:
            outcome = capture_untrusted(check, catch_system_exit=False)
            if outcome.failure is None and outcome.value:
                return True
        for wrapper in wrappers:
            if wrapper.has_in_flight is not None:
                outcome = capture_untrusted(wrapper.has_in_flight, catch_system_exit=False)
                if outcome.failure is None and outcome.value:
                    return True
        return False

    def _revoke_retiring_generations(self, plugin_id: str) -> None:
        with self._lock:
            retiring = tuple(gen for gen in self._retiring_generations.values() if gen.plugin_id == plugin_id)
        for generation in retiring:
            self._revoke_generation(generation)

    def _revoke_generation(self, generation: _PluginGeneration) -> None:
        with generation.lock:
            if generation.revoked:
                return
            generation.revoked = True
            revokes = tuple(generation.resource_revokes)
            wrappers = tuple(generation.attached.values())
        for revoke_fn in revokes:
            with UntrustedBoundary(on_failure=_exception_recorder("plugin.revoke_failed"), catch_system_exit=False):
                revoke_fn()
        for wrapper in wrappers:
            self._revoke_wrapper(wrapper)

    def _acquire_generation(self, generation: _PluginGeneration) -> None:
        with generation.lock:
            generation.refs += 1

    def _release_generation(self, generation: _PluginGeneration) -> None:
        should_finalize = False
        with generation.lock:
            if generation.refs > 0:
                generation.refs -= 1
            if generation.retired and generation.refs == 0 and not generation.closed:
                should_finalize = True
        if should_finalize:
            self._schedule_finalize(generation)

    def _retire_generation(self, generation: _PluginGeneration, *, revoke: bool = False) -> None:
        if revoke:
            self._revoke_generation(generation)
        should_finalize = False
        with self._lock:
            self._retiring_generations[generation.generation_id] = generation
        with generation.lock:
            if not generation.retired:
                generation.retired = True
                if generation.refs > 0:
                    generation.refs -= 1
            if generation.refs == 0 and not generation.closed:
                should_finalize = True
        if should_finalize:
            self._schedule_finalize(generation)

    def _schedule_finalize(self, generation: _PluginGeneration) -> None:
        with self._lock:
            closing = self._closing
        if not closing and self._generation_has_in_flight(generation):
            thread = Thread(
                target=logger.wrap(self._finalize_generation),
                args=(generation,),
                name=f"plugin-retire-{generation.plugin_id[:16]}-{generation.generation_id}",
                daemon=True,
            )
            with self._lock:
                self._retiring_threads = [t for t in self._retiring_threads if t.is_alive()]
                self._retiring_threads.append(thread)
            thread.start()
            return
        self._finalize_generation(generation)

    def _finalize_generation(self, generation: _PluginGeneration) -> None:
        with generation.lock:
            if generation.closed:
                return
            if generation.drained:
                resource_drains: tuple[Callable[[], None], ...] = ()
                wrappers: tuple[ManagedCapability[Any], ...] = ()
            else:
                generation.drained = True
                resource_drains = tuple(generation.resource_drains)
                wrappers = tuple(generation.attached.values())
        for drain_fn in resource_drains:
            with UntrustedBoundary(on_failure=_exception_recorder("plugin.drain_failed"), catch_system_exit=False):
                drain_fn()
        for wrapper in wrappers:
            self._drain_wrapper(wrapper)
        ok = self._close_generation_instance(generation)
        with self._lock:
            self._retiring_generations.pop(generation.generation_id, None)
            if not ok and self._generations.get(generation.plugin_id) is None and self._closing:
                record = self._records.get(generation.plugin_id)
                if record is not None:
                    closed_caps = {
                        cap_id: (
                            replace(status, state="unavailable", reason="插件关闭失败")
                            if status.state == "available"
                            else status
                        )
                        for cap_id, status in record.capabilities.items()
                    }
                    self._records[generation.plugin_id] = replace(
                        record,
                        state="close_failed",
                        reason="插件关闭失败，部分外部资源可能尚未释放",
                        capabilities=closed_caps,
                    )

    def _cleanup_unused_prefix(self, prefix: str | None) -> None:
        if not prefix:
            return
        with self._lock:
            for cls in self._classes.values():
                if _module_prefix_for(cls) == prefix:
                    return
            for gen in self._generations.values():
                if gen.module_prefix == prefix and not gen.closed:
                    return
            for gen in self._retiring_generations.values():
                if gen.module_prefix == prefix and not gen.closed:
                    return
        cleanup_plugin_modules(prefix)

    def _selected_capabilities_for(self, plugin_id: str) -> tuple[str, ...]:
        selected: list[str] = []
        for spec in self.capabilities.all():
            if spec.selection == "single":
                if self.settings.single_selection(spec.capability_id) == plugin_id:
                    selected.append(spec.capability_id)
            elif plugin_id in self.settings.multiple_selection(spec.capability_id):
                selected.append(spec.capability_id)
        return tuple(selected)

    def _run_before_switch(self, plan: PluginSwitchPlan) -> None:
        with self._lock:
            hook = self._before_switch
        if hook is not None:
            hook(plan)

    def _run_on_switch(self, plan: PluginSwitchPlan) -> None:
        with self._lock:
            hook = self._on_switch
        if hook is not None:
            hook(plan)

    def _run_on_switch_abort(self, plan: PluginSwitchPlan) -> None:
        with self._lock:
            hook = self._on_switch_abort
        if hook is not None:
            with UntrustedBoundary(
                on_failure=_exception_recorder("plugin.switch_abort_failed"), catch_system_exit=False
            ):
                hook(plan)

    def active_generation(self, plugin_id: str) -> PluginGenerationHandle | None:
        """
        返回指定插件当前激活代次的租约句柄；插件未运行或已撤销时返回 None。
        """
        with self._lock:
            generation = self._generations.get(plugin_id)
            if generation is None or generation.revoked:
                return None
            return PluginGenerationHandle(generation)

    def drain(self) -> None:
        """
        排空全部已接入与待退役的受管能力包装，不关闭插件实例；可重复调用。
        """
        with self._lock:
            active_gens = tuple(self._generations.values())
            retiring_gens = tuple(self._retiring_generations.values())
        for gen in (*active_gens, *retiring_gens):
            with gen.lock:
                resource_drains = tuple(gen.resource_drains)
                wrappers = tuple(gen.attached.values())
            for drain_fn in resource_drains:
                with UntrustedBoundary(on_failure=_exception_recorder("plugin.drain_failed"), catch_system_exit=False):
                    drain_fn()
            for wrapper in wrappers:
                self._drain_wrapper(wrapper)

    def close(self) -> None:
        """
        排空并关闭全部激活与退役中的插件实例；关闭失败的实例继续由管理器持有。
        """
        with self._lock:
            self._closing = True
            active_gens = tuple(self._generations.values())
            self._generations.clear()
            for cap_map in self._attached.values():
                cap_map.clear()
        self.drain()
        for gen in active_gens:
            self._retire_generation(gen)
        while True:
            with self._lock:
                threads = [t for t in self._retiring_threads if t.is_alive()]
                remaining = tuple(self._retiring_generations.values())
            if not threads and not remaining:
                break
            for thread in threads:
                thread.join()
            for gen in remaining:
                self._finalize_generation(gen)

    def records(self) -> tuple[PluginRecord, ...]:
        """
        返回全部插件（含加载失败与未发现）的有序状态快照。
        """
        with self._lock:
            return tuple(self._records[plugin_id] for plugin_id in sorted(self._records))

    def record(self, plugin_id: str) -> PluginRecord | None:
        """
        返回指定插件的状态快照；不存在时返回 None。
        """
        with self._lock:
            return self._records.get(plugin_id)

    def held_close_failed_ids(self) -> tuple[str, ...]:
        """
        返回因 `close()` 失败仍由管理器继续持有的插件标识。
        """
        with self._lock:
            return tuple(sorted({plugin_id for plugin_id, _ in self._held_close_failed.values()}))

    def active_selection(self, capability_id: str) -> str | None | tuple[str, ...]:
        """
        返回指定能力当前生效的插件选择快照。
        """
        spec = self.capabilities.get(capability_id)
        if spec is None:
            return None
        default: str | None | tuple[str, ...] = None if spec.selection == "single" else ()
        with self._lock:
            return self._active_selections.get(capability_id, default)

    def configured_selection(self, capability_id: str) -> str | None | tuple[str, ...]:
        """
        返回当前已持久化的能力选择。
        """
        spec = self.capabilities.get(capability_id)
        if spec is None:
            return None
        if spec.selection == "single":
            return self.settings.single_selection(capability_id)
        return self.settings.multiple_selection(capability_id)

    def is_configurable(self, plugin_id: str) -> bool:
        """
        判断指定插件是否已通过框架兼容性检查，允许查看和保存配置。
        """
        with self._lock:
            return plugin_id in self._classes

    def is_selectable(self, plugin_id: str, capability_id: str) -> bool:
        """
        判断指定插件是否已加载且提供与宿主兼容的对应能力。
        """
        with self._lock:
            if plugin_id not in self._classes:
                return False
            record = self._records.get(plugin_id)
            if record is None:
                return False
            cap = record.capabilities.get(capability_id)
            return cap is not None and cap.state != "incompatible"

    def single_capability_entry(self, capability_id: str) -> tuple[str, Any] | None:
        """
        返回单选能力当前激活的 `(plugin_id, 受管包装值)`；未激活时返回 None。
        """
        with self._lock:
            entries = self._attached.get(capability_id)
            if not entries:
                return None
            plugin_id, wrapper = next(iter(entries.items()))
            return plugin_id, wrapper.value

    def single_capability(self, capability_id: str) -> Any | None:
        """
        返回单选能力当前激活的受管包装值；未激活时返回 None。
        """
        entry = self.single_capability_entry(capability_id)
        return entry[1] if entry is not None else None

    def multiple_capabilities(self, capability_id: str) -> dict[str, Any]:
        """
        返回多选能力当前激活的 `{plugin_id: 受管包装值}` 映射，保留选择顺序。
        """
        with self._lock:
            entries = self._attached.get(capability_id, {})
            active = self._active_selections.get(capability_id)
            if isinstance(active, tuple):
                ordered: dict[str, Any] = {}
                for plugin_id in active:
                    wrapper = entries.get(plugin_id)
                    if wrapper is not None:
                        ordered[plugin_id] = wrapper.value
                for plugin_id, wrapper in entries.items():
                    if plugin_id not in ordered:
                        ordered[plugin_id] = wrapper.value
                return ordered
            return {plugin_id: wrapper.value for plugin_id, wrapper in entries.items()}

    def config_digest(self, plugin_id: str) -> str | None:
        """
        返回已启动插件当前代次的配置摘要；包含插件版本与重载代次，敏感字段仅参与单向摘要。
        """
        with self._lock:
            generation = self._generations.get(plugin_id)
            if generation is not None and not generation.revoked:
                return generation.config_digest
            record = self._records.get(plugin_id)
            normalized = self._normalized_configs.get(plugin_id)
            if record is None or normalized is None:
                return None
            epoch = self._epochs.get(plugin_id, 0)
        return _config_digest(record.version, epoch, record.fields, normalized)

    def plugin_config_view(self, plugin_id: str) -> tuple[dict[str, ConfigValue], dict[str, bool]]:
        """
        返回已保存的公开字段值。敏感字段只返回是否已设置。

        :param plugin_id: 插件标识。
        :return: `(非敏感字段值字典, 敏感字段键到是否已设置的字典)`。
        """
        record = self.record(plugin_id)
        saved = self.settings.plugin_config(plugin_id)
        if record is None:
            return {}, {}
        saved_map = saved if isinstance(saved, Mapping) else {}
        public_values: dict[str, ConfigValue] = {}
        secret_configured: dict[str, bool] = {}
        for item in record.fields:
            if item.kind == "secret":
                raw_secret = saved_map.get(item.key)
                secret_configured[item.key] = type(raw_secret) is str and bool(raw_secret)
            elif item.key in saved_map and _is_valid_public_field_value(item, saved_map[item.key]):
                public_values[item.key] = saved_map[item.key]
            elif item.default is not None:
                public_values[item.key] = item.default
        return public_values, secret_configured

    def _merge_config(self, record: PluginRecord, existing: Any, values: Mapping[str, Any]) -> dict[str, Any]:
        existing_map = existing if isinstance(existing, Mapping) else {}
        merged: dict[str, Any] = dict(values)
        for item in record.fields:
            if item.kind != "secret":
                continue
            incoming = merged.get(item.key)
            if item.key not in merged or incoming == "":
                previous = existing_map.get(item.key)
                if type(previous) is str and previous:
                    merged[item.key] = previous
                elif item.key in merged and incoming == "":
                    merged.pop(item.key, None)
        return merged

    def save_plugin_config(self, plugin_id: str, values: Mapping[str, Any]) -> dict[str, ConfigValue]:
        """
        校验并保存插件配置；已选插件立即以整个插件为单位原子切换，失败时恢复原配置和运行实例。

        未提交或留空的 `secret` 字段保留原已保存值；未选用插件仅保存配置，不启动实例。

        :param plugin_id: 目标插件标识。
        :param values: 提交的配置键值映射。
        :return: 归一化并已持久化的配置字典。
        :raises Rejected: 插件不可用、配置校验未通过、切换被前置检查阻止或启动失败时抛出脱敏错误。
        """
        with self._mutation_lock:
            with self._lock:
                plugin_cls = self._classes.get(plugin_id)
                record = self._records.get(plugin_id)
            if record is None or record.state == "not_found":
                raise Rejected(Problem("not_found", "未找到指定插件"))
            if plugin_cls is None:
                raise Rejected(Problem("invalid", "插件加载失败或框架版本不兼容，无法保存配置"))

            existing = self.settings.plugin_config(plugin_id)
            merged = self._merge_config(record, existing, values)
            try:
                normalized = normalize_config(plugin_cls, merged)
            except (Exception, SystemExit) as exc:
                raise Rejected(Problem("invalid", "插件配置无效，请按插件字段说明填写")) from exc

            requested_caps = self._selected_capabilities_for(plugin_id)
            if not requested_caps:
                return self.settings.save_plugin_config(plugin_id, normalized)

            with self._lock:
                current_gen = self._generations.get(plugin_id)
                epoch = self._epochs.get(plugin_id, 0)
            target_digest = _config_digest(record.version, epoch, record.fields, normalized)
            if (
                current_gen is not None
                and not current_gen.revoked
                and record.state == "available"
                and current_gen.config_digest == target_digest
                and set(current_gen.selected_capabilities) == set(requested_caps)
            ):
                return dict(current_gen.normalized_config)

            plan = PluginSwitchPlan(
                replaced_plugins=(plugin_id,),
                attached_capabilities={cap_id: (plugin_id,) for cap_id in requested_caps},
            )
            self._run_before_switch(plan)

            try:
                candidate, cap_statuses = self._build_candidate(
                    plugin_id,
                    record,
                    requested_caps,
                    normalized,
                    pre_normalized=normalized,
                )
            except _CandidateBuildFailure as exc:
                self._run_on_switch_abort(plan)
                raise Rejected(Problem("read_failed", exc.reason)) from exc
            except BaseException:
                self._run_on_switch_abort(plan)
                raise

            final_plan = PluginSwitchPlan(
                replaced_plugins=(plugin_id,),
                attached_capabilities={cap_id: (plugin_id,) for cap_id in candidate.selected_capabilities},
            )
            try:
                persisted = self.settings.save_plugin_config(plugin_id, normalized)
            except BaseException as exc:
                self._run_on_switch_abort(plan)
                self._discard_candidate(candidate)
                if isinstance(exc, Rejected):
                    raise
                raise Rejected(Problem("read_failed", "保存插件配置失败，已保留原配置与运行实例")) from exc

            previous = self._promote_generation(candidate, cap_statuses)
            self._run_on_switch(final_plan)
            if previous is not None:
                self._retire_generation(previous)
        return persisted

    def clear_plugin_secret(self, plugin_id: str, field_key: str) -> None:
        """
        显式清空指定插件的一个敏感字段；立即撤销已启动实例对旧值的使用且不随重启失败回滚。

        缺少必需凭据的已选插件保留选用状态并进入 `pending_config`，补全保存后自动恢复。

        :param plugin_id: 目标插件标识。
        :param field_key: 声明为 `secret` 类型的字段键名。
        :raises Rejected: 插件或字段不存在，或字段不是 `secret` 类型时抛出。
        """
        retired: _PluginGeneration | None = None
        with self._mutation_lock:
            with self._lock:
                record = self._records.get(plugin_id)
                plugin_cls = self._classes.get(plugin_id)
            if record is None or record.state == "not_found":
                raise Rejected(Problem("not_found", "未找到指定插件"))
            if plugin_cls is None:
                raise Rejected(Problem("invalid", "插件加载失败或框架版本不兼容"))
            target_field = next((item for item in record.fields if item.key == field_key), None)
            if target_field is None or target_field.kind != "secret":
                raise Rejected(Problem("invalid", "指定字段不是可清空的敏感项"))

            self.settings.remove_plugin_config_key(plugin_id, field_key)
            self._revoke_retiring_generations(plugin_id)
            requested_caps = self._selected_capabilities_for(plugin_id)
            if not requested_caps:
                return

            with self._lock:
                previous = self._generations.pop(plugin_id, None)
                self._normalized_configs.pop(plugin_id, None)
                if previous is not None:
                    for cap_id in previous.attached:
                        if self._attached.get(cap_id, {}).get(plugin_id) is previous.attached[cap_id]:
                            self._attached[cap_id].pop(plugin_id, None)
            if previous is not None:
                self._revoke_generation(previous)
                retired = previous

            saved = self.settings.plugin_config(plugin_id)
            removed_map = {cap_id: (plugin_id,) for cap_id in requested_caps}
            revoke_plan = PluginSwitchPlan(
                revoked_plugins=(plugin_id,),
                removed_capabilities=removed_map,
            )

            normalized_outcome = capture_untrusted(
                lambda: normalize_config(plugin_cls, saved),
                on_failure=_exception_recorder("plugin.config_failed", plugin_id=plugin_id),
            )
            if normalized_outcome.failure is not None:
                missing_secret = _is_missing_required_secret(record.fields, saved)
                new_state: PluginState = "pending_config" if missing_secret else "invalid_config"
                cap_reason = "缺少必需凭据，已进入待配置" if missing_secret else "插件配置无效或不完整"
                new_reason = (
                    "缺少必需凭据，已进入待配置；请补全并保存后自动恢复"
                    if missing_secret
                    else "插件配置无效或不完整，请修正并保存后自动恢复"
                )
                with self._lock:
                    cur = self._records[plugin_id]
                    cap_statuses = dict(cur.capabilities)
                    for cap_id in requested_caps:
                        existing_cap = cap_statuses.get(cap_id)
                        if existing_cap is not None:
                            cap_statuses[cap_id] = replace(
                                existing_cap, state="unavailable", selected=True, reason=cap_reason
                            )
                    self._active_configs[plugin_id] = copy.deepcopy(saved)
                    self._records[plugin_id] = replace(
                        cur,
                        state=new_state,
                        reason=new_reason,
                        capabilities=cap_statuses,
                    )
                self._run_on_switch(revoke_plan)
            else:
                assert normalized_outcome.value is not None
                normalized = dict(normalized_outcome.value)
                try:
                    self._run_before_switch(revoke_plan)
                except Rejected as exc:
                    with self._lock:
                        self._active_configs[plugin_id] = copy.deepcopy(saved)
                        self._records[plugin_id] = replace(
                            record,
                            state="start_failed",
                            reason="敏感项已清空，" + exc.problem.message,
                            capabilities={
                                key: replace(status, state="unavailable", reason=exc.problem.message)
                                if key in requested_caps
                                else status
                                for key, status in record.capabilities.items()
                            },
                        )
                    self._run_on_switch(revoke_plan)
                    if retired is not None:
                        self._retire_generation(retired)
                    raise
                try:
                    candidate, cap_statuses = self._build_candidate(
                        plugin_id,
                        record,
                        requested_caps,
                        normalized,
                        pre_normalized=normalized,
                    )
                except _CandidateBuildFailure as exc:
                    with self._lock:
                        cur = self._records[plugin_id]
                        self._active_configs[plugin_id] = copy.deepcopy(saved)
                        self._records[plugin_id] = replace(
                            cur,
                            state=exc.state,
                            reason="敏感项已清空且未恢复旧值；" + exc.reason,
                            capabilities=exc.capability_statuses,
                        )
                    self._run_on_switch(revoke_plan)
                else:
                    self._promote_generation(candidate, cap_statuses)
                    self._run_on_switch(
                        PluginSwitchPlan(
                            replaced_plugins=(plugin_id,),
                            revoked_plugins=(plugin_id,),
                            attached_capabilities={cap_id: (plugin_id,) for cap_id in candidate.selected_capabilities},
                        )
                    )
            if retired is not None:
                self._retire_generation(retired, revoke=True)

    def _selection_ids_for(self, capability_id: str) -> tuple[str, ...]:
        spec = self.capabilities.get(capability_id)
        if spec is None:
            return ()
        if spec.selection == "single":
            current = self.settings.single_selection(capability_id)
            return (current,) if current is not None else ()
        return self.settings.multiple_selection(capability_id)

    def _apply_selection_update(
        self,
        capability_id: str,
        current_ids: tuple[str, ...],
        requested_ids: tuple[str, ...],
        persist: Callable[[], str | None | tuple[str, ...]],
    ) -> tuple[str | None | tuple[str, ...], list[_PluginGeneration]]:
        spec = self.capabilities.get(capability_id)
        assert spec is not None
        current_set = set(current_ids)
        requested_set = set(requested_ids)
        added = tuple(pid for pid in requested_ids if pid not in current_set)
        removed = tuple(pid for pid in current_ids if pid not in requested_set)

        if not added and not removed and requested_ids == current_ids:
            value = (
                current_ids[0]
                if (spec.selection == "single" and current_ids)
                else (None if spec.selection == "single" else current_ids)
            )
            return value, []

        candidates: dict[str, tuple[_PluginGeneration, dict[str, CapabilityStatus]]] = {}
        try:
            for plugin_id in added:
                with self._lock:
                    record = self._records.get(plugin_id)
                if record is None or plugin_id not in self._classes:
                    raise Rejected(Problem("invalid", "所选插件不存在或未提供兼容的该项能力"))
                other_caps = [cap for cap in self._selected_capabilities_for(plugin_id) if cap != capability_id]
                target_caps = tuple(dict.fromkeys((*other_caps, capability_id)))
                saved = self.settings.plugin_config(plugin_id)
                candidates[plugin_id] = self._build_candidate(plugin_id, record, target_caps, saved)
        except _CandidateBuildFailure as exc:
            for candidate, _ in candidates.values():
                self._discard_candidate(candidate)
            error_code = "invalid" if exc.state in ("pending_config", "invalid_config") else "read_failed"
            raise Rejected(Problem(error_code, exc.reason)) from exc
        except BaseException:
            for candidate, _ in candidates.values():
                self._discard_candidate(candidate)
            raise

        removed_caps_map: dict[str, tuple[str, ...]] = {}
        attached_caps_map: dict[str, list[str]] = {}
        replaced: list[str] = []
        if removed:
            removed_caps_map[capability_id] = removed
        for plugin_id, (candidate, _) in candidates.items():
            replaced.append(plugin_id)
            for cap_id in candidate.selected_capabilities:
                attached_caps_map.setdefault(cap_id, []).append(plugin_id)

        plan = PluginSwitchPlan(
            replaced_plugins=tuple(replaced),
            removed_capabilities=removed_caps_map,
            attached_capabilities={k: tuple(v) for k, v in attached_caps_map.items()},
        )
        try:
            self._run_before_switch(plan)
        except BaseException:
            for candidate, _ in candidates.values():
                self._discard_candidate(candidate)
            raise

        try:
            persisted = persist()
        except BaseException as exc:
            self._run_on_switch_abort(plan)
            for candidate, _ in candidates.values():
                self._discard_candidate(candidate)
            if isinstance(exc, Rejected):
                raise
            raise Rejected(Problem("read_failed", "保存能力选择失败，已保留原选择与运行实例")) from exc

        to_retire: list[_PluginGeneration] = []
        with self._lock:
            self._active_selections[capability_id] = (
                (requested_ids[0] if requested_ids else None) if spec.selection == "single" else requested_ids
            )
            for plugin_id in removed:
                remaining_caps = self._selected_capabilities_for(plugin_id)
                gen = self._generations.get(plugin_id)
                if (
                    gen is not None
                    and capability_id in gen.attached
                    and self._attached.get(capability_id, {}).get(plugin_id) is gen.attached[capability_id]
                ):
                    self._attached[capability_id].pop(plugin_id, None)
                if not remaining_caps:
                    if gen is not None:
                        self._generations.pop(plugin_id, None)
                        self._normalized_configs.pop(plugin_id, None)
                        to_retire.append(gen)
                    record = self._records.get(plugin_id)
                    if record is not None and record.state not in ("load_failed", "incompatible", "not_found"):
                        updated_caps = {
                            cid: (
                                replace(status, state="unselected", selected=False, reason=None)
                                if status.state != "incompatible"
                                else replace(status, selected=False)
                            )
                            for cid, status in record.capabilities.items()
                        }
                        self._records[plugin_id] = replace(
                            record,
                            state="unselected",
                            reason="当前未被任何能力选用",
                            capabilities=updated_caps,
                        )
                else:
                    record = self._records.get(plugin_id)
                    if record is not None and capability_id in record.capabilities:
                        updated_caps = dict(record.capabilities)
                        cap_status = updated_caps[capability_id]
                        updated_caps[capability_id] = (
                            replace(cap_status, state="unselected", selected=False, reason=None)
                            if cap_status.state != "incompatible"
                            else replace(cap_status, selected=False)
                        )
                        self._records[plugin_id] = replace(record, capabilities=updated_caps)

            for candidate, cap_statuses in candidates.values():
                previous = self._promote_generation(candidate, cap_statuses)
                if previous is not None:
                    to_retire.append(previous)

        self._run_on_switch(plan)
        return persisted, to_retire

    def set_capability_selection(
        self, capability_id: str, selection: str | None | Sequence[str]
    ) -> str | None | tuple[str, ...]:
        """
        保存并立即应用指定能力的插件选择；新增插件失败时恢复原选择与运行实例。

        多选仅校验新加入的插件，已有不可用插件可保留。

        :param capability_id: 已注册的能力标识。
        :param selection: 新的插件选择。
        :return: 持久化后的选择值。
        :raises Rejected: 能力未注册、选择类型不符、新增插件不可用或启动失败时抛出。
        """
        to_retire: list[_PluginGeneration] = []
        with self._mutation_lock:
            spec = self.capabilities.get(capability_id)
            if spec is None:
                raise Rejected(Problem("not_found", "未知的插件能力类型"))
            current_ids = self._selection_ids_for(capability_id)
            if spec.selection == "single":
                if selection is not None and not isinstance(selection, str):
                    raise Rejected(Problem("invalid", "单选能力须提供单个插件标识或空值"))
                if selection is not None:
                    if not selection.strip():
                        raise Rejected(Problem("invalid", "插件标识不能为空"))
                    if selection not in current_ids and not self.is_selectable(selection, capability_id):
                        raise Rejected(Problem("invalid", "所选插件不存在或未提供兼容的该项能力"))
                requested_ids: tuple[str, ...] = (selection,) if selection is not None else ()
                result, to_retire = self._apply_selection_update(
                    capability_id,
                    current_ids,
                    requested_ids,
                    lambda: self.settings.set_single_selection(capability_id, selection),
                )
            else:
                if isinstance(selection, (str, bytes)) or selection is None:
                    raise Rejected(Problem("invalid", "多选能力须提供插件标识列表"))
                requested = tuple(dict.fromkeys(selection))
                for plugin_id in requested:
                    if not isinstance(plugin_id, str) or not plugin_id.strip():
                        raise Rejected(Problem("invalid", "插件标识不能为空"))
                    if plugin_id not in current_ids and not self.is_selectable(plugin_id, capability_id):
                        raise Rejected(Problem("invalid", "所选插件不存在或未提供兼容的该项能力"))
                result, to_retire = self._apply_selection_update(
                    capability_id,
                    current_ids,
                    requested,
                    lambda: self.settings.update_multiple_selection(capability_id, lambda _cur: requested),
                )

            for gen in to_retire:
                self._retire_generation(gen)
        return result


__all__ = [
    "CapabilityRegistry",
    "CapabilitySpec",
    "CapabilityState",
    "CapabilityStatus",
    "ManagedAdviceReader",
    "ManagedCapability",
    "ManagedMarketReader",
    "ManagedSourceReader",
    "ManagedTerminalReader",
    "PluginGenerationHandle",
    "PluginManager",
    "PluginOperationOutcome",
    "PluginRecord",
    "PluginSettingsStore",
    "PluginState",
    "PluginSwitchPlan",
    "SelectionPolicy",
    "advice_capability_spec",
    "default_capability_registry",
    "market_capability_spec",
    "sources_capability_spec",
    "terminal_capability_spec",
]
