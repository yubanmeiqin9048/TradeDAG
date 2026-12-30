from __future__ import annotations

from collections.abc import Callable, Generator
from concurrent.futures import Future
from contextlib import contextmanager, suppress
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from threading import Condition, Lock, RLock, Thread
from uuid import uuid4

from tradedag_sdk import logger
from tradedag_sdk.advice import AdviceCapability, AdviceReadMode, PositionAdviceObservation
from tradedag_sdk.types import BEIJING, Clock, Problem, Rejected

from tradedag.kernel.errors import UntrustedBoundary, UntrustedFailure, capture_untrusted
from tradedag.platform.db.cluster import SQLiteError

from .models import (
    AdviceCapabilityStatus,
    AdviceProgress,
    AdviceProgressKey,
    AdviceResponseStore,
    AdviceResult,
    CachedAdviceSnapshot,
    EphemeralAdviceProgress,
    MemoryAdviceResponseStore,
)

_BUSY_RETRY_SECONDS = 0.1
DEFAULT_WAIT_SECONDS = 5.0
DEFAULT_RETRY_SECONDS = 10.0
_STORE_ERRORS = (OSError, RuntimeError, SQLiteError, TypeError, ValueError)
_PCT_MIN = Decimal(0)
_PCT_MAX = Decimal(1)


def _is_valid_position_pct(value: object) -> bool:
    return isinstance(value, Decimal) and value.is_finite() and _PCT_MIN <= value <= _PCT_MAX


def _is_valid_available_at(value: object, trading_date: date) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.astimezone(BEIJING).date() <= trading_date


class AdviceService:
    """
    基于单个仓位建议插件的原始读取实现统一 `as_of` 请求-响应通道。

    对 `point_in_time=True` 插件，已确认的完整响应按 `(plugin_id, trading_date)` 统一归档并由
    正式、试运行与回测共用同一通道按 `as_of >= available_at` 门控回答；当日未完成进度与非时点快照
    保留在独立响应库中。未选用插件时抛出 `Rejected(Problem("missing_input", "未选用仓位建议插件"))`。
    """

    def __init__(
        self,
        clock: Clock,
        reader: AdviceCapability | None = None,
        *,
        plugin_id: str | None = None,
        plugin_name: str | None = None,
        reason: str | None = None,
        store: AdviceResponseStore | None = None,
        wait_seconds: float = DEFAULT_WAIT_SECONDS,
        default_retry_seconds: float = DEFAULT_RETRY_SECONDS,
    ) -> None:
        self.clock = clock
        self.plugin_id: str | None = plugin_id or None
        self.plugin_name: str | None = plugin_name or self.plugin_id
        self._reader = reader
        self._unavailable_reason = reason
        self._store: AdviceResponseStore = store if store is not None else MemoryAdviceResponseStore()
        self._wait_seconds = wait_seconds
        self._default_retry_seconds = default_retry_seconds
        self._lock = Condition()
        self._active: tuple[AdviceProgressKey, Future[tuple[AdviceProgress, datetime]]] | None = None
        self._waiting_callers = 0
        self._ephemeral_in_flight = 0
        self._closed = False
        self._closed_reason = "仓位建议服务已关闭。"
        self._observation: tuple[datetime, bool] | None = None

    def _require_reader(self) -> tuple[str, AdviceCapability]:
        if self._reader is not None and self.plugin_id is not None:
            return self.plugin_id, self._reader
        if not self.plugin_id:
            raise Rejected(Problem("missing_input", "未选用仓位建议插件"))
        detail = self._unavailable_reason or "请检查插件状态"
        raise Rejected(Problem("read_failed", f"仓位建议插件 {self.plugin_id} 不可用：{detail}"))

    def _is_point_in_time(self, reader: AdviceCapability) -> bool:
        outcome = capture_untrusted(
            lambda: reader.point_in_time,
            on_failure=lambda _: logger.exception("advice.point_in_time_failed", plugin_id=self.plugin_id),
        )
        if outcome.failure is not None or type(outcome.value) is not bool:
            return False
        return outcome.value

    @property
    def point_in_time(self) -> bool | None:
        """
        返回当前仓位建议插件是否支持历史时点还原；未选用或不可用时返回 None。
        """
        if self._reader is None:
            return None
        return self._is_point_in_time(self._reader)

    def status(self) -> AdviceCapabilityStatus:
        """
        返回当前仓位建议能力的只读运行状态快照。
        """
        obs = self._observation
        last_checked = obs[0] if obs is not None else None
        last_ok = obs[1] if obs is not None else None
        if not self.plugin_id:
            return AdviceCapabilityStatus(
                selected=False,
                available=False,
                plugin_id=None,
                plugin_name=None,
                point_in_time=None,
                reason="未选用仓位建议插件",
                last_checked_at=last_checked,
                last_ok=last_ok,
            )
        if self._reader is None:
            return AdviceCapabilityStatus(
                selected=True,
                available=False,
                plugin_id=self.plugin_id,
                plugin_name=self.plugin_name,
                point_in_time=None,
                reason=self._unavailable_reason or "仓位建议插件不可用",
                last_checked_at=last_checked,
                last_ok=last_ok,
            )
        return AdviceCapabilityStatus(
            selected=True,
            available=True,
            plugin_id=self.plugin_id,
            plugin_name=self.plugin_name,
            point_in_time=self._is_point_in_time(self._reader),
            reason=None,
            last_checked_at=last_checked,
            last_ok=last_ok,
        )

    def _read_known_snapshot(
        self,
        plugin_id: str,
        is_pit: bool,
        trading_date: date,
    ) -> CachedAdviceSnapshot | None:
        if not is_pit:
            return None
        try:
            snapshot = self._store.get_advice_snapshot(plugin_id, trading_date)
        except _STORE_ERRORS:
            logger.exception("advice.snapshot_read_failed", plugin_id=plugin_id)
            return None
        if snapshot is None:
            return None
        if (
            not snapshot.snapshot_id
            or not _is_valid_position_pct(snapshot.position_pct)
            or not _is_valid_available_at(snapshot.available_at, trading_date)
        ):
            return None
        return snapshot

    def _resolve_known_snapshot(
        self,
        plugin_id: str,
        is_pit: bool,
        trading_date: date,
        as_of_bj: datetime,
        cutoff: datetime,
        *,
        ephemeral: EphemeralAdviceProgress | None = None,
        key: AdviceProgressKey | None = None,
    ) -> AdviceResult | None:
        snapshot = self._read_known_snapshot(plugin_id, is_pit, trading_date)
        if snapshot is None:
            return None
        if as_of_bj >= cutoff:
            raise Rejected(Problem("timeout", "仓位建议响应晚于本次获取截止。"))
        available_bj = snapshot.available_at.astimezone(BEIJING)
        if as_of_bj < available_bj:
            pending_state = AdviceProgress(
                position_pct=None,
                received_at=None,
                next_read_at=available_bj,
                available_at=None,
                snapshot_id=None,
                problem=None,
                cutoff=None,
                plugin_id=plugin_id,
            )
            if ephemeral is not None and key is not None:
                ephemeral.put(key, pending_state)
            return AdviceResult(
                status="pending",
                plugin_id=plugin_id,
                trading_date=trading_date,
                position_pct=None,
                snapshot_id=None,
                received_at=as_of_bj,
                available_at=None,
                next_check_at=min(available_bj, cutoff),
                deadline=cutoff,
                problem=None,
            )
        if ephemeral is not None and key is not None:
            ephemeral.put(
                key,
                AdviceProgress(
                    position_pct=snapshot.position_pct,
                    received_at=available_bj,
                    next_read_at=available_bj,
                    available_at=available_bj,
                    snapshot_id=snapshot.snapshot_id,
                    problem=None,
                    cutoff=None,
                    plugin_id=plugin_id,
                ),
            )
        return AdviceResult(
            status="complete",
            plugin_id=plugin_id,
            trading_date=trading_date,
            position_pct=snapshot.position_pct,
            snapshot_id=snapshot.snapshot_id,
            received_at=available_bj,
            available_at=available_bj,
            next_check_at=None,
            deadline=cutoff,
            problem=None,
        )

    def _archive_snapshot(
        self,
        plugin_id: str,
        is_pit: bool,
        trading_date: date,
        state: AdviceProgress,
        available_bj: datetime | None,
    ) -> None:
        if not is_pit or state.snapshot_id is None or state.position_pct is None or available_bj is None:
            return
        snapshot = CachedAdviceSnapshot(
            plugin_id=plugin_id,
            trading_date=trading_date,
            snapshot_id=state.snapshot_id,
            available_at=available_bj,
            position_pct=state.position_pct,
        )
        try:
            self._store.put_advice_snapshot(snapshot)
        except _STORE_ERRORS:
            logger.exception("advice.snapshot_write_failed", plugin_id=plugin_id)

    def _prepare_live_request(
        self,
        trading_date: date,
        deadline: datetime,
    ) -> tuple[str, AdviceCapability, bool, datetime, datetime, datetime, AdviceProgressKey]:
        plugin_id, reader = self._require_reader()
        started_at = self.clock.now()
        if trading_date != started_at.astimezone(BEIJING).date():
            raise Rejected(Problem("invalid", "交易日期无效。"))
        day_end = datetime.combine(trading_date + timedelta(days=1), time(), BEIJING)
        caller_cutoff = min(deadline, day_end)
        if started_at >= caller_cutoff:
            raise Rejected(Problem("timeout", "仓位建议获取已截止。"))
        is_pit = self._is_point_in_time(reader)
        key: AdviceProgressKey = (plugin_id, trading_date.isoformat())
        return plugin_id, reader, is_pit, started_at, day_end, caller_cutoff, key

    def _effective_cutoff(
        self, state: AdviceProgress | None, caller_cutoff: datetime
    ) -> tuple[datetime, datetime, datetime | None]:
        now = self.clock.now()
        window_cutoff = state.cutoff if state and state.cutoff is not None and now < state.cutoff else None
        cutoff = min(caller_cutoff, window_cutoff) if window_cutoff is not None else caller_cutoff
        if now >= cutoff:
            raise Rejected(Problem("timeout", "仓位建议获取已截止。"))
        return now, cutoff, window_cutoff

    def _result(
        self,
        plugin_id: str,
        trading_date: date,
        eval_at: datetime,
        cutoff: datetime,
        state: AdviceProgress,
    ) -> AdviceResult:
        if eval_at >= cutoff:
            raise Rejected(Problem("timeout", "仓位建议响应晚于本次获取截止。"))
        resolved_plugin = state.plugin_id or plugin_id
        if state.snapshot_id is not None and state.position_pct is not None:
            available_bj = state.available_at.astimezone(BEIJING) if state.available_at is not None else None
            if available_bj is not None and eval_at.astimezone(BEIJING) < available_bj:
                return AdviceResult(
                    status="pending",
                    plugin_id=resolved_plugin,
                    trading_date=trading_date,
                    position_pct=None,
                    snapshot_id=None,
                    received_at=eval_at,
                    available_at=None,
                    next_check_at=min(available_bj, cutoff),
                    deadline=cutoff,
                    problem=None,
                )
            return AdviceResult(
                status="complete",
                plugin_id=resolved_plugin,
                trading_date=trading_date,
                position_pct=state.position_pct,
                snapshot_id=state.snapshot_id,
                received_at=state.received_at or eval_at,
                available_at=available_bj,
                next_check_at=None,
                deadline=cutoff,
                problem=None,
            )
        return AdviceResult(
            status="pending",
            plugin_id=resolved_plugin,
            trading_date=trading_date,
            position_pct=None,
            snapshot_id=None,
            received_at=state.received_at or eval_at,
            available_at=None,
            next_check_at=min(state.next_read_at, cutoff),
            deadline=cutoff,
            problem=state.problem,
        )

    def _apply(
        self,
        plugin_id: str,
        prior: AdviceProgress,
        observation: PositionAdviceObservation,
        trading_date: date,
        eval_at: datetime,
        next_read_at: datetime,
        late: bool,
    ) -> tuple[AdviceProgress, datetime | None, bool | None]:
        if not isinstance(observation, PositionAdviceObservation):
            return (
                replace(
                    prior,
                    position_pct=None,
                    snapshot_id=None,
                    available_at=None,
                    next_read_at=next_read_at,
                    problem=Problem("invalid", "仓位建议响应格式无效，等待重试。"),
                    plugin_id=plugin_id,
                ),
                None,
                False,
            )
        if observation.status == "failed":
            problem = (
                observation.problem
                if isinstance(observation.problem, Problem)
                else Problem("read_failed", "仓位建议读取失败，等待重试。")
            )
            return (
                replace(
                    prior,
                    position_pct=None,
                    snapshot_id=None,
                    available_at=None,
                    next_read_at=next_read_at,
                    problem=problem,
                    cutoff=observation.cutoff,
                    plugin_id=plugin_id,
                ),
                None,
                False,
            )
        if late:
            return (
                replace(
                    prior,
                    position_pct=None,
                    snapshot_id=None,
                    available_at=None,
                    next_read_at=next_read_at,
                    problem=Problem("timeout", "数据读取已截止。"),
                    cutoff=observation.cutoff,
                    plugin_id=plugin_id,
                ),
                None,
                False,
            )
        if observation.status == "pending":
            health: bool | None = None if observation.received_at is None else True
            received_at = (
                observation.received_at
                if isinstance(observation.received_at, datetime) and observation.received_at.tzinfo is not None
                else prior.received_at
            )
            return (
                AdviceProgress(
                    position_pct=None,
                    received_at=received_at,
                    next_read_at=next_read_at,
                    available_at=None,
                    snapshot_id=None,
                    problem=None,
                    cutoff=observation.cutoff,
                    plugin_id=plugin_id,
                ),
                None,
                health,
            )
        if observation.status != "complete":
            return (
                replace(
                    prior,
                    position_pct=None,
                    snapshot_id=None,
                    available_at=None,
                    next_read_at=next_read_at,
                    problem=Problem("invalid", "仓位建议响应状态无效，等待重试。"),
                    cutoff=observation.cutoff,
                    plugin_id=plugin_id,
                ),
                None,
                False,
            )
        if not _is_valid_position_pct(observation.position_pct):
            return (
                replace(
                    prior,
                    position_pct=None,
                    snapshot_id=None,
                    available_at=None,
                    next_read_at=next_read_at,
                    problem=Problem("invalid", "仓位建议比例无效，等待重试。"),
                    cutoff=observation.cutoff,
                    plugin_id=plugin_id,
                ),
                None,
                False,
            )
        if not _is_valid_available_at(observation.available_at, trading_date):
            return (
                replace(
                    prior,
                    position_pct=None,
                    snapshot_id=None,
                    available_at=None,
                    next_read_at=next_read_at,
                    problem=Problem("invalid", "仓位建议缺少有效的生效时刻，等待重试。"),
                    cutoff=observation.cutoff,
                    plugin_id=plugin_id,
                ),
                None,
                False,
            )
        assert observation.available_at is not None
        assert observation.position_pct is not None
        available_bj = observation.available_at.astimezone(BEIJING)
        received_at = (
            observation.received_at
            if isinstance(observation.received_at, datetime) and observation.received_at.tzinfo is not None
            else eval_at
        )
        return (
            AdviceProgress(
                position_pct=observation.position_pct,
                received_at=received_at,
                next_read_at=eval_at,
                available_at=available_bj,
                snapshot_id=uuid4().hex,
                problem=None,
                cutoff=None,
                plugin_id=plugin_id,
            ),
            available_bj,
            True,
        )

    def read(self, trading_date: date, deadline: datetime) -> AdviceResult:
        """
        按当前时刻推进指定交易日的正式仓位建议读取；已归档时点快照直接按 `as_of >= available_at` 门控回答，否则共享在途读取。

        :param trading_date: 本次交易日，须与当前北京时间自然日一致。
        :param deadline: 调用方等待的绝对截止时刻（不含等号，达到或超过即超时拒绝）。
        :return: 完整仓位建议或附带下次检查时刻的等待结果。
        :raises Rejected: 未选用插件、插件不可用、日期无效、服务已关闭或超时时抛出。
        """
        plugin_id, reader, is_pit, started_at, day_end, caller_cutoff, key = self._prepare_live_request(
            trading_date, deadline
        )
        with self._lock:
            if self._closed:
                raise Rejected(Problem("read_failed", self._closed_reason))
            known = self._resolve_known_snapshot(
                plugin_id, is_pit, trading_date, started_at.astimezone(BEIJING), caller_cutoff
            )
            if known is not None:
                logger.debug("advice.reused", plugin_id=plugin_id, snapshot_id=known.snapshot_id)
                return known
            state = self._store.get_advice_progress(plugin_id, trading_date)
            now, cutoff, window_cutoff = self._effective_cutoff(state, caller_cutoff)
            if state is not None and state.snapshot_id is not None:
                logger.debug("advice.reused", plugin_id=plugin_id, snapshot_id=state.snapshot_id)
                return self._result(plugin_id, trading_date, now, cutoff, state)
            if self._active is not None:
                active_key, future = self._active
                if active_key != key:
                    return AdviceResult(
                        status="pending",
                        plugin_id=plugin_id,
                        trading_date=trading_date,
                        position_pct=None,
                        snapshot_id=None,
                        received_at=now,
                        available_at=None,
                        next_check_at=min(now + timedelta(seconds=_BUSY_RETRY_SECONDS), cutoff),
                        deadline=cutoff,
                        problem=None,
                    )
            elif state is not None and now < state.next_read_at:
                return self._result(plugin_id, trading_date, now, cutoff, state)
            else:
                future = Future()
                self._active = (key, future)
                read_deadline = window_cutoff if window_cutoff is not None else day_end
                Thread(
                    target=logger.wrap(self._fetch),
                    args=(plugin_id, reader, is_pit, trading_date, read_deadline, day_end, state, future),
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
                return AdviceResult(
                    status="pending",
                    plugin_id=plugin_id,
                    trading_date=trading_date,
                    position_pct=None,
                    snapshot_id=None,
                    received_at=started_at,
                    available_at=None,
                    next_check_at=min(now + timedelta(seconds=_BUSY_RETRY_SECONDS), cutoff),
                    deadline=cutoff,
                    problem=None,
                )
        finally:
            with self._lock:
                self._waiting_callers -= 1
        effective_cutoff = min(cutoff, source_end)
        return self._result(plugin_id, trading_date, self.clock.now(), effective_cutoff, state)

    def _fetch(
        self,
        plugin_id: str,
        reader: AdviceCapability,
        is_pit: bool,
        trading_date: date,
        read_deadline: datetime,
        day_end: datetime,
        prior_state: AdviceProgress | None,
        future: Future[tuple[AdviceProgress, datetime]],
    ) -> None:
        reading = True

        def record_failure(failure: UntrustedFailure) -> None:
            if reading and isinstance(failure, Rejected):
                logger.warning("advice.rejected", plugin_id=plugin_id, error_code=failure.problem.code)
            else:
                logger.exception("advice.failed", plugin_id=plugin_id)

        try:
            with UntrustedBoundary(on_failure=record_failure) as boundary:
                observation = reader.read(
                    trading_date,
                    self.clock.now().astimezone(BEIJING),
                    read_deadline,
                    mode="live",
                )
                reading = False
                now = self.clock.now()
                source_end = min(read_deadline, observation.cutoff) if observation.cutoff is not None else read_deadline
                source_end = min(source_end, day_end)
                next_read_at = observation.next_check_at or (now + timedelta(seconds=self._default_retry_seconds))
                late = now >= source_end or (
                    observation.received_at is not None and observation.received_at >= source_end
                )
                prior = prior_state or AdviceProgress(None, None, now, plugin_id=plugin_id)
                state, available_bj, health = self._apply(
                    plugin_id, prior, observation, trading_date, now, next_read_at, late
                )
                self._store.save_advice_progress(plugin_id, trading_date, state)
                self._archive_snapshot(plugin_id, is_pit, trading_date, state, available_bj)
                logger.info(
                    "advice.observed",
                    plugin_id=plugin_id,
                    status=observation.status,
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
                        future.set_exception(Rejected(Problem("read_failed", "仓位建议进度无法读取或保存。")))
        finally:
            if not future.done():
                with self._lock:
                    self._observation = (self.clock.now(), False)
                    if self._active is not None and self._active[1] is future:
                        self._active = None
                    if not future.done():
                        future.set_exception(Rejected(Problem("read_failed", "仓位建议进度无法读取或保存。")))

    def _observe_ephemeral(
        self,
        plugin_id: str,
        reader: AdviceCapability,
        trading_date: date,
        as_of_bj: datetime,
        read_deadline: datetime,
        virtual_cutoff: datetime,
        day_end: datetime,
        prior: AdviceProgress | None,
        *,
        mode: AdviceReadMode,
    ) -> tuple[AdviceProgress, datetime, datetime | None]:
        observation = reader.read(
            trading_date,
            as_of_bj,
            read_deadline,
            mode=mode,
        )
        now = self.clock.now()
        if mode == "replay" and now >= read_deadline:
            raise Rejected(Problem("timeout", "仓位建议响应晚于本次获取截止。"))
        eval_at = as_of_bj if mode == "replay" else now
        source_end = min(virtual_cutoff, observation.cutoff) if observation.cutoff is not None else virtual_cutoff
        source_end = min(source_end, day_end)
        next_read_at = observation.next_check_at or (eval_at + timedelta(seconds=self._default_retry_seconds))
        if mode == "replay":
            late = eval_at >= source_end
        else:
            late = eval_at >= source_end or (
                observation.received_at is not None and observation.received_at >= source_end
            )
        base = prior or AdviceProgress(None, None, eval_at, plugin_id=plugin_id)
        updated, available_bj, health = self._apply(
            plugin_id, base, observation, trading_date, eval_at, next_read_at, late
        )
        if health is not None:
            with self._lock:
                self._observation = (now, health)
        return updated, source_end, available_bj

    def read_ephemeral(
        self,
        trading_date: date,
        deadline: datetime,
        ephemeral: EphemeralAdviceProgress | None = None,
    ) -> AdviceResult:
        """
        试运行专用仓位建议读取：复用已知时点响应与当日进度；新增未完成观测仅写入临时叠层，确认完整后同步归档。
        """
        plugin_id, reader, is_pit, started_at, day_end, caller_cutoff, key = self._prepare_live_request(
            trading_date, deadline
        )
        overlay = ephemeral if ephemeral is not None else EphemeralAdviceProgress()
        with self._lock:
            if self._closed:
                raise Rejected(Problem("read_failed", self._closed_reason))
            known = self._resolve_known_snapshot(
                plugin_id,
                is_pit,
                trading_date,
                started_at.astimezone(BEIJING),
                caller_cutoff,
                ephemeral=overlay,
                key=key,
            )
            if known is not None:
                return known
            state = overlay.get(key)
            if state is None:
                formal = self._store.get_advice_progress(plugin_id, trading_date)
                if formal is not None:
                    state = formal
                    overlay.put(key, formal)
            now, cutoff, _ = self._effective_cutoff(state, caller_cutoff)
            if state is not None and state.snapshot_id is not None:
                return self._result(plugin_id, trading_date, now, cutoff, state)
            self._ephemeral_in_flight += 1

        try:
            with UntrustedBoundary() as boundary:
                updated, source_end, available_bj = self._observe_ephemeral(
                    plugin_id,
                    reader,
                    trading_date,
                    self.clock.now().astimezone(BEIJING),
                    cutoff,
                    cutoff,
                    day_end,
                    state,
                    mode="live",
                )
            if boundary.failure is not None:
                with self._lock:
                    self._observation = (self.clock.now(), False)
                if isinstance(boundary.failure, Rejected):
                    raise boundary.failure
                raise Rejected(Problem("read_failed", "仓位建议响应无效，无法解析建议快照。"))
            overlay.put(key, updated)
            self._archive_snapshot(plugin_id, is_pit, trading_date, updated, available_bj)
            return self._result(plugin_id, trading_date, self.clock.now(), source_end, updated)
        finally:
            with self._lock:
                self._ephemeral_in_flight -= 1
                if self._ephemeral_in_flight == 0:
                    self._lock.notify_all()

    def read_at(
        self,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        ephemeral: EphemeralAdviceProgress | None = None,
        *,
        allow_non_pit: bool = False,
    ) -> AdviceResult:
        """
        历史回测与画布回放专用仓位建议读取：共用统一已知响应通道，按 `as_of >= available_at` 严格门控防穿越。

        当插件声明 `point_in_time=False` 且未显式传入 `allow_non_pit=True` 时拒绝执行。
        """
        plugin_id, reader = self._require_reader()
        if as_of.tzinfo is None:
            raise Rejected(Problem("invalid", "评估时点须包含时区信息。"))
        as_of_bj = as_of.astimezone(BEIJING)
        if trading_date != as_of_bj.date():
            raise Rejected(Problem("invalid", "交易日期与评估时点不一致。"))
        is_pit = self._is_point_in_time(reader)
        if not is_pit and not allow_non_pit:
            raise Rejected(Problem("unsupported", "当前仓位建议插件不支持历史时点还原，无法用于回测。"))
        if self.clock.now() >= deadline:
            raise Rejected(Problem("timeout", "仓位建议获取已截止。"))
        day_end = datetime.combine(trading_date + timedelta(days=1), time(), BEIJING)
        if as_of_bj >= day_end:
            raise Rejected(Problem("timeout", "仓位建议获取已截止。"))
        overlay = ephemeral if ephemeral is not None else EphemeralAdviceProgress()
        key: AdviceProgressKey = (plugin_id, trading_date.isoformat())

        with self._lock:
            if self._closed:
                raise Rejected(Problem("read_failed", self._closed_reason))
            state = overlay.get(key)
            window_cutoff = state.cutoff if state and state.cutoff is not None and as_of_bj < state.cutoff else None
            virtual_cutoff = min(day_end, window_cutoff) if window_cutoff is not None else day_end
            if as_of_bj >= virtual_cutoff:
                raise Rejected(Problem("timeout", "仓位建议获取已截止。"))
            if state is not None and state.snapshot_id is not None:
                return self._result(plugin_id, trading_date, as_of_bj, virtual_cutoff, state)
            if state is not None and as_of_bj < state.next_read_at:
                return self._result(plugin_id, trading_date, as_of_bj, virtual_cutoff, state)
            self._ephemeral_in_flight += 1

        try:
            known = self._resolve_known_snapshot(
                plugin_id,
                is_pit,
                trading_date,
                as_of_bj,
                virtual_cutoff,
                ephemeral=overlay,
                key=key,
            )
            if known is not None:
                return known
            with UntrustedBoundary() as boundary:
                updated, source_end, available_bj = self._observe_ephemeral(
                    plugin_id,
                    reader,
                    trading_date,
                    as_of_bj,
                    deadline,
                    virtual_cutoff,
                    day_end,
                    state,
                    mode="replay",
                )
            if boundary.failure is not None:
                with self._lock:
                    self._observation = (self.clock.now(), False)
                if isinstance(boundary.failure, Rejected):
                    raise boundary.failure
                raise Rejected(Problem("read_failed", "仓位建议响应无效，无法解析建议快照。"))
            overlay.put(key, updated)
            self._archive_snapshot(plugin_id, is_pit, trading_date, updated, available_bj)
            return self._result(plugin_id, trading_date, as_of_bj, source_end, updated)
        finally:
            with self._lock:
                self._ephemeral_in_flight -= 1
                if self._ephemeral_in_flight == 0:
                    self._lock.notify_all()

    def stop_accepting(self) -> None:
        """
        停止接收新的仓位建议读取请求，不阻塞等待当前在途观测结束。
        """
        with self._lock:
            self._closed = True

    def revoke(self, reason: str = "仓位建议插件凭据已清空或已停用，无法继续读取。") -> None:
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
        返回当前是否存在在途正式、试运行或回放外部观测。
        """
        with self._lock:
            return self._active is not None or self._ephemeral_in_flight > 0

    def request_stop(self) -> None:
        """
        通知支持协作停止的底层读取器尽早结束当前外部读取，不阻塞等待。
        """
        if self._reader is None:
            return
        revoke_fn = getattr(self._reader, "revoke", None)
        if callable(revoke_fn):
            revoke_fn()
            return
        stop_fn = getattr(self._reader, "request_stop", None)
        if callable(stop_fn):
            stop_fn()

    def close(self) -> None:
        """
        停止接收新读取、置位底层协作停止信号并等待全部在途观测结束；不关闭外部读取对象自身，便于多能力插件统一收尾。
        """
        with self._lock:
            self._closed = True
            active = self._active
        self.request_stop()
        if active is not None:
            with suppress(Rejected):
                active[1].result()
        with self._lock:
            while self._ephemeral_in_flight > 0:
                self._lock.wait()

    @property
    def waiting_callers(self) -> int:
        """
        返回当前正在共享等待在途仓位建议读取的调用方数量。
        """
        with self._lock:
            return self._waiting_callers

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回最近一次实际外部观测的完成时刻与结果，尚未发生外部读取时为 None。
        """
        with self._lock:
            return self._observation


class AdviceLease:
    """
    单个仓位建议服务代次的固定租约，支持上下文管理与幂等释放。
    """

    def __init__(self, value: AdviceService, release: Callable[[], None]) -> None:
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

    def __enter__(self) -> AdviceService:
        return self.value

    def __exit__(self, *_exc: object) -> None:
        self.release()


class _AdviceSlot:
    def __init__(self, service: AdviceService, release: Callable[[], None] | None) -> None:
        self.service = service
        self._release = release
        self._refs = 1
        self._lock = Lock()

    def retain(self) -> None:
        with self._lock:
            self._refs += 1

    def release(self) -> None:
        final: Callable[[], None] | None = None
        with self._lock:
            self._refs -= 1
            if self._refs == 0:
                final = self._release
                self._release = None
        if final is not None:
            final()


class AdviceRouter:
    """
    稳定的仓位建议路由代理：将读取路由至当前活跃代次，支持轮次固定、原子热切换与凭据撤销。
    """

    def __init__(
        self,
        initial: AdviceService,
        *,
        acquire: Callable[[], Callable[[], None]] | None = None,
    ) -> None:
        self.clock = initial.clock
        self._lock = RLock()
        self._slot = _AdviceSlot(initial, acquire() if acquire is not None else None)

    @property
    def switch_lock(self) -> RLock:
        """
        返回保护仓位建议代次切换的互斥锁。
        """
        return self._lock

    def _acquire_slot(self) -> _AdviceSlot:
        with self._lock:
            slot = self._slot
            slot.retain()
            return slot

    def current_service(self) -> AdviceService:
        """
        返回当前活跃的仓位建议服务实例。
        """
        with self._lock:
            return self._slot.service

    def pin(self) -> AdviceLease:
        """
        固定当前活跃的仓位建议服务实例，直到调用释放为止。
        """
        slot = self._acquire_slot()
        return AdviceLease(slot.service, slot.release)

    @contextmanager
    def _current(self) -> Generator[AdviceService]:
        slot = self._acquire_slot()
        try:
            yield slot.service
        finally:
            slot.release()

    def swap(
        self,
        next_service: AdviceService,
        *,
        acquire: Callable[[], Callable[[], None]] | None = None,
        revoke_previous: bool = False,
    ) -> None:
        """
        原子切换到新的仓位建议服务代次；可选立即撤销旧代次的新读取许可。
        """
        new_release = acquire() if acquire is not None else None
        new_slot = _AdviceSlot(next_service, new_release)
        with self._lock:
            previous = self._slot
            self._slot = new_slot
        if revoke_previous:
            previous.service.revoke()
        previous.release()

    def status(self) -> AdviceCapabilityStatus:
        """
        返回当前活跃仓位建议服务的只读状态快照。
        """
        with self._current() as service:
            return service.status()

    def read(self, trading_date: date, deadline: datetime) -> AdviceResult:
        """
        路由正式仓位建议读取至当前活跃服务代次。
        """
        with self._current() as service:
            return service.read(trading_date, deadline)

    def read_ephemeral(
        self,
        trading_date: date,
        deadline: datetime,
        ephemeral: EphemeralAdviceProgress | None = None,
    ) -> AdviceResult:
        """
        路由试运行仓位建议读取至当前活跃服务代次。
        """
        with self._current() as service:
            return service.read_ephemeral(trading_date, deadline, ephemeral)

    def read_at(
        self,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        ephemeral: EphemeralAdviceProgress | None = None,
        *,
        allow_non_pit: bool = False,
    ) -> AdviceResult:
        """
        路由历史回测或画布回放仓位建议读取至当前活跃服务代次。
        """
        with self._current() as service:
            return service.read_at(trading_date, as_of, deadline, ephemeral, allow_non_pit=allow_non_pit)

    def stop_accepting(self) -> None:
        """
        停止当前活跃仓位建议服务接收新的读取请求。
        """
        with self._lock:
            service = self._slot.service
        service.stop_accepting()

    def revoke(self, reason: str = "仓位建议插件凭据已清空或已停用，无法继续读取。") -> None:
        """
        立即撤销当前活跃仓位建议服务的新读取许可并置位底层协作停止信号。
        """
        with self._lock:
            service = self._slot.service
        service.revoke(reason)

    def close(self) -> None:
        """
        排空并关闭当前活跃仓位建议服务。
        """
        with self._lock:
            slot = self._slot
        slot.service.close()

    def drain(self) -> None:
        """
        排空当前活跃仓位建议服务。
        """
        self.close()

    @property
    def plugin_id(self) -> str | None:
        """
        返回当前活跃仓位建议服务绑定的插件标识；未选用时为 None。
        """
        with self._lock:
            service = self._slot.service
        return service.plugin_id

    @property
    def point_in_time(self) -> bool | None:
        """
        返回当前活跃仓位建议服务是否支持历史时点还原；未选用或不可用时为 None。
        """
        with self._lock:
            service = self._slot.service
        return service.point_in_time

    @property
    def has_in_flight(self) -> bool:
        """
        返回当前活跃仓位建议服务是否存在在途外部读取。
        """
        with self._lock:
            service = self._slot.service
        return service.has_in_flight

    @property
    def waiting_callers(self) -> int:
        """
        返回当前活跃仓位建议服务中等待在途读取的调用方总数。
        """
        with self._lock:
            service = self._slot.service
        return service.waiting_callers

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回当前活跃仓位建议服务最近一次外部观测的完成时刻与结果。
        """
        with self._lock:
            service = self._slot.service
        return service.observation


__all__ = [
    "DEFAULT_RETRY_SECONDS",
    "DEFAULT_WAIT_SECONDS",
    "AdviceLease",
    "AdviceRouter",
    "AdviceService",
]
