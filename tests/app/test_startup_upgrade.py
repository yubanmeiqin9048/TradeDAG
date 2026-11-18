"""
通过公开启动流程核验固定旧库副本的升级与原交易事实。
"""

import json
import os
import shutil
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from time import monotonic
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from app.config import LocalConfiguration
from app.data_directory import DataDirectory
from app.runtime import Runtime
from app.supervisor import Supervisor
from contracts.common import Clock, Deadline
from contracts.core import Core, TaskStatus
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.lifecycle import RuntimeStorage
from core.send_gate import SynchronizedSendGate
from factors.registry import FactorRegistry
from management.api import create_app
from pools.service import PoolService
from storage.config import DATABASE_VERSION
from storage.sqlite.backups import validate_backup, validate_records
from storage.sqlite.records import load_configuration, load_ledger, load_task
from storage.sqlite.recovery_records import load_recovery
from storage.sqlite.repositories import SQLiteStorage
from storage.sqlite.scheduler_records import load_scheduler
from tests.app.test_runtime import isolated_assembly
from tests.fakes.scenario import Scenario


def _frozen_copy(tmp_path: Path, group: str, case: str) -> Path:
    archive = Path(__file__).with_name("spec74_legacy_fixtures.zip")
    target = tmp_path / "old"
    prefix = f"{group}/{case}/"
    with ZipFile(archive) as frozen:
        for name in frozen.namelist():
            if name.startswith(prefix) and not name.endswith("/"):
                destination = target / name.removeprefix(prefix)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with frozen.open(name) as source, destination.open("xb") as file:
                    shutil.copyfileobj(source, file)
    return target


@pytest.mark.parametrize("layout", ["8", "9", "10", "11-53", "11-54", "12"])
def test_startup_installs_validated_upgrade_under_same_lock(tmp_path: Path, layout: str) -> None:
    fixture = _frozen_copy(tmp_path, "legacy-matrix", layout)
    directory = fixture / "data"
    original = (directory / "config.toml").read_bytes()
    original_manifest = validate_backup(fixture / "backup")
    raw = json.loads((fixture / "facts.json").read_text(encoding="utf-8"))["raw_records"]
    scenario = Scenario()

    def assemble(
        config: LocalConfiguration,
        storage: RuntimeStorage,
        clock: Clock,
        gate: SynchronizedSendGate,
        supervisor: Supervisor,
    ) -> Core:
        with pytest.raises(StorageUnavailable), DataDirectory(directory):
            pytest.fail("装配核心前数据目录锁仍应由启动流程持有。")
        (preserved,) = directory.glob("maintenance-*/before-migrate")
        manifest = validate_backup(preserved)
        assert manifest.database_version == int(layout.split("-")[0]) < DATABASE_VERSION
        assert manifest.instance_id == original_manifest.instance_id
        assert (preserved / "config.toml").read_bytes() == original
        validate_records(directory)
        assert not (directory / "maintenance.json").exists()
        authorization = storage.get_recovery().authorization
        assert not authorization.buy.enabled and not authorization.sell.enabled
        assert (authorization.buy.generation, authorization.sell.generation) == (3, 8)
        assert storage.get_ledger() == load_ledger(raw["ledger"][0][-1])
        [old_task] = raw["tasks"]
        task = json.loads(old_task[-1])
        if layout in ("8", "9"):
            task[0].append(None)
            task[2].extend([None, []])
            task.extend([None, None, None, False, None])
        assert storage.get_task("old-task") == load_task(json.dumps(task))
        if "scheduler" in raw:
            with storage.transaction() as transaction:
                assert transaction.get_scheduler() == load_scheduler(raw["scheduler"][0][-1])
        return isolated_assembly(scenario)(config, storage, clock, gate, supervisor)

    runtime = Runtime(directory, assemble=assemble, clock=scenario.clock)
    try:
        runtime.start()
        assert runtime.status().state == "running"
        assert not scenario.terminal.sent
    finally:
        assert runtime.close(Deadline(monotonic() + 2))
    repeated = Runtime(directory, assemble=isolated_assembly(scenario), clock=scenario.clock)
    try:
        repeated.start()
        assert len(tuple(directory.glob("maintenance-*/before-migrate"))) == 1
    finally:
        assert repeated.close(Deadline(monotonic() + 2))


@pytest.mark.parametrize("case", ["source_order", "opening_order", "thresholds"])
def test_startup_maps_only_equivalent_pool_configuration(tmp_path: Path, case: str) -> None:
    fixture = _frozen_copy(tmp_path, "legacy-mapping", case)
    directory = fixture / "data"
    original = json.loads((fixture / "facts.json").read_text(encoding="utf-8"))
    previous = load_configuration(original["raw_records"]["configurations"][0][1])
    assert previous.configuration is not None
    scenario = Scenario()
    runtime = Runtime(directory, assemble=isolated_assembly(scenario), clock=scenario.clock)
    try:
        runtime.start()
        current = runtime.core.get_pool(previous.pool_id).configuration
        config = current.configuration
        assert config is not None
        assert (current.pool_id, current.budget) == (previous.pool_id, previous.budget)
        assert config.buying == previous.configuration.buying
        assert config.selling == previous.configuration.selling
        assert config.source == original["expected_source_id"]
        assert config.sort == original["expected_sort"] and config.factors == previous.factors
        if case == "source_order":
            assert config.combinations is not None
            (combination,) = config.combinations
            projected = current.for_combination(combination.combination_id)
            assert projected is not None and projected.configuration is not None and projected.selection is not None
            assert projected.source_id == original["expected_source_id"]
            assert projected.configuration == previous.configuration
        else:
            assert config.combinations == ()
            assert (config.polling_start, config.polling_end, config.polling_interval_seconds) == tuple(
                original["expected_polling"]
            )
        assert not current.trading_enabled
        assert not scenario.terminal.sent
    finally:
        assert runtime.close(Deadline(monotonic() + 2))
    storage = SQLiteStorage.open(directory)
    try:
        task = storage.get_task(f"old-snapshot-{case}")
        assert task is not None and task.status == TaskStatus.BLOCKED
        assert task.snapshot == load_task(original["raw_records"]["tasks"][0][-1]).snapshot
    finally:
        storage.close()


def test_pending_mapping_exposes_legacy_values_and_requires_explicit_combination(tmp_path: Path) -> None:
    directory = _frozen_copy(tmp_path, "legacy-mapping", "thresholds") / "data"
    scenario = Scenario()
    pools = PoolService(scenario.candidates, FactorRegistry())
    runtime = Runtime(directory, assemble=isolated_assembly(scenario, pools=pools), clock=scenario.clock)
    try:
        runtime.start()
        with TestClient(
            create_app(runtime.core),
            base_url="http://127.0.0.1:8765",
            client=("127.0.0.1", 1234),
            headers={"origin": "http://127.0.0.1:8765"},
        ) as client:
            detail = client.get("/api/pools/pool-1").json()
            pending = detail["legacy_mapping"]
            assert "开盘" in pending["reason"]
            old = pending["configuration"]
            assert old["source"] == "gold_230"
            assert old["sort"] == "open_rise_asc"
            assert old["factors"] == [
                {"factor_id": "opening_change", "enabled": True, "parameters": {"threshold": "3"}}
            ]
            assert (old["polling_start"], old["polling_end"], old["polling_interval_seconds"]) == ("09:45", "14:30", 17)
            assert (
                client.post(
                    "/api/operations",
                    json={"request_id": "pending", "target_id": "pool-1", "action": "pull_and_screen"},
                ).status_code
                == 422
            )
            config = detail["configuration"]
            headers = {"If-Match": str(detail["version"])}
            assert (
                client.put("/api/pools/pool-1", json={**config, "combinations": None}, headers=headers).status_code
                == 422
            )
            config["combinations"] = [
                {
                    "combination_id": "reviewed",
                    "source": "gold_230",
                    "polling_enabled": True,
                    "polling_start": "09:45",
                    "polling_end": "14:30",
                    "polling_interval_seconds": 17,
                }
            ]
            assert client.put("/api/pools/pool-1", json=config, headers=headers).status_code == 422
            config["combinations"][0]["selection_plan"] = "configured"
            saved = client.put("/api/pools/pool-1", json=config, headers=headers)
            assert saved.status_code == 200, saved.json()
            assert saved.json()["legacy_mapping"] is None
        assert not runtime.core.get_recovery().authorization.buy.enabled
        assert not scenario.terminal.sent
    finally:
        assert runtime.close(Deadline(monotonic() + 2))


def test_mapped_pools_keep_independent_rules_and_polling(tmp_path: Path) -> None:
    directory = _frozen_copy(tmp_path, "legacy-mapping", "source_order") / "data"
    with closing(sqlite3.connect(directory / "trading.sqlite3")) as connection, connection:
        [payload] = connection.execute("SELECT payload FROM configurations").fetchone()
        second = json.loads(payload)
        second[0], second[2] = "second-old-snapshot", "pool-2"
        second[8]["polling_interval_seconds"] = 37
        second[8]["buying"]["slots"] = 5
        connection.execute("INSERT INTO configurations VALUES (?,?)", ("pool-2", json.dumps(second)))
    scenario = Scenario()
    runtime = Runtime(directory, assemble=isolated_assembly(scenario), clock=scenario.clock)
    try:
        runtime.start()
        first = runtime.core.get_pool("pool-1").configuration.for_combination("legacy")
        second = runtime.core.get_pool("pool-2").configuration.for_combination("legacy")
        assert first is not None and second is not None
        assert first.source_id == second.source_id == "morning_star"
        assert first.configuration is not None and second.configuration is not None
        assert first.configuration.buying is not None and second.configuration.buying is not None
        assert (first.configuration.buying.slots, second.configuration.buying.slots) == (3, 5)
        assert (first.configuration.polling_interval_seconds, second.configuration.polling_interval_seconds) == (17, 37)
        assert (first.pool_id, second.pool_id) == ("pool-1", "pool-2") and first.version != second.version
        assert not scenario.terminal.sent
    finally:
        assert runtime.close(Deadline(monotonic() + 2))


@pytest.mark.parametrize("case", ["accepted", "unknown", "partial"])
def test_upgrade_retains_task_evidence_and_unsettled_trade_facts(tmp_path: Path, case: str) -> None:
    fixture = _frozen_copy(tmp_path, "legacy-db12", case)
    directory = fixture / "data"
    original = json.loads((fixture / "facts.json").read_text(encoding="utf-8"))
    raw = original["raw_records"]
    old_tasks = tuple(load_task(row[-1]) for row in raw["tasks"])
    old_ledger = load_ledger(raw["ledger"][0][-1])
    old_recovery = load_recovery(raw["recovery"][0][-1])
    original_manifest = validate_backup(fixture / "backup")
    scenario = Scenario()
    if old_recovery.account_id:
        config_path = directory / "config.toml"
        settings = config_path.read_bytes()
        config_path.write_bytes(settings.replace(b"isolated-account", old_recovery.account_id.encode("utf-8")))

    def assemble(
        config: LocalConfiguration,
        storage: RuntimeStorage,
        clock: Clock,
        gate: SynchronizedSendGate,
        supervisor: Supervisor,
    ) -> Core:
        assert storage.tasks() == old_tasks
        assert storage.get_ledger() == old_ledger
        state = storage.get_recovery()
        assert replace(state, authorization=old_recovery.authorization) == old_recovery
        return isolated_assembly(scenario)(config, storage, clock, gate, supervisor)

    runtime = Runtime(directory, assemble=assemble, clock=scenario.clock)
    try:
        runtime.start()
        (preserved,) = directory.glob("maintenance-*/before-migrate")
        manifest = validate_backup(preserved)
        assert (manifest.instance_id, manifest.database_version) == (original_manifest.instance_id, 12)
        for previous in old_tasks:
            current = runtime.core.get_operation(previous.context.operation_id)
            assert current is not None
            assert (current.snapshot, current.batch, current.screening) == (
                previous.snapshot,
                previous.batch,
                previous.screening,
            )
            assert len(current.orders) == len(previous.orders)
            for order, old in zip(current.orders, previous.orders, strict=True):
                assert replace(order, status=old.status, message=old.message) == old
            if not previous.orders:
                assert current.status == TaskStatus.BLOCKED
        ledger = runtime.core.get_ledger()
        assert ledger.holdings == old_ledger.holdings
        assert ledger.reservations == old_ledger.reservations
        assert ledger.fills == old_ledger.fills
        assert [str(item.amount) for item in ledger.reservations] == original["reservation_amounts"]
        assert [item.quantity for item in ledger.holdings] == original["holding_quantities"]
        assert set(old_ledger.pauses) <= set(ledger.pauses)
        assert not scenario.terminal.sent
    finally:
        assert runtime.close(Deadline(monotonic() + 2))


@pytest.mark.parametrize("fault", ["no-config", "no-db", "instance", "account", "future", "backend"])
def test_startup_rejects_unverified_scene_without_changing_original(tmp_path: Path, fault: str) -> None:
    directory = _frozen_copy(tmp_path, "legacy-matrix", "12") / "data"
    config = directory / "config.toml"
    database = directory / "trading.sqlite3"
    if fault == "no-config":
        config.unlink()
    elif fault == "no-db":
        database.unlink()
    elif fault == "instance":
        contents = config.read_text(encoding="utf-8")
        config.write_text(contents.replace('instance_id = "', 'instance_id = "other-'), encoding="utf-8")
    elif fault == "account":
        with closing(sqlite3.connect(database)) as connection, connection:
            payload = json.loads(connection.execute("SELECT payload FROM recovery WHERE id=1").fetchone()[0])
            payload["account_id"] = "other-account"
            connection.execute("UPDATE recovery SET payload=? WHERE id=1", (json.dumps(payload),))
    elif fault == "future":
        contents = config.read_text(encoding="utf-8")
        config.write_text(contents.replace("database_version = 12", "database_version = 99"), encoding="utf-8")
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE database_identity SET database_version=99")
    else:
        contents = config.read_text(encoding="utf-8")
        config.write_text(contents.replace("local-trading-sqlite", "old-backend"), encoding="utf-8")
    before = {item.name: item.read_bytes() for item in directory.iterdir()}

    def assembly_was_reached(*args: object) -> Core:
        pytest.fail("现场不能核验时严禁装配核心。")

    runtime = Runtime(directory, assemble=assembly_was_reached)
    try:
        with pytest.raises(ContractViolation, match="启动失败"):
            runtime.start()
    finally:
        assert runtime.close(Deadline(monotonic() + 2))
    assert {item.name: item.read_bytes() for item in directory.iterdir()} == before


def test_interrupted_upgrade_keeps_verified_backup_and_blocks_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = _frozen_copy(tmp_path, "legacy-matrix", "12") / "data"
    settings_path = directory / "config.toml"
    original_config = settings_path.read_bytes()
    install = os.replace

    def interrupt_config(source: Path, target: Path) -> None:
        if target == settings_path:
            raise OSError("隔离文件替换中断")
        install(source, target)

    def assembly_was_reached(*args: object) -> Core:
        pytest.fail("升级未完成时严禁装配核心。")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt_config)
        runtime = Runtime(directory, assemble=assembly_was_reached)
        try:
            with pytest.raises(ContractViolation, match="升级未完成"):
                runtime.start()
        finally:
            assert runtime.close(Deadline(monotonic() + 2))
    (preserved,) = directory.glob("maintenance-*/before-migrate")
    assert validate_backup(preserved).database_version == 12
    assert (preserved / "config.toml").read_bytes() == original_config == settings_path.read_bytes()
    guard = directory / "maintenance.json"
    before = guard.read_bytes(), (directory / "trading.sqlite3").read_bytes()
    runtime = Runtime(directory, assemble=assembly_was_reached)
    try:
        with pytest.raises(ContractViolation, match="未完成"):
            runtime.start()
    finally:
        assert runtime.close(Deadline(monotonic() + 2))
    assert (guard.read_bytes(), (directory / "trading.sqlite3").read_bytes()) == before
