"""
来源与行情各持有一个实际请求槽。调用者停止等待不取消原生调用，也不释放它的槽。
"""

from collections.abc import Callable
from concurrent.futures import Future
from contextvars import ContextVar
from datetime import datetime
from queue import Queue
from threading import Lock, Thread
from typing import Any

import httpx2
from eltdx import TdxClient
from eltdx.exceptions import ResponseTimeoutError, TransportError
from eltdx.hosts import DEFAULT_HOSTS, resolve_hosts
from eltdx.transport import SocketTransport

from contracts.common import Clock, Problem, Rejected

from .reader import StopSignal


def _timeout() -> Rejected:
    return Rejected(Problem("timeout", "数据读取已截止。"))


class Budget:
    """
    同一次读取共用一个单调截止，排队、分页和最多一次网络错误重试均计时。
    截止只限制何时停止发起或等待读取；已经成功返回的值直接交付，新鲜度由缓存复用规则约束。
    """

    def __init__(self, clock: Clock, deadline: datetime, seconds: float, *, stop: StopSignal | None = None) -> None:
        self.clock = clock
        self._end = clock.monotonic() + min(seconds, (deadline - clock.now()).total_seconds())
        self._stop = stop

    def remaining(self) -> float:
        """
        返回可用于实际传输或等候的剩余秒数；等于零或已停止即拒收。
        """
        if self._stop is not None and self._stop.is_set():
            raise _timeout()
        left = self._end - self.clock.monotonic()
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
                return operation()
            except (
                httpx2.NetworkError,
                httpx2.TimeoutException,
                httpx2.RemoteProtocolError,
                TransportError,
                OSError,
            ) as exc:
                if attempt:
                    if isinstance(exc, (httpx2.TimeoutException, ResponseTimeoutError, TimeoutError)):
                        raise _timeout() from None
                    raise Rejected(Problem("read_failed", "上游数据读取失败。")) from None
        raise AssertionError


_REQUEST_TIMEOUT = 4.0
_active_budget: ContextVar[Budget | None] = ContextVar("workbench_request_budget", default=None)


class _BudgetSocket:
    """
    复用固定超时的原生连接；仅在未建连或传输异常时重连，不因剩余预算缩短主动拆链重做 DNS。
    """

    def __init__(self, server: str) -> None:
        self._hosts = (server,) if server else DEFAULT_HOSTS
        self._socket: SocketTransport | None = None

    def _for_request(self) -> SocketTransport:
        if self._socket is not None:
            return self._socket
        endpoints = resolve_hosts(self._hosts)
        if (budget := _active_budget.get()) is not None:
            budget.remaining()
        addresses = [f"[{e.address}]:{e.port}" if ":" in e.address else f"{e.address}:{e.port}" for e in endpoints]
        if not addresses:
            raise ValueError("未解析到行情地址。")
        self._socket = SocketTransport(hosts=addresses, timeout=_REQUEST_TIMEOUT, heartbeat_interval=None)
        return self._socket

    def execute(self, command: int, payload: dict[str, Any] | None = None) -> Any:
        socket = self._for_request()
        try:
            return socket.execute(command, payload)
        except (TransportError, OSError):
            self.close()
            raise

    def connect(self) -> None:
        try:
            self._for_request().connect()
        except (TransportError, OSError):
            self.close()
            raise

    def close(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None

    def request(self, command: str) -> str:
        try:
            return self._for_request().request(command)
        except (TransportError, OSError):
            self.close()
            raise

    def poll_push(self, timeout: float | None = 0.0, *, parse: bool = False) -> Any:
        return self._socket.poll_push(timeout, parse=parse) if self._socket is not None else None


def native_client(server: str) -> TdxClient:
    """
    创建复用长连接的行情客户端；不探测主机、不启动心跳。
    """
    return TdxClient(transport=_BudgetSocket(server), probe_hosts=False, heartbeat_interval=None)


class RequestSlot:
    """
    复用单一常驻工作线程串行执行实际网络读取；未获准的调用不排入后台队列。
    """

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self._slot = Lock()
        self._queue: Queue[tuple[Budget, Callable[[Budget], Any], Future[Any]] | None] = Queue(maxsize=1)
        self._worker: Thread | None = None
        self.observation: tuple[datetime, bool] | None = None

    def _loop(self) -> None:
        while (item := self._queue.get()) is not None:
            budget, operation, done = item
            token = _active_budget.set(budget)
            try:
                value = operation(budget)
                self.observation = (self.clock.now(), True)
                done.set_result(value)
            except Rejected as exc:
                self.observation = (self.clock.now(), False)
                done.set_exception(exc)
            except Exception:  # noqa: BLE001 — 线程边界必须唤醒等待方，并屏蔽 SDK、传输及响应中的敏感信息。
                self.observation = (self.clock.now(), False)
                done.set_exception(Rejected(Problem("read_failed", "上游响应无法读取。")))
            finally:
                _active_budget.reset(token)
                self._slot.release()

    def drain(self) -> None:
        """
        宿主停止接收后等待实际传输退出并回收工作线程，而非仅等待调用方超时。
        """
        with self._slot:
            worker = self._worker
            if worker is not None:
                self._queue.put(None)
                self._worker = None
        if worker is not None:
            worker.join()

    def run[T](
        self,
        deadline: datetime,
        operation: Callable[[Budget], T],
        *,
        seconds: float = 15,
        stop: StopSignal | None = None,
    ) -> T:
        """
        有限等待；只有实际工作退出才释放槽，调用方停止等待后迟到的返回值不交付。
        """
        budget = Budget(self.clock, deadline, seconds, stop=stop)
        if not self._slot.acquire(timeout=budget.remaining()):
            raise _timeout()
        submitted = False
        try:
            wait = budget.remaining()
            if self._worker is None:
                self._worker = Thread(target=self._loop, name="market-request", daemon=True)
                self._worker.start()
            done: Future[T] = Future()
            self._queue.put((budget, operation, done))
            submitted = True
        finally:
            if not submitted:
                self._slot.release()
        try:
            value = done.result(timeout=wait)
        except TimeoutError:
            raise _timeout() from None
        budget.remaining()
        return value
