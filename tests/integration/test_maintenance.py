from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import (
    FRAMEWORK_VERSION,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginDescriptor,
    PluginManifest,
    Rejected,
)
from tradedag_sdk.sources import SOURCES_API_VERSION

from tradedag.platform.db import DATABASE_NAME, Backups, Settings, WorkbenchDatabase
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS


def test_legacy_connections_and_terminal_config_endpoints_are_gone(tmp_path: Path) -> None:
    base = "http://127.0.0.1:9001"
    with (
        open_workbench(tmp_path, port=9001, plugins=(), synchronous="OFF") as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3214),
            headers={"Origin": base},
        ) as http,
    ):
        assert http.get("connections").status_code == 404
        assert http.put("connections/demo_market", json={"endpoint": ""}).status_code in (404, 405)
        assert http.put("connections/demo_source/credential", json={"secret": "private-input"}).status_code in (
            404,
            405,
        )
        assert http.delete("connections/demo_source/credential").status_code in (404, 405)
        assert http.put("terminal", json={"plugin_id": "demo_terminal", "values": {}}).status_code == 405
        status = next(row for row in http.get("status").json() if row["service"] == "market")
        assert status["state"] == "limited" and status["plugin_state"] == "unselected"


def test_rejects_extra_command_fields_redacts_credentials_and_preserves_bad_backup(tmp_path: Path) -> None:
    class _ValidatingPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (
                ConfigField("endpoint", "地址", "text", "HTTPS 地址"),
                ConfigField("token", "令牌", "secret", "只写凭据"),
            )

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            endpoint = str(config.get("endpoint", ""))
            if "@" in endpoint:
                raise ValueError(f"非法地址: {endpoint}")
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return None

        def close(self) -> None:
            return None

    validating_descriptor = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="demo_check",
            name="校验测试插件",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={"sources": SOURCES_API_VERSION},
        ),
        plugin_class=_ValidatingPlugin,
    )

    base = "http://127.0.0.1:9001"
    live = tmp_path / "live"
    with (
        open_workbench(live, port=9001, plugins=(validating_descriptor,), synchronous="OFF") as app,
        TestClient(
            app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214), headers={"Origin": base}
        ) as http,
    ):
        for url, body in [
            (
                "plugins/demo_check/config",
                {"values": {"endpoint": "https://private-input@example.invalid", "token": "private-input"}},
            ),
            (
                "plugins/demo_check/config",
                {"values": {"endpoint": "https://ok.invalid", "token": "private-input"}, "other": 1},
            ),
        ]:
            result = http.put(url, json=body)
            assert result.status_code == 422 and result.json()["code"] == "invalid"
            assert "private-input" not in result.text
        assert http.get("backups").json()["total"] == 0
        bid = http.post("backups").json()["backup_id"]
        config = live / "backups" / bid / "workbench.json"
        config.write_bytes(b"unsupported copied config")
        listed = http.get("backups").json()
        assert listed["total"] == 1 and listed["items"][0]["problem"] is None
        target = tmp_path / "copy"
        for action in ["verify", "restore"]:
            response = http.post(
                f"backups/{bid}/{action}", json={"directory": str(target)} if action == "restore" else None
            )
            assert response.status_code == 422 and response.json()["code"] == "format_mismatch"
        assert not any(target.iterdir()) if target.exists() else True
        assert config.read_bytes() == b"unsupported copied config"
        (live / "backups" / bid / "manifest.json").write_bytes(b"broken manifest")
        listed = http.get("backups").json()
        assert listed["items"][0]["backup_id"] == bid
        assert listed["items"][0]["problem"]["code"] == "format_mismatch"


def test_restore_publishes_verified_copy_only_into_empty_directory(tmp_path: Path) -> None:
    live, dest = tmp_path / "live", tmp_path / "dest"
    db = WorkbenchDatabase.initialize(live, components=ALL_SCHEMA_COMPONENTS)
    backups = Backups(db, Settings(db))
    bid = backups.create().backup_id
    source = {f.name: f.read_bytes() for f in (live / "backups" / bid).iterdir()}
    restored = backups.restore(bid, str(dest))
    assert (restored.directory, restored.backup_id, restored.store_id) == (str(dest), bid, str(db.store_id))
    assert {f.name for f in dest.iterdir()} == {"workbench.json", "workbench.sqlite3"}
    assert WorkbenchDatabase.open(dest, components=ALL_SCHEMA_COMPONENTS).store_id == db.store_id
    published = {f.name: f.read_bytes() for f in dest.iterdir()}
    with pytest.raises(Rejected) as exc:
        backups.restore(bid, str(dest))
    assert exc.value.problem.code == "busy"
    assert {f.name: f.read_bytes() for f in dest.iterdir()} == published
    assert {f.name: f.read_bytes() for f in (live / "backups" / bid).iterdir()} == source


def test_backup_verify_and_restore_ignore_os_metadata_but_reject_sqlite_sidecars(tmp_path: Path) -> None:
    live, dest, rejected_dest = tmp_path / "live", tmp_path / "dest", tmp_path / "rejected"
    db = WorkbenchDatabase.initialize(live, components=ALL_SCHEMA_COMPONENTS)
    backups = Backups(db, Settings(db))
    bid = backups.create().backup_id
    folder = live / "backups" / bid
    (folder / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    (folder / "Thumbs.db").write_bytes(b"thumb")

    assert backups.verify(bid).backup_id == bid
    restored = backups.restore(bid, str(dest))
    assert restored.backup_id == bid
    assert {f.name for f in dest.iterdir()} == {"workbench.json", DATABASE_NAME}

    (folder / f"{DATABASE_NAME}-wal").write_bytes(b"stray wal")
    with pytest.raises(Rejected) as verify_exc:
        backups.verify(bid)
    assert verify_exc.value.problem.code == "format_mismatch"
    with pytest.raises(Rejected) as restore_exc:
        backups.restore(bid, str(rejected_dest))
    assert restore_exc.value.problem.code == "format_mismatch"
