"""
向已连接的本机页面传送查询失效通知，不传送交易数据，也不重放历史。
"""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import suppress
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from storage.workbench_revisions import ChangeTopic

EVENTS_PATH = "/api/workbench/events"
EVENTS_OPERATION = "workbench_events"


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

    async def stream(self, heartbeat_seconds: float = 15) -> AsyncGenerator[str]:
        """
        先注册再发首包，让前端在首次连接与重连时安全重读；断开即清理订阅。
        """
        loop = asyncio.get_running_loop()
        ready = asyncio.Event()
        pending: set[ChangeTopic] = set()
        with self._lock:
            if self._closed:
                return
            self._subscribers[ready] = loop, pending
        try:
            yield ": connected\n\n"
            while True:
                with suppress(TimeoutError):
                    await asyncio.wait_for(ready.wait(), timeout=heartbeat_seconds)
                with self._lock:
                    if self._closed:
                        return
                    topics = sorted(pending)
                    pending.clear()
                    ready.clear()
                yield f"event: change\ndata: {json.dumps(topics)}\n\n" if topics else ": heartbeat\n\n"
        finally:
            with self._lock:
                self._subscribers.pop(ready)


async def _feed(request: Request) -> ChangeFeed:
    return request.app.state.feed


type FeedDep = Annotated[ChangeFeed, Depends(_feed)]

router = APIRouter(tags=["P08"])


@router.get(
    EVENTS_PATH,
    operation_id=EVENTS_OPERATION,
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "工作台查询变化事件流",
            "content": {"text/event-stream": {"schema": {"type": "string"}}},
        }
    },
)
async def events(feed: FeedDep) -> StreamingResponse:
    return StreamingResponse(feed.stream(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})
