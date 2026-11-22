"""
单进程回环 HTTP 边界：校验实际对端、Host、写入来源及命令正文，错误不包含原始输入。
"""

from collections.abc import Awaitable, Callable
from functools import cache
from typing import Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter, ValidationError

from contracts.workbench.common import Problem, Rejected
from management.workbench_api import OPERATIONS

OPS = {op.name: op for op in OPERATIONS}


@cache
def _adapter(model: Any) -> TypeAdapter[Any]:
    return TypeAdapter(model)


async def contract_body(request: Request) -> None:
    """
    不允许把额外费用、数量或草稿字段混入业务命令；空正文命令同样校验。
    """
    op = OPS.get(getattr(request.scope.get("route"), "operation_id", None))
    if op is None:
        return
    raw = await request.body()
    if op.method != "get" and not request.headers.get("Idempotency-Key", "").strip():
        raise Rejected(Problem("invalid", "写操作缺少命令身份"))
    if op.body is None:
        if raw:
            raise Rejected(Problem("invalid", "此操作不接受正文"))
    else:
        try:
            _adapter(op.body).validate_json(raw, extra="forbid")
        except ValidationError as exc:
            raise Rejected(Problem("invalid", "正文含未知字段或类型不符")) from exc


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
