"""
防止工作台 HTTP 接口散落到业务模块或被下层反向引用。
"""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_http_dependencies_stay_in_api_and_host_entry() -> None:
    packages = [path.parent for path in ROOT.glob("*/__init__.py") if path.parent.name not in {"api", "tests"}]
    files = [path for package in packages for path in package.rglob("*.py")]
    violations = []
    for path in files:
        if path == ROOT / "app/host.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                modules = [node.module]
            else:
                continue
            violations.extend(
                f"{path.relative_to(ROOT)}:{node.lineno} -> {module}"
                for module in modules
                if module.partition(".")[0] in {"api", "fastapi", "starlette"}
            )
    assert not violations
