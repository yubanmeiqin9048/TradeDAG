"""
本机 HTTP 公共约束和错误映射；正文只由真实路由的类型声明解析。
"""

from collections.abc import Awaitable, Callable, Sequence
from decimal import Decimal
from sqlite3 import DatabaseError
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

from contracts.common import Problem, Rejected
from contracts.errors import StorageUnavailable

Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, pattern=r"\S")]


async def contract_body(request: Request) -> None:
    """
    无正文操作拒绝任何正文；命令身份和字段校验由路由类型执行。
    """
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        return
    if route.body_field is None and await request.body():
        raise RequestValidationError([{"loc": ("body",), "msg": "此操作不接受正文", "type": "extra_forbidden"}])


def _problem(problem: Problem, status: int) -> JSONResponse:
    return JSONResponse(jsonable_encoder(problem, custom_encoder={Decimal: str}), status_code=status)


def create_http_app(routers: Sequence[APIRouter], port: int) -> FastAPI:
    """
    安装真实路由、统一响应和同源限制；构造过程不连接外部资源。
    """
    app = FastAPI(
        title="本地交易工作台",
        version="1",
        docs_url=None,
        redoc_url=None,
        dependencies=[Depends(contract_body)],
        responses={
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
        },
    )
    app.middleware("http")(local_only(port))
    for router in routers:
        app.include_router(router)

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

    @app.exception_handler(DatabaseError)
    async def database_error(request: Request, exc: DatabaseError) -> JSONResponse:
        problem = (
            Problem("read_failed", "数据库读取失败")
            if request.method == "GET"
            else Problem("commit_unknown", "数据库写入未确认，请按原身份重新核对")
        )
        return _problem(problem, 503)

    @app.exception_handler(OSError)
    async def filesystem_error(request: Request, exc: OSError) -> JSONResponse:
        return _problem(Problem("read_failed", "本机文件操作未完成，请检查现场"), 503)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _problem(Problem("invalid", "请求字段不符合工作台合同"), 422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # 框架在路由与正文解码阶段抛出，默认 {detail} 不符合合同；保留状态码与 Allow 等头。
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
        response = await next_request(request)
        response.headers.update(
            {
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'",
            }
        )
        return response

    return guard
