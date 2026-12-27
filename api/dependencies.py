"""
工作台管理路由共享的运行态依赖。
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from app.plugin_admin import PluginAdmin
from backtest.replay import CanvasReplayManager
from backtest.service import BacktestService
from contracts.common import Clock
from contracts.ledger import AccountReconciliation
from contracts.workbench import (
    ServiceStatus,
)
from market.calendar import XshgCalendar
from market.historical_cache import HistoricalMarketCache
from storage.backups import Backups


@dataclass(frozen=True)
class AdminState:
    """
    宿主管理路由所需的运行态依赖，挂载于 `app.state.admin`。
    """

    backups: Backups
    calendar: XshgCalendar
    clock: Clock
    worker_status: Callable[[], tuple[ServiceStatus, ...]]
    plugins: PluginAdmin
    reconcile: Callable[[], AccountReconciliation]
    on_status_change: Callable[[], None] = lambda: None
    market_history_cache: HistoricalMarketCache | None = None
    canvas_replay: CanvasReplayManager | None = None
    backtests: BacktestService | None = None


async def _admin(request: Request) -> AdminState:
    return request.app.state.admin


type AdminDep = Annotated[AdminState, Depends(_admin)]

UNREGISTERED_CAPABILITY_REASON = "能力尚未在当前宿主注册"
