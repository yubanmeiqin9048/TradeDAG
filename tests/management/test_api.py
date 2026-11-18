"""
通过管理 HTTP 与真实核心、隔离 SQLite 验证页面合同。
"""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.core.test_buying import buying_scenario

ORIGIN = {"origin": "http://127.0.0.1:8765"}


def http_client(core):
    from management.api import create_app

    return TestClient(create_app(core), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1234))


def test_local_management_keeps_task_identity_and_nested_unknown_values(tmp_path: Path) -> None:
    from management.api import create_app

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    client = TestClient(create_app(core), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1234))
    overview = client.get("/api/overview").json()
    assert overview["automation"] == {"buy": False, "sell": False}
    assert client.get("/api/pools").json()["pools"][0]["account"]["available_cash_yuan"] is None
    payload = {"request_id": "http-buy", "action": "buy_check", "target_id": "pool-1"}
    first = client.post("/api/operations", json=payload, headers={"origin": "http://127.0.0.1:8765"})
    assert first.status_code == 202
    task = first.json()
    assert task["operation_id"] != "http-buy"
    assert task["status"] == "queued" and task["configuration_snapshot"]["buying"]["budget_yuan"] == "10000"
    assert client.get(f"/api/operations/{task['operation_id']}").json() == task
    core.run_next()
    done = client.post("/api/operations", json=payload, headers={"origin": "http://127.0.0.1:8765"}).json()
    assert done["operation_id"] == task["operation_id"] and done["status"] == "completed"
    assert len(scenario.terminal.sent) == 2
    assert client.get("/api/orders").json()["orders"][0]["filled_quantity"] == 0
    storage.close()


def test_source_and_terminal_unconfigured_still_allow_actual_management(tmp_path: Path) -> None:
    import httpx

    from app.assembly import IsolatedTransports, assemble_modules
    from app.runtime import Runtime
    from contracts.common import Deadline
    from management.api import create_app
    from tests.app.test_assembly import IsolatedBao
    from tests.fakes.maintenance import prepare_data
    from tests.fakes.scenario import ControlledClock
    from tests.modules.market.test_history import TdxSDK
    from tests.modules.test_terminal import OfflineWindows

    prepare_data(tmp_path)
    text = (tmp_path / "config.toml").read_text(encoding="utf-8")
    assert "configured = false" in text and "account_id =" not in text and 'token = ""' in text
    (tmp_path / "config.toml").write_text(text.replace('mode = "production"', 'mode = "simulation"'), encoding="utf-8")
    clock = ControlledClock()
    isolated = IsolatedTransports(
        httpx.MockTransport(lambda request: httpx.Response(503)), TdxSDK(), IsolatedBao(), OfflineWindows()
    )

    def assembly(config, storage, clock, gate, supervisor):
        return assemble_modules(config, storage, clock, gate, supervisor, isolated=isolated)

    runtime = Runtime(tmp_path, assemble=assembly, clock=clock)
    runtime.start()
    try:
        client = TestClient(create_app(runtime.core), base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1234))
        assert client.get("/api/overview").status_code == 200
        status = client.get("/api/status").json()
        assert status["capabilities"]["management"]["available"] is True
        assert status["capabilities"]["trading"]["available"] is False
        assert status["terminal"]["state"] == "unavailable"
    finally:
        assert runtime.close(Deadline(110))


def test_pool_validation_preserves_exact_fields_global_versions_and_original_snapshot(tmp_path: Path) -> None:
    from contracts.lifecycle import ExecutionMode
    from core.application import Application
    from core.workflow import Workflow
    from factors.registry import FactorRegistry
    from management.views import configuration
    from pools.service import PoolService
    from portfolio.service import PortfolioService
    from storage.sqlite.repositories import SQLiteStorage
    from tests.fakes.scenario import Scenario
    from tests.modules.test_pools import configuration as valid_configuration

    scenario = Scenario()
    storage = SQLiteStorage.initialize(tmp_path / "data", scenario.snapshot, scenario.storage.get_ledger())
    registry = FactorRegistry()
    core = Application(
        storage,
        scenario.clock,
        Workflow(
            storage,
            scenario.clock,
            scenario.candidates,
            scenario.screening,
            scenario.market,
            scenario.rules,
            scenario.buying,
            PortfolioService(),
            scenario.terminal,
            scenario.acceptance,
            rule_inputs=scenario.rule_inputs,
            mode=ExecutionMode.SIMULATION,
            send_gate=scenario.send_gate,
        ),
        pools=PoolService(scenario.candidates, registry),
        catalog=registry,
    )
    client = http_client(core)
    payload = configuration(valid_configuration())
    assert payload is not None
    saved = client.put("/api/pools/pool-1", json=payload, headers={**ORIGIN, "If-Match": "1"})
    assert saved.status_code == 200 and saved.json()["version"] == 2
    queued = client.post(
        "/api/operations", json={"request_id": "old", "action": "buy_check", "target_id": "pool-1"}, headers=ORIGIN
    ).json()
    bad = {**payload, "polling_end": "09:00"}
    invalid = client.put("/api/pools/pool-1", json=bad, headers={**ORIGIN, "If-Match": "2"})
    assert invalid.status_code == 422 and invalid.json()["fields"] == ["body.polling_end"]
    bad = {**payload, "factors": [{"factor_id": "volume_ratio", "enabled": True, "parameters": {"period": 2}}]}
    invalid = client.put("/api/pools/pool-1", json=bad, headers={**ORIGIN, "If-Match": "2"})
    assert invalid.status_code == 422 and "body.factors.0.parameters.threshold" in invalid.json()["fields"]
    other = client.put(
        "/api/pools/pool-2", json={**payload, "name": "另一个池"}, headers={**ORIGIN, "If-Match": "0"}
    ).json()
    assert other["version"] == 3
    updated = client.put(
        "/api/pools/pool-1", json={**payload, "name": "新版"}, headers={**ORIGIN, "If-Match": "2"}
    ).json()
    stale = client.put("/api/pools/pool-1", json=payload, headers={**ORIGIN, "If-Match": "2"})
    assert stale.status_code == 409 and "刷新" in stale.text
    assert updated["version"] == 4 and "versions" not in updated
    assert client.get("/api/pools/pool-1").json()["configuration"]["name"] == "新版"
    assert client.get("/api/overview").json()["configuration_version"] == 4
    assert (
        client.get(f"/api/operations/{queued['operation_id']}").json()["configuration_snapshot"]["name"]
        == payload["name"]
    )
    assert len(client.get("/api/pools").json()["factors"]) == 7
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    old_task = reopened.get_task("old")
    assert old_task is not None and old_task.snapshot.version == 2
    reopened.close()


def test_full_screening_is_projected_with_original_dates_units_and_evidence(tmp_path: Path) -> None:
    from tests.modules.test_factors import factor, setup

    core, storage, _, _ = setup(
        tmp_path,
        (factor("volume_ratio", period=2, threshold=2), factor("average_amount", period=2, lower=25, upper=25)),
    )
    client = http_client(core)
    payload = {"request_id": "first", "action": "pull_and_screen", "target_id": "pool-1"}
    accepted = client.post("/api/operations", json=payload, headers=ORIGIN)
    assert accepted.status_code == 202
    core.run_next()
    first = client.get(f"/api/operations/{accepted.json()['operation_id']}").json()
    assert first["status"] == "completed" and first["batch_id"]
    assert client.post("/api/operations", json=payload, headers=ORIGIN).json() == first
    rerun = client.post("/api/operations", json={**payload, "request_id": "second"}, headers=ORIGIN).json()
    core.run_next()
    second = client.get(f"/api/operations/{rerun['operation_id']}").json()
    assert second["operation_id"] != first["operation_id"] and second["batch_id"] == first["batch_id"]
    assert not client.get("/api/orders").json()["orders"]
    detail = client.get("/api/pools/pool-1").json()
    assert detail["screening"]["results"][0]["status"] == "passed"
    factors = detail["screening"]["results"][0]["factors"]
    assert [item["value"] for item in factors] == ["2", "250000"]
    assert factors[0]["input_dates"] == ["2026-11-10", "2026-11-11", "2026-11-12"]
    assert factors[0]["evidence"]["history"] and factors[0]["evidence"]["calendar"]
    assert detail["batch"]["candidates"][0]["open_price"]["value"] is None
    storage.close()


def test_default_pool_isolates_current_source_plan_and_opening_evidence(tmp_path: Path) -> None:
    from factors.registry import FactorRegistry
    from management.views import configuration
    from pools.service import PoolService

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application(pools=PoolService(scenario.candidates, FactorRegistry()))
    client = http_client(core)
    path = "/api/pools/pool-1"
    payload = configuration(scenario.snapshot.configuration)
    assert payload is not None

    def save_source(source_id: str, sort: str, version: int) -> None:
        response = client.put(
            path, headers={**ORIGIN, "If-Match": str(version)}, json={**payload, "source": source_id, "sort": sort}
        )
        assert response.status_code == 200, response.text

    def run(action: str, request_id: str) -> str:
        response = client.post(
            "/api/operations", headers=ORIGIN, json={"request_id": request_id, "target_id": "pool-1", "action": action}
        )
        assert response.status_code == 202, response.text
        operation_id = response.json()["operation_id"]
        assert core.run_next() is not None
        return operation_id

    save_source("auction_long", "open_rise_desc", 1)
    scenario.candidates.batch = replace(scenario.candidates.batch, source_id="auction_long")
    run("pull_and_screen", "alpha-screen")
    alpha_buy = run("buy_check", "alpha-buy")
    alpha = client.get(path).json()
    original = alpha["buy_plan"]
    assert original["operation_id"] == alpha_buy and original["items"]
    assert alpha["batch"]["candidates"][0]["open_price"]["value"] == 10.1
    original_task = client.get(f"/api/operations/{alpha_buy}").json()
    assert original_task["configuration_snapshot"]["source"] == "auction_long"

    save_source("morning_star", "source", 2)
    scenario.candidates.batch = replace(scenario.candidates.batch, source_id="morning_star", batch_id="beta-batch")
    beta_screen = run("pull_and_screen", "beta-screen")
    detail = client.get(path).json()
    assert detail["batch"]["source"] == "morning_star"
    assert detail["screening"]["operation_id"] == beta_screen
    assert all(item["open_price"]["value"] is None for item in detail["batch"]["candidates"])
    assert detail["buy_plan"] is None and detail["buy_plans"] == []
    assert alpha_buy in {item["operation_id"] for item in detail["tasks"]}
    assert client.get(f"/api/operations/{alpha_buy}").json() == original_task
    save_source("auction_long", "open_rise_desc", 3)
    assert client.get(path).json()["buy_plan"] == original
    storage.close()


@pytest.mark.parametrize("combination_id", [None, "alpha"])
def test_actual_factor_threshold_change_marks_screening_stale(tmp_path: Path, combination_id: str | None) -> None:
    from contracts.configuration import CombinationConfiguration
    from contracts.management import AutomationChange
    from tests.modules.test_factors import factor, setup

    core, storage, _, _ = setup(tmp_path, (factor("volume_ratio", period=2, threshold=2),))
    snapshot = core.get_pool("pool-1").configuration
    config = snapshot.configuration
    assert config is not None
    if combination_id:
        core.save_pool(
            "pool-1",
            replace(
                config,
                combinations=(CombinationConfiguration(combination_id, config.source, True, "09:20", "09:35", 30),),
            ),
        )
    client = http_client(core)
    path = "/api/pools/pool-1"
    if combination_id:
        path += f"/combinations/{combination_id}"
    accepted = client.post(
        "/api/operations",
        json={
            "request_id": "screen-before-save",
            "action": "pull_and_screen",
            "target_id": "pool-1",
            "combination_id": combination_id,
        },
        headers=ORIGIN,
    )
    assert accepted.status_code == 202, accepted.text
    assert core.run_next() is not None
    first = client.get(path).json()
    assert first["screening"]["ordered"] and not first["stale"]
    preview = core.automation_preview("buy", "pool-1", combination_id)
    assert not preview.blockers
    core.automation_change(
        AutomationChange("on", "buy", True, preview.preview_token, ("pool-1",), "pool-1", combination_id)
    )

    config = core.get_pool("pool-1").configuration.configuration
    assert config is not None
    renamed = replace(
        config,
        name="仅改显示名",
        polling_interval_seconds=60,
        combinations=tuple(replace(item, polling_interval_seconds=60) for item in config.combinations)
        if config.combinations is not None
        else None,
    )
    core.save_pool("pool-1", renamed)
    assert not client.get(path).json()["stale"]
    assert core.automation_preview("buy", "pool-1", combination_id).enabled
    core.save_pool("pool-1", replace(renamed, factors=(factor("volume_ratio", period=2, threshold=3),)))
    detail = client.get(path).json()
    assert detail["screening"] == first["screening"]
    assert detail["stale"]
    assert not core.automation_preview("buy", "pool-1", combination_id).enabled
    storage.close()


def test_combination_view_isolates_runs_and_retains_disabled_history(tmp_path: Path) -> None:
    from contextlib import closing
    from datetime import date

    from contracts.common import Exchange, Security
    from contracts.configuration import ConfigurationSnapshot
    from contracts.pools import BatchStatus, Candidate, CandidateBatch
    from management.views import configuration as project_configuration
    from storage.sqlite.repositories import SQLiteStorage
    from tests.fakes.scenario import Scenario
    from tests.modules.test_pools import application, configuration

    scenario = Scenario()

    class StrategySource:
        def acquire(self, snapshot: ConfigurationSnapshot, trading_date: date) -> CandidateBatch:
            code = "000002" if snapshot.source_id == "morning_star" else "000003"
            return CandidateBatch(
                f"batch-{snapshot.source_id}",
                snapshot.pool_id,
                snapshot.source_id,
                trading_date,
                scenario.clock.now(),
                (Candidate(Security(Exchange.SZ, code, True), 0), Candidate(scenario.security, 1)),
                BatchStatus.VALID,
            )

    directory = tmp_path / "data"
    with closing(SQLiteStorage.initialize(directory, scenario.snapshot, scenario.storage.get_ledger())) as storage:
        core = application(scenario, storage, StrategySource())
        client = http_client(core)
        payload = project_configuration(configuration())
        assert payload is not None
        combo = {
            "combination_id": "a",
            "source": "auction_long",
            "polling_enabled": True,
            "polling_start": "09:50",
            "polling_end": "10:20",
            "polling_interval_seconds": 30,
        }
        payload["combinations"] = [combo, {**combo, "combination_id": "b", "source": "morning_star"}]
        assert client.put("/api/pools/pool-1", headers={**ORIGIN, "If-Match": "1"}, json=payload).status_code == 200
        alpha = client.get("/api/automation/preview/buy", params={"pool_id": "pool-1", "combination_id": "a"}).json()
        assert [item["pool_id"] for item in alpha["pools"]] == ["pool-1"]
        command = {
            "request_id": "enable-a",
            "side": "buy",
            "enabled": True,
            "preview_token": alpha["preview_token"],
            "pool_id": "pool-1",
            "combination_id": "a",
            "confirmed_pool_ids": ["pool-1"],
        }
        assert (
            client.post("/api/automation", headers=ORIGIN, json={**command, "combination_id": "b"}).status_code == 409
        )
        assert client.post("/api/automation", headers=ORIGIN, json=command).status_code == 200
        assert client.get("/api/pools/pool-1/combinations/a").json()["automatic_buy_enabled"] is True
        assert client.get("/api/pools/pool-1/combinations/b").json()["automatic_buy_enabled"] is False
        scopes = client.get("/api/automation").json()["scopes"]
        assert {(entry["side"], entry["combination_id"], entry["enabled"]) for entry in scopes} == {
            ("buy", "a", True),
            ("buy", "b", False),
            ("sell", None, False),
        }

        def submit(combination: str, request_id: str) -> dict:
            response = client.post(
                "/api/operations",
                headers=ORIGIN,
                json={
                    "request_id": request_id,
                    "action": "pull_and_screen",
                    "target_id": "pool-1",
                    "combination_id": combination,
                },
            )
            assert response.status_code == 202, response.text
            return response.json()

        first = submit("a", "a-1")
        next_result = core.run_next()
        assert next_result is not None and next_result.screening is not None
        assert submit("a", "a-1")["operation_id"] == first["operation_id"]
        other = submit("b", "b-1")
        assert core.run_next() is not None
        rerun = submit("a", "a-2")
        assert core.run_next() is not None
        assert rerun["operation_id"] != first["operation_id"]
        assert client.get(f"/api/operations/{rerun['operation_id']}").json()["batch_id"] == "batch-auction_long"
        assert client.get(f"/api/operations/{other['operation_id']}").json()["batch_id"] == "batch-morning_star"
        combo["polling_enabled"] = False
        assert client.put("/api/pools/pool-1", headers={**ORIGIN, "If-Match": "2"}, json=payload).status_code == 200
        assert not scenario.terminal.sent

    scenario.clock.current = scenario.clock.current.replace(day=17)
    with closing(SQLiteStorage.open(directory)) as storage:
        core = application(scenario, storage, StrategySource())
        client = http_client(core)
        first_path = "/api/pools/pool-1/combinations/a"
        alpha = client.get(first_path).json()
        beta = client.get("/api/pools/pool-1/combinations/b").json()
        assert not alpha["configuration"]["polling_enabled"] and alpha["stale"]
        assert [item["stock_code"] for item in alpha["batch"]["candidates"]] == ["000003", "000001"]
        assert [item["stock_code"] for item in beta["batch"]["candidates"]] == ["000002", "000001"]
        assert [item["operation_id"] for item in alpha["tasks"]] == [first["operation_id"], rerun["operation_id"]]
        assert [item["operation_id"] for item in beta["tasks"]] == [other["operation_id"]]
        assert (
            client.get(first_path, params={"operation_id": first["operation_id"]}).json()["screening"]["operation_id"]
            == first["operation_id"]
        )
        assert client.get(first_path, params={"operation_id": other["operation_id"]}).status_code == 404


def test_buy_retry_requires_zero_fill_terminal_state_uses_current_budget_and_original_target(tmp_path: Path) -> None:
    from contracts.core import OperationRequest, OrderState, TaskStatus
    from contracts.terminal import OrderEvidence, OrderStatus, Side

    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    core = scenario.application()
    client = http_client(core)
    first = client.post(
        "/api/operations", json={"request_id": "rejected", "action": "buy_check", "target_id": "pool-1"}, headers=ORIGIN
    ).json()
    original = core.run_next()
    assert original is not None
    order = original.orders[0]
    assert order.send_evidence is not None and order.send_evidence.reference is not None
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(
            OrderEvidence(
                order.send_evidence.reference,
                order.plan.security,
                Side.BUY,
                order.plan.quantity,
                order.plan.limit_price,
                0,
                Decimal(0),
                False,
                OrderStatus.REJECTED,
            ),
        ),
    )
    original = core.reconcile("rejected")
    assert original.orders[0].state == OrderState.REJECTED
    core.submit(OperationRequest("ordinary-after-reject", "pool-1"))
    blocked = core.run_next()
    assert blocked is not None and blocked.status == TaskStatus.BLOCKED and len(scenario.terminal.sent) == 1
    with storage.transaction() as transaction:
        snapshot = transaction.get_configuration("pool-1")
        assert snapshot.configuration is not None and snapshot.configuration.buying is not None
        buying = replace(snapshot.configuration.buying, budget_yuan=Decimal(5000))
        transaction.put_configuration(
            replace(
                snapshot, version=2, budget=Decimal(5000), configuration=replace(snapshot.configuration, buying=buying)
            )
        )
        transaction.commit()
    retry_request = {"request_id": "retry", "action": "order_retry", "target_id": original.orders[0].order_id}
    retry = client.post("/api/operations", json=retry_request, headers=ORIGIN).json()
    assert retry["target_id"] == original.orders[0].order_id and retry["configuration_version"] == 2
    retried = core.run_next()
    assert retried is not None
    assert retried.orders, (
        retried.message,
        [(item.reason, item.plan) for item in retried.buy_items],
        core.get_ledger().pauses,
    )
    assert scenario.terminal.sent[-1].quantity == 400 and len(scenario.terminal.sent) == 2
    assert (
        client.post("/api/operations", json=retry_request, headers=ORIGIN).json()["operation_id"]
        == retry["operation_id"]
    )
    assert len(scenario.terminal.sent) == 2
    first_task = core.get_operation(first["operation_id"])
    assert first_task is not None and first_task.snapshot.version == 1
    storage.close()


@pytest.mark.parametrize("status", ["unknown", "accepted", "partial", "filled"])
def test_unsafe_buy_retry_is_blocked_without_sending(tmp_path: Path, status: str) -> None:
    from contracts.core import OrderState

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    client = http_client(core)
    first = client.post(
        "/api/operations", json={"request_id": "original", "action": "buy_check", "target_id": "pool-1"}, headers=ORIGIN
    ).json()
    original = core.run_next()
    assert original is not None
    with storage.transaction() as transaction:
        transaction.put_task(
            replace(original, orders=(replace(original.orders[0], state=OrderState(status)), *original.orders[1:]))
        )
        transaction.commit()
    retry = client.post(
        "/api/operations",
        json={"request_id": "unsafe", "action": "order_retry", "target_id": original.orders[0].order_id},
        headers=ORIGIN,
    )
    assert retry.status_code == 202 and retry.json()["status"] == "blocked"
    assert len(scenario.terminal.sent) == 2 and core.run_next() is None
    assert first["operation_id"] != retry.json()["operation_id"]
    storage.close()


def test_missing_pool_task_is_idempotent_and_queryable_after_reopen(tmp_path: Path) -> None:
    from storage.sqlite.repositories import SQLiteStorage

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    client = http_client(core)
    payload = {"request_id": "missing", "action": "buy_check", "target_id": "absent"}
    response = client.post("/api/operations", json=payload, headers=ORIGIN)
    assert response.status_code == 202 and response.json()["status"] == "blocked"
    assert client.post("/api/operations", json=payload, headers=ORIGIN).json() == response.json()
    assert client.post("/api/operations", json={**payload, "action": "sell_check"}, headers=ORIGIN).status_code == 409
    operation_id = response.json()["operation_id"]
    storage.close()
    scenario.storage = SQLiteStorage.open(tmp_path / "data")
    assert http_client(scenario.application()).get(f"/api/operations/{operation_id}").json() == response.json()
    scenario.storage.close()


def test_loopback_origin_and_spa_contract(tmp_path: Path) -> None:
    from management.api import create_app

    scenario, storage = buying_scenario(tmp_path)
    root = tmp_path / "static"
    root.mkdir()
    (root / "index.html").write_text("<html>管理</html>", encoding="utf-8")
    app = create_app(scenario.application(), static_root=root)
    client = TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 1))
    for path in ("/", "/status", "/pools", "/holdings", "/orders"):
        assert client.get(path).status_code == 200
    assert client.get("/api/missing").status_code == 404
    assert client.get("/api/overview", headers={"host": "evil:8765"}).status_code == 403
    assert (
        TestClient(app, base_url="http://127.0.0.1:8765", client=("10.0.0.1", 1)).get("/api/overview").status_code
        == 403
    )
    payload = {"request_id": "origin", "action": "status_check"}
    for headers in ({}, {"origin": "http://evil"}, {**ORIGIN, "sec-fetch-site": "same-site"}):
        assert client.post("/api/operations", json=payload, headers=headers).status_code == 403
    assert client.post("/api/operations", json=payload, headers=ORIGIN).status_code == 202
    assert client.post("/api/operations", json={**payload, "action": "pool_poll"}, headers=ORIGIN).status_code == 422
    storage.close()


def test_audit_failure_is_persisted_idempotently_and_secrets_do_not_escape(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    client = http_client(scenario.application())
    payload = {
        "request_id": "manual-fail",
        "order_id": "missing",
        "contract_no": "00001",
        "trading_date": "2026-11-16",
        "final_status": "rejected",
        "filled_quantity": 0,
        "filled_amount_yuan": "0",
        "filled_fee_yuan": "0",
        "pool_id": "pool-1",
        "pool_quantity": 0,
        "source": "独立核查",
    }
    result = client.post("/api/orders/reconcile", json=payload, headers=ORIGIN)
    assert result.status_code == 200 and result.json()["status"] == "failed"
    assert isinstance(result.json()["evidence"], str)
    assert client.post("/api/orders/reconcile", json=payload, headers=ORIGIN).json() == result.json()
    assert (
        client.post("/api/orders/reconcile", json={**payload, "source": "另一依据"}, headers=ORIGIN).status_code == 409
    )
    view = client.get("/api/orders").json()
    assert view["reconciliations"][0] == result.json() and view["pauses"]
    assert client.post(
        "/api/recovery/resume", json={"request_id": "bad-scope", "scope": "invalid-secret"}, headers=ORIGIN
    ).json()["fields"] == ["body.scope"]
    storage.close()


def test_offline_evidence_survives_reopen_and_never_opens_any_market(tmp_path: Path) -> None:
    from acceptance.service import AcceptanceService
    from contracts.lifecycle import ExecutionMode
    from core.application import Application
    from core.workflow import Workflow
    from storage.sqlite.repositories import SQLiteStorage

    scenario, storage = buying_scenario(tmp_path)

    def application():
        workflow = Workflow(
            scenario.storage,
            scenario.clock,
            scenario.candidates,
            scenario.screening,
            scenario.market,
            scenario.rules,
            scenario.buying,
            scenario.portfolio,
            scenario.terminal,
            scenario.acceptance,
            rule_inputs=scenario.rule_inputs,
            mode=ExecutionMode.SIMULATION,
            send_gate=scenario.send_gate,
        )
        return Application(
            scenario.storage,
            scenario.clock,
            workflow,
            evidence=AcceptanceService(scenario.storage, writer=scenario.storage),
        )

    client = http_client(application())
    payload = {
        "evidence_id": "offline",
        "scope": "market",
        "key": "main",
        "item": "identity",
        "result": "passed",
        "verification": "offline",
        "version": "v1",
        "reference": "离线证据",
        "notes": "仅用于离线验证",
    }
    assert client.post("/api/acceptance/evidence", json=payload, headers=ORIGIN).status_code == 200
    storage.close()
    scenario.storage = SQLiteStorage.open(tmp_path / "data")
    client = http_client(application())
    evidence = client.get("/api/acceptance").json()
    assert evidence["evidence"][0]["evidence_id"] == "offline"
    assert [item["available"] for item in evidence["markets"]] == [False, False, False, False]
    assert client.get("/api/status").json()["capabilities"]["markets"]["available"] is False
    assert (
        client.post(
            "/api/automation", json={"request_id": "enable", "side": "buy", "enabled": True}, headers=ORIGIN
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/recovery/time",
            json={
                "request_id": "time",
                "scope": "clock",
                "confirmed_date": "2026-11-16",
                "confirmed_phase": "morning",
                "source": "独立确认",
            },
            headers=ORIGIN,
        ).json()["status"]
        == "failed"
    )
    assert (
        client.post(
            "/api/recovery/catch-up",
            json={"request_id": "catch", "recovery_id": "missing", "confirmed_differences": [], "source": "独立确认"},
            headers=ORIGIN,
        ).json()["status"]
        == "failed"
    )
    scenario.storage.close()


def test_detached_wait_keeps_same_progress_and_never_sends_again(tmp_path: Path) -> None:
    from threading import Event, Thread

    scenario, storage = buying_scenario(tmp_path)
    entered, release = Event(), Event()
    acquire = scenario.candidates.acquire

    def slow(snapshot, trading_date):
        entered.set()
        assert release.wait(3)
        return acquire(snapshot, trading_date)

    scenario.candidates.acquire = slow
    core = scenario.application()
    client = http_client(core)
    payload = {"request_id": "detached", "action": "buy_check", "target_id": "pool-1"}
    accepted = client.post("/api/operations", json=payload, headers=ORIGIN).json()
    worker = Thread(target=core.run_next)
    worker.start()
    try:
        assert entered.wait(2)
        progress = client.get(f"/api/operations/{accepted['operation_id']}").json()
        assert progress["status"] == "running"
        assert (
            client.post("/api/operations", json=payload, headers=ORIGIN).json()["operation_id"]
            == accepted["operation_id"]
        )
        assert not scenario.terminal.sent
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive() and len(scenario.terminal.sent) == 2
    assert client.get(f"/api/operations/{accepted['operation_id']}").json()["status"] == "completed"
    assert len(scenario.terminal.sent) == 2
    storage.close()


def test_ui_order_query_targets_reconcile_all_pending_orders_and_cancel_keeps_original(tmp_path: Path) -> None:
    from contracts.core import OperationRequest
    from contracts.terminal import AccountPosition, OrderStatus, SendEvidence, SendStatus

    scenario, storage = buying_scenario(tmp_path)
    core = scenario.application()
    core.submit(OperationRequest("buy", "pool-1"))
    original = core.run_next()
    assert original is not None
    scenario.terminal.publish_fill()
    result = scenario.terminal.result
    first = replace(result.orders[0], quantity=400, full_fill=False, status=OrderStatus.PARTIALLY_FILLED)
    second = replace(
        first,
        reference=replace(first.reference, contract_number="00002"),
        security=original.orders[1].plan.security,
        filled_quantity=0,
        filled_amount=Decimal(0),
        status=OrderStatus.ACCEPTED,
    )
    scenario.terminal.result = replace(
        result, orders=(first, second), positions=(AccountPosition(scenario.security, 100, 0),)
    )
    client = http_client(core)
    for index, target in enumerate((original.orders[0].order_id, "pool-1", None)):
        payload = {"request_id": f"query-{index}", "action": "order_query"}
        if target is not None:
            payload["target_id"] = target
        accepted = client.post("/api/operations", json=payload, headers=ORIGIN).json()
        queried = core.run_next()
        assert queried is not None and queried.queries and queried.queries[0].result is not None
        assert client.get(f"/api/operations/{accepted['operation_id']}").json()["status"] == "completed"
    orders = client.get("/api/orders").json()["orders"]
    assert [item["status"] for item in orders] == ["partially_filled", "accepted"]
    assert orders[0]["filled_quantity"] == 100 and orders[0]["reservation"]["quantity"] == 300
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    cancels = []

    def cancel(request, *, call=None):
        cancels.append(request)
        return SendEvidence(SendStatus.ACCEPTED, request.reference, "隔离撤单受理")

    scenario.terminal.cancel = cancel
    payload = {"request_id": "cancel", "action": "order_cancel", "target_id": original.orders[0].order_id}
    accepted = client.post("/api/operations", json=payload, headers=ORIGIN).json()
    core.run_next()
    assert len(cancels) == 1 and cancels[0].reference.contract_number == "00001"
    assert (
        client.post("/api/operations", json=payload, headers=ORIGIN).json()["operation_id"] == accepted["operation_id"]
    )
    cancelled = client.get("/api/orders").json()["orders"][0]
    assert cancelled["status"] == "partially_filled" and cancelled["cancel_status"] == "pending"
    assert cancelled["reservation"]["quantity"] == 300 and len(cancels) == 1
    storage.close()
