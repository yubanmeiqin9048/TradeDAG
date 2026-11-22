"""
来源与行情各持有一个实际请求槽。调用者停止等待不取消原生调用，也不释放它的槽。
"""

from collections.abc import Callable
from concurrent.futures import Future
from datetime import datetime
from threading import Lock, Thread
from time import monotonic

import httpx
from eltdx.exceptions import ResponseTimeoutError, TransportError

from contracts.common import Clock
from contracts.workbench.common import Problem, Rejected


def _timeout() -> Rejected:
    return Rejected(Problem("timeout", "数据读取已截止。"))


class Budget:
    """
    同一次读取共用原墙钟截止与单调预算，排队、分页和最多一次网络错误重试均计时。
    """

    def __init__(self, clock: Clock, deadline: datetime, seconds: float) -> None:
        self.clock = clock
        self.deadline = deadline
        duration = min(seconds, (deadline - clock.now()).total_seconds())
        self._end = clock.monotonic() + duration
        self._wait_end = monotonic() + duration

    def remaining(self) -> float:
        """
        返回可用于实际传输或等候的剩余秒数；等于零即拒收。
        """
        left = min(
            (self.deadline - self.clock.now()).total_seconds(),
            self._end - self.clock.monotonic(),
            self._wait_end - monotonic(),
        )
        if left <= 0:
            raise _timeout()
        return left

    def read[T](self, operation: Callable[[], T]) -> T:
        """
        单个原生读取最多重试一次，协议错误不重试且不传播地址、内容或凭据。
        """
        for attempt in range(2):
            self.remaining()
            try:
                value = operation()
            except (
                httpx.NetworkError,
                httpx.TimeoutException,
                httpx.RemoteProtocolError,
                TransportError,
                OSError,
            ) as exc:
                self.remaining()
                if not attempt:
                    continue
                if isinstance(exc, (httpx.TimeoutException, ResponseTimeoutError, TimeoutError)):
                    raise _timeout() from None
                raise Rejected(Problem("read_failed", "上游数据读取失败。")) from None
            self.remaining()
            return value
        raise AssertionError


class RequestSlot:
    """
    仅给已取得槽的工作启动线程；未获准的调用不排入后台任务队列。
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._slot = Lock()
        self.observation: tuple[datetime, bool] | None = None

    def drain(self) -> None:
        """
        宿主停止接收后等待实际传输退出，而非仅等待调用方超时。
        """
        with self._slot:
            pass

    def run[T](self, deadline: datetime, operation: Callable[[Budget], T], *, seconds: float = 15) -> T:
        """
        有限等待；只有实际工作退出才释放槽，迟到的返回值不交付。
        """
        budget = Budget(self.clock, deadline, seconds)
        if not self._slot.acquire(timeout=budget.remaining()):
            raise _timeout()
        done: Future[T] = Future()

        def work() -> None:
            try:
                budget.remaining()
                value = operation(budget)
                budget.remaining()
                self.observation = (self.clock.now(), True)
                done.set_result(value)
            except Rejected as exc:
                self.observation = (self.clock.now(), False)
                done.set_exception(exc)
            except Exception:  # noqa: BLE001 — 线程边界必须唤醒等待方，并屏蔽 SDK、传输及响应中的敏感信息。
                self.observation = (self.clock.now(), False)
                done.set_exception(Rejected(Problem("read_failed", "上游响应无法读取。")))
            finally:
                self._slot.release()

        Thread(target=work, daemon=True).start()
        try:
            value = done.result(timeout=budget.remaining())
        except TimeoutError:
            raise _timeout() from None
        budget.remaining()
        return value
