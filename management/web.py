"""
同源静态资源托管；外层注入绝对资源目录，不依赖当前工作目录。
"""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response


def mount_web(app: FastAPI, root: Path) -> None:
    """
    API 缺失仍返回 JSON 404，页面回退仅开放既有管理页面。
    """
    root = root.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "接口不存在。")
        requested = (root / path).resolve()
        if not requested.is_relative_to(root):
            raise HTTPException(404, "页面不存在。")
        if requested.is_file():
            return FileResponse(requested)
        if (
            path in {"", "status", "pools", "factors", "screen", "holdings", "orders", "settings"}
            and (root / "index.html").is_file()
        ):
            return FileResponse(root / "index.html")
        raise HTTPException(404, "页面不存在或管理资源尚未构建。")
