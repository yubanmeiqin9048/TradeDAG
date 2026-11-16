"""
托管必要后台与模块底层退出；资源未退或证据未保存时保留保护。
"""

from collections.abc import Callable
from dataclasses import dataclass
from threading import RLock, Thread

from contracts.common import Clock, Deadline
from contracts.core import Core, account_query_ids
from contracts.storage import Storage
from contracts.terminal import LateEvidence, Terminal


@dataclass
class _Resource:
    name: str
    close: Callable[[Deadline], bool]
    closed: bool = False
    start: Callable[[Deadline], None] | None = None


class Supervisor:
    """
    模块 close 必须以真实底层退出为依据；本类不发送业务动作或创建第二队列。
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._lock = RLock()
        self._resources: list[_Resource] = []
        self._workers: list[tuple[str, Thread]] = []
        self._errors: list[str] = []
        self._terminal: Terminal | None = None
        self._late: list[LateEvidence] = []

    def acquire(
        self,
        name: str,
        close: Callable[[Deadline], bool],
        *,
        start: Callable[[Deadline], None] | None = None,
    ) -> None:
        """
        取得资源后立即登记，部分构造失败也能逆序清理。
        """
        with self._lock:
            self._resources.append(_Resource(name, close, start=start))

    def start_services(self, deadline: Deadline) -> None:
        """
        连接失败只记录受影响能力；不让外部来源故障阻断管理恢复入口。
        """
        for resource in self._resources:
            if resource.start is not None:
                try:
                    resource.start(deadline)
                except Exception:  # noqa: BLE001 — 模块边界只记录脱敏失败并保持管理可用。
                    self.error(resource.name)

    def observe_terminal(self, terminal: Terminal) -> None:
        """
        保留同一终端的迟到证据入口，不构造独立账户来源。
        """
        self._terminal = terminal

    def launch(self, name: str, work: Callable[[], None]) -> Thread:
        """
        显式启动非 daemon 必要后台，异常保存脱敏状态。
        """

        def run() -> None:
            try:
                work()
            except Exception:  # noqa: BLE001 — 生命周期边界必须尝试全部清理并脱敏，不丢失资源保护。
                self.error(name)

        worker = Thread(target=run, name=name, daemon=False)
        with self._lock:
            self._workers.append((name, worker))
        try:
            worker.start()
        except Exception:
            with self._lock:
                self._workers.remove((name, worker))
            raise
        return worker

    def error(self, stage: str) -> None:
        """
        只记录调用方提供的阶段名，不读取外部异常或秘密。
        """
        with self._lock:
            message = f"{stage}：工作或清理失败，尚未安全关闭。"
            if message not in self._errors:
                self._errors.append(message)

    def wait_workers(self, deadline: Deadline) -> bool:
        """
        所有后台共用同一截止；线程退出仍须继续检查模块底层。
        """
        with self._lock:
            workers = tuple(self._workers)
        for _, worker in workers:
            worker.join(deadline.remaining(self.clock))
        return all(not worker.is_alive() for _, worker in workers)

    def close_resources(self, deadline: Deadline) -> bool:
        """
        每轮逆序尝试全部未关闭资源，单项失败不跳过其余项。
        """
        for resource in reversed(self._resources):
            if resource.closed:
                continue
            try:
                resource.closed = resource.close(deadline)
            except Exception:  # noqa: BLE001 — 生命周期边界必须尝试全部清理并脱敏，不丢失资源保护。
                self.error(resource.name)
        return all(resource.closed for resource in self._resources)

    def save_late(self, core: Core, storage: Storage) -> bool:
        """
        迟到证据按已保存原动作反查任务；保存失败保留内存证据并重试，不续发。
        """
        if self._terminal is not None:
            self._late.extend(self._terminal.drain_late_evidence())
        for evidence in tuple(self._late):
            matches = []
            for task in storage.tasks():
                ids = (
                    {order.order_id for order in task.orders}
                    if evidence.operation == "submit"
                    else {action.request.action_id for order in task.orders for action in order.cancel_actions}
                    if evidence.operation == "cancel"
                    else {item.request.request_id for item in task.queries} | set(account_query_ids(task))
                )
                if evidence.request_id in ids:
                    matches.append(task.request.request_id)
            if (
                evidence.operation == "query"
                and any(item.request.request_id == evidence.request_id for item in storage.get_recovery().observations)
                and evidence.request_id not in matches
            ):
                matches.append(evidence.request_id)
            if len(matches) != 1:
                self.error("迟到证据原动作关联")
                continue
            try:
                core.save_late_evidence(matches[0], evidence)
            except Exception:  # noqa: BLE001 — 生命周期边界必须尝试全部清理并脱敏，不丢失资源保护。
                self.error("迟到证据可靠保存")
            else:
                self._late.remove(evidence)
        return not self._late

    def unfinished(self) -> tuple[str, ...]:
        """
        合并后台、底层资源及未可靠保存证据，不以单个任务退出代替全部退出。
        """
        with self._lock:
            return (
                tuple(name for name, worker in self._workers if worker.is_alive())
                + tuple(resource.name for resource in self._resources if not resource.closed)
                + (("迟到证据",) if self._late else ())
            )

    def errors(self) -> tuple[str, ...]:
        """
        返回脱敏失败事实，成功重试不抹去曾发生的失败。
        """
        with self._lock:
            return tuple(self._errors)
