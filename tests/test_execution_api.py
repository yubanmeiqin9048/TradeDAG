from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.execution import router
from contracts.execution import Batch, Fill, OrderEvidence
from storage.execution import ExecutionStore
from tests.test_execution import Scene


def test_every_unplanned_hit_has_a_reason_in_its_batch(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    hits = tuple(scene.intent(f"60000{i}", f"b{i}", i, shares=1000) for i in range(1, 5))
    batch = Batch("limited", "w", "run-1", hits)
    plans = scene.execution.plan_batch(batch)
    assert len(plans) == 3
    scene.clock.at += timedelta(minutes=4)
    scene.execution.plan_batch(Batch("expired", "w", "run-2", (hits[0],)))
    app = FastAPI()
    app.state.execution = scene.execution
    app.include_router(router)
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        for bid, intent, reason in (("limited", hits[3], "名额"), ("expired", hits[0], "到期")):
            (skip,) = client.get(f"batches/{bid}/skips").json()["items"]
            assert reason in skip["reason"] and skip["intent_id"] == intent.intent_id
            assert skip["blocking_plan_id"] is None and skip["blocking_order_id"] is None


def test_fixed_plan_routes_and_no_replay(tmp_path: Path):
    scene = Scene(tmp_path / "db")
    scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "main", 1),)))
    app = FastAPI()
    app.state.execution = scene.execution
    app.include_router(router)
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        assert client.get("batches", params={"run_id": "other"}).json()["total"] == 0
        page = client.get("plans", params={"unit_id": "u", "status": "pending"}).json()
        p = page["items"][0]
        assert page["total"] == 1 and p["limit_price"] == "10"
        path = f"plans/{p['plan_id']}/confirm"
        result = client.post(path)
        assert result.status_code == 200
        oid = result.json()["order_id"]
        assert client.post(path).json()["order_id"] == oid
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
    app.state.execution = scene.execution
    app.include_router(router)
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        assert client.get("plans", params={"expired": True}).json()["total"] == 0
        scene.clock.at = plan.deadline
        expired = client.get("plans", params={"expired": True}).json()
        assert expired["total"] == 1
        (item,) = expired["items"]
        assert (item["plan_id"], item["status"], item["reason"]) == (plan.plan_id, "invalid", "固定计划已过期")
        assert client.get("plans", params={"status": "pending"}).json()["total"] == 0
        assert not scene.terminal.sent


def test_cancel_plan_route_is_idempotent_without_idempotency_key(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    (plan,) = scene.execution.plan_batch(Batch("b", "w", "r", (scene.intent("600001", "main", 1),)))
    app = FastAPI()
    app.state.execution = scene.execution
    app.include_router(router)
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        first = client.post(f"plans/{plan.plan_id}/cancel")
        second = client.post(f"plans/{plan.plan_id}/cancel")
        assert first.status_code == 200 and second.status_code == 200
        assert first.json()["status"] == "invalid" and second.json() == first.json()


def test_ex_command_prunes_reconciled_prior_day_orders_only(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    p1, p2, p3 = scene.execution.plan_batch(
        Batch(
            "b1",
            "w",
            "r1",
            (
                scene.intent("600001", "m1", 1, shares=1000),
                scene.intent("600002", "m2", 2, shares=1000),
                scene.intent("600003", "m3", 3, shares=1000),
            ),
        )
    )
    o1 = scene.execution.confirm_plan(p1.plan_id)
    o2 = scene.execution.confirm_plan(p2.plan_id)
    o3 = scene.execution.confirm_plan(p3.plan_id)
    now = scene.clock.now()
    a1 = p1.shares * p1.limit_price
    a2 = p2.shares * p2.limit_price
    a3 = p3.shares * p3.limit_price
    scene.execution.reconcile_order(
        o1.order_id,
        OrderEvidence(
            "ev-o1",
            o1.order_id,
            "ext-1",
            now,
            now.date(),
            "人工补录",
            "filled",
            p1.shares,
            None,
            (Fill("F1", o1.order_id, "ext-1", now.date(), p1.shares, a1),),
            cumulative_amount=a1,
        ),
        key="k-o1",
    )
    scene.execution.reconcile_order(
        o2.order_id,
        OrderEvidence("ev-o2", o2.order_id, "ext-2", now, now.date(), "人工补录", "accepted", 0, None, ()),
        key="k-o2",
    )
    scene.execution.reconcile_order(
        o3.order_id,
        OrderEvidence(
            "ev-o3",
            o3.order_id,
            "ext-3",
            now,
            now.date(),
            "人工补录",
            "filled",
            p3.shares,
            None,
            (Fill("F3", o3.order_id, "ext-3", now.date(), p3.shares, a3),),
            cumulative_amount=a3,
        ),
        key="k-o3",
    )

    store = ExecutionStore()
    tracked_commands = (
        (o1.order_id, "k-o1"),
        (o2.order_id, "k-o2"),
        (o2.order_id, "k-o2-done"),
        (o3.order_id, "k-o3"),
    )

    def command_targets() -> set[str]:
        with scene.db.read() as tx:
            return {
                target for target, key in tracked_commands if store.find_evidence_command(tx, target, key) is not None
            }

    scene.execution.recover()
    assert command_targets() == {o1.order_id, o2.order_id, o3.order_id}

    scene.clock.at += timedelta(days=1)
    day2 = scene.clock.now()
    scene.execution.reconcile_order(
        o2.order_id,
        OrderEvidence(
            "ev-o2-done",
            o2.order_id,
            "ext-2",
            day2,
            now.date(),
            "人工补录",
            "filled",
            p2.shares,
            None,
            (Fill("F2", o2.order_id, "ext-2", now.date(), p2.shares, a2),),
            cumulative_amount=a2,
        ),
        key="k-o2-done",
    )
    assert command_targets() == {o2.order_id}

    scene.execution.recover()
    assert command_targets() == set()


def test_pruning_ex_command_preserves_manual_evidence_protection(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    (plan,) = scene.execution.plan_batch(Batch("b1", "w", "r1", (scene.intent("600001", "m1", 1),)))
    order = scene.execution.confirm_plan(plan.plan_id)
    now = scene.clock.now()
    amount = plan.shares * plan.limit_price
    manual = OrderEvidence(
        "ev-manual",
        order.order_id,
        "ext-1",
        now,
        now.date(),
        "同源回执",
        "filled",
        plan.shares,
        None,
        (Fill("F1", order.order_id, "ext-1", now.date(), plan.shares, amount),),
        cumulative_amount=amount,
    )
    scene.execution.reconcile_order(order.order_id, manual, key="k-manual")

    scene.clock.at += timedelta(days=1)
    scene.execution.recover()
    store = ExecutionStore()
    with scene.db.read() as tx:
        assert store.find_evidence_command(tx, order.order_id, "k-manual") is None

    later = scene.clock.now()
    auto = replace(manual, evidence_id="ev-auto-later", observed_at=later)
    observed, conflict = scene.execution.observe_terminal(order.order_id, auto)
    assert not conflict and observed.reconciliation == "reconciled"
    with scene.db.read() as tx:
        rows = store.list_evidence(tx, order_id=order.order_id)
    assert rows == (manual, auto)
    assert scene.execution.reconcile_order(order.order_id, manual, key="k-manual").reconciliation == "reconciled"


def test_order_summary_counts_by_reconciliation_and_possibly_sent(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    p1, p2, p3 = scene.execution.plan_batch(
        Batch(
            "b-sum",
            "w",
            "r-sum",
            (
                scene.intent("600001", "m1", 1, shares=1000),
                scene.intent("600002", "m2", 2, shares=1000),
                scene.intent("600003", "m3", 3, shares=1000),
            ),
        )
    )
    app = FastAPI()
    app.state.execution = scene.execution
    app.include_router(router)
    with TestClient(app, base_url="http://test/api/workbench/") as client:
        empty = client.get("orders/summary").json()
        assert (
            empty["total"],
            empty["tracking"],
            empty["needs_evidence"],
            empty["reconciled"],
            empty["possibly_sent"],
        ) == (0, 0, 0, 0, 0)

        o1 = scene.execution.confirm_plan(p1.plan_id)
        o2 = scene.execution.confirm_plan(p2.plan_id)
        o3 = scene.execution.confirm_plan(p3.plan_id)
        now = scene.clock.now()
        amount = p1.shares * p1.limit_price
        scene.execution.reconcile_order(
            o1.order_id,
            OrderEvidence(
                "ev-sum-1",
                o1.order_id,
                "ext-1",
                now,
                now.date(),
                "交割单",
                "filled",
                p1.shares,
                None,
                (Fill("F1", o1.order_id, "ext-1", now.date(), p1.shares, amount),),
                cumulative_amount=amount,
            ),
            key="k-sum-1",
        )
        scene.execution.reconcile_order(
            o2.order_id,
            OrderEvidence("ev-sum-2", o2.order_id, "ext-2", now, now.date(), "终端回执", "accepted", 0, None, ()),
            key="k-sum-2",
        )
        store = ExecutionStore()
        with scene.db.write() as tx:
            store.save_order(tx, replace(store.get_order(tx, o2.order_id), send_state="possibly_sent"))
        assert o3.reconciliation == "needs_evidence"

        summary = client.get("orders/summary").json()
        assert (
            summary["total"],
            summary["tracking"],
            summary["needs_evidence"],
            summary["reconciled"],
            summary["possibly_sent"],
        ) == (3, 1, 1, 1, 1)
