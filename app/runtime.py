"""
显式启动、恢复、单核心后台与安全关闭；构造不取得资源或启动工作。
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from threading import Condition, Event, RLock, Thread

from app.config import LocalConfiguration
from app.data_directory import DataDirectory
from app.maintenance import MaintenanceService, backup_directory
from app.permissions import restrict_to_current_user
from app.startup import prepare_directory
from app.supervisor import Supervisor
from contracts.common import Clock, Deadline
from contracts.core import Core
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.lifecycle import RuntimeStatus, RuntimeStorage, TriggerService
from core.send_gate import SynchronizedSendGate
from storage.sqlite.backups import BackupManifest

Assembly = Callable[[LocalConfiguration, RuntimeStorage, Clock, SynchronizedSendGate, Supervisor], Core]
TriggerFactory = Callable[[Core, Clock], TriggerService]


class Runtime:
    """
    所有入口持有同一个 core；close 到期返回假并继续托管资源和锁。
    """

    def __init__(
        self,
        directory: Path,
        *,
        assemble: Assembly | None = None,
        clock: Clock | None = None,
        triggers: TriggerFactory | None = None,
    ) -> None:
        from app.assembly import SystemClock, assemble_modules
        from scheduler.service import SchedulerService

        self._directory = directory
        self._assemble = assemble or assemble_modules
        self._clock = clock or SystemClock()
        self._trigger_factory = triggers or SchedulerService
        self._trigger: TriggerService | None = None
        self._core: Core | None = None
        self._storage: RuntimeStorage | None = None
        self._configuration: LocalConfiguration | None = None
        self._lock_directory: DataDirectory | None = None
        self._supervisor = Supervisor(self._clock)
        self._gate = SynchronizedSendGate()
        self._stop = Event()
        self._finished = Event()
        self._state = "created"
        self._mutex = RLock()
        self._requests = Condition(self._mutex)
        self._active_requests = 0
        self._cleanup: Thread | None = None
        self._close_deadline: Deadline | None = None
        self._restore_result: str | None = None
        self._restore_finished = Event()
        self._close_after_restore = False

    @property
    def core(self) -> Core:
        """
        返回唯一核心入口；恢复完成前不开放。
        """
        if self._core is None or self._state in ("created", "starting", "failed"):
            raise ContractViolation("核心入口尚未启动。")
        return self._core

    def status(self) -> RuntimeStatus:
        """
        返回生命周期和真实未完成资源的脱敏视图。
        """
        return RuntimeStatus(
            self._state, self._state == "running", self._supervisor.unfinished(), self._supervisor.errors()
        )

    @contextmanager
    def management_request(self) -> Generator[bool]:
        """
        记录已放行的 HTTP 业务请求，维护开始后不再放行新请求。
        """
        with self._requests:
            admitted = self._state == "running"
            if admitted:
                self._active_requests += 1
        try:
            yield admitted
        finally:
            if admitted:
                with self._requests:
                    self._active_requests -= 1
                    self._requests.notify_all()

    def create_backup(self) -> tuple[str, BackupManifest]:
        """
        在运行目录锁内创建并校验已提交数据的备份。
        """
        with self._mutex:
            if self._state != "running" or self._lock_directory is None:
                raise ContractViolation("运行核心未就绪，无法创建备份。")
            return MaintenanceService().backup_running(self._lock_directory.path)

    def list_backups(self) -> list[tuple[str, BackupManifest]]:
        """
        列出当前数据目录内经校验的备份。
        """
        with self._mutex:
            if self._state != "running" or self._lock_directory is None:
                raise ContractViolation("运行核心未就绪，无法查找备份。")
            return MaintenanceService().list_backups(self._lock_directory.path)

    def restore_backup(self, backup_id: str) -> str:
        """
        以同一目录锁完成收尾、关闭存储及恢复；无论结果均不重启核心。
        """
        with self._mutex:
            if self._state != "running" or self._lock_directory is None:
                raise ContractViolation("运行核心未就绪，无法恢复备份。")
            backup_directory(self._lock_directory.path, backup_id)
            self._state = "restoring"
            self._begin_cleanup(Deadline(self._clock.monotonic() + 5), backup_id)
        self._restore_finished.wait()
        if self._restore_result is None:
            raise StorageUnavailable("恢复失败，当前运行已停止；请检查本机备份、现场及维护标记。")
        return self._restore_result

    def start(self) -> LocalConfiguration:
        """
        锁内判定目录并验证配置和数据库，恢复核心及调度后返回本次生效配置。
        """
        from storage.sqlite.repositories import SQLiteStorage

        with self._mutex:
            if self._state == "running":
                assert self._configuration is not None
                return self._configuration
            if self._state != "created":
                raise ContractViolation("运行对象不可重新启动，请创建新实例。")
            self._state = "starting"
            try:
                self._lock_directory = DataDirectory(self._directory)
                self._lock_directory.acquire()
                config = prepare_directory(self._lock_directory)
                restrict_to_current_user(config.directory)
                restrict_to_current_user(config.directory / "config.toml")
                self._storage = SQLiteStorage.open(config.directory)
                self._core = self._assemble(config, self._storage, self._clock, self._gate, self._supervisor)
                self._core.prepare_recovery()
                self._supervisor.start_services(Deadline(self._clock.monotonic() + config.operation_timeout_seconds))
                self._supervisor.launch("core-worker", self._work)
                if self._trigger_factory is not None:
                    self._trigger = self._trigger_factory(self._core, self._clock)
                    self._trigger.start()
                self._configuration = config
                self._state = "running"
                return config
            except Exception as exc:  # noqa: BLE001 — 生命周期边界必须尝试全部清理并脱敏，不丢失资源保护。
                self._state = "failed"
                self._supervisor.error("启动")
                self.close(Deadline(self._clock.monotonic() + 1))
                if self._storage is None and isinstance(exc, (ContractViolation, StorageUnavailable)):
                    raise ContractViolation(f"运行启动失败：{exc}") from None
                raise ContractViolation("运行启动失败，请检查本机配置、版本和脱敏运行状态。") from None

    def _work(self) -> None:
        assert self._core is not None
        while not self._stop.is_set():
            try:
                self._core.run_next()
            except Exception:  # noqa: BLE001 — 单任务失败只记录脱敏错误；已出队任务不重新入队或重发。
                self._supervisor.error("核心任务")
            if self._storage is not None:
                try:
                    self._supervisor.save_late(self._core, self._storage)
                except Exception:  # noqa: BLE001 — 暂时存储故障保留迟到证据，下一轮继续托管。
                    self._supervisor.error("迟到证据保存")
            self._stop.wait(0.01)

    def close(self, deadline: Deadline) -> bool:
        """
        总截止不逐段重置；封入口后启动同一次非 daemon 收尾，实际退出后才释放锁。
        """
        with self._mutex:
            if self._finished.is_set():
                return True
            if self._state == "restoring":
                self._close_after_restore = True
            elif self._state in ("restored", "restore_failed"):
                self._release_directory()
            elif self._cleanup is None:
                self._state = "closing"
                self._begin_cleanup(deadline)
        return self._finished.wait(deadline.remaining(self._clock))

    def _begin_cleanup(self, deadline: Deadline, restore_id: str | None = None) -> None:
        self._gate.stop()
        if self._core is not None:
            self._core.stop_accepting()
        self._stop.set()
        self._close_deadline = deadline
        self._cleanup = Thread(target=self._finish, args=(restore_id,), name="runtime-cleanup", daemon=False)
        self._cleanup.start()

    def _release_directory(self) -> None:
        if self._lock_directory is not None:
            self._lock_directory.close()
        self._state = "closed"
        self._finished.set()

    def _finish(self, restore_id: str | None) -> None:
        pending_interrupted = self._core is None
        trigger_closed = self._trigger is None
        authorization_closed: bool | None = None
        while True:
            # 返回调用预算耗尽后继续托管；每轮只等待短时间，不重启已关闭资源。
            assert self._close_deadline is not None
            deadline = (
                self._close_deadline
                if self._close_deadline.remaining(self._clock) > 0
                else Deadline(self._clock.monotonic() + 0.1)
            )
            if not trigger_closed and self._trigger is not None:
                try:
                    trigger_closed = self._trigger.close(deadline)
                except Exception:  # noqa: BLE001 — 生命周期边界必须尝试全部清理并脱敏，不丢失资源保护。
                    self._supervisor.error("调度停止")
            if not pending_interrupted and self._core is not None:
                try:
                    self._core.interrupt_pending()
                    pending_interrupted = True
                except Exception:  # noqa: BLE001 — 生命周期边界必须尝试全部清理并脱敏，不丢失资源保护。
                    self._supervisor.error("排队中断")
            workers_closed = self._supervisor.wait_workers(deadline)
            if self._core is not None:
                workers_closed = workers_closed and self._core.wait_idle(deadline)
            with self._requests:
                requests_closed = self._requests.wait_for(
                    lambda: not self._active_requests, deadline.remaining(self._clock)
                )
            if workers_closed and pending_interrupted and requests_closed:
                resources_closed = self._supervisor.close_resources(deadline)
                evidence_saved = True
                if self._core is not None and self._storage is not None:
                    try:
                        evidence_saved = self._supervisor.save_late(self._core, self._storage)
                    except Exception:  # noqa: BLE001 — 生命周期边界必须尝试全部清理并脱敏，不丢失资源保护。
                        self._supervisor.error("迟到证据收尾")
                        evidence_saved = False
                if resources_closed and evidence_saved and trigger_closed:
                    if restore_id is not None and authorization_closed is None:
                        try:
                            assert self._core is not None
                            self._core.prepare_recovery()
                        except Exception:  # noqa: BLE001 — 授权未能可靠关闭时禁止替换现场。
                            self._supervisor.error("恢复前关闭授权")
                            authorization_closed = False
                        else:
                            authorization_closed = True
                    try:
                        if self._storage is not None:
                            self._storage.close()
                            self._storage = None
                        if restore_id is None:
                            self._release_directory()
                    except Exception:  # noqa: BLE001 — 生命周期边界必须尝试全部清理并脱敏，不丢失资源保护。
                        self._supervisor.error("存储及目录锁关闭")
                    else:
                        if restore_id is not None:
                            self._finish_restore(restore_id, authorization_closed is True)
                        return
            Event().wait(0.02)

    def _finish_restore(self, backup_id: str, authorization_closed: bool) -> None:
        assert self._lock_directory is not None and self._storage is None
        if authorization_closed:
            try:
                self._restore_result = MaintenanceService().restore_running(self._lock_directory.path, backup_id)
            except Exception:  # noqa: BLE001 — 维护失败不重新开放入口，公开结果不回显异常内容。
                self._supervisor.error("备份恢复")
        with self._mutex:
            self._state = "restored" if self._restore_result is not None else "restore_failed"
            self._restore_finished.set()
            if self._close_after_restore:
                self._release_directory()
