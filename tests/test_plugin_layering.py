"""
通用插件框架分层约束检查（附属于接缝 2）：使用 AST 静态检查模块依赖与插件装配边界。
"""

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUSINESS_PACKAGES = ("account", "factors", "execution_rules", "portfolio", "scheduler", "market")
NON_ASSEMBLY_PACKAGES = (*BUSINESS_PACKAGES, "storage", "management", "contracts")
FORBIDDEN_BUSINESS_PREFIXES = ("plugins", "examples", "terminals", "app.plugins", "app.host")
FORBIDDEN_PLUGIN_LOADER_NAMES = frozenset({"PluginManager", "load_plugin", "load_plugin_class", "PluginContext"})


def _python_files(relative_dir: str) -> list[Path]:
    base = ROOT / relative_dir
    return sorted(path for path in base.rglob("*.py") if "__pycache__" not in path.parts)


def _imports(path: Path) -> tuple[list[str], list[str]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: list[str] = []
    imported_names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.append(alias.name)
                imported_names.append(alias.name.split(".")[-1])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.append(node.module)
            imported_names.extend(alias.name for alias in node.names)
    return modules, imported_names


def test_plugin_api_depends_only_on_stdlib_and_contracts() -> None:
    allowed_roots = set(sys.stdlib_module_names) | {"contracts"}
    violations: list[str] = []
    for path in _python_files("app/plugin_api"):
        modules, _ = _imports(path)
        violations.extend(
            f"{path.relative_to(ROOT)} -> {mod}"
            for mod in modules
            if mod != "app.plugin_api"
            and not mod.startswith("app.plugin_api.")
            and mod.split(".")[0] not in allowed_roots
        )
    assert violations == []


def test_business_modules_do_not_import_plugin_implementations_or_assembly() -> None:
    violations: list[str] = []
    for package in BUSINESS_PACKAGES:
        for path in _python_files(package):
            modules, _ = _imports(path)
            violations.extend(
                f"{path.relative_to(ROOT)} -> {mod}"
                for mod in modules
                if any(mod == prefix or mod.startswith(prefix + ".") for prefix in FORBIDDEN_BUSINESS_PREFIXES)
            )
    assert violations == []


def test_plugin_loading_and_instantiation_confined_to_host_assembly() -> None:
    violations: list[str] = []
    for package in NON_ASSEMBLY_PACKAGES:
        for path in _python_files(package):
            modules, names = _imports(path)
            violations.extend(
                f"{path.relative_to(ROOT)} imports {mod}"
                for mod in modules
                if mod == "app.plugins" or mod.startswith("app.plugins.")
            )
            violations.extend(
                f"{path.relative_to(ROOT)} imports {name}" for name in names if name in FORBIDDEN_PLUGIN_LOADER_NAMES
            )
    assert violations == []


def test_no_legacy_terminal_api_or_terminal_plugins_imports_remain() -> None:
    violations: list[str] = []
    scan_dirs = (
        "account",
        "app",
        "contracts",
        "execution_rules",
        "factors",
        "management",
        "market",
        "portfolio",
        "scheduler",
        "storage",
        "tests",
        "examples",
    )
    for directory in scan_dirs:
        for path in _python_files(directory):
            modules, _ = _imports(path)
            violations.extend(
                f"{path.relative_to(ROOT)} -> {mod}"
                for mod in modules
                if mod in ("app.terminal_api", "app.terminal_plugins") or mod.startswith("app.terminal_api.")
            )
    assert violations == []


def test_no_gushi_protocol_module_or_imports_remain_in_host() -> None:
    assert not (ROOT / "market" / "gushi_source.py").exists()
    assert not (ROOT / "market" / "sources.py").exists()
    violations: list[str] = []
    scan_dirs = (
        "account",
        "app",
        "contracts",
        "execution_rules",
        "factors",
        "management",
        "market",
        "portfolio",
        "scheduler",
        "storage",
        "tests",
        "examples",
    )
    for directory in scan_dirs:
        for path in _python_files(directory):
            modules, names = _imports(path)
            violations.extend(
                f"{path.relative_to(ROOT)} -> {mod}"
                for mod in modules
                if mod in ("market.gushi_source", "market.sources")
            )
            violations.extend(
                f"{path.relative_to(ROOT)} imports {name}"
                for name in names
                if name in ("GushiSources", "GushiSourceReader")
            )
    assert violations == []


def test_no_eltdx_imports_or_host_dependency_remain() -> None:
    violations: list[str] = []
    scan_dirs = (
        "account",
        "app",
        "contracts",
        "execution_rules",
        "factors",
        "management",
        "market",
        "portfolio",
        "scheduler",
        "storage",
        "tests",
        "examples",
    )
    forbidden_modules = ("eltdx", "market.eltdx", "market.market", "market.requests")
    for directory in scan_dirs:
        for path in _python_files(directory):
            modules, _ = _imports(path)
            violations.extend(
                f"{path.relative_to(ROOT)} -> {mod}"
                for mod in modules
                if any(mod == prefix or mod.startswith(prefix + ".") for prefix in forbidden_modules)
            )
    assert violations == []
    assert "eltdx" not in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "eltdx" not in (ROOT / "start-tradedag.cmd").read_text(encoding="utf-8")


def test_no_legacy_connection_or_terminal_config_symbols_remain() -> None:
    forbidden = frozenset(
        {
            "ConnectionId",
            "ConnectionSettings",
            "ConnectionView",
            "Credential",
            "TerminalConfiguration",
            "TerminalField",
            "TerminalPluginView",
            "TerminalView",
        }
    )
    violations: list[str] = []
    scan_dirs = (
        "account",
        "app",
        "contracts",
        "execution_rules",
        "factors",
        "management",
        "market",
        "portfolio",
        "scheduler",
        "storage",
        "examples",
    )
    for directory in scan_dirs:
        for path in _python_files(directory):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and node.name in forbidden:
                    violations.append(f"{path.relative_to(ROOT)} defines class {node.name}")
                elif isinstance(node, ast.ImportFrom):
                    violations.extend(
                        f"{path.relative_to(ROOT)} imports {alias.name}"
                        for alias in node.names
                        if alias.name in forbidden
                    )
    assert violations == []
