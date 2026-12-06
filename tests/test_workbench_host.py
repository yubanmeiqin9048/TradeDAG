from pathlib import Path
from typing import ClassVar

from fastapi.testclient import TestClient

from app.data_directory import DataDirectory
from app.host import open_workbench
from app.plugin_api import FRAMEWORK_VERSION, ConfigField, ConfigValue, Plugin
from management.workbench_api import openapi_contract


def test_official_assembly_has_every_route(tmp_path: Path) -> None:
    with open_workbench(tmp_path, port=9001, plugins=(), synchronous="OFF") as app:
        assert app.openapi() == openapi_contract()


def test_official_assembly_has_builtin_formulas_but_no_account_evidence(tmp_path: Path) -> None:
    with (
        open_workbench(tmp_path, port=9001, plugins=(), synchronous="OFF") as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        assert http.get("/openapi.json").json() == openapi_contract()
        assert http.get("/api/workbench/formulas").json()["total"] == 23
        result = http.get("/api/workbench/account")
        assert result.status_code == 503
        assert result.json()["code"] == "read_failed"


def test_backup_restores_settings_and_unit_to_separate_store(tmp_path: Path) -> None:
    class _SecretPlugin(Plugin):
        plugin_id = "demo_secret"
        name = "备份测试插件"
        version = "1.0.0"
        framework_version = FRAMEWORK_VERSION
        capabilities: ClassVar[dict[str, int]] = {"sources": 1}

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (ConfigField("token", "凭据", "secret", "测试令牌"),)

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return {"token": str(config.get("token", ""))}

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return None

        def close(self) -> None:
            return None

    live, restored = tmp_path / "live", tmp_path / "restored"
    base = "http://127.0.0.1:9001"

    def client(app):
        return TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3222),
            headers={"Origin": base},
        )

    with open_workbench(live, port=9001, plugins=(_SecretPlugin,), synchronous="OFF") as app, client(app) as http:
        reply = http.put("plugins/demo_secret/config", json={"values": {"token": "offline-only"}})
        assert reply.status_code == 200
        unit = http.post("units", json={"name": "第一单元", "max_holdings": 2, "allocation": "equal_batch"}).json()
        backup = http.post("backups").json()["backup_id"]
        assert http.post(f"backups/{backup}/verify").is_success
        assert http.post(f"backups/{backup}/restore", json={"directory": str(restored)}).is_success
        assert http.post(f"backups/{backup}/restore", json={"directory": str(live)}).status_code == 409
    with open_workbench(restored, port=9001, plugins=(_SecretPlugin,), synchronous="OFF") as app, client(app) as http:
        assert http.get("units").json()["items"] == [unit]
        assert http.get("plugins/demo_secret/config").json()["secrets"] == {"token": True}


def test_backup_restore_locked_directory_returns_busy_and_can_retry(tmp_path: Path) -> None:
    live, target = tmp_path / "live", tmp_path / "restored"
    base = "http://127.0.0.1:9001"
    with (
        open_workbench(live, port=9001, plugins=(), synchronous="OFF") as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3222),
            headers={"Origin": base},
            raise_server_exceptions=False,
        ) as http,
    ):
        backup = http.post("backups").json()["backup_id"]
        with DataDirectory(target):
            response = http.post(f"backups/{backup}/restore", json={"directory": str(target)})
            assert response.status_code == 409
            assert response.json()["code"] == "busy"
            assert response.json()["message"] == "隔离目录不能取得本机独占锁"
            assert str(target) not in response.text and not any(target.iterdir())
        assert http.post(f"backups/{backup}/restore", json={"directory": str(target)}).is_success
