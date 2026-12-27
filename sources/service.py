"""
聚合已选用插件的策略目录，按插件标识路由候选查询并隔离不可用的来源。
"""

from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date, datetime
from threading import Lock, RLock

from contracts.common import Clock, Problem, Rejected
from contracts.runtime import UnitOfWork
from contracts.sources import EphemeralPublications, SourceResult, Strategy, StrategyGroup
from storage.sources import SourceStore

from .publication import DEFAULT_RETRY_SECONDS, DEFAULT_WAIT_SECONDS, SourcePublicationService, SourceReader


@dataclass(frozen=True)
class SourcePluginEntry:
    """
    单个已选用选股来源插件的宿主装配条目；可用时附带受管读取器与配置摘要，不可用时附带脱敏原因。
    """

    plugin_id: str
    plugin_name: str
    reader: SourceReader | None = None
    config_digest: str | None = None
    reason: str | None = None


class MultiSourceService:
    """
    把多个已选用的选股来源插件汇总为一个 `Sources` 业务协议实例。

    按 `plugin_id` 隔离各来源的策略目录、共享进度与在途槽位；
    缺失或不可用插件调用 `candidates()` 时明确抛出脱敏后的 `Rejected`，绝不返回空名单。
    """

    def __init__(
        self,
        clock: Clock,
        uow: UnitOfWork,
        entries: Sequence[SourcePluginEntry],
        *,
        wait_seconds: float = DEFAULT_WAIT_SECONDS,
        default_retry_seconds: float = DEFAULT_RETRY_SECONDS,
        store: SourceStore | None = None,
        existing_services: Mapping[str, SourcePublicationService] | None = None,
    ) -> None:
        """
        装配零个或多个选股来源插件的发布服务；构造阶段不发起任何外部读取。

        :param clock: 墙钟与单调时钟。
        :param uow: 工作台事务工作单元。
        :param entries: 按选择顺序排列的选股来源插件条目。
        :param wait_seconds: 单个调用者每次等待共享在途读取的最大切片秒数。
        :param default_retry_seconds: 原始读取未提供建议下次检查时刻时的默认等待秒数。
        :param store: 类型化来源存储接口；缺省时由全部子来源共享一个默认 `SourceStore`。
        :param existing_services: 可复用的未变更子来源发布服务映射，避免无关插件被重建或中断。
        """
        shared_store = store if store is not None else SourceStore()
        reused = existing_services or {}
        self._entries: tuple[SourcePluginEntry, ...] = tuple(entries)
        self._services: dict[str, SourcePublicationService] = {}
        self._unavailable: dict[str, SourcePluginEntry] = {}
        for entry in self._entries:
            if entry.plugin_id in reused and entry.reader is not None and entry.config_digest is not None:
                self._services[entry.plugin_id] = reused[entry.plugin_id]
            elif entry.reader is not None and entry.config_digest is not None:
                self._services[entry.plugin_id] = SourcePublicationService(
                    clock,
                    uow,
                    entry.reader,
                    plugin_id=entry.plugin_id,
                    plugin_name=entry.plugin_name,
                    context=entry.config_digest,
                    wait_seconds=wait_seconds,
                    default_retry_seconds=default_retry_seconds,
                    store=shared_store,
                )
            else:
                self._unavailable[entry.plugin_id] = entry

    def publication_service(self, plugin_id: str) -> SourcePublicationService | None:
        """
        返回指定插件当前挂载的发布服务实例；不可用或不存在时返回 None。
        """
        return self._services.get(plugin_id)

    def publication_services(self) -> dict[str, SourcePublicationService]:
        """
        返回当前聚合内全部可用子来源的发布服务映射副本。
        """
        return dict(self._services)

    def strategies(self) -> tuple[Strategy, ...]:
        """
        汇总全部可用来源插件的策略列表；不同插件中同标识或同名策略各自保留 `plugin_id`。

        :return: 有序策略元组。
        """
        items: list[Strategy] = []
        for group in self.strategy_groups():
            if group.available:
                items.extend(group.strategies)
        return tuple(items)

    def strategy_groups(self) -> tuple[StrategyGroup, ...]:
        """
        按已选用来源插件顺序返回分组后的策略目录，包含不可用插件的脱敏原因。

        :return: 分组策略目录元组。
        """
        groups: list[StrategyGroup] = []
        for entry in self._entries:
            service = self._services.get(entry.plugin_id)
            if service is None:
                groups.append(
                    StrategyGroup(
                        plugin_id=entry.plugin_id,
                        plugin_name=entry.plugin_name,
                        available=False,
                        reason=entry.reason or "选股来源插件不可用",
                        strategies=(),
                    )
                )
                continue
            try:
                catalog = service.strategies()
            except Rejected as exc:
                groups.append(
                    StrategyGroup(
                        plugin_id=entry.plugin_id,
                        plugin_name=entry.plugin_name,
                        available=False,
                        reason=exc.problem.message,
                        strategies=(),
                    )
                )
                continue
            groups.append(
                StrategyGroup(
                    plugin_id=entry.plugin_id,
                    plugin_name=entry.plugin_name,
                    available=True,
                    reason=None,
                    strategies=catalog,
                )
            )
        return tuple(groups)

    def candidates(self, plugin_id: str, strategy_id: str, trading_date: date, deadline: datetime) -> SourceResult:
        """
        按 `(plugin_id, strategy_id)` 路由至对应来源发布服务；插件缺失或不可用时明确拒绝。

        :param plugin_id: 选股来源插件标识。
        :param strategy_id: 策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param deadline: 调用方等待的绝对截止时刻。
        :return: 就绪快照或等待结果。
        :raises Rejected: 插件缺失、未启用、启动失败或底层读取拒绝时抛出脱敏错误。
        """
        service = self._services.get(plugin_id)
        if service is not None:
            return service.candidates(plugin_id, strategy_id, trading_date, deadline)
        unavailable = self._unavailable.get(plugin_id)
        if unavailable is not None:
            detail = unavailable.reason or "请检查插件状态"
            raise Rejected(Problem("read_failed", f"选股来源插件 {plugin_id} 不可用：{detail}"))
        raise Rejected(Problem("read_failed", f"未找到已启用的选股来源插件 {plugin_id}，请检查插件安装与选择"))

    def candidates_ephemeral(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        """
        试运行专用选股路由：允许读取正式完成快照，新增观测仅更新类型化临时进度叠层，不写入正式进度。
        """
        service = self._services.get(plugin_id)
        if service is not None:
            return service.candidates_ephemeral(plugin_id, strategy_id, trading_date, deadline, ephemeral)
        unavailable = self._unavailable.get(plugin_id)
        if unavailable is not None:
            detail = unavailable.reason or "请检查插件状态"
            raise Rejected(Problem("read_failed", f"选股来源插件 {plugin_id} 不可用：{detail}"))
        raise Rejected(Problem("read_failed", f"未找到已启用的选股来源插件 {plugin_id}，请检查插件安装与选择"))

    def candidates_at(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        """
        历史回测与画布回放专用选股路由：按虚拟评估时点 `as_of` 与真实超时 `deadline` 读取并完全隔离在 `ephemeral` 中。
        """
        service = self._services.get(plugin_id)
        if service is not None:
            return service.candidates_at(plugin_id, strategy_id, trading_date, as_of, deadline, ephemeral)
        unavailable = self._unavailable.get(plugin_id)
        if unavailable is not None:
            detail = unavailable.reason or "请检查插件状态"
            raise Rejected(Problem("read_failed", f"选股来源插件 {plugin_id} 不可用：{detail}"))
        raise Rejected(Problem("read_failed", f"未找到已启用的选股来源插件 {plugin_id}，请检查插件安装与选择"))

    def stop_accepting(self) -> None:
        """
        停止全部子来源接收新的读取请求，不阻塞等待在途观测结束。
        """
        for service in self._services.values():
            service.stop_accepting()

    def close(self) -> None:
        """
        先停止全部子来源接收新读取并置位底层协作停止信号，再依次排空在途读取；单个排空异常不阻断其余来源收尾。
        """
        self.stop_accepting()
        for service in self._services.values():
            with suppress(Exception):
                service.request_stop()
        for service in self._services.values():
            with suppress(Exception):
                service.close()

    @property
    def waiting_callers(self) -> int:
        """
        返回全部可用来源中当前共享等待在途读取的调用方总数。
        """
        return sum(service.waiting_callers for service in self._services.values())

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回全部可用来源中最近一次外部观测的完成时刻与结果；尚未读取时为 None。
        """
        latest: tuple[datetime, bool] | None = None
        for service in self._services.values():
            obs = service.observation
            if obs is not None and (latest is None or obs[0] >= latest[0]):
                latest = obs
        return latest


class SourcesLease:
    """
    单个选股来源聚合快照的固定租约，支持上下文管理与幂等释放。
    """

    def __init__(self, value: MultiSourceService, release: Callable[[], None]) -> None:
        self.value = value
        self._release = release
        self._released = False
        self._lock = Lock()

    def release(self) -> None:
        """
        幂等释放本次固定租约。
        """
        with self._lock:
            if self._released:
                return
            self._released = True
        self._release()

    def __enter__(self) -> MultiSourceService:
        return self.value

    def __exit__(self, *_exc: object) -> None:
        self.release()


class _SourcesSlot:
    def __init__(self, service: MultiSourceService, releases: tuple[Callable[[], None], ...]) -> None:
        self.service = service
        self._releases = releases
        self._refs = 1
        self._lock = Lock()

    def retain(self) -> None:
        with self._lock:
            self._refs += 1

    def release(self) -> None:
        pending: tuple[Callable[[], None], ...] = ()
        with self._lock:
            self._refs -= 1
            if self._refs == 0:
                pending = self._releases
                self._releases = ()
        for release_fn in pending:
            release_fn()


class SourcesRouter:
    """
    稳定的选股来源路由代理：支持按插件粒度原子切换快照与轮次固定，未变更插件保持原有服务实例。
    """

    def __init__(
        self,
        initial: MultiSourceService,
        *,
        releases: Sequence[Callable[[], None]] = (),
    ) -> None:
        self._lock = RLock()
        self._slot = _SourcesSlot(initial, tuple(releases))

    @property
    def switch_lock(self) -> RLock:
        return self._lock

    def _acquire_slot(self) -> _SourcesSlot:
        with self._lock:
            slot = self._slot
            slot.retain()
            return slot

    def current_service(self) -> MultiSourceService:
        """
        返回当前活跃的聚合服务快照。
        """
        with self._lock:
            return self._slot.service

    def pin(self) -> SourcesLease:
        """
        固定当前活跃的选股来源聚合快照，直到调用释放为止。
        """
        slot = self._acquire_slot()
        return SourcesLease(slot.service, slot.release)

    @contextmanager
    def _current(self):
        slot = self._acquire_slot()
        try:
            yield slot.service
        finally:
            slot.release()

    def swap(
        self,
        next_service: MultiSourceService,
        *,
        releases: Sequence[Callable[[], None]] = (),
        revoke_services: Sequence[SourcePublicationService] = (),
    ) -> None:
        """
        原子切换到新的选股来源聚合快照；被撤销的旧子服务立即阻止新读取。
        """
        new_slot = _SourcesSlot(next_service, tuple(releases))
        with self._lock:
            previous = self._slot
            self._slot = new_slot
        for pub in revoke_services:
            pub.revoke()
        previous.release()

    def strategies(self) -> tuple[Strategy, ...]:
        with self._current() as service:
            return service.strategies()

    def strategy_groups(self) -> tuple[StrategyGroup, ...]:
        with self._current() as service:
            return service.strategy_groups()

    def candidates(self, plugin_id: str, strategy_id: str, trading_date: date, deadline: datetime) -> SourceResult:
        with self._current() as service:
            return service.candidates(plugin_id, strategy_id, trading_date, deadline)

    def candidates_ephemeral(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        with self._current() as service:
            return service.candidates_ephemeral(plugin_id, strategy_id, trading_date, deadline, ephemeral)

    def candidates_at(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        """
        历史回测与画布回放专用选股路由：按指定虚拟业务时点读取选股快照并将进度隔离在临时叠层中。
        """
        with self._current() as service:
            return service.candidates_at(plugin_id, strategy_id, trading_date, as_of, deadline, ephemeral)

    def stop_accepting(self) -> None:
        with self._lock:
            service = self._slot.service
        service.stop_accepting()

    def close(self) -> None:
        with self._lock:
            slot = self._slot
        slot.service.close()

    @property
    def waiting_callers(self) -> int:
        with self._lock:
            service = self._slot.service
        return service.waiting_callers

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        with self._lock:
            service = self._slot.service
        return service.observation
