"""
P02 管理操作：只分页展示外部策略目录，不开放全市场候选或行情扫描。
"""

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Query

from contracts.common import Clock
from contracts.workbench.common import Page
from contracts.workbench.data import Sources, Strategy


def router(sources: Sources, clock: Clock) -> APIRouter:
    """
    提供含 /api/workbench 前缀的策略目录；宿主统一将拒绝或校验错误映射为 Problem。
    """
    api = APIRouter(prefix="/api/workbench", tags=["P02"])

    @api.get("/strategies", operation_id="list_strategies")
    def list_strategies(
        offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1)] = 50
    ) -> Page[Strategy]:
        rows = sources.strategies(clock.now() + timedelta(seconds=15))
        return Page(rows[offset : offset + limit], len(rows), clock.now())

    return api
