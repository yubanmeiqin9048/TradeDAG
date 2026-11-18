"""
通过本机管理接口和隔离数据目录验证备份维护。
"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from app.data_directory import DataDirectory
from app.runtime import Runtime
from contracts.common import Deadline
from contracts.errors import StorageUnavailable
from contracts.management import AutomationChange
from factors.registry import FactorRegistry
from management.api import create_app
from pools.service import PoolService
from storage.config import DATABASE_FILE, DATABASE_VERSION
from storage.sqlite.backups import validate_backup
from storage.sqlite.repositories import SQLiteStorage
from tests.app.test_configuration import configuration_text
from tests.app.test_runtime import initialized_directory, isolated_assembly
from tests.core.test_buying import buying_scenario
from tests.fakes.scenario import FixedCandidates, Scenario
from tests.management.test_api import ORIGIN


def test_web_creates_and_lists_verified_backup_without_stopping_runtime(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    runtime = Runtime(tmp_path, assemble=isolated_assembly(Scenario()))
    runtime.start()
    try:
        with TestClient(
            create_app(runtime.core, maintenance=runtime), base_url=ORIGIN["origin"], client=("127.0.0.1", 1234)
        ) as client:
            assert client.get("/api/settings/backups").json() == []
            created = client.post("/api/settings/backups", headers=ORIGIN)
            assert created.status_code == 201
            backup = created.json()
            manifest = validate_backup(tmp_path / backup["backup_id"])
            assert manifest.database_version == backup["database_version"] == DATABASE_VERSION
            assert manifest.created_at.isoformat() == backup["created_at"]
            assert client.get("/api/settings/backups").json() == [backup]
            assert client.get("/api/overview").status_code == 200
    finally:
        assert runtime.close(Deadline(monotonic() + 3))


def test_confirmed_web_restore_waits_for_work_and_keeps_directory_lock(tmp_path: Path) -> None:
    initialized_directory(tmp_path)
    scenario = Scenario()
    entered, release = Event(), Event()

    class SlowSource(FixedCandidates):
        def acquire(self, snapshot, trading_date):
            entered.set()
            assert release.wait(10)
            return super().acquire(snapshot, trading_date)

    scenario.candidates = SlowSource(scenario.candidates.batch)
    pools = PoolService(scenario.candidates, FactorRegistry())
    runtime = Runtime(tmp_path, assemble=isolated_assembly(scenario, pools=pools), clock=scenario.clock)
    runtime.start()
    try:
        with (
            TestClient(
                create_app(runtime.core, maintenance=runtime), base_url=ORIGIN["origin"], client=("127.0.0.1", 1234)
            ) as client,
            ThreadPoolExecutor(max_workers=1) as executor,
        ):
            backup = client.post("/api/settings/backups", headers=ORIGIN).json()
            restore_path = "/api/settings/backups/restore"
            assert client.post(restore_path, headers=ORIGIN, json={"backup_id": backup["backup_id"]}).status_code == 422
            assert (
                client.put(
                    "/api/automation/settings",
                    headers=ORIGIN,
                    json={"sell_interval_seconds": 41, "order_tracking": False},
                ).status_code
                == 200
            )
            request = {"request_id": "in-flight", "action": "pull_and_screen", "target_id": "pool-1"}
            assert client.post("/api/operations", headers=ORIGIN, json=request).status_code == 202
            assert entered.wait(3)
            restored = executor.submit(
                client.post, restore_path, headers=ORIGIN, json={"backup_id": backup["backup_id"], "confirmed": True}
            )
            try:
                limit = monotonic() + 3
                while runtime.status().state != "restoring" and monotonic() < limit:
                    sleep(0.01)
                assert runtime.status().state == "restoring"
                assert client.post("/api/operations", headers=ORIGIN, json=request).status_code == 503
                assert not restored.done()
                assert not list(tmp_path.glob("maintenance-*"))
                with pytest.raises(StorageUnavailable):
                    DataDirectory(tmp_path).acquire()
            finally:
                release.set()
            assert restored.result(timeout=8).status_code == 200
            assert client.get("/api/overview").status_code == 503
            assert not scenario.terminal.sent
            with pytest.raises(StorageUnavailable):
                DataDirectory(tmp_path).acquire()
    finally:
        assert runtime.close(Deadline(scenario.clock.monotonic() + 3))
    assert (tmp_path / DATABASE_FILE).is_file()
    reopened = Runtime(tmp_path, assemble=isolated_assembly(scenario))
    reopened.start()
    try:
        assert reopened.core.automation_settings().sell_interval_seconds != 41
        recovery = reopened.core.get_recovery()
        assert not recovery.authorization.buy.enabled and not recovery.authorization.sell.enabled
        assert any(
            difference.original_task and difference.original_task.request.request_id == "in-flight"
            for difference in recovery.sources[-1].differences
        )
        assert not scenario.terminal.sent
    finally:
        assert reopened.close(Deadline(monotonic() + 3))


def test_changed_backup_is_rejected_without_reopening_trading(tmp_path: Path) -> None:
    _, storage = buying_scenario(tmp_path)
    storage.close()
    scenario = Scenario()
    directory = tmp_path / "data"
    config = directory / "config.toml"
    with config.open("a", encoding="utf-8") as file:
        file.write(configuration_text())
    runtime = Runtime(directory, assemble=isolated_assembly(scenario), clock=scenario.clock)
    runtime.start()
    try:
        preview = runtime.core.automation_preview("buy", "pool-1")
        result = runtime.core.automation_change(
            AutomationChange("buy-on", "buy", True, preview.preview_token, ("pool-1",), "pool-1")
        )
        assert result.status == "passed", preview.blockers
        assert runtime.core.get_recovery().authorization.buy.enabled
        with TestClient(
            create_app(runtime.core, maintenance=runtime), base_url=ORIGIN["origin"], client=("127.0.0.1", 1234)
        ) as client:
            backup = client.post("/api/settings/backups", headers=ORIGIN).json()
            copied_config = directory / backup["backup_id"] / "config.toml"
            with copied_config.open("a", encoding="utf-8") as file:
                file.write("\n# 已被改动\n")
            assert client.get("/api/settings/backups").json() == []
            restored = client.post(
                "/api/settings/backups/restore",
                headers=ORIGIN,
                json={"backup_id": backup["backup_id"], "confirmed": True},
            )
            assert restored.status_code == 503
            assert "恢复失败" in restored.json()["detail"]
            assert runtime.status().state == "restore_failed"
            assert client.get("/api/automation").status_code == 503
            with pytest.raises(StorageUnavailable):
                DataDirectory(directory).acquire()
    finally:
        assert runtime.close(Deadline(scenario.clock.monotonic() + 3))
    assert not (directory / "maintenance.json").exists()
    storage = SQLiteStorage.open(directory)
    try:
        authorization = storage.get_recovery().authorization
        assert not authorization.buy.enabled and not authorization.sell.enabled
        assert storage.get_ledger().cash == 10000
    finally:
        storage.close()
    assert not scenario.terminal.sent
