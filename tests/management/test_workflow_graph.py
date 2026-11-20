"""
通过管理 API 验证整图修订与配置管理，使用真实业务和隔离新库。
"""

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.management.test_workbench import client_for


def node(kind: str, config: dict[str, Any], *, x: int = 20) -> dict[str, Any]:
    return {"node_id": str(uuid4()), "kind": kind, "position": {"x": x, "y": 40}, "config": config}


def edge(source: dict[str, Any], target: dict[str, Any]) -> dict[str, str]:
    return {"edge_id": str(uuid4()), "source": source["node_id"], "target": target["node_id"]}


def create(client: TestClient) -> str:
    workflow = client.post("/api/workflows", json={"name": "图草稿", "request_id": str(uuid4())}).json()
    return f"/api/workflows/{workflow['workflow_id']}"


def test_complete_graph_revision_survives_reopening_without_changing_permissions(tmp_path: Path) -> None:
    source = node("source", {"strategy_id": "morning"}, x=600)
    take = node("take", {"count": 5}, x=10)
    graph = {"nodes": [source, take], "edges": [edge(source, take)]}
    with client_for(tmp_path) as client:
        url = create(client)
        saved = client.put(f"{url}/graph", json={"expected_revision": 1, "graph": graph})
        assert saved.status_code == 200
        result = saved.json()
        assert result["revision"] == 2
        assert result["paused"] is True
        assert result["submission_enabled"] is False
        assert result["graph"]["nodes"][0]["position"] == {"x": 600, "y": 40}
        assert result["graph"]["edges"] == graph["edges"]
    with client_for(tmp_path) as client:
        assert client.get(url).json() == result
        assert client.get(f"{url}/revisions/1").json()["graph"] == {"nodes": [], "edges": []}
        assert client.get(f"{url}/revisions/2").json() == result


def test_eight_node_kinds_preserve_explicit_collection_and_trading_configuration(tmp_path: Path) -> None:
    with client_for(tmp_path) as client:
        unit = client.post(
            "/api/trading-units",
            json={
                "request_id": str(uuid4()),
                "name": "图配置单元",
                "max_holdings": 3,
                "allocation_mode": "batch_equal",
            },
        )
        assert unit.status_code == 201
        unit_id = unit.json()["unit_id"]
    formula = {"formula_id": str(uuid4()), "output": "signal", "parameters": {"N": 5}}
    source = node("source", {"strategy_id": "morning"})
    holdings = node("holdings", {"unit_ids": [unit_id]})
    filtering = node("filter", {"conditions": [{"kind": "formula", "formula": formula, "operator": "eq", "value": 1}]})
    sorting = node(
        "sort", {"mode": "weighted", "terms": [{"formula": formula, "direction": "descending", "weight": 2}]}
    )
    take = node("take", {"count": 3})
    collection = node("set", {"operation": "difference", "primary_input": source["node_id"]})
    buy = node("buy", {"unit_id": unit_id, "price": {"mode": "book", "level": "ask1"}, "priority": 7})
    sell = node("sell", {"price": {"mode": "fixed", "value": 10.5}})
    graph = {
        "nodes": [source, holdings, filtering, sorting, take, collection, buy, sell],
        "edges": [
            edge(source, filtering),
            edge(source, collection),
            edge(filtering, collection),
            edge(collection, sorting),
            edge(sorting, take),
            edge(take, buy),
            edge(holdings, sell),
        ],
    }
    with client_for(tmp_path) as client:
        url = create(client)
        saved = client.put(f"{url}/graph", json={"expected_revision": 1, "graph": graph})
        assert saved.status_code == 200
        nodes = saved.json()["graph"]["nodes"]
        assert [item["kind"] for item in nodes] == [
            "source",
            "holdings",
            "filter",
            "sort",
            "take",
            "set",
            "buy",
            "sell",
        ]
        assert nodes[6]["config"]["priority"] == 7
        assert nodes[6]["config"]["confirmation"] == "manual"
        assert nodes[1]["config"]["unit_ids"] == [unit_id]
        assert nodes[5]["config"]["primary_input"] == source["node_id"]


@pytest.mark.parametrize(
    "fault",
    [
        "mixed",
        "multiple",
        "cycle",
        "terminal",
        "sell_candidate",
        "buy_holdings",
        "missing_input",
        "dangling",
        "duplicate_node",
        "duplicate_edge",
        "duplicate_connection",
        "difference",
        "score_after_set",
        "weights",
        "book_auction",
    ],
)
def test_invalid_graph_is_rejected_atomically_with_node_or_edge_location(tmp_path: Path, fault: str) -> None:
    source = node("source", {"strategy_id": "morning"})
    other = node("source", {"strategy_id": "afternoon"})
    holdings = node("holdings", {"unit_ids": [str(uuid4())]})
    take = node("take", {"count": 3})
    collection = node("set", {"operation": "union"})
    buy = node("buy", {"unit_id": str(uuid4()), "price": {"mode": "book", "level": "ask1"}})
    sell = node("sell", {"price": {"mode": "book", "level": "bid1"}})
    nodes = [source, take]
    edges = [edge(source, take)]
    if fault in {"mixed", "difference", "score_after_set"}:
        nodes = [source, holdings if fault == "mixed" else other, collection]
        edges = [edge(nodes[0], collection), edge(nodes[1], collection)]
        if fault == "difference":
            collection["config"] = {"operation": "difference", "primary_input": str(uuid4())}
        if fault == "score_after_set":
            filtering = node(
                "filter",
                {"conditions": [{"kind": "score", "sort_node_id": str(uuid4()), "operator": "gt", "value": 50}]},
            )
            nodes.append(filtering)
            edges.append(edge(collection, filtering))
    elif fault == "multiple":
        nodes.append(other)
        edges.append(edge(other, take))
    elif fault == "cycle":
        other_take = node("take", {"count": 2})
        nodes = [take, other_take]
        edges = [edge(take, other_take), edge(other_take, take)]
    elif fault == "terminal":
        nodes = [source, buy, take]
        edges = [edge(source, buy), edge(buy, take)]
    elif fault in {"sell_candidate", "buy_holdings"}:
        nodes = [source, sell] if fault == "sell_candidate" else [holdings, buy]
        edges = [edge(nodes[0], nodes[1])]
    elif fault == "missing_input":
        edges = []
    elif fault == "dangling":
        edges[0]["source"] = str(uuid4())
    elif fault == "duplicate_node":
        nodes.append(source)
    elif fault == "duplicate_edge":
        edges.append(edges[0])
    elif fault == "duplicate_connection":
        edges.append(edge(source, take))
    elif fault == "weights":
        take = node(
            "sort",
            {
                "mode": "weighted",
                "terms": [
                    {
                        "formula": {"formula_id": str(uuid4()), "output": "v", "parameters": {}},
                        "direction": "descending",
                        "weight": 0,
                    }
                ],
            },
        )
        nodes, edges = [source, take], [edge(source, take)]
    elif fault == "book_auction":
        buy["config"]["presubmit"] = True
        nodes, edges = [source, buy], [edge(source, buy)]
    with client_for(tmp_path) as client:
        url = create(client)
        before = client.get(url).json()
        rejected = client.put(f"{url}/graph", json={"expected_revision": 1, "graph": {"nodes": nodes, "edges": edges}})
        assert rejected.status_code == 422
        issues = rejected.json()["issues"]
        assert issues and all(item["node_id"] or item["edge_id"] for item in issues)
        assert all(item["field"].startswith("graph.") and item["message"] for item in issues)
        assert client.get(url).json() == before


@pytest.mark.parametrize(
    "kind,config,field",
    [
        ("source", {}, "strategy_id"),
        ("take", {"count": 0}, "count"),
        ("holdings", {"unit_ids": []}, "unit_ids"),
        ("filter", {"conditions": []}, "conditions"),
        ("buy", {"unit_id": str(uuid4())}, "price"),
        ("sort", {"mode": "single", "terms": []}, "terms"),
    ],
)
def test_missing_or_invalid_configuration_points_to_stable_node(
    tmp_path: Path, kind: str, config: dict[str, Any], field: str
) -> None:
    invalid = node(kind, config)
    with client_for(tmp_path) as client:
        url = create(client)
        result = client.put(f"{url}/graph", json={"expected_revision": 1, "graph": {"nodes": [invalid], "edges": []}})
        assert result.status_code == 422
        issue = result.json()["issues"][0]
        assert issue["node_id"] == invalid["node_id"]
        assert issue["field"].endswith(field)
        assert client.get(url).json()["revision"] == 1


def test_stale_graph_cannot_overwrite_new_graph_and_conflict_identifies_changes(tmp_path: Path) -> None:
    source = node("source", {"strategy_id": "morning"})
    graph = {"nodes": [source], "edges": []}
    with client_for(tmp_path) as client:
        url = create(client)
        first = client.put(f"{url}/graph", json={"expected_revision": 1, "graph": graph}).json()
        source["config"]["strategy_id"] = "afternoon"
        current = client.put(f"{url}/graph", json={"expected_revision": 2, "graph": graph}).json()
        conflict = client.put(f"{url}/graph", json={"expected_revision": 2, "graph": first["graph"]})
        assert conflict.status_code == 409
        assert conflict.json()["expected_revision"] == 2
        assert conflict.json()["current_revision"] == 3
        assert f"graph.nodes.{source['node_id']}" in conflict.json()["fields"]
        assert client.get(url).json() == current


def test_copy_archive_and_restore_preserve_history_with_fresh_permissions(tmp_path: Path) -> None:
    source = node("source", {"strategy_id": "morning"})
    take = node("take", {"count": 2})
    graph = {"nodes": [source, take], "edges": [edge(source, take)]}
    with client_for(tmp_path) as client:
        url = create(client)
        saved = client.put(f"{url}/graph", json={"expected_revision": 1, "graph": graph}).json()
        command = {"expected_revision": 2, "name": "复制图", "request_id": str(uuid4())}
        response = client.post(f"{url}/copy", json=command)
        assert response.status_code == 201
        copied = response.json()
        assert copied["workflow_id"] != saved["workflow_id"]
        assert copied["revision"] == 1 and copied["name"] == "复制图"
        assert copied["paused"] is True and copied["submission_enabled"] is False
        assert copied["graph"]["nodes"][0]["node_id"] != source["node_id"]
        assert copied["graph"]["edges"][0]["source"] == copied["graph"]["nodes"][0]["node_id"]
        assert copied["graph"]["nodes"][0]["config"] == saved["graph"]["nodes"][0]["config"]
        assert client.post(f"{url}/copy", json=command).json() == copied
        assert client.post(f"{url}/copy", json={**command, "name": "其他"}).status_code == 409
        archived = client.post(f"{url}/archive", json={"expected_revision": 2}).json()
        assert archived["archived"] is True and archived["paused"] is True
        assert archived["submission_enabled"] is False
        assert client.get(f"{url}/revisions/2").json() == saved
        assert client.put(f"{url}/graph", json={"expected_revision": 3, "graph": graph}).status_code == 422
        assert client.delete(url).status_code == 405
        assert client.post(f"{url}/restore", json={"expected_revision": 2}).status_code == 409
    with client_for(tmp_path) as client:
        assert client.get(url).json()["archived"] is True
        restored = client.post(f"{url}/restore", json={"expected_revision": 3}).json()
        assert restored["workflow_id"] == saved["workflow_id"] and restored["revision"] == 4
        assert restored["archived"] is False and restored["submission_enabled"] is False
        assert restored["paused"] is True and restored["graph"] == saved["graph"]
        assert client.get("/api/workflows").json()["total"] == 2
