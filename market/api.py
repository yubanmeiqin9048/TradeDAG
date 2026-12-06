"""
P02 管理操作：只展示外部策略目录，不开放全市场候选或行情扫描。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from contracts.data import Sources, Strategy


async def _sources(request: Request) -> Sources:
    return request.app.state.sources


type SourcesDep = Annotated[Sources, Depends(_sources)]

router = APIRouter(prefix="/api/workbench", tags=["P02"])


@router.get("/strategies", operation_id="list_strategies")
def list_strategies(sources: SourcesDep) -> tuple[Strategy, ...]:
    return sources.strategies()
