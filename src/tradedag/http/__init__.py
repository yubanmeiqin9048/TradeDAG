"""
TradeDAG 本机 HTTP 接口层、OpenAPI 合同导出与静态构建挂载出口。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from tradedag.http.core import AdminDep, AdminState, Key, create_http_app, create_http_shell, local_only
from tradedag.http.static import mount_web

if TYPE_CHECKING:
    from tradedag.http.app import create_app
    from tradedag.http.openapi import field_catalog_contract, openapi_contract


def __getattr__(name: str) -> Any:
    if name == "create_app":
        from tradedag.http.app import create_app

        return create_app
    if name in ("field_catalog_contract", "openapi_contract"):
        from tradedag.http import openapi

        return getattr(openapi, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AdminDep",
    "AdminState",
    "Key",
    "create_app",
    "create_http_app",
    "create_http_shell",
    "field_catalog_contract",
    "local_only",
    "mount_web",
    "openapi_contract",
]
