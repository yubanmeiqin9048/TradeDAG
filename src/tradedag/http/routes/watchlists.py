"""
具名股票池 CRUD 与手工增删成员 HTTP 路由。业务规则和短事务归 WatchlistService。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response
from pydantic import ConfigDict, Field, with_config
from tradedag_sdk.types import Security

from tradedag.watchlist.models import Watchlist, WatchlistDetail, WatchlistLifetime, WatchlistMutationResult
from tradedag.watchlist.service import WatchlistService


async def _watchlists(request: Request) -> WatchlistService:
    return request.app.state.watchlists


type WatchlistsDep = Annotated[WatchlistService, Depends(_watchlists)]

router = APIRouter(prefix="/api/workbench", tags=["P04"])


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class CreateWatchlistRequest:
    """
    创建具名股票池的请求体。
    """

    name: Annotated[str, Field(min_length=1, description="股票池名称")]
    lifetime: Annotated[WatchlistLifetime, Field(description="有效周期：permanent 长期有效，trading_day 当日有效")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class UpdateWatchlistRequest:
    """
    重命名具名股票池的请求体。
    """

    name: Annotated[str, Field(min_length=1, description="新的股票池名称")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class AddWatchlistMembersRequest:
    """
    手工向股票池添加成员的请求体。
    """

    securities: Annotated[tuple[Security, ...], Field(min_length=1, description="待加入的沪深普通 A 股或场内 ETF 列表")]
    update_existing: Annotated[bool, Field(description="成员已存在时是否刷新其入池快照")] = False


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class RemoveWatchlistMembersRequest:
    """
    手工从股票池移除成员的请求体。
    """

    securities: Annotated[tuple[Security, ...], Field(min_length=1, description="待移出的沪深普通 A 股或场内 ETF 列表")]


@router.get("/watchlists", operation_id="list_watchlists")
def list_watchlists(service: WatchlistsDep) -> tuple[Watchlist, ...]:
    """
    列出全部具名股票池及其当前生效成员数量。
    """
    return service.list()


@router.post("/watchlists", operation_id="create_watchlist")
def create_watchlist(service: WatchlistsDep, body: CreateWatchlistRequest) -> Watchlist:
    """
    创建新的具名股票池。
    """
    return service.create(body.name, body.lifetime)


@router.get("/watchlists/{watchlist_id}", operation_id="get_watchlist")
def get_watchlist(service: WatchlistsDep, watchlist_id: str) -> WatchlistDetail:
    """
    查询单个具名股票池的元数据与当前有效成员快照。
    """
    return service.get(watchlist_id)


@router.patch("/watchlists/{watchlist_id}", operation_id="update_watchlist")
def update_watchlist(service: WatchlistsDep, watchlist_id: str, body: UpdateWatchlistRequest) -> Watchlist:
    """
    重命名指定具名股票池。
    """
    return service.rename(watchlist_id, body.name)


@router.delete("/watchlists/{watchlist_id}", operation_id="delete_watchlist", status_code=204)
def delete_watchlist(service: WatchlistsDep, watchlist_id: str) -> Response:
    """
    删除指定具名股票池；被活动工作流引用时拒绝删除。
    """
    service.delete(watchlist_id)
    return Response(status_code=204)


@router.post("/watchlists/{watchlist_id}/members", operation_id="add_watchlist_members")
def add_watchlist_members(
    service: WatchlistsDep,
    watchlist_id: str,
    body: AddWatchlistMembersRequest,
) -> WatchlistMutationResult:
    """
    手工向股票池添加成员并返回更新后视图与结构化差异。
    """
    return service.manual_add(watchlist_id, body.securities, update_existing=body.update_existing)


@router.delete("/watchlists/{watchlist_id}/members", operation_id="remove_watchlist_members")
def remove_watchlist_members(
    service: WatchlistsDep,
    watchlist_id: str,
    body: RemoveWatchlistMembersRequest,
) -> WatchlistMutationResult:
    """
    手工从股票池移除成员并返回更新后视图与结构化差异。
    """
    return service.manual_remove(watchlist_id, body.securities)
