"""
托管 SDK 串行调用；超时仅终止等待，在途工作继续持锁，关闭不得假退出。
"""

from _thread import LockType
from collections.abc import Callable
from threading import Event, Lock, Thread
from typing import TypeVar

from contracts.common import Clock, Deadline

T = TypeVar("T")


class SerialResource:
    """
    构造不启动线程；锁可由 BaoStock 全局会话共享，关闭失败可重复等待。
    """

    def __init__(self, clock: Clock, gate: LockType | None = None) -> None:
        self.clock = clock
        self.gate = gate if gate is not None else Lock()
        self.closing = False
        self.closed = False

    def run(self, work: Callable[[], T], deadline: Deadline, *, closing: bool = False) -> T:
        """
        排队和工作共用 deadline；等待超时不会释放工作线程所持资源。
        """
        deadline.check(self.clock)
        if self.closing and not closing:
            raise RuntimeError("行情资源正在关闭")
        if not self.gate.acquire(timeout=deadline.remaining(self.clock)):
            raise TimeoutError("行情串行资源等待超时")
        try:
            deadline.check(self.clock)
            if self.closing and not closing:
                raise RuntimeError("行情资源正在关闭")
        except BaseException:
            self.gate.release()
            raise
        done = Event()
        values: list[T] = []
        errors: list[BaseException] = []

        def execute() -> None:
            try:
                deadline.check(self.clock)
                values.append(work())
            except BaseException as error:  # noqa: BLE001 — 跨线程转交原异常，finally 仍须释放资源。
                errors.append(error)
            finally:
                self.gate.release()
                done.set()

        worker = Thread(target=execute, name="market-sdk", daemon=False)
        try:
            worker.start()
        except BaseException:
            self.gate.release()
            raise
        if not done.wait(deadline.remaining(self.clock)):
            raise TimeoutError("行情调用超时，资源仍由在途工作持有")
        deadline.check(self.clock)
        if errors:
            raise errors[0]
        return values[0]

    def close(self, work: Callable[[], None], deadline: Deadline) -> bool:
        """
        返回真仅表示实际关闭完成；失败或在途超时保持关闭中，禁止新查询。
        """
        self.closing = True
        if self.closed:
            return True

        def finish() -> None:
            if not self.closed:
                work()
                self.closed = True

        try:
            self.run(finish, deadline, closing=True)
        except Exception:  # noqa: BLE001 — 关闭失败明确返回假，资源仍处于关闭中。
            return False
        return self.closed
