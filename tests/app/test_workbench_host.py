from pathlib import Path

from fastapi.openapi.utils import get_openapi
from fastapi.testclient import TestClient

from app.host import open_workbench
from management.workbench_api import OPERATIONS, openapi_contract


def test_official_assembly_has_every_route(tmp_path: Path) -> None:
    with open_workbench(tmp_path, port=9001) as app:
        paths = get_openapi(title="工作台", version="1", routes=app.routes)["paths"]
        for op in OPERATIONS:
            assert paths[f"/api/workbench{op.path}"][op.method]["operationId"] == op.name


def test_official_assembly_has_four_current_formulas_but_no_account_evidence(tmp_path: Path) -> None:
    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        assert http.get("/openapi.json").json() == openapi_contract()
        assert http.get("/api/workbench/formulas").json()["total"] == 4
        result = http.get("/api/workbench/account")
        assert result.status_code == 503
        assert result.json()["code"] == "read_failed"


def test_backup_restores_settings_and_unit_to_separate_store(tmp_path: Path) -> None:
    live, restored = tmp_path / "live", tmp_path / "restored"
    base = "http://127.0.0.1:9001"

    def client(app):
        return TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3222),
            headers={"Origin": base, "Idempotency-Key": "first"},
        )

    with open_workbench(live, port=9001) as app, client(app) as http:
        reply = http.put("connections/gushi/credential", json={"secret": "offline-only"})
        assert reply.status_code == 200 and "offline-only" not in reply.text
        unit = http.post("units", json={"name": "第一单元", "max_holdings": 2, "allocation": "equal_batch"}).json()
        backup = http.post("backups").json()["backup_id"]
        assert http.post("backups").json()["backup_id"] == backup
        assert http.post(f"backups/{backup}/verify").is_success
        assert http.post(f"backups/{backup}/restore", json={"directory": str(restored)}).is_success
        assert http.post(f"backups/{backup}/restore", json={"directory": str(live)}).status_code == 409
    with open_workbench(restored, port=9001) as app, client(app) as http:
        assert http.get("units").json()["items"] == [unit]
        assert http.get("connections").json()[0]["credential_configured"] is True
