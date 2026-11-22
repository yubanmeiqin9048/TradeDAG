"""
通过管理路由验证分页、固定计划确认与原单核对，真实执行模块只连接合同替身。
"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from contracts.workbench.execution import Batch
from execution_rules.workbench.api import router
from tests.modules.test_workbench_execution import Scene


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
        assert client.get("orders", params={"unit_id": "u", "reconciliation": "needs_evidence"}).json()["total"] == 1
        assert client.get(f"orders/{oid}/fills").json()["items"] == []
        assert scene.terminal.sent == [oid]
