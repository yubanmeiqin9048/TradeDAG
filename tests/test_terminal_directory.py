from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.host import open_workbench
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID
from app.plugins import PluginManager
from factors.builtin_formulas import BUILTIN_FORMULAS
from storage.database import WorkbenchDatabase
from storage.settings import Settings
from tests.test_execution import Clock


def test_empty_plugin_directory_keeps_workbench_available(tmp_path: Path) -> None:
    with (
        open_workbench(tmp_path / "data", port=9001, plugin_directory=tmp_path / "plugins", synchronous="OFF") as app,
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
        assert http.get("/api/workbench/account").status_code == 503


SOURCE = """from app.plugin_api import ConfigField
from tests.terminal_fake import OfflinePlugin
class Plugin(OfflinePlugin):
    fields = (
        ConfigField("account_id", "账户", "text", "完整身份"),
        ConfigField("count", "次数", "integer", "整次数", default=2),
        ConfigField("enabled", "启用", "boolean", "开关", default=False),
        ConfigField("mode", "模式", "choice", "选择模式", choices=("A", "B"), default="A"),
    )
"""


def source_plugin(
    tmp_path: Path,
    source: str = SOURCE,
    *,
    plugin_id: str = "demo",
    framework_version: int = 2,
    terminal_version: int = 2,
) -> Path:
    directory = tmp_path / "plugins" / "demo"
    directory.mkdir(parents=True)
    (directory / "plugin.toml").write_text(
        f'plugin_id = "{plugin_id}"\n'
        'name = "离线终端替身"\n'
        'version = "3.4.5"\n'
        f"framework_version = {framework_version}\n"
        'requires_python = ">=3.14"\n\n'
        "[capabilities]\n"
        f"terminal = {terminal_version}\n",
        encoding="utf-8",
    )
    (directory / "__init__.py").write_text(source, encoding="utf-8")
    return directory.parent


def test_source_plugin_defaults_configuration_and_restart(tmp_path: Path) -> None:
    directory = source_plugin(tmp_path)
    base = "http://127.0.0.1:9001"
    expected_values = {"account_id": "test", "count": 2, "enabled": False, "mode": "A"}
    for restarted in (False, True):
        with (
            open_workbench(tmp_path / "data", port=9001, plugin_directory=directory, synchronous="OFF") as app,
            TestClient(
                app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214), headers={"Origin": base}
            ) as http,
        ):
            overview = http.get("plugins").json()
            assert overview["plugins"][0]["version"] == "3.4.5"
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
        ('raise RuntimeError("private-configuration")', "demo", 2, 2),
        (SOURCE, "demo", 99, 2),
        (SOURCE, "demo", 2, 99),
        (SOURCE, "wrong", 2, 2),
    ],
)
def test_broken_source_is_isolated_without_leaking_import_error(
    tmp_path: Path, source: str, plugin_id: str, framework_version: int, terminal_version: int
) -> None:
    directory = source_plugin(
        tmp_path,
        source,
        plugin_id=plugin_id,
        framework_version=framework_version,
        terminal_version=terminal_version,
    )
    db = WorkbenchDatabase.initialize(tmp_path / "data")
    settings = Settings(db)
    settings.set_single_selection(TERMINAL_CAPABILITY_ID, "demo")
    clock = Clock()
    manager = PluginManager(settings, clock, directory=directory)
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
