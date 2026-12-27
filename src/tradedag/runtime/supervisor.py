"""
工作台后台工作线程监督器：统一管理调度循环、账户与原单核对循环、行情撮合事件管道、插件更新检查与线程安全状态回报。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from threading import Event, Lock, Thread
from typing import Literal, Protocol

from tradedag_sdk.types import BEIJING, Clock, Rejected

from tradedag.kernel.errors import UntrustedBoundary, UntrustedFailure
from tradedag.kernel.tx import WriteTx
from tradedag.market.models import MarketUpdate
from tradedag.market.updates import MarketUpdates
from tradedag.platform.db import SQLiteError
from tradedag.platform.events import ChangeFeed
from tradedag.platform.logging import logger
from tradedag.plugin_host.manager import PluginManager
from tradedag.trading.account.reconciliation import AccountCollection
from tradedag.trading.coordinator import TradingCoordinator
from tradedag.trading.execution.service import WorkbenchExecution
from tradedag.trading.models import ServiceStatus

type WorkerName = Literal["scheduler", "reconciliation"]

_SQLITE_BUSY_CODE = 5
_SQLITE_LOCKED_CODE = 6


class WorkflowTickTarget(Protocol):
    """
    后台调度循环依赖的工作流最小驱动协议。
    """

    def tick(self, now: datetime) -> None: ...
    def dispatch_queued_events(self, now: datetime) -> None: ...
    def prune_expired_details(self, now: datetime) -> object: ...


def _is_database_busy(exc: SQLiteError) -> bool:
    code = getattr(exc, "sqlite_errorcode", 0) & 255
    return code in (_SQLITE_BUSY_CODE, _SQLITE_LOCKED_CODE)


def _worker_failure_status(
    worker: str, previous_state: str, failure: UntrustedFailure
) -> tuple[Literal["limited", "failed"], str]:
    if isinstance(failure, Rejected):
        if previous_state != "limited":
            logger.warning("worker.rejected", worker=worker, error_code=failure.problem.code)
        return "limited", "本次动作被拒绝，下周期重新核对"
    if isinstance(failure, SQLiteError):
        if _is_database_busy(failure):
            if previous_state != "limited":
                logger.warning("worker.busy", worker=worker)
            return "limited", "数据库暂时被锁，下周期读取最新状态"
        logger.exception("worker.failed", worker=worker)
        return "failed", "数据库异常，后台任务已停止，请检查现场"
    logger.exception("worker.failed", worker=worker)
    return "failed", "后台任务异常停止，请检查现场"


class WorkerSupervisor:
    """
    显式管理工作台后台线程生命周期、行情到模拟撮合再到工作流事件的管道衔接，以及线程安全的状态回报。
    """

    def __init__(
        self,
        *,
        clock: Clock,
        workflows: WorkflowTickTarget,
        execution: WorkbenchExecution,
        collection: AccountCollection,
        coordinator: TradingCoordinator,
        market_updates: MarketUpdates,
        feed: ChangeFeed,
        plugin_manager: PluginManager | None = None,
        auto_check_updates: bool = False,
        update_check_interval: float = 3600.0,
        scheduler_interval: float = 0.25,
        reconciliation_interval: float = 5.0,
        scheduler_wake: Event | None = None,
        reconciliation_wake: Event | None = None,
    ) -> None:
        self._clock = clock
        self._workflows = workflows
        self._execution = execution
        self._collection = collection
        self._coordinator = coordinator
        self._market_updates = market_updates
        self._feed = feed
        self._plugin_manager = plugin_manager
        self._auto_check_updates = auto_check_updates
        self._update_check_interval = update_check_interval
        self._scheduler_interval = scheduler_interval
        self._reconciliation_interval = reconciliation_interval
        self._scheduler_wake = scheduler_wake if scheduler_wake is not None else Event()
        self._reconciliation_wake = reconciliation_wake if reconciliation_wake is not None else Event()
        self._stop = Event()
        self._lock = Lock()
        self._workers: dict[WorkerName, ServiceStatus] = {
            "scheduler": ServiceStatus(
                service="scheduler", state="unknown", reason="尚未执行周期任务", checked_at=None
            ),
            "reconciliation": ServiceStatus(
                service="reconciliation", state="unknown", reason="尚未执行周期任务", checked_at=None
            ),
        }
        self._threads: list[tuple[Thread, Event, float | None]] = []
        self._last_prune_day: date = clock.now().astimezone(BEIJING).date()
        self._market_updates.bind(self._execution.market_demands, self._consume_market_update)

    @property
    def scheduler_wake(self) -> Event:
        """
        返回调度循环唤醒事件，供事件入队后即时触发派发。
        """
        return self._scheduler_wake

    @property
    def reconciliation_wake(self) -> Event:
        """
        返回核对循环唤醒事件，供已授权计划与终端切换事件即时触发。
        """
        return self._reconciliation_wake

    def _consume_market_update(self, tx: WriteTx, update: MarketUpdate) -> None:
        self._execution.consume_market_update(tx, update)

    def start(self) -> None:
        """
        启动调度、账户核对及可选的 Git 插件更新后台线程。
        """
        self._reconciliation_wake.set()
        for name, action, seconds, wake in (
            ("scheduler", self._tick_scheduler, self._scheduler_interval, self._scheduler_wake),
            ("reconciliation", self._tick_reconciliation, self._reconciliation_interval, self._reconciliation_wake),
        ):
            worker = Thread(
                target=self._run_periodically,
                args=(name, action, seconds, wake),
                name="workbench-" + name,
            )
            worker.start()
            self._threads.append((worker, wake, None))
        if self._auto_check_updates and self._plugin_manager is not None and self._plugin_manager.store is not None:
            updater = Thread(
                target=self._check_updates_loop,
                name="workbench-plugin-updates",
                daemon=True,
            )
            updater.start()
            self._threads.append((updater, self._stop, 1.0))

    def stop(self) -> None:
        """
        幂等停止所有后台工作线程并等待其安全退出。
        """
        self._stop.set()
        self._scheduler_wake.set()
        self._reconciliation_wake.set()
        for thread, wake, timeout in reversed(self._threads):
            wake.set()
            thread.join(timeout=timeout)
        self._threads.clear()

    def worker_status(self) -> tuple[ServiceStatus, ...]:
        """
        线程安全地返回调度与账户核对后台工作线程的当前状态快照。
        """
        with self._lock:
            result = dict(self._workers)
        status = result["reconciliation"]
        if status.state == "failed":
            return tuple(result.values())
        checked_at, reason = self._collection.status_evidence()
        if reason:
            result["reconciliation"] = ServiceStatus(
                service="reconciliation",
                state="limited",
                reason=reason,
                checked_at=status.checked_at,
            )
        elif checked_at is not None:
            result["reconciliation"] = status.model_copy(
                update={"state": "available", "reason": None, "checked_at": checked_at}
            )
        elif status.state == "available":
            result["reconciliation"] = status.model_copy(
                update={"state": "unknown", "reason": "等待账户活动采集与核对"}
            )
        return tuple(result.values())

    def _run_periodically(
        self,
        name: WorkerName,
        action: Callable[[], datetime | Literal["idle"] | None],
        seconds: float,
        wake: Event,
    ) -> None:
        while not self._stop.is_set():
            wake.wait(seconds)
            wake.clear()
            if self._stop.is_set():
                return
            state: Literal["available", "idle", "limited", "failed"] = "available"
            reason: str | None = None
            checked_at: datetime | None = None
            failure_status: tuple[Literal["limited", "failed"], str] | None = None

            def record_failure(failure: UntrustedFailure) -> None:
                nonlocal failure_status
                with self._lock:
                    prev_state = self._workers[name].state
                failure_status = _worker_failure_status(name, prev_state, failure)

            with UntrustedBoundary(on_failure=record_failure, catch_system_exit=False) as boundary:
                outcome = action()
                checked_at = outcome if isinstance(outcome, datetime) else None
                if outcome == "idle":
                    state, reason = "idle", "暂无核对任务"
            if boundary.failure is not None:
                assert failure_status is not None
                state, reason = failure_status
            next_status = ServiceStatus(
                service=name,
                state=state,
                reason=reason,
                checked_at=checked_at,
            )
            with self._lock:
                previous = self._workers.get(name)
                self._workers[name] = next_status
            if previous is None or (previous.state, previous.reason) != (next_status.state, next_status.reason):
                self._feed.publish(("status",))
            if state == "failed":
                return

    def _tick_scheduler(self) -> datetime:
        now = self._clock.now()
        today = now.astimezone(BEIJING).date()
        if today != self._last_prune_day:
            self._workflows.prune_expired_details(now)
            self._last_prune_day = today
        self._execution.settle_simulated_sessions(now)
        if (
            self._execution.has_simulated_work()
            or self._collection.lifecycle_due(now)
            or self._execution.resource_retry_due(now)
            or self._collection.tracking_due(now)
        ):
            self._reconciliation_wake.set()
        self._workflows.tick(now)
        self._execution.expire_due_plans(now)
        self._market_updates.tick(now)
        self._workflows.dispatch_queued_events(now)
        return now

    def _tick_reconciliation(self) -> datetime | Literal["idle"] | None:
        self._coordinator.retry_simulated_plans()
        lifecycle = self._collection.run_lifecycle(self._clock.now())
        if lifecycle is not None:
            self._feed.publish(("status",))
        tracking = self._collection.tracking_due(self._clock.now())
        if not (tracking or self._execution.has_pending_work()):
            return "idle" if lifecycle is None else lifecycle.checked_at
        retry_first = tracking and self._execution.resource_retry_due(self._clock.now())
        if tracking and not retry_first:
            self._coordinator.collect()
        self._coordinator.retry_authorized_plans()
        if retry_first:
            self._coordinator.collect()
        return lifecycle.checked_at if lifecycle is not None else None

    def _check_updates_loop(self) -> None:
        assert self._plugin_manager is not None
        while not self._stop.is_set():
            with UntrustedBoundary(
                on_failure=lambda _: logger.warning("plugin.update_check_failed"),
                catch_system_exit=False,
            ):
                updates = self._plugin_manager.check_git_updates()
                if any(value is not None for value in updates.values()):
                    self._feed.publish(("status",))
            self._stop.wait(self._update_check_interval)


__all__ = [
    "WorkerName",
    "WorkerSupervisor",
    "WorkflowTickTarget",
]
