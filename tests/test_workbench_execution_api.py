"""
通过管理路由验证分页、固定计划确认与原单核对，真实执行模块只连接合同替身。
"""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from contracts.execution import Batch, Fill, OrderEvidence
from contracts.workflows import Pricing, TradeRule
from execution_rules.api import router
from tests.test_workbench_execution import Scene


def test_fixed_plan_routes_and_no_replay(tmp_path: Path):
    scene = Scene(tmp_path / "db")
    scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "main", 1),)))
    app = FastAPI()
    app.include_router(router(scene.execution))
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        assert client.get("batches", params={"run_id": "other"}).json()["total"] == 0
        page = client.get("plans", params={"unit_id": "u", "status": "pending"}).json()
        p = page["items"][0]
        assert page["total"] == 1 and p["limit_price"] == "10"
        path = f"plans/{p['plan_id']}/confirm"
        assert client.post(path).status_code == 422
        headers = {"Idempotency-Key": "intentional"}
        assert client.post(path, headers=headers, json={"shares": 100}).status_code == 422
        result = client.post(path, headers=headers)
        assert result.status_code == 200
        oid = result.json()["order_id"]
        assert client.post(path, headers={"Idempotency-Key": "another"}).json()["order_id"] == oid
        cancel_path = f"plans/{p['plan_id']}/cancel"
        cancelled = client.post(cancel_path, headers={"Idempotency-Key": "possible-send"})
        assert cancelled.json() == {
            "plan_id": p["plan_id"],
            "outcome": "possibly_sent",
            "order_id": oid,
            "reason": "原计划已生成原单，请按原单核对",
        }
        assert client.post(cancel_path, headers={"Idempotency-Key": "possible-send"}).json() == cancelled.json()
        repeated = client.post(cancel_path, headers={"Idempotency-Key": "possible-send-again"}).json()
        assert (repeated["outcome"], repeated["order_id"]) == ("possibly_sent", oid)
        assert scene.terminal.sent == [oid]
        assert client.get("orders", params={"unit_id": "u", "reconciliation": "needs_evidence"}).json()["total"] == 1
        assert client.get(f"orders/{oid}/fills").json()["items"] == []
        now = scene.clock.now()
        scene.execution.reconcile_order(
            oid,
            OrderEvidence(
                "fill",
                oid,
                "007",
                now,
                now.date(),
                "逐笔凭证",
                "accepted",
                100,
                None,
                (Fill("F1", oid, "007", now.date(), 100, Decimal(1000)),),
            ),
        )
        fills = client.get(f"orders/{oid}/fills").json()
        (booked,) = fills["items"]
        assert fills["total"] == 1 and booked["broker_fill_id"] == "F1"
        assert booked["fill_id"] != booked["broker_fill_id"]
        assert scene.terminal.sent == [oid]


def test_expired_filter_keeps_plan_visible_after_leaving_queue(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "main", 1),)))
    app = FastAPI()
    app.include_router(router(scene.execution))
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        assert client.get("plans", params={"expired": True}).json()["total"] == 0
        scene.clock.at = plan.deadline
        expired = client.get("plans", params={"expired": True}).json()
        assert expired["total"] == 1
        (item,) = expired["items"]
        assert (item["plan_id"], item["status"], item["reason"]) == (plan.plan_id, "invalid", "固定计划已过期")
        assert client.get("plans", params={"status": "pending"}).json()["total"] == 0
        assert not scene.terminal.sent


def test_cancel_authorized_plan_route_is_idempotent(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    account = scene.terminal.account
    calls = 0

    def second_read_waits_for_cash(deadline):
        nonlocal calls
        calls += 1
        snapshot = account(deadline)
        return replace(snapshot, available_cash=None) if calls == 2 else snapshot

    scene.terminal.account = second_read_waits_for_cash
    auto = TradeRule(0, Pricing("ask", 1), "auto")
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "auto", 1, auto),)))
    assert (plan.status, plan.reason) == ("authorized", "等待有效账户证据")
    app = FastAPI()
    app.include_router(router(scene.execution))
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        path = f"plans/{plan.plan_id}/cancel"
        first = client.post(path, headers={"Idempotency-Key": "authorized-cancel"})
        assert first.status_code == 200
        assert first.json() == {
            "plan_id": plan.plan_id,
            "outcome": "cancelled",
            "order_id": None,
            "reason": "用户已取消计划",
        }
        assert client.post(path, headers={"Idempotency-Key": "authorized-cancel"}).json() == first.json()
        repeated = client.post(path, headers={"Idempotency-Key": "authorized-cancel-again"}).json()
        assert (repeated["outcome"], repeated["order_id"], repeated["reason"]) == (
            "already_cancelled",
            None,
            "用户已取消计划",
        )
        saved = scene.execution.get_plan(plan.plan_id)
        assert (saved.status, saved.reason) == ("invalid", "用户已取消计划")
        assert not scene.terminal.sent
