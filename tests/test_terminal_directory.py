"""
插件发现与配置规则直接验证服务；保留 HTTP 装配和重启接线检查。
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.host import open_workbench
from app.plugins import PluginManager
from app.terminal_bridge import TerminalBridge
from execution_rules.terminal import WorkbenchTerminal
from storage.workbench import WorkbenchDatabase
from storage.workbench_settings import Settings
from tests.test_workbench_execution import Clock


def test_empty_plugin_directory_keeps_workbench_available(tmp_path: Path) -> None:
    with (
        open_workbench(tmp_path / "data", port=9001, plugin_directory=tmp_path / "plugins", synchronous="OFF") as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        terminal = http.get("/api/workbench/terminal").json()
        assert terminal["plugins"] == [] and terminal["state"] == "limited"
        assert http.get("/api/workbench/formulas").json()["total"] == 23
        assert http.get("/api/workbench/account").status_code == 503


SOURCE = """from app.plugin_api import ConfigField
from tests.terminal_fake import OfflinePlugin
from .version import VERSION
class Plugin(OfflinePlugin):
    plugin_id = "demo"
    version = VERSION
    fields = (
        ConfigField("account_id", "账户", "text", "完整身份"),
        ConfigField("count", "次数", "integer", "整次数", default=2),
        ConfigField("enabled", "启用", "boolean", "开关", default=False),
        ConfigField("mode", "模式", "choice", "选择模式", choices=("A", "B"), default="A"),
    )
"""


def source_plugin(tmp_path: Path, source: str = SOURCE) -> Path:
    directory = tmp_path / "plugins" / "demo"
    directory.mkdir(parents=True)
    (directory / "__init__.py").write_text(source, encoding="utf-8")
    (directory / "version.py").write_text('VERSION = "3.4.5"\n', encoding="utf-8")
    return directory.parent


def test_source_plugin_defaults_configuration_and_restart(tmp_path: Path) -> None:
    directory = source_plugin(tmp_path)
    base = "http://127.0.0.1:9001"
    expected = {"plugin_id": "demo", "values": {"account_id": "test", "count": 2, "enabled": False, "mode": "A"}}
    for restarted in (False, True):
        with (
            open_workbench(tmp_path / "data", port=9001, plugin_directory=directory, synchronous="OFF") as app,
            TestClient(
                app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214), headers={"Origin": base}
            ) as http,
        ):
            view = http.get("terminal").json()
            assert view["plugins"][0]["version"] == "3.4.5"
            assert view["plugins"][0]["available"]
            if restarted:
                assert view["configuration"] == expected and not view["restart_required"]
                assert http.post("terminal/connect").json()["state"] == "available"
            else:
                response = http.put(
                    "terminal", json={"plugin_id": "demo", "values": {"account_id": "test", "count": "2"}}
                )
                assert response.status_code == 422
                result = http.put("terminal", json={"plugin_id": "demo", "values": {"account_id": "test"}})
                assert result.json()["configuration"] == expected and result.json()["restart_required"]
                assert http.post("terminal/connect").status_code == 409


@pytest.mark.parametrize(
    "change",
    [
        'raise RuntimeError("private-configuration")',
        SOURCE + "\n    framework_version = 99\n",
        SOURCE + '\n    capabilities = {"terminal": 99}\n',
        SOURCE + '\n    plugin_id = "wrong"\n',
    ],
)
def test_broken_source_is_isolated_without_leaking_import_error(tmp_path: Path, change: str) -> None:
    """
    导入和声明错误只禁用对应插件，公开视图不泄漏导入异常。
    """
    directory = source_plugin(tmp_path, change)
    db = WorkbenchDatabase.initialize(tmp_path / "data")
    settings = Settings(db)
    clock = Clock()
    manager = PluginManager(settings, clock, directory=directory)
    terminal = WorkbenchTerminal(db, clock)
    bridge = TerminalBridge(manager, terminal, settings)
    try:
        view = bridge.view()
        plugin = view.plugins[0]
        assert not plugin.available and plugin.reason is not None
        assert "private-configuration" not in view.model_dump_json()
        assert view.state == "limited"
    finally:
        terminal.close()
        manager.close()
