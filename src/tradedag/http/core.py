"""
本机 HTTP 公共约束、统一错误映射与管理路由共享运行态依赖。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from time import monotonic_ns
from typing import TYPE_CHECKING, Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from tradedag_sdk.types import Clock, Problem, Rejected

from tradedag.kernel.calendar import XshgCalendar
from tradedag.kernel.errors import StorageUnavailable
from tradedag.market.historical_cache import HistoricalMarketCache
from tradedag.platform.db import Backups, SQLiteError
from tradedag.platform.logging import logger
from tradedag.plugin_host.admin import PluginAdmin
from tradedag.trading.models import AccountReconciliation, ServiceStatus

if TYPE_CHECKING:
    from tradedag.backtest.replay import CanvasReplayManager
    from tradedag.backtest.service import BacktestService

type Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, pattern=r"\S")]

UNREGISTERED_CAPABILITY_REASON = "能力尚未在当前宿主注册"

ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    code: {"model": Problem, "description": label}
    for code, label in (
        (400, "正文无法解析"),
        (403, "仅允许本机同源请求"),
        (404, "身份不存在"),
        (405, "请求方法不支持"),
        (409, "状态或修订冲突"),
        (422, "输入或证据不合法"),
        (503, "读取失败或提交结果未知"),
    )
}


def _noop() -> None:
    return None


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
    on_status_change: Callable[[], None] = _noop
    market_history_cache: HistoricalMarketCache | None = None
    canvas_replay: CanvasReplayManager | None = None
    backtests: BacktestService | None = None


async def _admin(request: Request) -> AdminState:
    return request.app.state.admin


type AdminDep = Annotated[AdminState, Depends(_admin)]


def _problem(problem: Problem, status: int) -> JSONResponse:
    return JSONResponse(jsonable_encoder(problem, custom_encoder={Decimal: str}), status_code=status)


def create_http_shell(port: int, *, include_error_responses: bool = False, app_cls: type[FastAPI] = FastAPI) -> FastAPI:
    """
    构造带同源限制与统一异常映射的空白应用壳；业务路由由调用方或共享模板挂载。
    """
    app = app_cls(
        title="TradeDAG",
        version="1",
        docs_url=None,
        redoc_url=None,
        responses=ERROR_RESPONSES if include_error_responses else None,
    )
    app.middleware("http")(local_only(port))

    @app.exception_handler(Rejected)
    async def rejected(request: Request, exc: Rejected) -> JSONResponse:
        code = exc.problem.code
        status = (
            404
            if code == "not_found"
            else 503
            if code in {"read_failed", "commit_unknown", "timeout"}
            else 422
            if code
            in {
                "invalid",
                "unsupported",
                "insufficient_evidence",
                "format_mismatch",
                "missing_input",
                "warmup_short",
                "history_short",
                "division_by_zero",
                "overflow",
            }
            else 409
        )
        return _problem(exc.problem, status)

    @app.exception_handler(StorageUnavailable)
    async def unavailable(request: Request, exc: StorageUnavailable) -> JSONResponse:
        return _problem(Problem("busy", "隔离目录不能取得本机独占锁"), 409)

    @app.exception_handler(SQLiteError)
    async def database_error(request: Request, exc: SQLiteError) -> JSONResponse:
        logger.exception("http.database_failed", operation=getattr(request.scope.get("route"), "name", None))
        problem = (
            Problem("commit_unknown", "数据库写入未确认，请按原身份重新核对")
            if request.headers.get("Idempotency-Key")
            else Problem("read_failed", "数据库读取失败" if request.method == "GET" else "数据库写入失败")
        )
        return _problem(problem, 503)

    @app.exception_handler(OSError)
    async def filesystem_error(request: Request, exc: OSError) -> JSONResponse:
        logger.exception("http.filesystem_failed", operation=getattr(request.scope.get("route"), "name", None))
        return _problem(Problem("read_failed", "本机文件操作未完成，请检查现场"), 503)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _problem(Problem("invalid", "请求字段不符合工作台合同"), 422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        problem = (
            Problem("not_found", "接口不存在。")
            if exc.status_code == 404
            else Problem("unsupported", "接口不支持该请求方法")
            if exc.status_code == 405
            else Problem("invalid", "请求正文无法解析")
        )
        response = _problem(problem, exc.status_code)
        response.headers.update(exc.headers or {})
        return response

    return app


def create_http_app(routers: Sequence[APIRouter], port: int) -> FastAPI:
    """
    安装真实路由、统一响应和同源限制；构造过程不连接外部资源。
    """
    app = create_http_shell(port, include_error_responses=True)
    for router in routers:
        app.include_router(router)
    return app


def local_only(port: int) -> Callable[[Request, Callable[[Request], Awaitable[Response]]], Awaitable[Response]]:
    """
    仅接受当前监听端口的本机访问，浏览器写操作必须同源。
    """
    host = f"127.0.0.1:{port}" if port != 80 else "127.0.0.1"

    async def guard(request: Request, next_request: Callable[[Request], Awaitable[Response]]) -> Response:
        if (
            not request.client
            or request.client.host != "127.0.0.1"
            or request.headers.getlist("host") != [host]
            or (
                request.method not in {"GET", "HEAD"}
                and (
                    request.headers.getlist("origin") != [f"http://{host}"]
                    or request.headers.get("sec-fetch-site") in {"same-site", "cross-site"}
                )
            )
        ):
            return JSONResponse({"code": "unauthorized", "message": "仅支持本机同源访问"}, status_code=403)
        started = monotonic_ns()
        try:
            response = await next_request(request)
        except Exception:
            logger.exception("http.failed", operation=getattr(request.scope.get("route"), "name", None))
            raise
        elapsed = (monotonic_ns() - started) // 1_000_000
        if elapsed >= 1000:
            logger.warning(
                "http.slow",
                operation=getattr(request.scope.get("route"), "name", None),
                http_status=response.status_code,
                duration_ms=elapsed,
            )
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
                "Content-Security-Policy": (
                    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"
                ),
            }
        )
        return response

    return guard
