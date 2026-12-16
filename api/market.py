"""
查询待撮合证券的最近一次行情判断，不触发外部行情读取。
"""

from typing import Literal

from fastapi import APIRouter, Request

from contracts.common import Security
from contracts.data import MarketUpdate

router = APIRouter(prefix="/api/workbench/market", tags=["P02"])


@router.get("/updates/{market}/{code}", operation_id="latest_market_update")
def latest_market_update(request: Request, market: Literal["SH", "SZ"], code: str) -> MarketUpdate | None:
    """
    返回该证券的最新调度结果及采集依据。尚无需求或尚未采集时为空。
    """
    return request.app.state.market_updates.latest(Security(market, code))
