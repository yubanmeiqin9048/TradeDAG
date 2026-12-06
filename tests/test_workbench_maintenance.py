"""
验证正式入口拒绝旧现场、损坏副本及非合同输入；失败不创建替代现场。
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.host import open_workbench


def test_eltdx_uses_default_address_without_credentials(tmp_path: Path) -> None:
    base = "http://127.0.0.1:9001"
    path = "connections/eltdx"
    with (
        open_workbench(tmp_path, port=9001, terminal_plugins=(), synchronous="OFF") as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3214),
            headers={"Origin": base},
        ) as http,
    ):
        initial = next(row for row in http.get("connections").json() if row["connection_id"] == "eltdx")
        assert initial["endpoint"] == "" and initial["credential_configured"] is False
        status = next(row for row in http.get("status").json() if row["service"] == "eltdx")
        assert status["state"] == "unknown"

        explicit = http.put(path, json={"endpoint": "quotes.example.invalid:7709"})
        assert explicit.status_code == 200 and explicit.json()["endpoint"] == "quotes.example.invalid:7709"
        credential = f"{path}/credential"
        for result in (http.put(credential, json={"secret": "private-input"}), http.delete(credential)):
            assert result.status_code == 422 and result.json()["code"] == "invalid"

        restored = http.put(path, json={"endpoint": ""})
        assert restored.status_code == 200 and restored.json() == initial
        assert http.put("connections/gushi", json={"endpoint": ""}).status_code == 422

    with (
        open_workbench(tmp_path, port=9001, terminal_plugins=(), synchronous="OFF") as app,
        TestClient(app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214)) as http,
    ):
        assert initial in http.get("connections").json()


def test_rejects_extra_command_fields_redacts_credentials_and_preserves_bad_backup(tmp_path: Path) -> None:
    base = "http://127.0.0.1:9001"
    live = tmp_path / "live"
    with (
        open_workbench(live, port=9001, terminal_plugins=(), synchronous="OFF") as app,
        TestClient(
            app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214), headers={"Origin": base}
        ) as http,
    ):
        for url, body in [
            ("connections/gushi", {"endpoint": "https://private-input@example.invalid"}),
            ("connections/xiadan/credential", {"secret": "private-input", "other": 1}),
        ]:
            result = http.put(url, json=body)
            assert result.status_code == 422 and result.json()["code"] == "invalid"
            assert "private-input" not in result.text
        assert {row["connection_id"] for row in http.get("connections").json()} == {"gushi", "eltdx"}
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
    from contracts.common import Rejected
    from storage.workbench import WorkbenchDatabase
    from storage.workbench_backups import Backups
    from storage.workbench_settings import Settings

    live, dest = tmp_path / "live", tmp_path / "dest"
    db = WorkbenchDatabase.initialize(live)
    backups = Backups(db, Settings(db))
    bid = backups.create().backup_id
    source = {f.name: f.read_bytes() for f in (live / "backups" / bid).iterdir()}
    restored = backups.restore(bid, str(dest))
    assert (restored.directory, restored.backup_id, restored.store_id) == (str(dest), bid, str(db.store_id))
    assert {f.name for f in dest.iterdir()} == {"workbench.json", "workbench.sqlite3"}
    assert WorkbenchDatabase.open(dest).store_id == db.store_id
    published = {f.name: f.read_bytes() for f in dest.iterdir()}
    with pytest.raises(Rejected) as exc:
        backups.restore(bid, str(dest))
    assert exc.value.problem.code == "busy"
    assert {f.name: f.read_bytes() for f in dest.iterdir()} == published
    assert {f.name: f.read_bytes() for f in (live / "backups" / bid).iterdir()} == source


def test_backup_verify_and_restore_ignore_os_metadata_but_reject_sqlite_sidecars(tmp_path: Path) -> None:
    from contracts.common import Rejected
    from storage.workbench import DATABASE_NAME, WorkbenchDatabase
    from storage.workbench_backups import Backups
    from storage.workbench_settings import Settings

    live, dest, rejected_dest = tmp_path / "live", tmp_path / "dest", tmp_path / "rejected"
    db = WorkbenchDatabase.initialize(live)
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
