"""
管理命令与查询仅调用新业务服务；FastAPI 生命周期持有同一运行装配。
"""

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from app.workbench import WorkbenchRuntime
from contracts.errors import ContractViolation, RequestConflict, StorageUnavailable
from contracts.trading_units import AccountUnavailable
from contracts.workbench import RevisionConflict, Workflow, WorkflowPage
from contracts.workflow_graph import GraphInvalid
from management.formulas import formula_request_error, install_formula_routes
from management.trading_units import asset_routes, unit_routes
from management.workflow_graph import graph_request_issues, workflow_graph_router


class CreateWorkflow(BaseModel):
    """
    新建请求身份由调用方生成，重试复用。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100, description="工作流名称")
    request_id: UUID = Field(description="新建请求的稳定身份")


class RenameWorkflow(BaseModel):
    """
    命名使用读取时的修订进行并发校验。
    """

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100, description="新的工作流名称")
    expected_revision: int = Field(ge=1, description="读取时的工作流修订号")


def create_app(runtime: WorkbenchRuntime, *, static_root: Path | None = None) -> FastAPI:
    """
    绑定独立新生命周期；普通查询不触发真实来源、行情或终端操作。
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        runtime.start()
        try:
            yield
        finally:
            runtime.close()

    app = FastAPI(title="交易工作流工作台", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.exception_handler(AccountUnavailable)
    async def account_unavailable(request: Request, exc: AccountUnavailable) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.middleware("http")
    async def local_only(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        port = runtime.store.configuration.port if runtime.store else 8765
        host = f"127.0.0.1:{port}"
        if request.client is None or request.client.host != "127.0.0.1" or request.headers.get("host") != host:
            return JSONResponse({"detail": "仅允许通过本机 127.0.0.1 地址访问。"}, status_code=403)
        if request.method not in {"GET", "HEAD", "OPTIONS"} and (
            request.headers.get("origin") != f"http://{host}"
            or request.headers.get("sec-fetch-site") in {"cross-site", "same-site"}
        ):
            return JSONResponse({"detail": "操作来源校验失败，请从本机工作台重试。"}, status_code=403)
        with runtime.management_request() as admitted:
            if not admitted and request.url.path.startswith("/api/") and request.url.path != "/api/status":
                return JSONResponse({"detail": "运行已停止接收命令，正在等待资源退出。"}, status_code=503)
            response = await call_next(request)
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'",
            }
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        if request.url.path == "/api/formulas" or request.url.path.startswith("/api/formulas/"):
            return formula_request_error(exc)
        return JSONResponse(
            {
                "detail": "请求字段无效，请检查名称、身份与修订。",
                "fields": [".".join(str(part) for part in error["loc"]) for error in exc.errors()],
                "issues": [issue.model_dump(mode="json") for issue in graph_request_issues(exc)],
            },
            status_code=422,
        )

    @app.exception_handler(RevisionConflict)
    async def revision_conflict(request: Request, exc: RevisionConflict) -> JSONResponse:
        return JSONResponse(
            {
                "detail": str(exc),
                "expected_revision": exc.expected,
                "current_revision": exc.current,
                "fields": exc.fields,
            },
            status_code=409,
        )

    @app.exception_handler(GraphInvalid)
    async def invalid_graph(request: Request, exc: GraphInvalid) -> JSONResponse:
        return JSONResponse(
            {"detail": str(exc), "issues": [issue.model_dump(mode="json") for issue in exc.issues]}, status_code=422
        )

    @app.exception_handler(RequestConflict)
    async def request_conflict(request: Request, exc: RequestConflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(ContractViolation)
    async def invalid_command(request: Request, exc: ContractViolation) -> JSONResponse:
        return JSONResponse({"detail": str(exc), "fields": exc.fields}, status_code=422)

    @app.exception_handler(StorageUnavailable)
    async def storage_unavailable(request: Request, exc: StorageUnavailable) -> JSONResponse:
        return JSONResponse({"detail": "存储暂不可用，请按原请求身份核对结果。"}, status_code=503)

    @app.post("/api/workflows", response_model=Workflow, status_code=201)
    def create_workflow(request: CreateWorkflow) -> Workflow:
        assert runtime.workflows is not None
        return runtime.workflows.create(request.name, request.request_id)

    @app.get("/api/status")
    def status() -> dict[str, object]:
        return runtime.status()

    @app.get("/api/workflows", response_model=WorkflowPage)
    def list_workflows(offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)) -> WorkflowPage:
        assert runtime.workflows is not None
        return runtime.workflows.list(offset, limit)

    @app.get("/api/workflows/{workflow_id}", response_model=Workflow)
    def get_workflow(workflow_id: UUID) -> Workflow:
        assert runtime.workflows is not None
        workflow = runtime.workflows.get(workflow_id)
        if workflow is None:
            raise HTTPException(404, "工作流不存在。")
        return workflow

    @app.patch("/api/workflows/{workflow_id}", response_model=Workflow)
    def rename_workflow(workflow_id: UUID, request: RenameWorkflow) -> Workflow:
        assert runtime.workflows is not None
        try:
            return runtime.workflows.rename(workflow_id, request.name, request.expected_revision)
        except KeyError:
            raise HTTPException(404, "工作流不存在。") from None

    app.include_router(unit_routes(runtime))
    app.include_router(asset_routes(runtime))
    install_formula_routes(app, runtime)
    app.include_router(workflow_graph_router(runtime))

    if static_root is not None:
        root = static_root.resolve()

        @app.get("/{path:path}", include_in_schema=False)
        def frontend(path: str) -> Response:
            if path == "api" or path.startswith("api/"):
                raise HTTPException(404, "接口不存在。")
            target = (root / path).resolve()
            if target.is_relative_to(root) and target.is_file():
                return FileResponse(target)
            if path in {"", "workflows", "settings", "status"} and (root / "index.html").is_file():
                return FileResponse(root / "index.html")
            raise HTTPException(404, "页面不存在或静态资源尚未构建。")

    return app
