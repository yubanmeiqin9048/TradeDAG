from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
from fastapi import FastAPI, HTTPException, Path, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import ValidationError

from trading.acceptance import AcceptanceRecord
from trading.automation import AutomationChange, AutomationSettings
from trading.buying import AccountSource
from trading.config import Settings, StartupError
from trading.deployment import open_runtime
from trading.market_data import Clock, MarketDataSource, SourceError, utc_now
from trading.orders import (
    ExternalReconciliationRequest,
    ManualReconciliationRequest,
    RecoveryCatchupRequest,
    ResumeRequest,
)
from trading.pool_source import PoolSource
from trading.pools import PoolConfiguration, PoolNotFound
from trading.quotes import MonotonicClock, QuoteSource
from trading.safety import TimeRecoveryRequest
from trading.services import OperationRequest, RequestConflict, TaskProgress
from trading.terminal import Terminal


def create_app(
    settings: Settings,
    *,
    market_source: MarketDataSource | None = None,
    clock: Clock = utc_now,
    pool_transport: httpx.BaseTransport | None = None,
    account_source: AccountSource | None = None,
    quote_source: QuoteSource | None = None,
    pool_source: PoolSource | None = None,
    monotonic: MonotonicClock | None = None,
    terminal: Terminal | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        if not (settings.static_dir / "index.html").is_file():
            raise StartupError(
                "管理界面尚未构建，请先执行 frontend 中的 npm run build。"
            )
        with open_runtime(
            settings,
            market_source=market_source,
            clock=clock,
            pool_transport=pool_transport,
            account_source=account_source,
            quote_source=quote_source,
            pool_source=pool_source,
            monotonic=monotonic,
            terminal=terminal,
        ) as runtime:
            scheduler = runtime.scheduler
            app.state.runtime = runtime
            app.state.scheduler = scheduler
            scheduler.start()
            try:
                yield
            finally:
                runtime.tasks.stop_accepting()
                scheduler.close()

    app = FastAPI(
        title="本机交易管理", lifespan=lifespan, docs_url=None, redoc_url=None
    )

    @app.middleware("http")
    async def local_only(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        expected_host = f"127.0.0.1:{settings.port}"
        expected_origin = f"http://{expected_host}"
        if (
            request.client is None
            or request.client.host != "127.0.0.1"
            or request.headers.get("host") != expected_host
        ):
            return JSONResponse(
                {"detail": "仅允许通过本机 127.0.0.1 地址访问。"}, status_code=403
            )
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if request.headers.get("origin") != expected_origin or request.headers.get(
                "sec-fetch-site"
            ) in {"cross-site", "same-site"}:
                return JSONResponse(
                    {"detail": "操作来源校验失败，请从本机管理页面重试。"},
                    status_code=403,
                )
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'"
        )
        return response

    @app.get("/api/automation")
    def automation() -> dict[str, Any]:
        return app.state.runtime.automation.view()

    @app.get("/api/automation/preview/{side}")
    def automation_preview(side: str) -> dict[str, Any]:
        if side not in {"buy", "sell"}:
            raise HTTPException(status_code=404, detail="自动类型不存在。")
        return app.state.runtime.automation.preview(side)

    @app.post("/api/automation")
    def automation_change(request: AutomationChange) -> dict[str, Any]:
        try:
            return app.state.runtime.automation.change(request)
        except SourceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.put("/api/automation/settings")
    def automation_settings(request: AutomationSettings) -> dict[str, Any]:
        return app.state.runtime.automation.save_settings(request)

    @app.get("/api/acceptance")
    def acceptance() -> dict[str, Any]:
        return app.state.runtime.acceptance.view()

    @app.post("/api/acceptance/evidence")
    def acceptance_evidence(request: AcceptanceRecord) -> dict[str, Any]:
        try:
            return app.state.runtime.acceptance.record(request)
        except SourceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/api/recovery/time")
    def recover_time(request: TimeRecoveryRequest) -> dict[str, Any]:
        try:
            return app.state.runtime.safety.resume(request)
        except SourceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.get("/api/overview")
    def overview() -> dict[str, object]:
        return app.state.runtime.overview()

    @app.get("/api/status")
    def status() -> dict[str, object]:
        return app.state.runtime.status()

    @app.get("/api/holdings")
    def holdings() -> dict[str, Any]:
        return app.state.runtime.selling.view()

    @app.get("/api/orders")
    def orders() -> dict[str, Any]:
        return app.state.runtime.orders.view()

    @app.post("/api/orders/reconcile")
    def reconcile_order(request: ManualReconciliationRequest) -> dict[str, Any]:
        try:
            return app.state.runtime.orders.reconcile(request)
        except SourceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/api/recovery/resume")
    def resume_scope(request: ResumeRequest) -> dict[str, Any]:
        try:
            return app.state.runtime.orders.resume(request)
        except SourceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/api/orders/reconcile-external")
    def reconcile_external(request: ExternalReconciliationRequest) -> dict[str, Any]:
        try:
            return app.state.runtime.orders.reconcile_external(request)
        except SourceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.post("/api/recovery/catch-up")
    def catch_up_recovery(request: RecoveryCatchupRequest) -> dict[str, Any]:
        try:
            return app.state.runtime.orders.catch_up(request)
        except SourceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.get("/api/pools")
    def pools() -> dict[str, Any]:
        return app.state.runtime.pools.list()

    @app.get("/api/pools/{pool_id}")
    def pool(pool_id: str) -> dict[str, Any]:
        try:
            return app.state.runtime.pools.get(pool_id)
        except PoolNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None

    @app.put("/api/pools/{pool_id}")
    def save_pool(
        pool_id: Annotated[str, Path(pattern=r"^[a-zA-Z0-9_-]{1,80}$")],
        configuration: PoolConfiguration,
    ) -> dict[str, Any]:
        try:
            return app.state.runtime.pools.save(
                pool_id, configuration.model_dump(exclude_defaults=True)
            )
        except ValidationError as exc:
            raise RequestValidationError(
                [{**error, "loc": ("body", *error["loc"])} for error in exc.errors()]
            ) from None

    @app.post("/api/operations", status_code=202, response_model=TaskProgress)
    def submit(request: OperationRequest) -> TaskProgress:
        try:
            return app.state.runtime.tasks.submit(request, trigger="manual")
        except RequestConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None

    @app.get("/api/operations/{operation_id}", response_model=TaskProgress)
    def progress(operation_id: str) -> TaskProgress:
        task = app.state.runtime.tasks.get(operation_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在，请检查操作标识。")
        return task

    @app.exception_handler(RequestValidationError)
    async def validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        fields = [".".join(map(str, error["loc"])) for error in exc.errors()]
        return JSONResponse(
            {"detail": "请求字段非法，请检查输入。", "fields": fields}, status_code=422
        )

    @app.get("/{path:path}")
    def frontend(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail="接口不存在。")
        root = settings.static_dir.resolve()
        requested = (root / path).resolve()
        if not requested.is_relative_to(root):
            raise HTTPException(status_code=404, detail="页面不存在。")
        if requested.is_file():
            return FileResponse(requested)
        if path in {"", "status", "pools", "holdings", "orders"}:
            return FileResponse(root / "index.html")
        raise HTTPException(status_code=404, detail="页面不存在。")

    return app
