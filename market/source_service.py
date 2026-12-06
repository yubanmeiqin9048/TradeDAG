"""
宿主选股来源发布服务：负责共享在途读取、观测去重合并、来源观测批次、快照持久化以及截止与迟到响应规则。
"""

from concurrent.futures import Future
from contextlib import suppress
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from threading import Lock, Thread
from uuid import uuid4

from contracts.common import Clock, Problem, Rejected, Security, market_for
from contracts.data import SourceResult, Strategy
from contracts.runtime import UnitOfWork

from . import source_store
from .source_reader import ObservedMember, SourceObservation, SourceReader
from .source_store import Publication

BEIJING = timezone(timedelta(hours=8))

_BUSY_RETRY_SECONDS = 0.1
_DEFAULT_WAIT_SECONDS = 5.0
_DEFAULT_RETRY_SECONDS = 10.0


class SourcePublicationService:
    """
    基于原始来源读取实现业务协议 Sources；同一上下文、策略与交易日共享在途读取与持久化发布进度。
    """

    def __init__(
        self,
        clock: Clock,
        uow: UnitOfWork,
        reader: SourceReader,
        *,
        context: str,
        wait_seconds: float = _DEFAULT_WAIT_SECONDS,
        default_retry_seconds: float = _DEFAULT_RETRY_SECONDS,
    ) -> None:
        """
        构造宿主来源发布服务，构造阶段不发起任何外部读取。

        :param clock: 墙钟与单调时钟。
        :param uow: 工作台事务工作单元，仅在短事务内读写来源进度表。
        :param reader: 负责目录与单次外部观测的原始来源读取对象。
        :param context: 发布进度身份上下文摘要，用以隔离不同来源或配置。
        :param wait_seconds: 单个调用者每次等待共享在途读取的最大切片秒数。
        :param default_retry_seconds: 原始读取未提供建议下次检查时刻时的默认等待秒数。
        """
        self.clock = clock
        self._uow = uow
        self._reader = reader
        self._context = context
        self._wait_seconds = wait_seconds
        self._default_retry_seconds = default_retry_seconds
        self._lock = Lock()
        self._active: tuple[tuple[str, str, str], Future[tuple[Publication, datetime]]] | None = None
        self._closed = False
        self._observation: tuple[datetime, bool] | None = None

    def strategies(self) -> tuple[Strategy, ...]:
        """
        返回当前来源支持的外部策略目录。

        :return: 外部策略目录元组。
        """
        return self._reader.strategies()

    def candidates(self, strategy_id: str, trading_date: date, deadline: datetime) -> SourceResult:
        """
        推进指定策略在当日的发布检查；等待状态不交付部分名单，完整状态返回共享快照。

        :param strategy_id: 外部策略标识。
        :param trading_date: 本次交易日，须与当前北京时间自然日一致。
        :param deadline: 调用方等待的绝对截止时刻（不含等号，达到或超过即超时拒绝）。
        :return: 就绪快照或附带下次检查时刻的等待结果。
        :raises Rejected: 策略或日期无效、服务已关闭、已达截止时刻或原始读取返回终止拒绝时抛出。
        """
        if (
            strategy_id not in {s.strategy_id for s in self._reader.strategies()}
            or trading_date != self.clock.now().astimezone(BEIJING).date()
        ):
            raise Rejected(Problem("invalid", "策略或交易日期无效。"))
        started_at = self.clock.now()
        day_end = datetime.combine(trading_date + timedelta(days=1), time(), BEIJING)
        caller_cutoff = min(deadline, day_end)
        if started_at >= caller_cutoff:
            raise Rejected(Problem("timeout", "来源获取已截止。"))
        key = (self._context, trading_date.isoformat(), strategy_id)
        with self._lock:
            if self._closed:
                raise Rejected(Problem("read_failed", "来源已经关闭。"))
            with self._uow.read() as tx:
                state = source_store.read(tx, key)
            now = self.clock.now()
            window_cutoff = state.cutoff if state and state.cutoff is not None and now < state.cutoff else None
            cutoff = min(caller_cutoff, window_cutoff) if window_cutoff is not None else caller_cutoff
            if now >= cutoff:
                raise Rejected(Problem("timeout", "来源获取已截止。"))
            if state and state.snapshot_id:
                return self._result(strategy_id, trading_date, cutoff, state)
            if self._active is not None:
                active_key, future = self._active
                if active_key != key:
                    return SourceResult(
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
                    target=self._fetch,
                    args=(key, trading_date, strategy_id, read_deadline, day_end, prior_members, future),
                    daemon=True,
                ).start()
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
                strategy_id,
                trading_date,
                "pending",
                (),
                started_at,
                cutoff,
                min(now + timedelta(seconds=_BUSY_RETRY_SECONDS), cutoff),
            )
        effective_cutoff = min(cutoff, source_end)
        return self._result(strategy_id, trading_date, effective_cutoff, state)

    def _result(self, strategy: str, day: date, cutoff: datetime, state: Publication) -> SourceResult:
        now = self.clock.now()
        if now >= cutoff:
            raise Rejected(Problem("timeout", "来源响应晚于本次获取截止。"))
        ready = state.snapshot_id is not None
        return SourceResult(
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
        key: tuple[str, str, str],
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
                prior = source_store.read(tx, key) or Publication((), None, now)
                state, health = self._apply(prior, observation, now, next_read_at, late)
                source_store.save(tx, key, state)
            with self._lock:
                if health is not None:
                    self._observation = (now, health)
                self._active = None
                future.set_result((state, source_end))
        except Exception:  # noqa: BLE001 — 后台边界隔离存储与读取异常，脱敏唤醒全部等待方。
            with self._lock:
                self._observation = (self.clock.now(), False)
                self._active = None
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
            return replace(prior, next_read_at=next_read_at, problem=problem, cutoff=observation.cutoff), False
        if late:
            return (
                replace(
                    prior,
                    next_read_at=next_read_at,
                    problem=Problem("timeout", "数据读取已截止。"),
                    cutoff=observation.cutoff,
                ),
                False,
            )
        if observation.status == "pending" and observation.received_at is None and not observation.members:
            return replace(prior, next_read_at=next_read_at, problem=None, cutoff=observation.cutoff), None
        if any(market_for(sec.code) != sec.market for sec in observation.members):
            return (
                replace(
                    prior,
                    next_read_at=next_read_at,
                    problem=Problem("invalid", "候选响应格式、身份或数量不符，等待重试。"),
                    cutoff=observation.cutoff,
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
            ),
            True,
        )

    def close(self) -> None:
        """
        停止接收新读取并等待当前在途观测结束；不关闭外部读取对象自身，便于多能力插件统一收尾。
        """
        with self._lock:
            self._closed = True
            active = self._active
        if active:
            with suppress(Rejected):
                active[1].result()

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回最近一次实际外部观测的完成时刻与结果，尚未发生外部读取时为 None。
        """
        return self._observation
