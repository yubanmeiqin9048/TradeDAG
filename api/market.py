"""
行情判断查询与独立本地历史行情缓存状态、清理接口。
"""

from typing import Literal

from fastapi import APIRouter, Request

from api.dependencies import AdminDep
from api.http import Key
from contracts.common import Problem, Rejected, Security
from contracts.data import MarketUpdate
from contracts.workbench import MarketHistoryCacheStatus
from market.historical_cache import HistoricalMarketCache

router = APIRouter(prefix="/api/workbench/market", tags=["P02"])


def _require_history_cache(admin: AdminDep) -> HistoricalMarketCache:
    if admin.market_history_cache is None:
        raise Rejected(Problem("read_failed", "本地历史行情缓存未启用。"))
    return admin.market_history_cache


@router.get("/updates/{market}/{code}", operation_id="latest_market_update")
def latest_market_update(request: Request, market: Literal["SH", "SZ"], code: str) -> MarketUpdate | None:
    """
    返回该证券的最新调度结果及采集依据。尚无需求或尚未采集时为空。
    """
    return request.app.state.market_updates.latest(Security(market, code))


@router.get("/history-cache", operation_id="market_history_cache_status")
def market_history_cache_status(admin: AdminDep) -> MarketHistoryCacheStatus:
    """
    返回独立本地历史行情缓存库当前的磁盘占用、已缓存证券数与历史交易日范围统计。
    """
    return _require_history_cache(admin).status()


@router.delete("/history-cache", operation_id="clear_market_history_cache")
def clear_market_history_cache(admin: AdminDep, key: Key) -> MarketHistoryCacheStatus:
    """
    清空本地历史行情缓存库并回收磁盘空间，返回清理后的最新缓存状态；不影响正式业务数据与备份。
    """
    return _require_history_cache(admin).clear(idempotency_key=key)
