"""
通过真实管理 API 验证工作流修订与交易单元引用共同提交，使用隔离 SQLite。
"""

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from terminal.workbench_account import WorkbenchAccountTerminal
from tests.management.test_trading_units import client_for
from tests.management.test_workflow_graph import create, edge, node
from tests.modules.test_terminal import terminal_fixture


def _create_unit(client: TestClient) -> str:
    response = client.post(
        "/api/trading-units",
        json={"request_id": str(uuid4()), "name": "图引用单元", "max_holdings": 3, "allocation_mode": "batch_equal"},
    )
    assert response.status_code == 201
    return response.json()["unit_id"]


def _graph(unit_id: str, kind: str) -> dict[str, Any]:
    if kind == "holdings":
        holdings = node("holdings", {"unit_ids": [unit_id]})
        holdings["enabled"] = False
        return {"nodes": [holdings], "edges": []}
    source = node("source", {"strategy_id": "morning"})
    buy = node("buy", {"unit_id": unit_id, "price": {"mode": "book", "level": "ask1"}})
    return {"nodes": [source, buy], "edges": [edge(source, buy)]}


@pytest.mark.parametrize("kind", ["holdings", "buy"])
def test_graph_copy_archive_and_restore_keep_unit_deletion_protection(tmp_path: Path, kind: str) -> None:
    with client_for(tmp_path) as client:
        unit_id = _create_unit(client)
        unit_url = f"/api/trading-units/{unit_id}"
        url = create(client)
        response = client.put(f"{url}/graph", json={"expected_revision": 1, "graph": _graph(unit_id, kind)})
        assert response.status_code == 200
        saved = response.json()
        assert client.delete(unit_url).status_code == 409
        command = {"expected_revision": 2, "name": "引用副本", "request_id": str(uuid4())}
        copied = client.post(f"{url}/copy", json=command)
        assert copied.status_code == 201
        copy_url = f"/api/workflows/{copied.json()['workflow_id']}"
        assert client.post(f"{url}/copy", json=command).json() == copied.json()
        assert client.post(f"{url}/archive", json={"expected_revision": 2}).status_code == 200
        assert client.delete(unit_url).status_code == 409
        assert client.post(f"{copy_url}/archive", json={"expected_revision": 1}).status_code == 200
    with client_for(tmp_path) as client:
        archived = client.get(url).json()
        assert client.delete(unit_url).status_code == 200
        assert client.post(f"{url}/restore", json={"expected_revision": 3}).status_code == 422
        assert client.get(url).json() == archived
        assert client.get(f"{url}/revisions/4").status_code == 404
        assert client.get(f"{url}/revisions/2").json() == saved


def test_restoring_existing_unit_reestablishes_references_and_empty_graph_releases_them(tmp_path: Path) -> None:
    with client_for(tmp_path) as client:
        unit_id = _create_unit(client)
        unit_url = f"/api/trading-units/{unit_id}"
        url = create(client)
        assert (
            client.put(f"{url}/graph", json={"expected_revision": 1, "graph": _graph(unit_id, "holdings")}).status_code
            == 200
        )
        assert client.post(f"{url}/archive", json={"expected_revision": 2}).status_code == 200
        restored = client.post(f"{url}/restore", json={"expected_revision": 3})
        assert restored.status_code == 200
        assert client.delete(unit_url).status_code == 409
        assert (
            client.put(f"{url}/graph", json={"expected_revision": 4, "graph": {"nodes": [], "edges": []}}).status_code
            == 200
        )
        assert client.delete(unit_url).status_code == 200


@pytest.mark.parametrize("state", ["missing", "archived"])
@pytest.mark.parametrize("action", ["save", "copy", "restore"])
def test_unavailable_unit_rejects_entire_workflow_change(tmp_path: Path, state: str, action: str) -> None:
    with client_for(tmp_path) as client:
        unit_id = _create_unit(client)
        unit_url = f"/api/trading-units/{unit_id}"
        url = create(client)
        graph = _graph(unit_id, "holdings")
        assert client.put(f"{url}/graph", json={"expected_revision": 1, "graph": graph}).status_code == 200
        if action != "save":
            assert client.post(f"{url}/archive", json={"expected_revision": 2}).status_code == 200
        if state == "archived":
            assert client.patch(unit_url, json={"expected_revision": 1, "archived": True}).status_code == 200
        elif action == "save":
            graph = _graph(str(uuid4()), "holdings")
        else:
            assert client.delete(unit_url).status_code == 200
        before = client.get(url).json()
        command = {"expected_revision": before["revision"]}
        if action == "save":
            response = client.put(f"{url}/graph", json={**command, "graph": graph})
        elif action == "copy":
            response = client.post(f"{url}/copy", json={**command, "name": "无效副本", "request_id": str(uuid4())})
        else:
            response = client.post(f"{url}/restore", json=command)
        assert response.status_code == 422
        assert response.json()["issues"][0]["field"].endswith(".config.unit_ids")
        assert client.get(url).json() == before
        assert client.get(f"{url}/revisions/{before['revision'] + 1}").status_code == 404
        assert client.get("/api/workflows").json()["total"] == 1
        if action == "save":
            assert client.delete(unit_url).status_code == 409


@pytest.mark.parametrize("action", ["save", "copy", "archive", "restore"])
def test_workflow_reference_changes_invalidate_asset_previews(tmp_path: Path, action: str) -> None:
    terminal, windows, clock = terminal_fixture()
    windows.pages["当日委托"] = windows.pages["当日委托"].splitlines()[0]
    with client_for(tmp_path, WorkbenchAccountTerminal(terminal, clock)) as client:
        unit_id = _create_unit(client)
        url = create(client)
        graph = _graph(unit_id, "holdings")
        assert client.put(f"{url}/graph", json={"expected_revision": 1, "graph": graph}).status_code == 200
        if action == "restore":
            assert client.post(f"{url}/archive", json={"expected_revision": 2}).status_code == 200
        preview = client.post(
            "/api/asset-assignments/preview",
            json={"request_id": str(uuid4()), "unit_id": unit_id, "cash": "100.00", "lots": []},
        )
        assert preview.status_code == 201
        if action == "save":
            response = client.put(f"{url}/graph", json={"expected_revision": 2, "graph": graph})
        elif action == "copy":
            response = client.post(
                f"{url}/copy", json={"expected_revision": 2, "name": "新增引用", "request_id": str(uuid4())}
            )
        else:
            response = client.post(f"{url}/{action}", json={"expected_revision": 3 if action == "restore" else 2})
        assert response.status_code in {200, 201}
        assert client.post(f"/api/asset-assignments/{preview.json()['preview_id']}/confirm").status_code == 409
        assert client.get(f"/api/trading-units/{unit_id}").json()["cash"] == "0.00"
    assert windows.commands == []
