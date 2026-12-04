"""
P02 管理操作：只展示外部策略目录，不开放全市场候选或行情扫描。
"""

from datetime import timedelta

from fastapi import APIRouter

from contracts.common import Clock
from contracts.data import Sources, Strategy


def router(sources: Sources, clock: Clock) -> APIRouter:
    """
    提供含 /api/workbench 前缀的策略目录；目录是少量常量，整体返回不分页。
    """
    api = APIRouter(prefix="/api/workbench", tags=["P02"])

    @api.get("/strategies", operation_id="list_strategies")
    def list_strategies() -> tuple[Strategy, ...]:
        return sources.strategies(clock.now() + timedelta(seconds=15))

    return api
