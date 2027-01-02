from __future__ import annotations

import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

from fastapi.testclient import TestClient
from tradedag_sdk import (
    FRAMEWORK_VERSION,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginDescriptor,
    PluginManifest,
    Problem,
    Rejected,
)
from tradedag_sdk.sources import (
    SOURCES_API_VERSION,
    ObservedMember,
    SourceObservation,
    SourceReadMode,
    SourcesCapability,
    SourceStrategy,
    StopSignal,
)

from tradedag.formula.builtins import BUILTIN_FORMULAS, LIMIT_STATUS
from tradedag.http.openapi import openapi_contract
from tradedag.platform.data_dir import DataDirectory
from tradedag.platform.db import Settings, WorkbenchDatabase
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.sources.models import Sources


def test_official_assembly_has_every_route(tmp_path: Path) -> None:
    with open_workbench(tmp_path, port=9001, plugins=(), synchronous="OFF") as app:
        assert app.openapi() == openapi_contract()


def test_official_assembly_has_builtin_formulas_but_no_account_evidence(tmp_path: Path) -> None:
    with (
        open_workbench(tmp_path, port=9001, plugins=(), synchronous="OFF") as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        assert http.get("/openapi.json").json() == openapi_contract()
        assert http.get("/api/workbench/formulas").json()["total"] == len(BUILTIN_FORMULAS)
        result = http.get("/api/workbench/account")
        assert result.status_code == 200
        assert result.json() is None
        unassigned = http.get("/api/workbench/account/unassigned")
        assert unassigned.status_code == 200
        assert unassigned.json() is None
        fee_rule = http.get("/api/workbench/account/fee-rule")
        assert fee_rule.status_code == 200
        assert fee_rule.json() is None


def test_upgrade_installs_missing_limit_status_once_and_preserves_user_edit(tmp_path: Path) -> None:
    previous = tuple(item for item in BUILTIN_FORMULAS if item != LIMIT_STATUS)
    with patch("tradedag.formula._sql.BUILTIN_FORMULAS", previous):
        WorkbenchDatabase.initialize(tmp_path, components=ALL_SCHEMA_COMPONENTS)
    edited = replace(LIMIT_STATUS, name="自定义涨停判断", archived=True)
    custom = replace(LIMIT_STATUS, formula_id="custom_limit_status", name="自定义涨停副本", builtin=False)
    with open_workbench(tmp_path, port=9001, plugins=(), synchronous="OFF") as app:
        installed = app.state.formulas.get_formula(LIMIT_STATUS.formula_id)
        assert installed == LIMIT_STATUS and installed.builtin is True
        try:
            app.state.formulas.save_formula(edited)
        except Rejected as exc:
            assert exc.problem.code == "blocked"
        else:
            raise AssertionError("内置公式模板应禁止编辑")
        try:
            app.state.formulas.archive(LIMIT_STATUS.formula_id)
        except Rejected as exc:
            assert exc.problem.code == "blocked"
        else:
            raise AssertionError("内置公式模板应禁止归档")
        app.state.formulas.save_formula(custom)
    with open_workbench(tmp_path, port=9001, plugins=(), synchronous="OFF") as app:
        assert app.state.formulas.get_formula(LIMIT_STATUS.formula_id) == LIMIT_STATUS
        assert app.state.formulas.get_formula(custom.formula_id).name == "自定义涨停副本"


def test_backup_restores_settings_and_unit_to_separate_store(tmp_path: Path) -> None:
    class _SecretPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (ConfigField("token", "凭据", "secret", "测试令牌"),)

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return {"token": str(config.get("token", ""))}

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return None

        def close(self) -> None:
            return None

    secret_descriptor = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="demo_secret",
            name="备份测试插件",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={"sources": SOURCES_API_VERSION},
        ),
        plugin_class=_SecretPlugin,
    )

    live, restored = tmp_path / "live", tmp_path / "restored"
    base = "http://127.0.0.1:9001"

    def client(app):
        return TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3222),
            headers={"Origin": base},
        )

    with open_workbench(live, port=9001, plugins=(secret_descriptor,), synchronous="OFF") as app, client(app) as http:
        reply = http.put("plugins/demo_secret/config", json={"values": {"token": "offline-only"}})
        assert reply.status_code == 200
        unit = http.post("units", json={"environment": "live", "name": "第一单元", "max_holdings": 2}).json()
        backup = http.post("backups").json()["backup_id"]
        assert http.post(f"backups/{backup}/verify").is_success
        assert http.post(f"backups/{backup}/restore", json={"directory": str(restored)}).is_success
        assert http.post(f"backups/{backup}/restore", json={"directory": str(live)}).status_code == 409
    with (
        open_workbench(restored, port=9001, plugins=(secret_descriptor,), synchronous="OFF") as app,
        client(app) as http,
    ):
        assert http.get("units").json()["items"] == [unit]
        assert http.get("plugins/demo_secret/config").json()["secrets"] == {"token": True}


def test_backup_restore_locked_directory_returns_busy_and_can_retry(tmp_path: Path) -> None:
    live, target = tmp_path / "live", tmp_path / "restored"
    base = "http://127.0.0.1:9001"
    with (
        open_workbench(live, port=9001, plugins=(), synchronous="OFF") as app,
        TestClient(
            app,
            base_url=base + "/api/workbench/",
            client=("127.0.0.1", 3222),
            headers={"Origin": base},
            raise_server_exceptions=False,
        ) as http,
    ):
        backup = http.post("backups").json()["backup_id"]
        with DataDirectory(target):
            response = http.post(f"backups/{backup}/restore", json={"directory": str(target)})
            assert response.status_code == 409
            assert response.json()["code"] == "busy"
            assert response.json()["message"] == "隔离目录不能取得本机独占锁"
            assert str(target) not in response.text and not any(target.iterdir())
        assert http.post(f"backups/{backup}/restore", json={"directory": str(target)}).is_success


def test_shutdown_signals_cooperative_stop_for_inflight_source_read_before_plugin_close(tmp_path: Path) -> None:
    beijing = timezone(timedelta(hours=8))

    class FixedClock:
        def __init__(self) -> None:
            self._now = datetime(2026, 4, 2, 10, 0, tzinfo=beijing)

        def now(self) -> datetime:
            return self._now

        def monotonic(self) -> float:
            return time.monotonic()

    read_entered = Event()
    observed_stop = False
    events: list[str] = []

    class CoopSources(SourcesCapability):
        def strategies(self) -> tuple[SourceStrategy, ...]:
            return (SourceStrategy("s1", "协作停止测试策略"),)

        def read(
            self,
            strategy_id: str,
            trading_date: date,
            as_of: datetime,
            deadline: datetime,
            *,
            observed: tuple[ObservedMember, ...] = (),
            mode: SourceReadMode = "live",
            stop: StopSignal | None = None,
        ) -> SourceObservation:
            del as_of, mode
            nonlocal observed_stop
            read_entered.set()
            wait_until = time.monotonic() + 2.0
            while time.monotonic() < wait_until:
                if stop is not None and stop.is_set():
                    observed_stop = True
                    break
                time.sleep(0.01)
            events.append("read_exited")
            return SourceObservation("failed", problem=Problem("read_failed", "已协作停止"))

    class CoopSourcePlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            self._cap = CoopSources()

        def capability(self, capability_id: str) -> object | None:
            return self._cap if capability_id == "sources" else None

        def close(self) -> None:
            events.append("plugin_closed")

    coop_descriptor = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="coop_src",
            name="协作停止来源插件",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={"sources": SOURCES_API_VERSION},
        ),
        plugin_class=CoopSourcePlugin,
    )

    data_dir = tmp_path / "data"
    db = WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS)
    Settings(db).set_multiple_selection("sources", ["coop_src"])
    clock = FixedClock()

    caller_done = Event()

    def call_candidates(sources_svc: Sources) -> None:
        try:
            sources_svc.candidates(
                "coop_src",
                "s1",
                clock.now().date(),
                clock.now() + timedelta(minutes=5),
            )
        except Rejected:
            pass
        finally:
            caller_done.set()

    with open_workbench(
        data_dir,
        port=9001,
        clock=clock,
        plugins=(coop_descriptor,),
        synchronous="OFF",
    ) as app:
        worker = Thread(target=call_candidates, args=(app.state.sources,), daemon=True)
        worker.start()
        assert read_entered.wait(timeout=2.0)

    assert caller_done.wait(timeout=2.0)
    assert observed_stop is True
    assert events == ["read_exited", "plugin_closed"]
