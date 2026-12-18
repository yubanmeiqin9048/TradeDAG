"""
集中存储与模块边界静态检查：验证生产 SQL 与表定义唯一归属 storage、无跨域读表、无反向依赖及无公开通用 CRUD。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from storage.registry import SCHEMA_COMPONENTS, expected_indexes, expected_tables, expected_triggers

ROOT = Path(__file__).resolve().parent.parent
PRODUCTION_DIRS = (
    "account",
    "app",
    "contracts",
    "execution_rules",
    "factors",
    "api",
    "market",
    "portfolio",
    "scheduler",
    "sources",
    "web",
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
ALLOWED_SQLITE3_EXCEPTIONS = frozenset(
    {
        "DatabaseError",
        "Error",
        "OperationalError",
        "SQLITE_BUSY",
        "SQLITE_LOCKED",
    }
)
ALLOWED_STORAGE_IMPORTS: dict[str, frozenset[str]] = {
    "account": frozenset({"storage.account", "storage.account_state"}),
    "contracts": frozenset(),
    "execution_rules": frozenset({"storage.execution", "storage.account_state"}),
    "factors": frozenset({"storage.formulas"}),
    "api": frozenset({"storage.backups", "storage.change_tracking"}),
    "market": frozenset({"storage.market"}),
    "sources": frozenset({"storage.sources"}),
    "portfolio": frozenset({"storage.portfolio", "storage.account_state"}),
    "scheduler": frozenset({"storage.workflows"}),
    "web": frozenset(),
}
FORBIDDEN_STORAGE_HELPERS = frozenset(
    {
        "_read_conn",
        "_write_conn",
        "_ReadTx",
        "_WriteTx",
        "run_read_tx",
        "run_write_tx",
    }
)
FORBIDDEN_LEGACY_CALLBACK_ATTRS = frozenset(
    {
        "reconcile_account",
        "require_account_allocation",
        "block_rejected_resource",
    }
)
API_MODULES_WITHOUT_DIRECT_STORAGE = (
    "api/account.py",
    "api/execution.py",
    "api/factors.py",
    "api/sources.py",
    "api/portfolio.py",
    "api/workflows.py",
)


def _python_files(relative_dir: str) -> list[Path]:
    base = ROOT / relative_dir
    if base.is_file():
        return [base]
    return sorted(path for path in base.rglob("*.py") if "__pycache__" not in path.parts)


def test_no_raw_sql_or_db_connection_leaks_outside_storage() -> None:
    """
    验证 storage 以外的全部生产代码不含原始 SQL、DDL、底层连接调用或 storage 私有辅助导入。
    """
    violations: list[str] = []
    files = [path for directory in PRODUCTION_DIRS for path in _python_files(directory)]
    files.append(ROOT / "main.py")

    for path in files:
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "sqlite3" or alias.name.startswith("sqlite3."):
                        violations.append(f"{rel}: 禁止直接 import {alias.name}")
                    if alias.name == "storage.tx" or alias.name.startswith("storage._"):
                        violations.append(f"{rel}: 禁止导入 {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module == "sqlite3":
                    disallowed = [a.name for a in node.names if a.name not in ALLOWED_SQLITE3_EXCEPTIONS]
                    if disallowed:
                        violations.append(f"{rel}: 禁止从 sqlite3 导入 {disallowed}")
                if node.module == "storage.tx" or node.module.startswith("storage._"):
                    violations.append(f"{rel}: 禁止从 {node.module} 导入")
                if node.module == "storage" or node.module.startswith("storage."):
                    leaked = [
                        a.name for a in node.names if a.name in FORBIDDEN_STORAGE_HELPERS or a.name.startswith("_")
                    ]
                    if leaked:
                        violations.append(f"{rel}: 禁止从 {node.module} 导入私有存储符号 {leaked}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL_PATTERN.search(node.value):
                violations.append(f"{rel}:{node.lineno}: 检测到非 storage 生产 SQL 字符串")

    assert violations == []


def test_business_domains_import_only_their_own_typed_storage_and_respect_direction() -> None:
    """
    验证各业务域只导入所属领域的类型化存储、账本不反向依赖账户核对、HTTP 路由层不绕过业务服务直连存储。
    """
    violations: list[str] = []
    for package, allowed in ALLOWED_STORAGE_IMPORTS.items():
        for path in _python_files(package):
            rel = path.relative_to(ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if (alias.name == "storage" or alias.name.startswith("storage.")) and alias.name not in allowed:
                            violations.append(f"{rel}: 越界导入 {alias.name}")
                        if package == "portfolio" and (alias.name == "account" or alias.name.startswith("account.")):
                            violations.append(f"{rel}: 账本禁止反向依赖 {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    if (node.module == "storage" or node.module.startswith("storage.")) and node.module not in allowed:
                        violations.append(f"{rel}: 越界导入 {node.module}")
                    if package == "portfolio" and (node.module == "account" or node.module.startswith("account.")):
                        violations.append(f"{rel}: 账本禁止反向依赖 {node.module}")

    for rel in API_MODULES_WITHOUT_DIRECT_STORAGE:
        path = ROOT / rel
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                violations.extend(
                    f"{rel}: HTTP 路由禁止直接导入存储模块 {alias.name}"
                    for alias in node.names
                    if alias.name == "storage" or alias.name.startswith("storage.")
                )
            elif (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module
                and (node.module == "storage" or node.module.startswith("storage."))
            ):
                violations.append(f"{rel}: HTTP 路由禁止直接导入存储模块 {node.module}")

    assert violations == []


def test_storage_domain_modules_have_unique_table_ownership_and_no_cross_domain_sql() -> None:
    """
    验证显式存储登记中每张表、每个索引与触发器都有唯一业务所有者，且各域存储 SQL 不引用其他域表名。
    """
    component_names = [component.name for component in SCHEMA_COMPONENTS]
    assert len(component_names) == len(set(component_names))

    all_tables = [table for component in SCHEMA_COMPONENTS for table in component.tables]
    assert len(all_tables) == len(set(all_tables))
    assert frozenset(all_tables) == expected_tables()

    all_indexes = [index for component in SCHEMA_COMPONENTS for index in component.indexes]
    assert len(all_indexes) == len(set(all_indexes))
    assert frozenset(all_indexes) == expected_indexes()
    assert expected_triggers()

    owner_by_table = {table: component.name for component in SCHEMA_COMPONENTS for table in component.tables}
    violations: list[str] = []
    for component in SCHEMA_COMPONENTS:
        if component.name == "core":
            continue
        module_path = ROOT / "storage" / f"{component.name}.py"
        assert module_path.exists(), f"缺少域存储模块 {module_path}"
        tree = ast.parse(module_path.read_text(encoding="utf-8"), filename=str(module_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL_PATTERN.search(node.value):
                for table, owner in owner_by_table.items():
                    if owner != component.name and re.search(rf"\b{re.escape(table)}\b", node.value):
                        violations.append(
                            f"storage/{component.name}.py:{node.lineno} 的 SQL 引用了 {owner} 域的表 {table}"
                        )
    assert violations == []


def test_no_public_generic_crud_or_legacy_account_callbacks_remain() -> None:
    """
    验证生产代码中不存在公开通用 CRUD（Records）或旧账户核对回调属性赋值。
    """
    violations: list[str] = []
    for directory in (*PRODUCTION_DIRS, "storage"):
        for path in _python_files(directory):
            rel = path.relative_to(ROOT).as_posix()
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and node.name == "Records":
                    violations.append(f"{rel}: 仍存在公开通用 CRUD 类 Records")
                elif isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_LEGACY_CALLBACK_ATTRS:
                    violations.append(f"{rel}:{node.lineno}: 仍引用旧账户核对回调 {node.attr}")
    assert violations == []
