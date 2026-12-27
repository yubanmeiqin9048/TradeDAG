"""
单个选股来源的共享读取、观测合并、发布截止控制与快照持久化。
"""

from concurrent.futures import Future
from contextlib import suppress
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from threading import Condition, Thread
from typing import Protocol
from uuid import uuid4

from app.plugin_api.sources import ObservedMember, SourceObservation, SourceStrategy
from contracts.boundaries import UntrustedBoundary, UntrustedFailure, capture_untrusted
from contracts.common import BEIJING, Clock, Problem, Rejected, Security, market_for
from contracts.runtime import UnitOfWork
from contracts.sources import EphemeralPublications, Publication, PublicationKey, SourceResult, Strategy, StrategyGroup
from diagnostics import logger
from storage.sources import SourceStore

_BUSY_RETRY_SECONDS = 0.1
DEFAULT_WAIT_SECONDS = 5.0
DEFAULT_RETRY_SECONDS = 10.0


class SourceReader(Protocol):
    """
    发布服务所需的策略目录与单次观测接口。受管读取器负责向插件传入停止信号。
    """

    def strategies(self) -> tuple[SourceStrategy, ...]:
        """
        返回来源支持的外部策略目录；调用不发起网络请求。

        :return: 外部策略目录元组。
        """
        ...

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
    ) -> SourceObservation:
        """
        按策略、交易日与业务评估时点执行一次外部观测读取，返回当前观测、完整状态与建议下次检查时刻。

        :param strategy_id: 外部策略标识。
        :param trading_date: 本次交易日（北京时间自然日）。
        :param as_of: 业务评估时点（带时区北京时间）。
        :param deadline: 宿主允许本次共享读取的最晚墙钟截止时刻。
        :param observed: 宿主已持久化的先前累计观测成员，供来源判断分批发布是否完整。
        :return: 本次原始观测结果。
        """
        ...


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
        wait_seconds: float = DEFAULT_WAIT_SECONDS,
        default_retry_seconds: float = DEFAULT_RETRY_SECONDS,
        store: SourceStore | None = None,
    ) -> None:
        """
        构造单个插件的宿主来源发布服务，构造阶段不发起任何外部读取。

        :param clock: 墙钟与单调时钟。
        :param uow: 工作台事务工作单元，仅在短事务内读写来源进度表。
        :param reader: 负责目录与单次外部观测的原始来源读取对象。
        :param plugin_id: 提供该能力的选股来源插件标识。
        :param context: 发布进度配置摘要（包含插件版本、重载代次、排序字段及 secret 单向摘要）。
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
        self._lock = Condition()
        self._active: tuple[PublicationKey, Future[tuple[Publication, datetime]]] | None = None
        self._waiting_callers = 0
        self._ephemeral_in_flight = 0
        self._closed = False
        self._closed_reason = "来源已经关闭。"
        self._observation: tuple[datetime, bool] | None = None

    def strategies(self) -> tuple[Strategy, ...]:
        """
        返回当前来源插件支持的外部策略目录，每条策略附带已校验的 `plugin_id`。

        :return: 外部策略目录元组。
        :raises Rejected: 插件无法提供目录时抛出脱敏的读取失败。
        """

        def read_catalog() -> tuple[Strategy, ...]:
            strategies: list[Strategy] = []
            for item in self._reader.strategies():
                strategy_id, name = item.strategy_id, item.name
                if not isinstance(strategy_id, str) or not strategy_id.strip() or not isinstance(name, str):
                    raise ValueError("插件策略标识或名称格式无效。")
                point_in_time = item.point_in_time
                if type(point_in_time) is not bool:
                    raise ValueError("插件策略时点属性须为布尔值。")
                strategies.append(Strategy(self.plugin_id, strategy_id, name, point_in_time=point_in_time))
            return tuple(strategies)

        outcome = capture_untrusted(
            read_catalog,
            on_failure=lambda _: logger.exception("source.catalog_failed", plugin_id=self.plugin_id),
        )
        if outcome.failure is not None:
            raise Rejected(Problem("read_failed", "读取插件策略目录失败")) from None
        assert outcome.value is not None
        return outcome.value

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

    def _prepare_request(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
    ) -> tuple[datetime, datetime, datetime, PublicationKey]:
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
        return started_at, day_end, caller_cutoff, key

    def _effective_cutoff(
        self, state: Publication | None, caller_cutoff: datetime
    ) -> tuple[datetime, datetime, datetime | None]:
        now = self.clock.now()
        window_cutoff = state.cutoff if state and state.cutoff is not None and now < state.cutoff else None
        cutoff = min(caller_cutoff, window_cutoff) if window_cutoff is not None else caller_cutoff
        if now >= cutoff:
            raise Rejected(Problem("timeout", "来源获取已截止。"))
        return now, cutoff, window_cutoff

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
        started_at, day_end, caller_cutoff, key = self._prepare_request(plugin_id, strategy_id, trading_date, deadline)
        with self._lock:
            if self._closed:
                raise Rejected(Problem("read_failed", self._closed_reason))
            with self._uow.read() as tx:
                state = self._store.get_publication(tx, key)
            now, cutoff, window_cutoff = self._effective_cutoff(state, caller_cutoff)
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
        reading = True

        def record_failure(failure: UntrustedFailure) -> None:
            if reading and isinstance(failure, Rejected):
                logger.warning(
                    "source.rejected",
                    plugin_id=self.plugin_id,
                    strategy_id=strategy_id,
                    error_code=failure.problem.code,
                )
            else:
                logger.exception("source.failed", plugin_id=self.plugin_id, strategy_id=strategy_id)

        try:
            with UntrustedBoundary(on_failure=record_failure) as boundary:
                observation = self._reader.read(
                    strategy_id,
                    trading_date,
                    self.clock.now(),
                    read_deadline,
                    observed=prior_members,
                )
                reading = False
                now = self.clock.now()
                source_end = min(read_deadline, observation.cutoff) if observation.cutoff is not None else read_deadline
                source_end = min(source_end, day_end)
                next_read_at = observation.next_check_at or (now + timedelta(seconds=self._default_retry_seconds))
                late = now >= source_end or (
                    observation.received_at is not None and observation.received_at >= source_end
                )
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
            if boundary.failure is not None:
                failure = boundary.failure
                with self._lock:
                    self._observation = (self.clock.now(), False)
                    self._active = None
                    if reading and isinstance(failure, Rejected):
                        future.set_exception(failure)
                    elif not future.done():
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
        observed: dict[Security, ObservedMember] = (
            {} if observation.replace else {member.security: member for member in prior.members}
        )
        for security in observation.members:
            previous = observed.get(security)
            if previous is None:
                observed[security] = ObservedMember(security, received_at)
            elif security.name:
                observed[security] = replace(previous, security=security)
        members = tuple(sorted(observed.values(), key=lambda member: (member.security.market, member.security.code)))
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

    def _observe_for_state(
        self,
        strategy_id: str,
        trading_date: date,
        read_deadline: datetime,
        day_end: datetime,
        prior: Publication | None,
        *,
        prior_members: tuple[ObservedMember, ...],
    ) -> tuple[Publication, datetime, bool | None]:
        observation = self._reader.read(
            strategy_id,
            trading_date,
            self.clock.now(),
            read_deadline,
            observed=prior_members,
        )
        now = self.clock.now()
        source_end = min(read_deadline, observation.cutoff) if observation.cutoff is not None else read_deadline
        source_end = min(source_end, day_end)
        next_read_at = observation.next_check_at or (now + timedelta(seconds=self._default_retry_seconds))
        late = now >= source_end or (observation.received_at is not None and observation.received_at >= source_end)
        base = prior or Publication((), None, now, plugin_id=self.plugin_id)
        updated, health = self._apply(base, observation, now, next_read_at, late)
        return updated, source_end, health

    def candidates_ephemeral(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        """
        试运行专用选股读取：可复用正式完整快照；新增或推进观测仅写入类型化临时叠层，纳入停机排空而不占正式共享槽位。
        """
        _, day_end, caller_cutoff, key = self._prepare_request(plugin_id, strategy_id, trading_date, deadline)
        with self._lock:
            if self._closed:
                raise Rejected(Problem("read_failed", self._closed_reason))
            state = ephemeral.get(key)
            if state is None:
                with self._uow.read() as tx:
                    formal = self._store.get_publication(tx, key)
                if formal is not None:
                    state = formal
                    ephemeral.put(key, formal)
            _, cutoff, _ = self._effective_cutoff(state, caller_cutoff)
            if state and state.snapshot_id:
                return self._result(strategy_id, trading_date, cutoff, state)
            prior_members = state.members if state is not None else ()
            self._ephemeral_in_flight += 1

        try:
            with UntrustedBoundary() as boundary:
                updated, source_end, _ = self._observe_for_state(
                    strategy_id,
                    trading_date,
                    cutoff,
                    day_end,
                    state,
                    prior_members=prior_members,
                )
            if boundary.failure is not None:
                if isinstance(boundary.failure, Rejected):
                    raise boundary.failure
                raise Rejected(Problem("read_failed", "来源响应无效，无法解析候选快照。"))
            ephemeral.put(key, updated)
            return self._result(strategy_id, trading_date, source_end, updated)
        finally:
            with self._lock:
                self._ephemeral_in_flight -= 1
                if self._ephemeral_in_flight == 0:
                    self._lock.notify_all()

    def _result_at(
        self,
        strategy: str,
        day: date,
        as_of: datetime,
        cutoff: datetime,
        state: Publication,
    ) -> SourceResult:
        if as_of >= cutoff:
            raise Rejected(Problem("timeout", "来源响应晚于本次获取截止。"))
        ready = state.snapshot_id is not None
        return SourceResult(
            state.plugin_id or self.plugin_id,
            strategy,
            day,
            "ready" if ready else "pending",
            tuple(m.security for m in state.members) if ready else (),
            state.received_at or as_of,
            cutoff,
            None if ready else min(state.next_read_at, cutoff),
            state.snapshot_id,
            state.problem,
        )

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
        历史回测与画布回放专用选股读取：按虚拟评估时点 `as_of` 与真实网络超时 `deadline` 解耦读取，
        进度完全隔离在 `ephemeral` 中，绝不访问正式业务数据库。
        """
        if plugin_id != self.plugin_id:
            raise Rejected(Problem("read_failed", f"未找到已启用的选股来源插件 {plugin_id}。"))
        as_of_bj = as_of.astimezone(BEIJING)
        if strategy_id not in {s.strategy_id for s in self.strategies()} or trading_date != as_of_bj.date():
            raise Rejected(Problem("invalid", "策略或交易日期无效。"))
        if self.clock.now() >= deadline:
            raise Rejected(Problem("timeout", "来源获取已截止。"))
        day_end = datetime.combine(trading_date + timedelta(days=1), time(), BEIJING)
        if as_of_bj >= day_end:
            raise Rejected(Problem("timeout", "来源获取已截止。"))
        key: PublicationKey = (self.plugin_id, self._context, trading_date.isoformat(), strategy_id)

        with self._lock:
            if self._closed:
                raise Rejected(Problem("read_failed", self._closed_reason))
            state = ephemeral.get(key)
            window_cutoff = state.cutoff if state and state.cutoff is not None and as_of_bj < state.cutoff else None
            virtual_cutoff = min(day_end, window_cutoff) if window_cutoff is not None else day_end
            if as_of_bj >= virtual_cutoff:
                raise Rejected(Problem("timeout", "来源获取已截止。"))
            if state is not None and state.snapshot_id is not None:
                return self._result_at(strategy_id, trading_date, as_of_bj, virtual_cutoff, state)
            if state is not None and as_of_bj < state.next_read_at:
                return self._result_at(strategy_id, trading_date, as_of_bj, virtual_cutoff, state)
            prior_members = state.members if state is not None else ()
            self._ephemeral_in_flight += 1

        try:
            with UntrustedBoundary() as boundary:
                read = getattr(self._reader, "read_historical", self._reader.read)
                observation = read(
                    strategy_id,
                    trading_date,
                    as_of_bj,
                    deadline,
                    observed=prior_members,
                )
                if self.clock.now() >= deadline:
                    raise Rejected(Problem("timeout", "来源响应晚于本次获取截止。"))
                source_end = (
                    min(virtual_cutoff, observation.cutoff) if observation.cutoff is not None else virtual_cutoff
                )
                source_end = min(source_end, day_end)
                next_read_at = observation.next_check_at or (as_of_bj + timedelta(seconds=self._default_retry_seconds))
                late = as_of_bj >= source_end or (
                    observation.received_at is not None and observation.received_at >= source_end
                )
                base = state or Publication((), None, as_of_bj, plugin_id=self.plugin_id)
                updated, _ = self._apply(base, observation, as_of_bj, next_read_at, late)
            if boundary.failure is not None:
                if isinstance(boundary.failure, Rejected):
                    raise boundary.failure
                raise Rejected(Problem("read_failed", "来源响应无效，无法解析候选快照。"))
            ephemeral.put(key, updated)
            return self._result_at(strategy_id, trading_date, as_of_bj, source_end, updated)
        finally:
            with self._lock:
                self._ephemeral_in_flight -= 1
                if self._ephemeral_in_flight == 0:
                    self._lock.notify_all()

    def stop_accepting(self) -> None:
        """
        停止接收新的来源读取请求，不阻塞等待当前在途观测结束。
        """
        with self._lock:
            self._closed = True

    def revoke(self, reason: str = "选股来源插件凭据已清空或已停用，无法继续读取。") -> None:
        """
        立即阻止新读取并置位底层协作停止信号，不阻塞等待在途观测结束。
        """
        with self._lock:
            self._closed = True
            self._closed_reason = reason
        self.request_stop()

    @property
    def has_in_flight(self) -> bool:
        """
        返回当前是否存在在途正式或试运行外部观测。
        """
        with self._lock:
            return self._active is not None or self._ephemeral_in_flight > 0

    def request_stop(self) -> None:
        """
        通知支持协作停止的底层读取器尽早结束当前外部读取，不阻塞等待。
        """
        stop_fn = getattr(self._reader, "request_stop", None)
        if callable(stop_fn):
            stop_fn()

    def close(self) -> None:
        """
        停止接收新读取、置位底层协作停止信号并等待全部在途观测（含试运行）结束；不关闭外部读取对象自身，便于多能力插件统一收尾。
        """
        with self._lock:
            self._closed = True
            active = self._active
        self.request_stop()
        if active:
            with suppress(Rejected):
                active[1].result()
        with self._lock:
            while self._ephemeral_in_flight > 0:
                self._lock.wait()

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
