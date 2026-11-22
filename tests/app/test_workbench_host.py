from pathlib import Path

from fastapi.testclient import TestClient

from app.host import open_workbench
from management.workbench_api import OPERATIONS


def test_official_assembly_has_every_route(tmp_path: Path) -> None:
    with open_workbench(tmp_path, port=9001) as app:
        paths = app.openapi()["paths"]
        for op in OPERATIONS:
            assert paths[f"/api/workbench{op.path}"][op.method]["operationId"] == op.name


def test_official_assembly_has_four_current_formulas_but_no_account_evidence(tmp_path: Path) -> None:
    with (
        open_workbench(tmp_path, port=9001) as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        assert http.get("/api/workbench/formulas").json()["total"] == 4
        result = http.get("/api/workbench/account")
        assert result.status_code == 503
        assert result.json()["code"] == "read_failed"
