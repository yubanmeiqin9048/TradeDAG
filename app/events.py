"""
汇总提交后的查询失效通知，不传送交易数据，也不重放历史。
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import suppress
from threading import Lock

from storage.change_tracking import ChangeTopic


class ChangeFeed:
    """
    将后台线程提交后的变化合并到每个订阅者，慢连接最多保留每类查询一个信号。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._subscribers: dict[asyncio.Event, tuple[asyncio.AbstractEventLoop, set[ChangeTopic]]] = {}
        self._closed = False

    def publish(self, topics: tuple[ChangeTopic, ...]) -> None:
        """
        在写事务退出后调用；没有订阅者时无需保留事件。
        """
        with self._lock:
            for ready, (loop, pending) in self._subscribers.items():
                notify = not pending
                pending.update(topics)
                if notify and pending:
                    self._wake(loop, ready)

    def close(self) -> None:
        """
        唤醒并结束全部连接，供 HTTP 服务在等待其它请求收尾前调用。
        """
        with self._lock:
            self._closed = True
            for ready, (loop, _) in self._subscribers.items():
                self._wake(loop, ready)

    def _wake(self, loop: asyncio.AbstractEventLoop, ready: asyncio.Event) -> None:
        try:
            loop.call_soon_threadsafe(ready.set)
        except RuntimeError:
            # 服务循环已结束；不能把通知故障报告为提交失败。
            self._subscribers[ready][1].clear()

    async def stream(self, heartbeat_seconds: float = 15) -> AsyncGenerator[tuple[ChangeTopic, ...] | None]:
        """
        注册后先返回 None 表示订阅就绪，随后返回变更主题，空元组表示心跳。
        """
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        pending: set[ChangeTopic] = set()
        with self._lock:
            if self._closed:
                return
            self._subscribers[ready] = loop, pending
        try:
            yield None
            while True:
                with suppress(TimeoutError):
                    await asyncio.wait_for(ready.wait(), timeout=heartbeat_seconds)
                with self._lock:
                    if self._closed:
                        return
                    topics = tuple(sorted(pending))
                    pending.clear()
                    ready.clear()
                yield topics
        finally:
            with self._lock:
                self._subscribers.pop(ready)
