"""
来源与行情各持有一个实际请求槽。调用者停止等待不取消原生调用，也不释放它的槽。
"""

from collections.abc import Callable
from concurrent.futures import Future
from contextvars import ContextVar
from datetime import datetime
from threading import Lock, Thread
from time import monotonic
from typing import Any

import httpx
from eltdx import TdxClient
from eltdx.exceptions import ResponseTimeoutError, TransportError
from eltdx.hosts import DEFAULT_HOSTS, resolve_hosts
from eltdx.transport import SocketTransport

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


_active_budget = ContextVar[Budget]("workbench_request_budget")


class _BudgetSocket:
    """
    通过 SDK 的 Transport 接口适配截止时间；地址解析与原生命令都在同一请求槽内。
    """

    def __init__(self, server: str) -> None:
        self._hosts = (server,) if server else DEFAULT_HOSTS
        self._socket: SocketTransport | None = None
        self._timeout = 0.0

    def _for_request(self) -> SocketTransport:
        budget = _active_budget.get()
        if budget.remaining() >= 4 and self._timeout == 4 and self._socket is not None:
            return self._socket
        self.close()
        endpoints = resolve_hosts(self._hosts)
        # 仅交付数字地址：SDK 对数字地址不再做 DNS，创建引擎时使用解析后的剩余秒数。
        addresses = [f"[{e.address}]:{e.port}" if ":" in e.address else f"{e.address}:{e.port}" for e in endpoints]
        if not addresses:
            raise ValueError("未解析到行情地址。")
        self._timeout = min(4.0, budget.remaining())
        self._socket = SocketTransport(hosts=addresses, timeout=self._timeout, heartbeat_interval=None)
        return self._socket

    def execute(self, command: int, payload: dict[str, Any] | None = None) -> Any:
        socket = self._for_request()
        try:
            return socket.execute(command, payload)
        finally:
            if self._timeout < 4:
                self.close()

    def connect(self) -> None:
        self._for_request().connect()

    def close(self) -> None:
        if self._socket is not None:
            self._socket.close()
            self._socket = None

    def request(self, command: str) -> str:
        return self._for_request().request(command)

    def poll_push(self, timeout: float | None = 0.0, *, parse: bool = False) -> Any:
        return self._socket.poll_push(timeout, parse=parse) if self._socket is not None else None


def native_client(server: str) -> TdxClient:
    """
    创建按请求预算传输的行情客户端；不探测主机、不启动心跳。
    """
    return TdxClient(transport=_BudgetSocket(server), probe_hosts=False, heartbeat_interval=None)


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
            token = _active_budget.set(budget)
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
                _active_budget.reset(token)
                self._slot.release()

        Thread(target=work, daemon=True).start()
        try:
            value = done.result(timeout=budget.remaining())
        except TimeoutError:
            raise _timeout() from None
        budget.remaining()
        return value
