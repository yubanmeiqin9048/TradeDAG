from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from contracts.data import Strategy
from management.workbench_api import create_app, openapi_contract


@pytest.fixture(scope="module")
def api() -> dict[str, Any]:
    """
    只读合同文档生成一次，字段断言不重复构建全部模型。
    """
    return openapi_contract()


def test_ui_can_save_one_graph_conditionally_and_locate_a_conflict(api: dict[str, Any]) -> None:
    save = api["paths"]["/api/workbench/workflows/{workflow_id}/revisions"]["post"]
    assert {p["name"] for p in save["parameters"] if p["required"]} == {"workflow_id"}
    models = api["components"]["schemas"]

    def model(content: dict) -> dict:
        ref = content["content"]["application/json"]["schema"]["$ref"]
        return models[ref.split("/")[-1]]

    assert {"expected_revision_id", "graph"} <= set(model(save["requestBody"])["required"])
    conflict = model(save["responses"]["409"])["properties"]
    assert {"code", "expected_revision_id", "current_revision_id", "node_id", "edge_id", "field"} <= conflict.keys()


def test_confirmation_returns_an_identifiable_original_order_not_a_fill(api: dict[str, Any]) -> None:
    confirm = api["paths"]["/api/workbench/plans/{plan_id}/confirm"]["post"]
    assert "requestBody" not in confirm
    schema = confirm["responses"]["200"]["content"]["application/json"]["schema"]
    properties = api["components"]["schemas"][schema["$ref"].split("/")[-1]]["properties"]
    assert {
        "plan_id",
        "order_id",
        "send_state",
        "acceptance",
        "termination",
        "cancel_state",
        "filled_shares",
    } <= properties.keys()


def test_create_app_isolates_state_across_instances_while_reusing_routes() -> None:
    def make_app(strategy_id: str, port: int):
        sources = Mock()
        sources.strategies.return_value = (Strategy(strategy_id=strategy_id, name=strategy_id),)
        return create_app(
            workflows=Mock(),
            formulas=Mock(),
            ledger=Mock(),
            execution=Mock(),
            sources=sources,
            market=Mock(),
            settings=Mock(),
            backups=Mock(),
            calendar=Mock(),
            clock=Mock(),
            terminal=Mock(),
            feed=Mock(),
            active_connections={},
            observation=lambda _: None,
            worker_status=lambda: (),
            reconcile=Mock(),
            port=port,
        )

    app_a = make_app("alpha", 9011)
    app_b = make_app("beta", 9012)
    assert app_a.router.routes[1:] == app_b.router.routes[1:]
    with (
        TestClient(app_a, base_url="http://127.0.0.1:9011", client=("127.0.0.1", 4001)) as client_a,
        TestClient(app_b, base_url="http://127.0.0.1:9012", client=("127.0.0.1", 4002)) as client_b,
    ):
        assert client_a.get("/api/workbench/strategies").json() == [{"strategy_id": "alpha", "name": "alpha"}]
        assert client_b.get("/api/workbench/strategies").json() == [{"strategy_id": "beta", "name": "beta"}]
