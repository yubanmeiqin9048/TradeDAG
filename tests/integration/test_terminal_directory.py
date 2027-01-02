from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import FRAMEWORK_VERSION
from tradedag_sdk.terminal import TERMINAL_API_VERSION, TERMINAL_CAPABILITY_ID

from tests.support.scenes import Clock
from tradedag.formula import BUILTIN_FORMULAS
from tradedag.platform.db import Settings, WorkbenchDatabase
from tradedag.plugin_host import IsolatedPackageBackend, PluginManager
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS


def test_empty_plugin_environment_keeps_workbench_available(tmp_path: Path) -> None:
    backend = IsolatedPackageBackend(tmp_path / "site")
    with (
        open_workbench(
            tmp_path / "data",
            port=9001,
            plugin_state_root=tmp_path / "state",
            package_backend=backend,
            synchronous="OFF",
        ) as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        overview = http.get("/api/workbench/plugins").json()
        assert overview["plugins"] == []
        terminal = next(c for c in overview["capabilities"] if c["capability_id"] == "terminal")
        assert (
            terminal["active_selection"] == []
            and terminal["plugin_state"] == "unselected"
            and terminal["service_state"] == "limited"
        )
        assert http.get("/api/workbench/formulas").json()["total"] == len(BUILTIN_FORMULAS)
        account_response = http.get("/api/workbench/account")
        assert account_response.status_code == 200
        assert account_response.json() is None


SOURCE = """from tradedag_sdk import ConfigField
from tests.support.terminal_fake import OfflinePlugin
class Plugin(OfflinePlugin):
    fields = (
        ConfigField("account_id", "账户", "text", "完整身份"),
        ConfigField("count", "次数", "integer", "整次数", default=2),
        ConfigField("enabled", "启用", "boolean", "开关", default=False),
        ConfigField("mode", "模式", "choice", "选择模式", choices=("A", "B"), default="A"),
    )
"""


def _install_demo_package(
    tmp_path: Path,
    source: str = SOURCE,
    *,
    plugin_id: str = "demo",
    framework_version: int = FRAMEWORK_VERSION,
    terminal_version: int = TERMINAL_API_VERSION,
) -> IsolatedPackageBackend:
    src = tmp_path / "pkg_src" / "tradedag-demo"
    pkg_dir = src / "tradedag_demo"
    pkg_dir.mkdir(parents=True)
    (src / "pyproject.toml").write_text(
        "[project]\n"
        'name = "tradedag-demo"\n'
        'version = "3.4.5"\n'
        'requires-python = ">=3.14"\n\n'
        '[project.entry-points."tradedag.plugins"]\n'
        f'{plugin_id} = "tradedag_demo:Plugin"\n\n'
        "[tool.tradedag]\n"
        f'plugin_id = "{plugin_id}"\n'
        'name = "离线终端替身"\n'
        f"framework_version = {framework_version}\n\n"
        "[tool.tradedag.capabilities]\n"
        f"terminal = {terminal_version}\n",
        encoding="utf-8",
    )
    (pkg_dir / "__init__.py").write_text(source, encoding="utf-8")
    backend = IsolatedPackageBackend(tmp_path / "site")
    backend.install(src, editable=False)
    return backend


def test_installed_package_defaults_configuration_and_restart(tmp_path: Path) -> None:
    backend = _install_demo_package(tmp_path)
    state_root = tmp_path / "state"
    base = "http://127.0.0.1:9001"
    expected_values = {"account_id": "test", "count": 2, "enabled": False, "mode": "A"}
    for restarted in (False, True):
        with (
            open_workbench(
                tmp_path / "data",
                port=9001,
                plugin_state_root=state_root,
                package_backend=backend,
                synchronous="OFF",
            ) as app,
            TestClient(
                app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214), headers={"Origin": base}
            ) as http,
        ):
            overview = http.get("plugins").json()
            assert overview["plugins"][0]["version"] == "3.4.5"
            assert overview["plugins"][0]["package_name"] == "tradedag-demo"
            view = next(c for c in overview["capabilities"] if c["capability_id"] == "terminal")
            if restarted:
                assert view["active_selection"] == ["demo"]
                assert view["plugin_state"] == "available"
                assert "restart_required" not in view
                assert http.get("plugins/demo/config").json()["values"] == expected_values
                assert http.post("terminal/connect").json()["service_state"] == "available"
            else:
                response = http.put("plugins/demo/config", json={"values": {"account_id": "test", "count": "2"}})
                assert response.status_code == 422
                saved = http.put("plugins/demo/config", json={"values": {"account_id": "test"}})
                assert saved.status_code == 200 and saved.json()["values"] == expected_values
                selected = http.put("plugins/capabilities/terminal", json={"plugin_id": "demo"})
                assert selected.status_code == 200
                assert selected.json()["active_selection"] == ["demo"]
                assert selected.json()["plugin_state"] == "available"
                assert "restart_required" not in selected.json()
                assert http.post("terminal/connect").json()["service_state"] == "available"
                assert (
                    http.put("terminal", json={"plugin_id": "demo", "values": {"account_id": "test"}}).status_code
                    == 405
                )


@pytest.mark.parametrize(
    ("source", "plugin_id", "framework_version", "terminal_version"),
    [
        ('raise RuntimeError("private-configuration")', "demo", FRAMEWORK_VERSION, TERMINAL_API_VERSION),
        (SOURCE, "demo", 99, TERMINAL_API_VERSION),
        (SOURCE, "demo", FRAMEWORK_VERSION, 99),
    ],
)
def test_broken_package_is_isolated_without_leaking_import_error(
    tmp_path: Path, source: str, plugin_id: str, framework_version: int, terminal_version: int
) -> None:
    backend = _install_demo_package(
        tmp_path,
        source,
        plugin_id=plugin_id,
        framework_version=framework_version,
        terminal_version=terminal_version,
    )
    db = replace(WorkbenchDatabase.initialize(tmp_path / "data", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    settings.set_single_selection(TERMINAL_CAPABILITY_ID, "demo")
    clock = Clock()
    manager = PluginManager(settings, clock, state_root=tmp_path / "state", package_backend=backend)
    try:
        record = manager.records()[0]
        assert (
            record.state in ("load_failed", "incompatible") or record.capabilities["terminal"].state == "incompatible"
        )
        assert "private-configuration" not in (record.reason or "")
        assert "private-configuration" not in (record.capabilities[TERMINAL_CAPABILITY_ID].reason or "")
        assert manager.single_capability(TERMINAL_CAPABILITY_ID) is None
    finally:
        manager.close()
