"""
按选股来源插件分组展示外部策略目录，不开放全市场候选或行情扫描。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from tradedag.sources.models import Sources, StrategyGroup


async def _sources(request: Request) -> Sources:
    return request.app.state.sources


type SourcesDep = Annotated[Sources, Depends(_sources)]

router = APIRouter(prefix="/api/workbench", tags=["P02"])


@router.get("/strategies", operation_id="list_strategies")
def list_strategies(sources: SourcesDep) -> tuple[StrategyGroup, ...]:
    """
    按已选用的选股来源插件分组返回外部策略目录及插件可用状态。
    """
    return sources.strategy_groups()
