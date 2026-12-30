"""
工作台 HTTP 路由组聚合出口。
"""

from fastapi import APIRouter

from tradedag.http.routes.account import router as account_router
from tradedag.http.routes.advice import router as advice_router
from tradedag.http.routes.backtests import router as backtests_router
from tradedag.http.routes.backups import router as backups_router
from tradedag.http.routes.events import router as events_router
from tradedag.http.routes.execution import router as execution_router
from tradedag.http.routes.formulas import router as formulas_router
from tradedag.http.routes.market import router as market_router
from tradedag.http.routes.overview import router as overview_router
from tradedag.http.routes.pending import router as pending_router
from tradedag.http.routes.plugins import router as plugins_router
from tradedag.http.routes.portfolio import router as portfolio_router
from tradedag.http.routes.sources import router as sources_router
from tradedag.http.routes.status import router as status_router
from tradedag.http.routes.terminal import router as terminal_router
from tradedag.http.routes.watchlists import router as watchlists_router
from tradedag.http.routes.workflows import router as workflows_router

ALL_ROUTERS: tuple[APIRouter, ...] = (
    plugins_router,
    terminal_router,
    status_router,
    backups_router,
    overview_router,
    pending_router,
    sources_router,
    advice_router,
    market_router,
    formulas_router,
    watchlists_router,
    workflows_router,
    backtests_router,
    portfolio_router,
    account_router,
    execution_router,
    events_router,
)

__all__ = [
    "ALL_ROUTERS",
    "account_router",
    "advice_router",
    "backtests_router",
    "backups_router",
    "events_router",
    "execution_router",
    "formulas_router",
    "market_router",
    "overview_router",
    "pending_router",
    "plugins_router",
    "portfolio_router",
    "sources_router",
    "status_router",
    "terminal_router",
    "watchlists_router",
    "workflows_router",
]
