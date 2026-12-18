"""
宿主选股来源发布服务与多来源聚合器：负责共享在途读取、观测去重合并、快照持久化以及多插件目录分组与故障隔离。
"""

from collections.abc import Sequence
from concurrent.futures import Future
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from threading import Lock, Thread
from uuid import uuid4

from contracts.common import Clock, Problem, Rejected, Security, market_for
from contracts.data import SourceResult, Strategy, StrategyGroup
from contracts.diagnostics import logger
from contracts.runtime import UnitOfWork
from storage.sources import Publication, PublicationKey, SourceStore

from .source_reader import ObservedMember, SourceObservation, SourceReader

BEIJING = timezone(timedelta(hours=8))

_BUSY_RETRY_SECONDS = 0.1
_DEFAULT_WAIT_SECONDS = 5.0
_DEFAULT_RETRY_SECONDS = 10.0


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


class SourcePublicationService:
    """
    基于单个来源插件的原始读取实现业务协议 Sources；同一插件、配置摘要、策略与交易日共享在途读取与持久化发布进度。
    """

    def __init__(
        self,
        clock: Clock,
        uow: UnitOfWork,
        reader: SourceReader,
        *,
        plugin_id: str,
        context: str,
        plugin_name: str | None = None,
        wait_seconds: float = _DEFAULT_WAIT_SECONDS,
        default_retry_seconds: float = _DEFAULT_RETRY_SECONDS,
        store: SourceStore | None = None,
    ) -> None:
        """
        构造单个插件的宿主来源发布服务，构造阶段不发起任何外部读取。

        :param clock: 墙钟与单调时钟。
        :param uow: 工作台事务工作单元，仅在短事务内读写来源进度表。
        :param reader: 负责目录与单次外部观测的原始来源读取对象。
        :param plugin_id: 提供该能力的选股来源插件标识。
        :param context: 发布进度配置摘要（secret 单向摘要且不含插件版本）。
        :param plugin_name: 插件显示名称；缺省时回退为 `plugin_id`。
        :param wait_seconds: 单个调用者每次等待共享在途读取的最大切片秒数。
        :param default_retry_seconds: 原始读取未提供建议下次检查时刻时的默认等待秒数。
        :param store: 类型化来源存储接口；缺省时使用默认 `SourceStore`。
        """
        self.clock = clock
        self.plugin_id = plugin_id
        self.plugin_name = plugin_name or plugin_id
        self._uow = uow
        self._reader = reader
        self._store = store if store is not None else SourceStore()
        self._context = context
        self._wait_seconds = wait_seconds
        self._default_retry_seconds = default_retry_seconds
        self._lock = Lock()
        self._active: tuple[PublicationKey, Future[tuple[Publication, datetime]]] | None = None
        self._waiting_callers = 0
        self._closed = False
        self._observation: tuple[datetime, bool] | None = None

    def strategies(self) -> tuple[Strategy, ...]:
        """
        返回当前来源插件支持的外部策略目录，每条策略附带已校验的 `plugin_id`。

        :return: 外部策略目录元组。
        :raises Rejected: 插件无法提供目录时抛出脱敏的读取失败。
        """
        try:
            strategies: list[Strategy] = []
            for item in self._reader.strategies():
                strategy_id, name = item.strategy_id, item.name
                if not isinstance(strategy_id, str) or not strategy_id.strip() or not isinstance(name, str):
                    raise ValueError("插件策略标识或名称格式无效。")
                strategies.append(Strategy(self.plugin_id, strategy_id, name))
            return tuple(strategies)
        except (Exception, SystemExit):  # noqa: BLE001  读取插件目录的边界隔离任意插件异常及退出信号并隐藏原始错误。
            logger.exception("source.catalog_failed", plugin_id=self.plugin_id)
            raise Rejected(Problem("read_failed", "读取插件策略目录失败")) from None

    def strategy_groups(self) -> tuple[StrategyGroup, ...]:
        """
        返回按本插件分组的策略目录。

        :return: 单元素策略分组元组。
        """
        return (
            StrategyGroup(
                plugin_id=self.plugin_id,
                plugin_name=self.plugin_name,
                available=True,
                reason=None,
                strategies=self.strategies(),
            ),
        )

    def candidates(self, plugin_id: str, strategy_id: str, trading_date: date, deadline: datetime) -> SourceResult:
        """
        推进指定策略在当日的发布检查；等待状态不交付部分名单，完整状态返回共享快照。

        :param plugin_id: 选股来源插件标识，须与本服务一致。
        :param strategy_id: 外部策略标识。
        :param trading_date: 本次交易日，须与当前北京时间自然日一致。
        :param deadline: 调用方等待的绝对截止时刻（不含等号，达到或超过即超时拒绝）。
        :return: 就绪快照或附带下次检查时刻的等待结果。
        :raises Rejected: 插件标识不匹配、策略或日期无效、服务已关闭、已达截止时刻或原始读取返回终止拒绝时抛出。
        """
        if plugin_id != self.plugin_id:
            raise Rejected(Problem("read_failed", f"未找到已启用的选股来源插件 {plugin_id}。"))
        if (
            strategy_id not in {s.strategy_id for s in self.strategies()}
            or trading_date != self.clock.now().astimezone(BEIJING).date()
        ):
            raise Rejected(Problem("invalid", "策略或交易日期无效。"))
        started_at = self.clock.now()
        day_end = datetime.combine(trading_date + timedelta(days=1), time(), BEIJING)
        caller_cutoff = min(deadline, day_end)
        if started_at >= caller_cutoff:
            raise Rejected(Problem("timeout", "来源获取已截止。"))
        key: PublicationKey = (self.plugin_id, self._context, trading_date.isoformat(), strategy_id)
        with self._lock:
            if self._closed:
                raise Rejected(Problem("read_failed", "来源已经关闭。"))
            with self._uow.read() as tx:
                state = self._store.get_publication(tx, key)
            now = self.clock.now()
            window_cutoff = state.cutoff if state and state.cutoff is not None and now < state.cutoff else None
            cutoff = min(caller_cutoff, window_cutoff) if window_cutoff is not None else caller_cutoff
            if now >= cutoff:
                raise Rejected(Problem("timeout", "来源获取已截止。"))
            if state and state.snapshot_id:
                logger.debug(
                    "source.reused", plugin_id=self.plugin_id, strategy_id=strategy_id, snapshot_id=state.snapshot_id
                )
                return self._result(strategy_id, trading_date, cutoff, state)
            if self._active is not None:
                active_key, future = self._active
                if active_key != key:
                    return SourceResult(
                        self.plugin_id,
                        strategy_id,
                        trading_date,
                        "pending",
                        (),
                        now,
                        cutoff,
                        min(now + timedelta(seconds=_BUSY_RETRY_SECONDS), cutoff),
                    )
            elif state and now < state.next_read_at:
                return self._result(strategy_id, trading_date, cutoff, state)
            else:
                future = Future()
                self._active = (key, future)
                read_deadline = window_cutoff if window_cutoff is not None else day_end
                prior_members = state.members if state is not None else ()
                Thread(
                    target=logger.wrap(self._fetch),
                    args=(key, trading_date, strategy_id, read_deadline, day_end, prior_members, future),
                    daemon=True,
                ).start()
            self._waiting_callers += 1
        try:
            wait_end = self.clock.monotonic() + (cutoff - self.clock.now()).total_seconds()
            left = wait_end - self.clock.monotonic()
            if left <= 0:
                raise Rejected(Problem("timeout", "数据读取已截止。"))
            try:
                state, source_end = future.result(timeout=min(self._wait_seconds, left))
            except TimeoutError:
                if wait_end - self.clock.monotonic() <= 0 or self.clock.now() >= cutoff:
                    raise Rejected(Problem("timeout", "数据读取已截止。")) from None
                now = self.clock.now()
                return SourceResult(
                    self.plugin_id,
                    strategy_id,
                    trading_date,
                    "pending",
                    (),
                    started_at,
                    cutoff,
                    min(now + timedelta(seconds=_BUSY_RETRY_SECONDS), cutoff),
                )
        finally:
            with self._lock:
                self._waiting_callers -= 1
        effective_cutoff = min(cutoff, source_end)
        return self._result(strategy_id, trading_date, effective_cutoff, state)

    def _result(self, strategy: str, day: date, cutoff: datetime, state: Publication) -> SourceResult:
        now = self.clock.now()
        if now >= cutoff:
            raise Rejected(Problem("timeout", "来源响应晚于本次获取截止。"))
        ready = state.snapshot_id is not None
        return SourceResult(
            state.plugin_id or self.plugin_id,
            strategy,
            day,
            "ready" if ready else "pending",
            tuple(m.security for m in state.members) if ready else (),
            state.received_at or now,
            cutoff,
            None if ready else min(state.next_read_at, cutoff),
            state.snapshot_id,
            state.problem,
            {m.security: m.name for m in state.members if m.name} if ready else {},
        )

    def _fetch(
        self,
        key: PublicationKey,
        trading_date: date,
        strategy_id: str,
        read_deadline: datetime,
        day_end: datetime,
        prior_members: tuple[ObservedMember, ...],
        future: Future[tuple[Publication, datetime]],
    ) -> None:
        try:
            try:
                observation = self._reader.read(strategy_id, trading_date, read_deadline, observed=prior_members)
            except Rejected as exc:
                logger.warning(
                    "source.rejected", plugin_id=self.plugin_id, strategy_id=strategy_id, error_code=exc.problem.code
                )
                with self._lock:
                    self._observation = (self.clock.now(), False)
                    self._active = None
                    future.set_exception(exc)
                return
            now = self.clock.now()
            source_end = min(read_deadline, observation.cutoff) if observation.cutoff is not None else read_deadline
            source_end = min(source_end, day_end)
            next_read_at = observation.next_check_at or (now + timedelta(seconds=self._default_retry_seconds))
            late = now >= source_end or (observation.received_at is not None and observation.received_at >= source_end)
            with self._uow.write() as tx:
                prior = self._store.get_publication(tx, key) or Publication((), None, now, plugin_id=self.plugin_id)
                state, health = self._apply(prior, observation, now, next_read_at, late)
                self._store.save_publication(tx, key, state)
            logger.info(
                "source.observed",
                plugin_id=self.plugin_id,
                strategy_id=strategy_id,
                status=observation.status,
                snapshot_id=state.snapshot_id,
                output_total=len(state.members),
                error_code=state.problem.code if state.problem else None,
            )
            with self._lock:
                if health is not None:
                    self._observation = (now, health)
                self._active = None
                future.set_result((state, source_end))
        except (Exception, SystemExit):  # noqa: BLE001  后台边界隔离存储、读取异常与 SystemExit，脱敏唤醒全部等待方。
            logger.exception("source.failed", plugin_id=self.plugin_id, strategy_id=strategy_id)
            with self._lock:
                self._observation = (self.clock.now(), False)
                self._active = None
                if not future.done():
                    future.set_exception(Rejected(Problem("read_failed", "来源进度无法读取或保存。")))
        finally:
            if not future.done():
                with self._lock:
                    self._observation = (self.clock.now(), False)
                    if self._active is not None and self._active[1] is future:
                        self._active = None
                    if not future.done():
                        future.set_exception(Rejected(Problem("read_failed", "来源进度无法读取或保存。")))

    def _apply(
        self,
        prior: Publication,
        observation: SourceObservation,
        now: datetime,
        next_read_at: datetime,
        late: bool,
    ) -> tuple[Publication, bool | None]:
        if observation.status == "failed":
            problem = observation.problem or Problem("read_failed", "来源读取失败，等待重试。")
            return (
                replace(
                    prior,
                    next_read_at=next_read_at,
                    problem=problem,
                    cutoff=observation.cutoff,
                    plugin_id=self.plugin_id,
                ),
                False,
            )
        if late:
            return (
                replace(
                    prior,
                    next_read_at=next_read_at,
                    problem=Problem("timeout", "数据读取已截止。"),
                    cutoff=observation.cutoff,
                    plugin_id=self.plugin_id,
                ),
                False,
            )
        if observation.status == "pending" and observation.received_at is None and not observation.members:
            return (
                replace(
                    prior, next_read_at=next_read_at, problem=None, cutoff=observation.cutoff, plugin_id=self.plugin_id
                ),
                None,
            )
        if any(market_for(sec.code) != sec.market for sec in observation.members):
            return (
                replace(
                    prior,
                    next_read_at=next_read_at,
                    problem=Problem("invalid", "候选响应格式、身份或数量不符，等待重试。"),
                    cutoff=observation.cutoff,
                    plugin_id=self.plugin_id,
                ),
                False,
            )
        received_at = observation.received_at or now
        observed: dict[Security, datetime] = (
            {} if observation.replace else {m.security: m.first_seen_at for m in prior.members}
        )
        names: dict[Security, str] = (
            {} if observation.replace else {m.security: m.name for m in prior.members if m.name}
        )
        for security in observation.members:
            observed.setdefault(security, received_at)
            if security in observation.names:
                names[security] = observation.names[security]
        members = tuple(
            ObservedMember(sec, at, names.get(sec))
            for sec, at in sorted(observed.items(), key=lambda item: (item[0].market, item[0].code))
        )
        complete = observation.status == "complete"
        return (
            Publication(
                members=members,
                received_at=received_at,
                next_read_at=now if complete else next_read_at,
                snapshot_id=uuid4().hex if complete else None,
                problem=None,
                cutoff=None if complete else observation.cutoff,
                plugin_id=self.plugin_id,
            ),
            True,
        )

    def stop_accepting(self) -> None:
        """
        停止接收新的来源读取请求，不阻塞等待当前在途观测结束。
        """
        with self._lock:
            self._closed = True

    def request_stop(self) -> None:
        """
        通知支持协作停止的底层读取器尽早结束当前外部读取，不阻塞等待。
        """
        stop_fn = getattr(self._reader, "request_stop", None)
        if callable(stop_fn):
            stop_fn()

    def close(self) -> None:
        """
        停止接收新读取、置位底层协作停止信号并等待当前在途观测结束；不关闭外部读取对象自身，便于多能力插件统一收尾。
        """
        with self._lock:
            self._closed = True
            active = self._active
        self.request_stop()
        if active:
            with suppress(Rejected):
                active[1].result()

    @property
    def waiting_callers(self) -> int:
        """
        返回当前正在共享等待在途来源读取的调用方数量。
        """
        with self._lock:
            return self._waiting_callers

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回最近一次实际外部观测的完成时刻与结果，尚未发生外部读取时为 None。
        """
        return self._observation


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
        wait_seconds: float = _DEFAULT_WAIT_SECONDS,
        default_retry_seconds: float = _DEFAULT_RETRY_SECONDS,
        store: SourceStore | None = None,
    ) -> None:
        """
        装配零个或多个选股来源插件的发布服务；构造阶段不发起任何外部读取。

        :param clock: 墙钟与单调时钟。
        :param uow: 工作台事务工作单元。
        :param entries: 按选择顺序排列的选股来源插件条目。
        :param wait_seconds: 单个调用者每次等待共享在途读取的最大切片秒数。
        :param default_retry_seconds: 原始读取未提供建议下次检查时刻时的默认等待秒数。
        :param store: 类型化来源存储接口；缺省时由全部子来源共享一个默认 `SourceStore`。
        """
        shared_store = store if store is not None else SourceStore()
        self._entries: tuple[SourcePluginEntry, ...] = tuple(entries)
        self._services: dict[str, SourcePublicationService] = {}
        self._unavailable: dict[str, SourcePluginEntry] = {}
        for entry in self._entries:
            if entry.reader is not None and entry.config_digest is not None:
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
            detail = unavailable.reason or "请检查插件状态后重启"
            raise Rejected(Problem("read_failed", f"选股来源插件 {plugin_id} 不可用：{detail}"))
        raise Rejected(Problem("read_failed", f"未找到已启用的选股来源插件 {plugin_id}，请检查插件安装与选择后重启"))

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
