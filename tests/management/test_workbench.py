"""
新工作台通过管理 API 使用真实服务和隔离 SQLite，不访问外部账户。
"""

import json
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.workbench import WorkbenchRuntime
from management.workbench import create_app


def client_for(directory: Path) -> TestClient:
    return TestClient(
        create_app(WorkbenchRuntime(directory)),
        base_url="http://127.0.0.1:8765",
        client=("127.0.0.1", 50000),
        headers={"origin": "http://127.0.0.1:8765"},
    )


def test_create_workflow_is_paused_and_survives_reopening(tmp_path: Path) -> None:
    with client_for(tmp_path) as client:
        assert client.get("/api/workflows").json()["items"] == []
        response = client.post("/api/workflows", json={"name": "早盘候选", "request_id": str(uuid4())})
        assert response.status_code == 201
        workflow = response.json()
        assert workflow["name"] == "早盘候选"
        assert workflow["revision"] == 1
        assert workflow["paused"] is True
        assert workflow["submission_enabled"] is False
        assert datetime.fromisoformat(workflow["created_at"]).tzinfo is not None
    with client_for(tmp_path) as client:
        listing = client.get("/api/workflows").json()
        assert listing["items"] == [workflow]
        assert listing["total"] == 1
        assert client.get(f"/api/workflows/{workflow['workflow_id']}").json() == workflow


def test_workflow_commands_are_idempotent_and_rename_checks_revision(tmp_path: Path) -> None:
    request = {"name": "原名称", "request_id": str(uuid4())}
    with client_for(tmp_path) as client:
        workflow = client.post("/api/workflows", json=request).json()
        assert client.post("/api/workflows", json=request).json() == workflow
        assert client.post("/api/workflows", json={**request, "name": "另一名称"}).status_code == 409
        url = f"/api/workflows/{workflow['workflow_id']}"
        renamed = client.patch(url, json={"name": "新名称", "expected_revision": 1})
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "新名称"
        assert renamed.json()["revision"] == 2
        conflict = client.patch(url, json={"name": "旧页面覆盖", "expected_revision": 1})
        assert conflict.status_code == 409
        assert conflict.json()["expected_revision"] == 1
        assert conflict.json()["current_revision"] == 2
    with client_for(tmp_path) as client:
        assert client.get(url).json() == renamed.json()
        assert client.post("/api/workflows", json=request).json()["workflow_id"] == workflow["workflow_id"]
        assert client.get("/api/workflows?limit=1&offset=1").json()["total"] == 1


def test_local_access_validation_and_errors_do_not_echo_inputs(tmp_path: Path) -> None:
    with client_for(tmp_path) as client:
        request = {"name": "名单", "request_id": str(uuid4())}
        for origin in ("https://other.example", "null", ""):
            assert client.post("/api/workflows", json=request, headers={"origin": origin}).status_code == 403
        assert client.get("/api/workflows", headers={"host": "evil.example"}).status_code == 403
        assert client.post("/api/workflows", json=request, headers={"sec-fetch-site": "same-site"}).status_code == 403
        invalid = client.post("/api/workflows", json={**request, "token": "must-not-echo"})
        assert invalid.status_code == 422
        assert "must-not-echo" not in invalid.text
        assert invalid.json()["fields"] == ["body.token"]
        assert client.get("/api/workflows").json()["total"] == 0
        assert client.get("/api/pools").status_code == 404
    app = create_app(WorkbenchRuntime(tmp_path))
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("10.0.0.2", 1)) as client:
        assert client.get("/api/workflows").status_code == 403


@pytest.mark.parametrize("filename", ["config.toml", "trading.sqlite3", "manifest.json", "local-factor.py"])
def test_legacy_inputs_are_rejected_without_modification(tmp_path: Path, filename: str) -> None:
    from contracts.errors import StorageUnavailable

    legacy = tmp_path / filename
    legacy.write_bytes(b"old-format-original")
    with pytest.raises(StorageUnavailable, match="拒绝旧格式"), client_for(tmp_path):
        pass
    assert legacy.read_bytes() == b"old-format-original"
    assert {path.name for path in tmp_path.iterdir()} == {filename, ".trading.lock"}


@pytest.mark.parametrize("fault", ["missing-config", "missing-database", "instance", "schema", "legacy-file"])
def test_reopen_rejects_incomplete_or_mismatched_identity(tmp_path: Path, fault: str) -> None:
    from contracts.errors import StorageUnavailable
    from storage.workbench import CONFIG_FILE, DATABASE_FILE

    with client_for(tmp_path):
        pass
    if fault == "missing-config":
        (tmp_path / CONFIG_FILE).unlink()
    elif fault == "missing-database":
        (tmp_path / DATABASE_FILE).unlink()
    elif fault == "legacy-file":
        (tmp_path / "config.toml").write_text("old", encoding="utf-8")
    else:
        config = json.loads((tmp_path / CONFIG_FILE).read_text(encoding="utf-8"))
        config["instance_id" if fault == "instance" else "schema_version"] = str(uuid4()) if fault == "instance" else 99
        (tmp_path / CONFIG_FILE).write_text(json.dumps(config), encoding="utf-8")
    originals = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(StorageUnavailable, match="身份不匹配"), client_for(tmp_path):
        pass
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == originals
