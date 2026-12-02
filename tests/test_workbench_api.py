from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from contracts.execution import Batch
from contracts.ledger import AccountSnapshot
from management.workbench_api import openapi_contract


@pytest.fixture(scope="module")
def api() -> dict[str, Any]:
    """
    只读合同文档生成一次，字段断言不重复构建全部模型。
    """
    return openapi_contract()


def test_optional_matched_freezes_and_default_batch_plan_lifetime(api: dict[str, Any]) -> None:
    models = api["components"]["schemas"]
    assert models["AccountSnapshot"]["properties"]["order_freezes"]["default"] == []
    assert set(models["AccountFreeze"]["required"]) == {"order_id", "cash", "shares"}
    assert AccountSnapshot("s", datetime.now(UTC), Decimal(10), (), Decimal(0)).order_freezes == ()
    assert models["Batch"]["properties"]["plan_seconds"]["default"] == 60
    assert Batch("b", "w", "r", ()).plan_seconds == 60


def test_ui_can_save_one_graph_conditionally_and_locate_a_conflict(api: dict[str, Any]) -> None:
    save = api["paths"]["/api/workbench/workflows/{workflow_id}/revisions"]["post"]
    assert {p["name"] for p in save["parameters"] if p["required"]} == {"workflow_id", "Idempotency-Key"}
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


def test_batch_decisions_expose_non_generation_reason_and_linkable_blocker(api: dict[str, Any]) -> None:
    operation = api["paths"]["/api/workbench/batches/{batch_id}/decisions"]["get"]
    assert operation["operationId"] == "batch_decisions"
    schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    decision = api["components"]["schemas"][schema["items"]["$ref"].split("/")[-1]]
    assert {"reason", "problem_code", "blocker", "plan_id"} <= decision["properties"].keys()
