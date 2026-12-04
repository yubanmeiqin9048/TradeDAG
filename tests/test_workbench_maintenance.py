"""
验证正式入口拒绝旧现场、损坏副本及非合同输入；失败不创建替代现场。
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.host import open_workbench
from storage.workbench import FormatError


def test_recursive_unknown_fields_are_rejected_by_real_routes(tmp_path: Path) -> None:
    base = "http://127.0.0.1:9001"
    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3214),
            headers={"Origin": base, "Idempotency-Key": "nested-fields"},
        ) as http,
    ):
        parameter = {"name": "P", "kind": "integer", "default": 1, "minimum": 0, "maximum": 10}
        definition = {
            "formula_id": "draft",
            "name": "参数",
            "text": "X:P;",
            "parameters": [parameter],
            "outputs": [{"name": "X", "kind": "number"}],
        }
        assert http.post("formulas/validate", json=definition).status_code == 200
        parameter["unexpected"] = "private-input"
        result = http.post("formulas/validate", json=definition)
        assert result.status_code == 422 and "private-input" not in result.text

        schedule = {"mode": "manual"}
        revision = {
            "expected_revision_id": "missing",
            "graph": {
                "nodes": [
                    {
                        "node_id": "entry",
                        "x": 0,
                        "y": 0,
                        "enabled": True,
                        "config": {"kind": "trigger", "name": "入口", "schedule": schedule},
                    }
                ],
                "edges": [],
            },
        }
        path = "workflows/missing/revisions"
        assert http.post(path, json=revision).status_code == 404
        schedule["unexpected"] = "private-input"
        result = http.post(path, json=revision)
        assert result.status_code == 422 and "private-input" not in result.text

        fill = {
            "fill_id": "001",
            "order_id": "missing",
            "external_order_id": "001",
            "trading_date": "2026-12-03",
            "shares": 100,
            "amount": "1000",
        }
        evidence = {
            "evidence_id": "e",
            "order_id": "missing",
            "external_order_id": "001",
            "observed_at": "2026-12-03T10:00:00+08:00",
            "trading_date": "2026-12-03",
            "source_reference": "人工凭证",
            "fact": "filled",
            "cumulative_shares": 100,
            "cancelled_shares": None,
            "fills": [fill],
        }
        path = "orders/missing/evidence"
        assert http.post(path, json=evidence).status_code == 404
        fill["fee"] = "private-input"
        result = http.post(path, json=evidence)
        assert result.status_code == 422 and "private-input" not in result.text


def test_refuses_legacy_input_without_writing_inside(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_bytes(b"old config")
    (tmp_path / "trading.sqlite3").write_bytes(b"old database")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(FormatError), open_workbench(tmp_path, port=9001):
        pytest.fail("不应启动")
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_eltdx_uses_default_address_without_credentials(tmp_path: Path) -> None:
    base = "http://127.0.0.1:9001"
    path = "connections/eltdx"
    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3214),
            headers={"Origin": base, "Idempotency-Key": "set-address"},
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
            assert "private-input" not in result.text

        restored = http.put(path, json={"endpoint": ""}, headers={"Idempotency-Key": "restore-default"})
        assert restored.status_code == 200 and restored.json() == initial
        assert http.put("connections/gushi", json={"endpoint": ""}).status_code == 422

    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214)) as http,
    ):
        assert initial in http.get("connections").json()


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
        assert result.status_code == 422
        assert {row["connection_id"] for row in http.get("connections").json()} == {"gushi", "eltdx"}
        assert http.post("status/refresh", headers={"Idempotency-Key": ""}).status_code == 422
        assert http.post("status/refresh", headers={"Idempotency-Key": "   "}).status_code == 422
        assert http.request("GET", "status", json={"unexpected": "private-input"}).status_code == 422
        nested = http.post(
            "allocations",
            json={
                "unit_id": "missing",
                "account_snapshot_id": "missing",
                "cash": "0",
                "lots": [
                    {
                        "security": {"market": "SH", "code": "600000", "unexpected": "private-input"},
                        "shares": 100,
                        "amount": "1000",
                        "fee": "5",
                        "bought": "2026-11-20",
                    }
                ],
            },
        )
        assert nested.status_code == 422 and "private-input" not in nested.text
        assert http.get("backups").json()["total"] == 0
        bid = http.post("backups").json()["backup_id"]
        config = live / "backups" / bid / "workbench.json"
        config.write_bytes(b"unsupported copied config")
        listed = http.get("backups").json()
        assert listed["total"] == 1 and listed["items"][0]["problem"] is None
        manifest = live / "backups" / bid / "manifest.json"
        original_manifest = manifest.read_bytes()
        manifest.write_bytes(b"broken manifest")
        listed = http.get("backups").json()
        assert listed["items"][0]["backup_id"] == bid
        assert listed["items"][0]["problem"]["code"] == "format_mismatch"
        other = http.post("backups", headers={"Idempotency-Key": "other-backup"}).json()["backup_id"]
        listed = http.get("backups").json()
        assert listed["total"] == 2
        assert {row["backup_id"]: row["problem"] is None for row in listed["items"]} == {bid: False, other: True}
        first = http.get("backups", params={"limit": 1}).json()
        second = http.get("backups", params={"offset": 1, "limit": 1}).json()
        assert first["total"] == second["total"] == 2
        assert {first["items"][0]["backup_id"], second["items"][0]["backup_id"]} == {bid, other}
        manifest.write_bytes(original_manifest)
        target = tmp_path / "copy"
        for action in ["verify", "restore"]:
            response = http.post(
                f"backups/{bid}/{action}", json={"directory": str(target)} if action == "restore" else None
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
