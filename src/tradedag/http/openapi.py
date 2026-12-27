"""
离线导出工作台真实 OpenAPI 合同与前端共享字段目录；支持 `python -m tradedag.http.openapi` 无运行现场直出 JSON。
"""

from __future__ import annotations

import argparse
import copy
import json
from functools import cache
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from starlette.routing import BaseRoute

from tradedag.http.core import create_http_app
from tradedag.http.routes import ALL_ROUTERS
from tradedag.http.routes.workflows import field_catalog


class CachedOpenAPIApp(FastAPI):
    """
    复用预编译 OpenAPI 模板的 FastAPI 应用子类，避免多实例装配重复生成大合同。
    """

    template_schema: dict[str, Any]

    def openapi(self) -> dict[str, Any]:
        """
        返回缓存的 OpenAPI 合同副本。
        """
        if self.openapi_schema is None:
            self.openapi_schema = copy.deepcopy(self.template_schema)
        return self.openapi_schema


@cache
def shared_http_template() -> tuple[tuple[BaseRoute, ...], dict[str, Any]]:
    """
    构建并缓存全量业务路由与 OpenAPI 合同模板，不绑定运行态数据库或插件实例。
    """
    template = create_http_app(ALL_ROUTERS, port=9001)
    schema = template.openapi()
    api_routes = tuple(route for route in template.router.routes if getattr(route, "path", None) != "/openapi.json")
    return api_routes, schema


def openapi_contract() -> dict[str, Any]:
    """
    导出工作台全量 OpenAPI 3 合同字典，不打开运行现场或启动后台线程。
    """
    return copy.deepcopy(shared_http_template()[1])


def field_catalog_contract() -> dict[str, Any]:
    """
    导出业务字段目录、公式语言、变更主题与基础规则合同，供前端共享单一事实来源。
    """
    return field_catalog().model_dump(mode="json")


def _main() -> None:
    parser = argparse.ArgumentParser(description="从真实路由导出工作台 OpenAPI，不启动运行现场")
    parser.add_argument("--output", type=Path, help="输出 UTF-8 JSON 文件；省略时输出到标准输出")
    args = parser.parse_args()
    document = json.dumps(openapi_contract(), ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(document, encoding="utf-8")
    else:
        print(document, end="")


if __name__ == "__main__":
    _main()


__all__ = [
    "CachedOpenAPIApp",
    "field_catalog_contract",
    "openapi_contract",
    "shared_http_template",
]
