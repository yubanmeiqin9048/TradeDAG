"""
向已连接的本机页面传送查询失效通知，不传送交易数据，也不重放历史。
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from tradedag.platform.events import ChangeFeed

EVENTS_PATH = "/api/workbench/events"
EVENTS_OPERATION = "workbench_events"


async def event_stream(feed: ChangeFeed, heartbeat_seconds: float = 15) -> AsyncGenerator[str]:
    """
    将订阅信号转换为 SSE 帧，客户端断开时同步解除订阅。
    """
    async with aclosing(feed.stream(heartbeat_seconds)) as subscription:
        async for topics in subscription:
            if topics is None:
                yield ": connected\n\n"
            elif topics:
                yield f"event: change\ndata: {json.dumps(topics)}\n\n"
            else:
                yield ": heartbeat\n\n"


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
    """
    订阅工作台主题失效 SSE 事件流。
    """
    return StreamingResponse(event_stream(feed), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})
