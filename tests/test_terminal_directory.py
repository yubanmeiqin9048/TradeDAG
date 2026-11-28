"""
通过工作台 HTTP 验证源码目录发现，测试不安装真实终端插件。
"""

import pytest
from fastapi.testclient import TestClient

from app.host import open_workbench


def test_empty_plugin_directory_keeps_workbench_available(tmp_path):
    with (
        open_workbench(tmp_path / "data", port=9001, terminal_directory=tmp_path / "terminals") as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        terminal = http.get("/api/workbench/terminal").json()
        assert terminal["plugins"] == [] and terminal["state"] == "limited"
        assert http.get("/api/workbench/formulas").json()["total"] == 23
        assert http.get("/api/workbench/account").status_code == 503


SOURCE = """from tests.terminal_fake import OfflinePlugin
from app.terminal_api.plugin import ConfigField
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


def source_plugin(tmp_path, source=SOURCE):
    directory = tmp_path / "terminals" / "demo"
    directory.mkdir(parents=True)
    (directory / "__init__.py").write_text(source, encoding="utf-8")
    (directory / "version.py").write_text('VERSION = "3.4.5"\n', encoding="utf-8")
    return directory.parent


def test_source_plugin_defaults_configuration_and_restart(tmp_path):
    directory = source_plugin(tmp_path)
    base = "http://127.0.0.1:9001"
    expected = {"plugin_id": "demo", "values": {"account_id": "test", "count": 2, "enabled": False, "mode": "A"}}
    for restarted in (False, True):
        with (
            open_workbench(tmp_path / "data", port=9001, terminal_directory=directory) as app,
            TestClient(
                app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214), headers={"Origin": base}
            ) as http,
        ):
            view = http.get("terminal").json()
            assert view["plugins"][0]["version"] == "3.4.5"
            assert view["plugins"][0]["available"]
            if restarted:
                assert view["configuration"] == expected and not view["restart_required"]
                assert (
                    http.post("terminal/connect", headers={"Idempotency-Key": "connect"}).json()["state"] == "available"
                )
            else:
                for value in (True, "2", 2.0, 2.5):
                    response = http.put(
                        "terminal",
                        json={"plugin_id": "demo", "values": {"account_id": "test", "count": value}},
                        headers={"Idempotency-Key": "bad"},
                    )
                    assert response.status_code == 422
                result = http.put(
                    "terminal",
                    json={"plugin_id": "demo", "values": {"account_id": "test"}},
                    headers={"Idempotency-Key": "save"},
                )
                assert result.json()["configuration"] == expected and result.json()["restart_required"]
                assert http.post("terminal/connect", headers={"Idempotency-Key": "connect"}).status_code == 409


@pytest.mark.parametrize(
    "change",
    [
        'raise RuntimeError("private-configuration")',
        SOURCE + "\n    api_version = 99\n",
        SOURCE + '\n    plugin_id = "wrong"\n',
        SOURCE + '\n    version = ""\n',
        SOURCE + "\n    query = None\n",
        SOURCE + "\n    def send(self): pass\n",
        SOURCE + '\n    def account_id(self): return "test"\n',
    ],
)
def test_broken_source_is_isolated_without_leaking_import_error(tmp_path, change):
    directory = source_plugin(tmp_path, change)
    with (
        open_workbench(tmp_path / "data", port=9001, terminal_directory=directory) as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        response = http.get("/api/workbench/terminal")
        plugin = response.json()["plugins"][0]
        assert not plugin["available"] and "terminals/demo" in plugin["reason"]
        assert "private-configuration" not in response.text
        assert http.get("/api/workbench/formulas").status_code == 200


def test_new_declared_defaults_do_not_require_another_restart(tmp_path):
    import json

    directory = source_plugin(tmp_path)
    base = "http://127.0.0.1:9001"
    with open_workbench(tmp_path / "data", port=9001, terminal_directory=directory):
        pass
    path = tmp_path / "data" / "workbench.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["terminal"] = {"plugin_id": "demo", "values": {"account_id": "test"}}
    path.write_text(json.dumps(document), encoding="utf-8")
    with (
        open_workbench(tmp_path / "data", port=9001, terminal_directory=directory) as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3214),
            headers={"Origin": base, "Idempotency-Key": "defaults"},
        ) as http,
    ):
        assert not http.get("terminal").json()["restart_required"]
        assert http.post("terminal/connect").json()["state"] == "available"
        saved = http.put("terminal", json=document["terminal"])
        assert not saved.json()["restart_required"]
        assert http.post("terminal/connect").json()["state"] == "available"
