"""
APScheduler 内存未来计划；所有业务触发交给同一个共享核心。
"""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import Event, Lock, RLock, Thread

from apscheduler.executors.pool import ThreadPoolExecutor
from apscheduler.schedulers.background import BackgroundScheduler

from contracts.common import Clock, Deadline
from contracts.core import OperationAction, OperationRequest, OperationTrigger
from contracts.errors import ContractViolation, RequestConflict, StorageUnavailable
from contracts.scheduler import ScheduledTrigger, SchedulerCore
from scheduler.config import SchedulerConfig

BEIJING = timezone(timedelta(hours=8))


def next_poll(now: datetime, start_time: str, interval: int) -> datetime:
    """
    取严格未来格点；当天 start 尚未到达时使用 start，窗口末端由消费方排除。
    """
    local = now.astimezone(BEIJING)
    start = datetime.fromisoformat(f"{local.date()}T{start_time}").replace(tzinfo=BEIJING)
    steps = max(0, int((local - start).total_seconds() // interval) + 1)
    return start + timedelta(seconds=steps * interval)


class SchedulerService:
    """
    构造零线程；start 显式开启非 daemon 调度，close 托管直到分派确实退出。
    """

    def __init__(self, core: SchedulerCore, clock: Clock, config: SchedulerConfig | None = None) -> None:
        self._core, self._clock = core, clock
        self._config = config or SchedulerConfig()
        self._lock = RLock()
        self._stop, self._closed = Event(), Event()
        self._scheduler = BackgroundScheduler(
            timezone=BEIJING, daemon=False, executors={"default": ThreadPoolExecutor(1)}
        )
        self._signature: object = None
        self._plans: dict[str, datetime] = {}
        self._sell_signature: object = None
        self._sell_next: datetime | None = None
        self._query_next: datetime | None = None
        self._cleanup: Thread | None = None
        self._shutdown_lock = Lock()
        self._time_identity: object = None

    def rebuild(self) -> None:
        """
        从共享配置查询重排未来，重启或时间恢复均不补跑过去格点。
        """
        with self._lock:
            view = self._core.schedule_view()
            now = view.at.astimezone(BEIJING)
            signature = (now.date(), view.pools, view.state.epoch)
            if signature != self._signature:
                self._plans = {
                    item.pool_id: next_poll(
                        now, item.configuration.polling_start, item.configuration.polling_interval_seconds
                    )
                    for item in view.pools
                    if item.configuration and item.configuration.polling_enabled
                }
                self._signature = signature
            sell_signature = (view.authorization.sell, view.state.settings.sell_interval_seconds, view.state.epoch)
            if sell_signature != self._sell_signature:
                self._sell_next = now + timedelta(seconds=view.state.settings.sell_interval_seconds)
                self._sell_signature = sell_signature
            if self._time_identity != (now.date(), view.state.epoch):
                self._query_next = now + timedelta(seconds=5)
                self._time_identity = (now.date(), view.state.epoch)

    def dispatch(self) -> None:
        """
        先推进未来再提交本轮；迟到 [0,1) 秒可跑，一秒及以后跳过。
        """
        with self._lock:
            if self._stop.is_set():
                return
            view = self._core.schedule_view()
            now = view.at.astimezone(BEIJING)
            if self._signature != (now.date(), view.pools, view.state.epoch):
                self.rebuild()
                return
            self.rebuild()
            triggers = []

            def trigger(
                action: OperationAction, pool_id: str, scheduled: datetime, version: int, generation: int
            ) -> ScheduledTrigger:
                identity = sha256(pool_id.encode("utf-8")).hexdigest()[:16]
                request_id = (
                    f"{action.value}:{identity}:{version}:{generation}:{view.state.epoch}:{scheduled:%Y%m%d%H%M%S}"
                )
                return ScheduledTrigger(
                    OperationRequest(request_id, pool_id, action, OperationTrigger.AUTOMATIC),
                    scheduled,
                    version,
                    generation,
                    view.state.epoch,
                )

            for snapshot in view.pools:
                config = snapshot.configuration
                scheduled = self._plans.get(snapshot.pool_id)
                if config is None or scheduled is None or now < scheduled:
                    continue
                self._plans[snapshot.pool_id] = next_poll(now, config.polling_start, config.polling_interval_seconds)
                if now.strftime("%H:%M:%S") >= f"{config.polling_end}:00" or (now - scheduled).total_seconds() >= 1:
                    continue
                triggers.append(
                    trigger(
                        OperationAction.POOL_POLL,
                        snapshot.pool_id,
                        scheduled,
                        snapshot.version,
                        view.authorization.buy.generation,
                    )
                )
            if self._sell_next and now >= self._sell_next:
                scheduled, self._sell_next = (
                    self._sell_next,
                    now + timedelta(seconds=view.state.settings.sell_interval_seconds),
                )
                if view.authorization.sell.enabled and (now - scheduled).total_seconds() < 1:
                    triggers.extend(
                        trigger(
                            OperationAction.SELL,
                            item.pool_id,
                            scheduled,
                            item.version,
                            view.authorization.sell.generation,
                        )
                        for item in view.pools
                        if item.pool_id in view.holding_pool_ids
                    )
            if self._query_next and now >= self._query_next:
                scheduled, self._query_next = self._query_next, now + timedelta(seconds=5)
                if view.state.settings.order_tracking and (now - scheduled).total_seconds() < 1:
                    triggers.append(trigger(OperationAction.ORDER_QUERY, "", scheduled, 0, 0))
            if triggers and not self._stop.is_set():
                try:
                    self._core.submit_triggers(tuple(triggers))
                except (ContractViolation, RequestConflict, StorageUnavailable):
                    # 本轮结束，下次只检查严格未来，不因准入或提交失败补跑。
                    return

    def start(self) -> None:
        """
        恢复完成后构建未来计划，APScheduler 仅触发公共 dispatch。
        """
        with self._lock:
            if self._scheduler.running:
                return
            if self._stop.is_set():
                raise ContractViolation("调度已关闭，请创建新的运行对象。")
            self.rebuild()
            self._scheduler.add_job(
                self.dispatch,
                "interval",
                seconds=self._config.dispatch_seconds,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=1,
            )
            self._scheduler.start()

    def close(self, deadline: Deadline) -> bool:
        """
        封触发后非 daemon 托管 shutdown；截止只限制等待，不假称已退出。
        """
        self._stop.set()
        with self._shutdown_lock:
            if self._cleanup is None:

                def finish() -> None:
                    if self._scheduler.running:
                        self._scheduler.shutdown(wait=True)
                    with self._lock:
                        self._closed.set()

                self._cleanup = Thread(target=finish, name="scheduler-cleanup", daemon=False)
                self._cleanup.start()
        return self._closed.wait(deadline.remaining(self._clock))
