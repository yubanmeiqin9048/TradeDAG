"""
验证正式入口拒绝旧现场、损坏副本及非合同输入；失败不创建替代现场。
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.host import open_workbench
from storage.workbench import FormatError


def test_refuses_legacy_input_without_writing_inside(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_bytes(b"old config")
    (tmp_path / "trading.sqlite3").write_bytes(b"old database")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(FormatError), open_workbench(tmp_path, port=9001):
        pytest.fail("不应启动")
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_rejects_extra_command_fields_redacts_credentials_and_preserves_bad_backup(tmp_path: Path) -> None:
    base = "http://127.0.0.1:9001"
    live = tmp_path / "live"
    with (
        open_workbench(live, port=9001) as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3214),
            headers={"Origin": base, "Idempotency-Key": "cmd"},
        ) as http,
    ):
        for url, body in [
            ("backups", {"unexpected": "private-input"}),
            ("connections/gushi", {"endpoint": "https://private-input@example.invalid"}),
            ("connections/xiadan/credential", {"secret": "private-input", "other": 1}),
        ]:
            result = http.request("POST" if url == "backups" else "PUT", url, json=body)
            assert result.status_code == 422 and result.json()["code"] == "invalid"
            assert "private-input" not in result.text
        result = http.put("connections/xiadan", json={"endpoint": str(tmp_path / "Offline Terminal" / "xiadan.exe")})
        assert result.is_success
        assert http.post("status/refresh", headers={"Idempotency-Key": ""}).status_code == 422
        assert http.get("backups").json()["total"] == 0
        bid = http.post("backups").json()["backup_id"]
        config = live / "backups" / bid / "workbench.json"
        config.write_bytes(b"unsupported copied config")
        target = tmp_path / "copy"
        for action in ["verify", "restore"]:
            response = http.post(
                f"backups/{bid}/{action}", **({"json": {"directory": str(target)}} if action == "restore" else {})
            )
            assert response.status_code == 422 and response.json()["code"] == "format_mismatch"
        assert not target.exists() and config.read_bytes() == b"unsupported copied config"
        assert http.get("formulas").json()["total"] == 23


@pytest.mark.parametrize("fault", ["rename", "before_commit", "lost_receipt"])
def test_restore_recovers_published_copy_without_overwrite(tmp_path, monkeypatch, fault):
    from contextlib import contextmanager
    from sqlite3 import OperationalError

    from contracts.common import Rejected
    from storage.workbench import WorkbenchDatabase
    from storage.workbench_backups import Backups
    from storage.workbench_settings import Settings

    live, dest = tmp_path / "live", tmp_path / "dest"
    db = WorkbenchDatabase.initialize(live)
    with db.write() as tx:
        tx.execute(
            "CREATE TABLE wb_restore(backup TEXT, command TEXT, destination TEXT NOT NULL, PRIMARY KEY(backup, command))"
        )

    def reopen():
        db = WorkbenchDatabase.open(live)
        return Backups(db, Settings(db))

    backups = reopen()
    bid = backups.create("backup").backup_id
    rename, write = Path.rename, WorkbenchDatabase.write

    def publish(path, target):
        result = rename(path, target)
        if target == dest and fault == "rename":
            raise OSError("发布后中断")
        return result

    @contextmanager
    def commit(db):
        with write(db) as tx:
            yield tx
            if (dest / "workbench.json").exists() and fault == "before_commit":
                raise OperationalError("回执提交前中断")
        if (dest / "workbench.json").exists() and fault == "lost_receipt":
            raise OperationalError("回执提交结果未知")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", publish)
        patch.setattr(WorkbenchDatabase, "write", commit)
        with pytest.raises((OSError, OperationalError)):
            backups.restore(bid, str(dest), "restore")
    before = {f.name: f.read_bytes() for f in dest.iterdir()}
    backups = reopen()
    with pytest.raises(Rejected):
        backups.restore(bid, str(tmp_path / "other"), "restore")
    if fault == "rename":
        database = dest / "workbench.sqlite3"
        database.write_bytes(b"unrelated")
        with pytest.raises(Rejected):
            backups.restore(bid, str(dest), "restore")
        assert database.read_bytes() == b"unrelated"
        database.write_bytes(before[database.name])
    restored = backups.restore(bid, str(dest), "restore")
    assert restored == reopen().restore(bid, str(dest), "restore") and restored.restore_id
    assert before == {f.name: f.read_bytes() for f in dest.iterdir()}
