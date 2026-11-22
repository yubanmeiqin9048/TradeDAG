from datetime import UTC, datetime
from decimal import Decimal

from contracts.workbench.execution import Batch
from contracts.workbench.ledger import AccountSnapshot
from management.workbench_api import openapi_contract


def test_optional_matched_freezes_and_default_batch_plan_lifetime() -> None:
    models = openapi_contract()["components"]["schemas"]
    assert models["AccountSnapshot"]["properties"]["order_freezes"]["default"] == []
    assert set(models["AccountFreeze"]["required"]) == {"order_id", "cash", "shares"}
    assert AccountSnapshot("s", datetime.now(UTC), Decimal(10), (), Decimal(0)).order_freezes == ()
    assert models["Batch"]["properties"]["plan_seconds"]["default"] == 60
    assert Batch("b", "w", "r", ()).plan_seconds == 60


def test_ui_can_save_one_graph_conditionally_and_locate_a_conflict() -> None:
    api = openapi_contract()
    save = api["paths"]["/api/workbench/workflows/{workflow_id}/revisions"]["post"]
    assert {p["name"] for p in save["parameters"] if p["required"]} == {"workflow_id", "Idempotency-Key"}
    models = api["components"]["schemas"]

    def model(content: dict) -> dict:
        ref = content["content"]["application/json"]["schema"]["$ref"]
        return models[ref.split("/")[-1]]

    assert {"expected_revision_id", "graph"} <= set(model(save["requestBody"])["required"])
    conflict = model(save["responses"]["409"])["properties"]
    assert {"code", "expected_revision_id", "current_revision_id", "node_id", "edge_id", "field"} <= conflict.keys()


def test_confirmation_returns_an_identifiable_original_order_not_a_fill() -> None:
    api = openapi_contract()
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
