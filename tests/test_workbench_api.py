from sqlite3 import DatabaseError
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from contracts.data import Strategy, StrategyGroup
from management.workbench_api import create_app, openapi_contract
from management.workbench_http import create_http_app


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
    cancel = api["paths"]["/api/workbench/plans/{plan_id}/cancel"]["post"]
    assert "requestBody" not in confirm
    assert {p["name"] for p in confirm["parameters"] if p["required"]} == {"plan_id"}
    assert {p["name"] for p in cancel["parameters"] if p["required"]} == {"plan_id"}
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


def test_legacy_connections_and_terminal_config_routes_are_removed(api: dict[str, Any]) -> None:
    paths = api["paths"]
    assert all(not path.startswith("/api/workbench/connections") for path in paths)
    terminal_path = paths["/api/workbench/terminal"]
    assert "get" in terminal_path and "put" not in terminal_path
    assert "post" in paths["/api/workbench/terminal/connect"]
    models = api["components"]["schemas"]
    for legacy_schema in (
        "ConnectionSettings",
        "ConnectionView",
        "Credential",
        "TerminalConfiguration",
        "TerminalField",
        "TerminalPluginView",
        "TerminalView",
    ):
        assert legacy_schema not in models
    runtime_props = set(models["TerminalRuntimeView"]["properties"])
    assert {
        "plugin_id",
        "plugin_name",
        "plugin_version",
        "session_ready",
        "state",
        "reason",
        "checked_at",
        "restart_required",
    } <= runtime_props
    assert "configuration" not in runtime_props
    assert "plugins" not in runtime_props


def test_create_app_isolates_state_across_instances_while_reusing_routes() -> None:
    def make_app(strategy_id: str, port: int):
        sources = Mock()
        sources.strategy_groups.return_value = (
            StrategyGroup(
                plugin_id="demo_src",
                plugin_name="示例来源",
                available=True,
                reason=None,
                strategies=(Strategy(plugin_id="demo_src", strategy_id=strategy_id, name=strategy_id),),
            ),
        )
        return create_app(
            workflows=Mock(),
            formulas=Mock(),
            ledger=Mock(),
            execution=Mock(),
            sources=sources,
            market=Mock(),
            backups=Mock(),
            calendar=Mock(),
            clock=Mock(),
            terminal=Mock(),
            plugins=Mock(),
            feed=Mock(),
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
        assert client_a.get("/api/workbench/strategies").json() == [
            {
                "plugin_id": "demo_src",
                "plugin_name": "示例来源",
                "available": True,
                "reason": None,
                "strategies": [{"plugin_id": "demo_src", "strategy_id": "alpha", "name": "alpha"}],
            }
        ]
        assert client_b.get("/api/workbench/strategies").json() == [
            {
                "plugin_id": "demo_src",
                "plugin_name": "示例来源",
                "available": True,
                "reason": None,
                "strategies": [{"plugin_id": "demo_src", "strategy_id": "beta", "name": "beta"}],
            }
        ]


def test_database_error_only_reports_commit_unknown_with_idempotency_key() -> None:
    router = APIRouter(prefix="/api/workbench")

    @router.get("/fail")
    def fail_get() -> None:
        raise DatabaseError("disk io")

    @router.post("/fail")
    def fail_post() -> None:
        raise DatabaseError("disk io")

    base = "http://127.0.0.1:9013"
    app = create_http_app((router,), port=9013)
    with TestClient(
        app, base_url=base + "/api/workbench/", client=("127.0.0.1", 4003), headers={"Origin": base}
    ) as http:
        get_err = http.get("fail")
        assert get_err.status_code == 503 and get_err.json()["code"] == "read_failed"
        post_err = http.post("fail")
        assert post_err.status_code == 503 and post_err.json()["code"] == "read_failed"
        keyed_err = http.post("fail", headers={"Idempotency-Key": "cmd-1"})
        assert keyed_err.status_code == 503 and keyed_err.json()["code"] == "commit_unknown"
