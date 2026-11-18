"""
使用固定旧停机备份、Web API 和可控时钟验证切换的交易边界。
"""

import json
import shutil
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from time import monotonic, sleep

from fastapi.testclient import TestClient

from app.config import LocalConfiguration
from app.runtime import Runtime
from app.supervisor import Supervisor
from contracts.common import Clock, Deadline, Exchange, Security
from contracts.core import Core
from contracts.lifecycle import RuntimeStorage
from contracts.pools import Candidate
from contracts.terminal import CancelRequest, SendEvidence, TerminalCall
from core.application import Application
from core.send_gate import SynchronizedSendGate
from core.workflow import Workflow
from execution_rules.buying import BuyingService
from execution_rules.selling import SellingService
from factors.registry import FactorRegistry
from factors.screening import ScreeningService
from management.api import create_app
from pools.service import PoolService
from portfolio.service import PortfolioService
from scheduler.config import SchedulerConfig
from scheduler.service import SchedulerService
from storage.sqlite.backups import validate_backup
from tests.app.test_startup_upgrade import _frozen_copy
from tests.fakes.scenario import Scenario, SimulatedTerminal

ORIGIN = "http://127.0.0.1:8765"
POOL = "/api/pools/pool-1"


class _ObservationTerminal(SimulatedTerminal):
    def cancel(self, request: CancelRequest, *, call: TerminalCall | None = None) -> SendEvidence:
        raise AssertionError("隔离切换不得自动撤单。")


@contextmanager
def _runtime(directory: Path, scenario: Scenario) -> Generator[tuple[Runtime, TestClient, SchedulerService]]:
    schedulers: list[SchedulerService] = []

    def triggers(core: Core, clock: Clock) -> SchedulerService:
        scheduler = SchedulerService(core, clock, SchedulerConfig(dispatch_seconds=3600))
        schedulers.append(scheduler)
        return scheduler

    def assemble(
        config: LocalConfiguration,
        storage: RuntimeStorage,
        clock: Clock,
        gate: SynchronizedSendGate,
        supervisor: Supervisor,
    ) -> Core:
        registry = FactorRegistry()
        workflow = Workflow(
            storage,
            clock,
            scenario.candidates,
            ScreeningService(registry, clock, calendar_start=clock.now().date(), timeout_seconds=5),
            scenario.market,
            scenario.rules,
            BuyingService(),
            PortfolioService(),
            scenario.terminal,
            scenario.acceptance,
            rule_inputs=scenario.rule_inputs,
            mode=config.mode,
            send_gate=gate,
            selling=SellingService(),
        )
        return Application(storage, clock, workflow, pools=PoolService(scenario.candidates, registry))

    runtime = Runtime(directory, assemble=assemble, clock=scenario.clock, triggers=triggers)
    try:
        config = runtime.start()
        assert config.terminal.account_id == runtime.core.get_recovery().account_id == scenario.terminal.account_id
        with TestClient(
            create_app(runtime.core, maintenance=runtime, deployment=config.view()),
            base_url=ORIGIN,
            client=("127.0.0.1", 1234),
            headers={"origin": ORIGIN},
        ) as client:
            assert client.get("/api/status").json()["deployment"]["account_configured"]
            yield runtime, client, schedulers[0]
    finally:
        assert runtime.close(Deadline(scenario.clock.monotonic() + 3))


def test_cutover_retains_partial_fill_and_rollback_copy_if_no_new_broker_calls(tmp_path: Path) -> None:
    fixture = _frozen_copy(tmp_path, "legacy-db12", "partial")
    backup = fixture / "backup"
    old_manifest = validate_backup(backup)
    facts = json.loads((fixture / "facts.json").read_text(encoding="utf-8"))
    directory = tmp_path / "upgraded"
    directory.mkdir()
    for name in ("config.toml", "trading.sqlite3"):
        shutil.copyfile(backup / name, directory / name)
    config_path = directory / "config.toml"
    scenario = Scenario()
    scenario.terminal = _ObservationTerminal(scenario.clock)
    config_path.write_text(
        config_path.read_text(encoding="utf-8").replace("isolated-account", scenario.terminal.account_id),
        encoding="utf-8",
    )

    with _runtime(directory, scenario) as (_, client, _):
        positions = client.get("/api/holdings").json()["positions"]
        assert [(item["pool_id"], item["quantity"]) for item in positions] == [("pool-1", 100)]
        orders = client.get("/api/orders").json()
        (order,) = orders["orders"]
        assert order["status"] == "partially_filled" and order["filled_quantity"] == 100
        assert len(orders["fills"]) == facts["fill_count"]
        reserved = Decimal(order["reservation"]["principal_yuan"]) + Decimal(order["reservation"]["fee_yuan"])
        assert reserved == Decimal("8005.00")
        overview = client.get("/api/overview").json()
        assert overview["automation"] == {"buy": False, "sell": False}
        queued = next(item for item in overview["recent_tasks"] if item["request_id"] == "queued-partial")
        assert queued["status"] == "blocked"
        assert client.get(POOL).json()["legacy_mapping"] is not None
        assert not scenario.terminal.sent

    preserved = next(directory.glob("maintenance-*/before-migrate"))
    assert validate_backup(preserved).instance_id == old_manifest.instance_id
    rollback = tmp_path / "rollback"
    shutil.copytree(backup, rollback)
    assert validate_backup(rollback) == old_manifest == validate_backup(backup)
    assert (rollback / "trading.sqlite3").read_bytes() == (backup / "trading.sqlite3").read_bytes()
    assert (directory / "trading.sqlite3").read_bytes() != (rollback / "trading.sqlite3").read_bytes()


def test_cutover_observes_order_then_confirms_future_scopes_and_retains_possible_send(tmp_path: Path) -> None:
    fixture = _frozen_copy(tmp_path, "legacy-mapping", "source_order")
    backup = fixture / "backup"
    manifest = validate_backup(backup)
    directory = fixture / "data"
    scenario = Scenario()
    scenario.terminal = _ObservationTerminal(scenario.clock)
    config = directory / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8").replace("isolated-account", scenario.terminal.account_id), encoding="utf-8"
    )
    second = Security(Exchange.SZ, "000002", True)
    scenario.candidates.batch = replace(
        scenario.candidates.batch,
        source_id="morning_star",
        candidates=(Candidate(second, 0), Candidate(scenario.security, 1)),
    )
    scenario.terminal.raise_after_send = True

    with _runtime(directory, scenario) as (_, client, scheduler):
        assert client.get("/api/overview").json()["automation"] == {"buy": False, "sell": False}
        detail = client.get(POOL).json()
        assert detail["legacy_mapping"] is None
        (combination,) = detail["configuration"]["combinations"]
        assert (combination["combination_id"], combination["source"], combination["polling_interval_seconds"]) == (
            "legacy",
            "morning_star",
            17,
        )

        def poll(seconds: int, prior: str | None) -> dict:
            scenario.clock.current += timedelta(seconds=seconds)
            scenario.clock.seconds += seconds
            scheduler.dispatch()
            limit = monotonic() + 4
            while monotonic() < limit:
                view = client.get(f"{POOL}/combinations/legacy").json()
                operation_id = view["selected_operation_id"]
                if operation_id not in (None, prior):
                    task = client.get(f"/api/operations/{operation_id}").json()
                    if task["status"] not in ("queued", "running"):
                        response = client.get(f"{POOL}/combinations/legacy", params={"operation_id": operation_id})
                        assert response.status_code == 200, response.text
                        detail = response.json()
                        assert detail["selected_operation_id"] == operation_id
                        return detail
                sleep(0.02)
            raise AssertionError("预期格点未完成隔离选股。")

        observed = poll(1, None)
        assert observed["screening"]["ordered"] == ["000002", "000001"]
        assert not observed["automatic_buy_enabled"] and not scenario.terminal.sent

        for side, combination_id in (("buy", "legacy"), ("sell", None)):
            scope = {"pool_id": "pool-1", "combination_id": combination_id}
            preview = client.get(
                f"/api/automation/preview/{side}", params={key: value for key, value in scope.items() if value}
            ).json()
            confirmed = client.post(
                "/api/automation",
                json={
                    **scope,
                    "request_id": f"cutover-{side}",
                    "side": side,
                    "enabled": True,
                    "preview_token": preview["preview_token"],
                    "confirmed_pool_ids": ["pool-1"],
                },
            )
            assert confirmed.status_code == 200 and confirmed.json()["status"] == "passed", confirmed.text
        assert client.get("/api/overview").json()["automation"] == {"buy": True, "sell": True}
        assert not scenario.terminal.sent

        future = poll(17, observed["selected_operation_id"])
        assert future["screening"]["ordered"] == ["000002", "000001"]
        assert [request.security.code for request in scenario.terminal.sent] == ["000002"]
        queued = next(
            item for item in client.get("/api/overview").json()["recent_tasks"] if item["request_id"].startswith("old-")
        )
        assert queued["status"] == "blocked"
        (unknown,) = (item for item in client.get("/api/orders").json()["orders"] if item["status"] == "unknown")
        assert unknown["stock_code"] == "000002"
        assert unknown["status"] == "unknown"
        assert Decimal(unknown["reservation"]["principal_yuan"]) > 0

    sent = tuple(scenario.terminal.sent)
    with _runtime(directory, scenario) as (_, client, _):
        assert client.get("/api/overview").json()["automation"] == {"buy": False, "sell": False}
        retained = next(
            item for item in client.get("/api/orders").json()["orders"] if item["order_id"] == unknown["order_id"]
        )
        assert retained["status"] == "unknown"
        assert retained["reservation"] == unknown["reservation"]
        assert tuple(scenario.terminal.sent) == sent
    assert validate_backup(backup) == manifest
