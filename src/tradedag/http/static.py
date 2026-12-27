"""
同源静态资源托管；外层注入绝对资源目录，不依赖当前工作目录。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, Response
from tradedag_sdk.types import Problem, Rejected


def mount_web(app: FastAPI, root: Path) -> None:
    """
    API 缺失仍返回 JSON 404，页面回退仅开放既有管理页面。
    """
    resolved_root = root.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            raise Rejected(Problem("not_found", "接口不存在。"))
        requested = (resolved_root / path).resolve()
        if not requested.is_relative_to(resolved_root):
            raise Rejected(Problem("not_found", "页面不存在。"))
        if requested.is_file():
            return FileResponse(requested)
        if path == "" and (resolved_root / "index.html").is_file():
            return FileResponse(resolved_root / "index.html")
        raise Rejected(Problem("not_found", "页面不存在或管理资源尚未构建。"))
