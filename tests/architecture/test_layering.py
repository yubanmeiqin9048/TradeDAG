from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from tradedag.platform.db import expected_indexes, expected_tables, expected_triggers
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS

ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = ROOT / "src" / "tradedag"
SDK_ROOT = ROOT / "packages" / "tradedag-sdk" / "src" / "tradedag_sdk"

LEGACY_TOP_LEVEL_PACKAGES = frozenset(
    {
        "account",
        "api",
        "app",
        "backtest",
        "contracts",
        "diagnostics",
        "execution_rules",
        "factors",
        "market",
        "portfolio",
        "scheduler",
        "sources",
        "storage",
    }
)
FORBIDDEN_PLUGIN_IMPORTS = frozenset(
    {"eltdx", "niulai", "xiadan", "tradedag_eltdx", "tradedag_niulai", "tradedag_xiadan"}
)
FORBIDDEN_CALLBACK_PATCH_ATTRS = frozenset(
    {
        "cancel_reconciler",
        "submission_permit",
        "on_dispatch",
        "account_identity_failed",
        "reconcile_account",
        "require_account_allocation",
        "block_rejected_resource",
    }
)
SQL_PATTERN = re.compile(
    r"\b("
    r"SELECT\s+.+\s+FROM\b|"
    r"INSERT\s+INTO\b|"
    r"UPDATE\s+[A-Za-z_][A-Za-z0-9_]*\s+SET\b|"
    r"DELETE\s+FROM\b|"
    r"CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX|TRIGGER)\b|"
    r"DROP\s+(?:TABLE|INDEX|TRIGGER)\b|"
    r"PRAGMA\s+[A-Za-z_]|"
    r"json_extract\s*\("
    r")",
    re.IGNORECASE | re.DOTALL,
)


def _python_files(base: Path) -> list[Path]:
    if not base.exists():
        return []
    if base.is_file():
        return [base]
    return sorted(path for path in base.rglob("*.py") if "__pycache__" not in path.parts)


def _module_name_for(path: Path, package_root: Path, prefix: str) -> str:
    rel = path.relative_to(package_root).with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join([prefix, *parts]) if parts else prefix


def _resolve_import_targets(path: Path, package_root: Path, prefix: str) -> list[tuple[int, str, list[str]]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    current_mod = _module_name_for(path, package_root, prefix)
    is_pkg = path.name == "__init__.py"
    pkg_parts = current_mod.split(".") if is_pkg else current_mod.split(".")[:-1]
    results: list[tuple[int, str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            results.extend((node.lineno, alias.name, [alias.name.split(".")[-1]]) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names = [alias.name for alias in node.names]
            if node.level == 0:
                if node.module:
                    results.append((node.lineno, node.module, names))
            else:
                up = node.level - 1
                base_parts = pkg_parts[: len(pkg_parts) - up] if up <= len(pkg_parts) else []
                resolved = ".".join([*base_parts, node.module]) if node.module else ".".join(base_parts)
                results.append((node.lineno, resolved, names))
    return results


def _raw_imports(path: Path) -> list[tuple[int, str, list[str]]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    results: list[tuple[int, str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            results.extend((node.lineno, alias.name, [alias.name.split(".")[-1]]) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            results.append((node.lineno, node.module, [alias.name for alias in node.names]))
    return results


def test_sdk_imports_only_stdlib_packaging_and_self() -> None:
    allowed_roots = set(sys.stdlib_module_names) | {"packaging", "tradedag_sdk"}
    violations: list[str] = []
    for path in _python_files(SDK_ROOT):
        rel = path.relative_to(ROOT).as_posix()
        for lineno, module, _ in _resolve_import_targets(path, SDK_ROOT, "tradedag_sdk"):
            top = module.split(".")[0]
            if top not in allowed_roots:
                violations.append(f"{rel}:{lineno} -> {module}")
    assert violations == []


def test_five_layer_unidirectional_dag() -> None:
    violations: list[str] = []
    allowed_kernel_third_party = set(sys.stdlib_module_names) | {"tradedag_sdk", "pydantic"}
    platform_forbidden = frozenset(
        {
            "formula",
            "market",
            "sources",
            "watchlist",
            "trading",
            "workflow",
            "backtest",
            "http",
            "runtime",
            "plugin_host",
        }
    )
    mid_domains = ("formula", "market", "sources", "watchlist")
    higher_layers = frozenset({"trading", "workflow", "backtest", "runtime", "http"})

    for path in _python_files(SRC_ROOT / "kernel"):
        rel = path.relative_to(ROOT).as_posix()
        for lineno, module, _ in _resolve_import_targets(path, SRC_ROOT, "tradedag"):
            top = module.split(".")[0]
            if module == "tradedag.kernel" or module.startswith("tradedag.kernel."):
                continue
            if top not in allowed_kernel_third_party:
                violations.append(f"{rel}:{lineno} kernel 越界导入 {module}")

    for path in _python_files(SRC_ROOT / "platform"):
        rel = path.relative_to(ROOT).as_posix()
        for lineno, module, _ in _resolve_import_targets(path, SRC_ROOT, "tradedag"):
            parts = module.split(".")
            if len(parts) >= 2 and parts[0] == "tradedag" and parts[1] in platform_forbidden:
                violations.append(f"{rel}:{lineno} platform 禁止导入业务域 {module}")

    for domain in mid_domains:
        for path in _python_files(SRC_ROOT / domain):
            rel = path.relative_to(ROOT).as_posix()
            for lineno, module, _ in _resolve_import_targets(path, SRC_ROOT, "tradedag"):
                parts = module.split(".")
                if len(parts) >= 2 and parts[0] == "tradedag" and parts[1] in higher_layers:
                    violations.append(f"{rel}:{lineno} {domain} 禁止导入上层 {module}")

    assert violations == []


def test_pure_state_modules_have_no_storage_or_tx_dependencies() -> None:
    targets = (
        SRC_ROOT / "trading" / "ledger" / "state.py",
        SRC_ROOT / "watchlist" / "state.py",
    )
    violations: list[str] = []
    for path in targets:
        assert path.exists(), f"缺少纯状态模块 {path}"
        rel = path.relative_to(ROOT).as_posix()
        for lineno, module, names in _resolve_import_targets(path, SRC_ROOT, "tradedag"):
            if (
                module in {"sqlite3", "tradedag.kernel.tx"}
                or module.startswith(("sqlite3.", "tradedag.platform.db"))
                or module.endswith("._sql")
                or "._sql." in module
                or any(name in {"ReadTx", "WriteTx", "UnitOfWork", "read_conn", "write_conn"} for name in names)
            ):
                violations.append(f"{rel}:{lineno} 纯状态模块禁止导入 {module} ({names})")
    assert violations == []


def test_private_sql_encapsulation_and_no_db_leaks() -> None:
    violations: list[str] = []
    for path in _python_files(SRC_ROOT):
        rel = path.relative_to(ROOT).as_posix()
        in_platform_db = (SRC_ROOT / "platform" / "db") in path.parents
        is_private_sql = path.name == "_sql.py"
        current_mod = _module_name_for(path, SRC_ROOT, "tradedag")
        current_pkg = current_mod if path.name == "__init__.py" else current_mod.rsplit(".", 1)[0]

        for lineno, module, names in _resolve_import_targets(path, SRC_ROOT, "tradedag"):
            if not in_platform_db and not is_private_sql:
                if module == "sqlite3" or module.startswith("sqlite3."):
                    violations.append(f"{rel}:{lineno} 禁止在私有 _sql.py 外导入 {module}")
                if any(name in {"read_conn", "write_conn"} for name in names):
                    violations.append(f"{rel}:{lineno} 禁止在私有 _sql.py 外导入 {names}")

            if module.endswith("._sql") or "._sql." in module:
                sql_pkg = module.split("._sql", 1)[0]
                if not (current_pkg == sql_pkg or current_pkg.startswith(sql_pkg + ".")):
                    violations.append(f"{rel}:{lineno} 禁止跨域导入私有存储模块 {module}")

        if not in_platform_db and not is_private_sql:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            violations.extend(
                f"{rel}:{node.lineno} 禁止在私有 _sql.py 外编写 SQL"
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL_PATTERN.search(node.value)
            )

    assert violations == []


def test_schema_components_have_unique_ownership_and_no_cross_domain_sql() -> None:
    component_names = [component.name for component in ALL_SCHEMA_COMPONENTS]
    assert len(component_names) == len(set(component_names))

    all_tables = [table for component in ALL_SCHEMA_COMPONENTS for table in component.tables]
    assert len(all_tables) == len(set(all_tables))
    assert frozenset(all_tables) == expected_tables(ALL_SCHEMA_COMPONENTS)

    all_indexes = [index for component in ALL_SCHEMA_COMPONENTS for index in component.indexes]
    assert len(all_indexes) == len(set(all_indexes))
    assert frozenset(all_indexes) == expected_indexes(ALL_SCHEMA_COMPONENTS)
    assert expected_triggers(ALL_SCHEMA_COMPONENTS)

    owner_by_table = {table: component.name for component in ALL_SCHEMA_COMPONENTS for table in component.tables}
    sql_files_by_component: dict[str, Path] = {
        "formulas": SRC_ROOT / "formula" / "_sql.py",
        "market": SRC_ROOT / "market" / "_sql.py",
        "sources": SRC_ROOT / "sources" / "_sql.py",
        "watchlists": SRC_ROOT / "watchlist" / "_sql.py",
        "workflows": SRC_ROOT / "workflow" / "_sql.py",
        "account": SRC_ROOT / "trading" / "account" / "_sql.py",
        "execution": SRC_ROOT / "trading" / "execution" / "_sql.py",
        "portfolio": SRC_ROOT / "trading" / "ledger" / "_sql.py",
    }
    violations: list[str] = []
    for component in ALL_SCHEMA_COMPONENTS:
        if component.name == "core":
            continue
        module_path = sql_files_by_component[component.name]
        assert module_path.exists(), f"缺少域存储模块 {module_path}"
        tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL_PATTERN.search(node.value):
                for table, owner in owner_by_table.items():
                    if owner != component.name and re.search(rf"\b{re.escape(table)}\b", node.value):
                        violations.append(
                            f"{module_path.relative_to(ROOT).as_posix()}:{node.lineno} 的 SQL 引用了 {owner} 域的表 {table}"
                        )
    assert violations == []


def test_http_framework_confined_to_http_and_workbench() -> None:
    allowed_runtime_http = {
        SRC_ROOT / "runtime" / "workbench.py",
        SRC_ROOT / "runtime" / "capabilities.py",
    }
    violations: list[str] = []
    for path in _python_files(SRC_ROOT):
        if (SRC_ROOT / "http") in path.parents or path in allowed_runtime_http:
            continue
        rel = path.relative_to(ROOT).as_posix()
        for lineno, module, _ in _resolve_import_targets(path, SRC_ROOT, "tradedag"):
            top = module.split(".")[0]
            if top in {"fastapi", "starlette"}:
                violations.append(f"{rel}:{lineno} 禁止在 http/runtime 装配外导入 {module}")
            if module == "tradedag.http" or module.startswith("tradedag.http."):
                violations.append(f"{rel}:{lineno} 禁止依赖 HTTP 层 {module}")
    assert violations == []


def test_no_legacy_or_concrete_plugin_imports_in_host_and_tests() -> None:
    scan_targets = (
        SRC_ROOT,
        SDK_ROOT,
        ROOT / "examples",
        ROOT / "tests" / "conftest.py",
        ROOT / "tests" / "support",
        ROOT / "tests" / "architecture",
        ROOT / "tests" / "unit",
        ROOT / "tests" / "integration",
        ROOT / "tests" / "scenarios",
    )
    violations: list[str] = []
    for target in scan_targets:
        for path in _python_files(target):
            rel = path.relative_to(ROOT).as_posix()
            for lineno, module, _ in _raw_imports(path):
                top = module.split(".")[0]
                if top in LEGACY_TOP_LEVEL_PACKAGES:
                    violations.append(f"{rel}:{lineno} 遗留顶层包导入 {module}")
                if module == "app.plugin_api" or module.startswith("app.plugin_api."):
                    violations.append(f"{rel}:{lineno} 遗留 app.plugin_api 导入 {module}")
                if top in FORBIDDEN_PLUGIN_IMPORTS:
                    violations.append(f"{rel}:{lineno} 禁止宿主/测试直接导入具体插件 {module}")

    assert violations == []
    assert "eltdx" not in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "eltdx" not in (ROOT / "start-tradedag.cmd").read_text(encoding="utf-8")
    assert "eltdx" not in (ROOT / "start-tradedag.sh").read_text(encoding="utf-8")


def test_no_mutable_callback_backpatching_in_host() -> None:
    violations: list[str] = []
    for path in _python_files(SRC_ROOT):
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                violations.extend(
                    f"{rel}:{node.lineno} 禁止回调回填赋值 .{target.attr} ="
                    for target in node.targets
                    if isinstance(target, ast.Attribute) and target.attr in FORBIDDEN_CALLBACK_PATCH_ATTRS
                )
            elif isinstance(node, ast.Attribute) and node.attr in {
                "reconcile_account",
                "require_account_allocation",
                "block_rejected_resource",
            }:
                violations.append(f"{rel}:{node.lineno} 遗留旧回调属性 .{node.attr}")
    assert violations == []


def test_cli_entry_has_no_top_level_heavy_imports() -> None:
    cli_path = SRC_ROOT / "cli.py"
    tree = ast.parse(cli_path.read_text(encoding="utf-8"), filename=str(cli_path))
    forbidden = {"uvicorn", "fastapi", "starlette", "sqlite3"}
    violations: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            violations.extend(
                f"cli.py:{node.lineno} -> {alias.name}" for alias in node.names if alias.name.split(".")[0] in forbidden
            )
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module
            and node.module.split(".")[0] in forbidden
        ):
            violations.append(f"cli.py:{node.lineno} -> {node.module}")
    assert violations == []
