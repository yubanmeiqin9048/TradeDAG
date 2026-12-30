from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, Thread
from typing import cast

import pytest
from tradedag_sdk import (
    BEIJING,
    FRAMEWORK_VERSION,
    KNOWN_CAPABILITY_VERSIONS,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginManifest,
    Problem,
    Rejected,
    StopSignal,
    check_plugin,
)
from tradedag_sdk.advice import (
    ADVICE_API_VERSION,
    ADVICE_CAPABILITY_ID,
    AdviceCapability,
    AdviceReadMode,
    PositionAdviceObservation,
)
from tradedag_sdk.market import MARKET_API_VERSION, MARKET_CAPABILITY_ID
from tradedag_sdk.sources import SOURCES_API_VERSION, SOURCES_CAPABILITY_ID
from tradedag_sdk.terminal import TERMINAL_API_VERSION, TERMINAL_CAPABILITY_ID

from tradedag.advice import (
    AdviceCapabilityStatus,
    AdviceProgress,
    AdviceRouter,
    AdviceService,
    CachedAdviceSnapshot,
    EphemeralAdviceProgress,
    MemoryAdviceResponseStore,
)
from tradedag.platform.db.cluster import SOURCE_HISTORY_DATABASE_NAME, Settings, WorkbenchDatabase
from tradedag.plugin_host.manager import (
    ManagedAdviceReader,
    PluginManager,
    advice_capability_spec,
    default_capability_registry,
)
from tradedag.sources._sql import SourceHistoryCacheStore

REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_ADVICE_DIR = REPO_ROOT / "examples" / "advice_plugins" / "demo"
DAY = date(2026, 12, 10)
OPEN_TIME = datetime(2026, 12, 10, 9, 30, tzinfo=BEIJING)
CLOSE_TIME = datetime(2026, 12, 10, 15, 0, tzinfo=BEIJING)


class FakeClock:
    def __init__(self, initial: datetime = OPEN_TIME) -> None:
        self.at = initial
        self._mono = 0.0

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)
        self._mono += seconds


class FakeAdviceCapability(AdviceCapability):
    def __init__(
        self,
        handler: Callable[[date, datetime, datetime, AdviceReadMode, StopSignal | None], PositionAdviceObservation],
        *,
        pit: bool = True,
    ) -> None:
        self._handler = handler
        self._pit = pit
        self.modes: list[AdviceReadMode] = []

    @property
    def point_in_time(self) -> bool:
        return self._pit

    def read(
        self,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        mode: AdviceReadMode = "live",
        stop: StopSignal | None = None,
    ) -> PositionAdviceObservation:
        self.modes.append(mode)
        return self._handler(trading_date, as_of, deadline, mode, stop)


def test_sdk_constants_and_demo_advice_plugin_offline_check(tmp_path: Path) -> None:
    assert FRAMEWORK_VERSION == 3
    assert ADVICE_CAPABILITY_ID == "advice"
    assert ADVICE_API_VERSION == 1
    assert KNOWN_CAPABILITY_VERSIONS[TERMINAL_CAPABILITY_ID] == TERMINAL_API_VERSION == 2
    assert KNOWN_CAPABILITY_VERSIONS[SOURCES_CAPABILITY_ID] == SOURCES_API_VERSION == 3
    assert KNOWN_CAPABILITY_VERSIONS[MARKET_CAPABILITY_ID] == MARKET_API_VERSION == 6
    assert KNOWN_CAPABILITY_VERSIONS[ADVICE_CAPABILITY_ID] == ADVICE_API_VERSION == 1

    ok, summary = check_plugin(DEMO_ADVICE_DIR)
    assert ok is True
    assert "advice:v1" in summary
    assert "框架 v3" in summary

    valid_cfg = tmp_path / "valid.json"
    valid_cfg.write_text(json.dumps({"endpoint": "https://advice.example.invalid"}), encoding="utf-8")
    ok_cfg, summary_cfg = check_plugin(DEMO_ADVICE_DIR, config_path=valid_cfg)
    assert ok_cfg is True
    assert "配置校验通过" in summary_cfg

    bad_cfg = tmp_path / "bad.json"
    bad_cfg.write_text(json.dumps({"endpoint": "ftp://SECRET_CANARY_HOST"}), encoding="utf-8")
    ok_bad, msg_bad = check_plugin(DEMO_ADVICE_DIR, config_path=bad_cfg)
    assert ok_bad is False
    assert "SECRET_CANARY_HOST" not in msg_bad

    spec = default_capability_registry().get(ADVICE_CAPABILITY_ID)
    assert spec is not None
    assert spec.capability_id == "advice"
    assert spec.name == "仓位建议"
    assert spec.api_version == 1
    assert spec.selection == "single"
    assert spec.interface is AdviceCapability


def test_sdk_check_rejects_bad_advice_signature_and_version(tmp_path: Path) -> None:
    bad_sig_dir = tmp_path / "bad_sig"
    bad_sig_dir.mkdir()
    (bad_sig_dir / "pyproject.toml").write_text(
        """
[build-system]
requires = ["setuptools>=77"]
build-backend = "setuptools.build_meta"

[project]
name = "tradedag-bad-advice"
version = "1.0.0"
requires-python = ">=3.14"

[project.entry-points."tradedag.plugins"]
bad = "bad_advice:Plugin"

[tool.tradedag]
plugin_id = "bad"
name = "错误签名仓位插件"
framework_version = 3

[tool.tradedag.capabilities]
advice = 1

[tool.setuptools]
packages = ["bad_advice"]

[tool.setuptools.package-dir]
bad_advice = "."
""".strip(),
        encoding="utf-8",
    )
    (bad_sig_dir / "__init__.py").write_text(
        """
from tradedag_sdk import ConfigField, ConfigValue, Plugin as BasePlugin
from tradedag_sdk.advice import AdviceCapability

class BadAdvice(AdviceCapability):
    def read(self, trading_date):
        return None

class Plugin(BasePlugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return ()

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""".strip(),
        encoding="utf-8",
    )
    ok_sig, msg_sig = check_plugin(bad_sig_dir)
    assert ok_sig is False
    assert "方法签名" in msg_sig

    bad_ver_dir = tmp_path / "bad_ver"
    bad_ver_dir.mkdir()
    (bad_ver_dir / "pyproject.toml").write_text(
        (DEMO_ADVICE_DIR / "pyproject.toml").read_text(encoding="utf-8").replace("advice = 1", "advice = 2"),
        encoding="utf-8",
    )
    (bad_ver_dir / "__init__.py").write_text(
        (DEMO_ADVICE_DIR / "__init__.py").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    ok_ver, msg_ver = check_plugin(bad_ver_dir)
    assert ok_ver is False
    assert "接口主版本不兼容" in msg_ver


@pytest.mark.parametrize(
    "obs",
    [
        PositionAdviceObservation("complete", position_pct=None, available_at=OPEN_TIME),
        PositionAdviceObservation("complete", position_pct=Decimal("-0.01"), available_at=OPEN_TIME),
        PositionAdviceObservation("complete", position_pct=Decimal("1.01"), available_at=OPEN_TIME),
        PositionAdviceObservation("complete", position_pct=Decimal("NaN"), available_at=OPEN_TIME),
        PositionAdviceObservation("complete", position_pct=Decimal("Infinity"), available_at=OPEN_TIME),
        PositionAdviceObservation("complete", position_pct=cast(Decimal, 0.5), available_at=OPEN_TIME),
        PositionAdviceObservation("complete", position_pct=Decimal("0.5"), available_at=None),
        PositionAdviceObservation("complete", position_pct=Decimal("0.5"), available_at=datetime(2026, 12, 10, 9, 30)),
        PositionAdviceObservation(
            "complete",
            position_pct=Decimal("0.5"),
            available_at=datetime(2026, 12, 11, 0, 0, tzinfo=BEIJING),
        ),
        PositionAdviceObservation(
            "complete",
            position_pct=Decimal("0.5"),
            available_at=datetime(2026, 12, 10, 16, 30, tzinfo=UTC),
        ),
    ],
)
def test_managed_advice_reader_rejects_invalid_complete_boundaries(obs: PositionAdviceObservation) -> None:
    clock = FakeClock()
    cap = FakeAdviceCapability(lambda *_args: obs)
    reader = ManagedAdviceReader("demo_adv", cap, clock)
    result = reader.read(DAY, OPEN_TIME, CLOSE_TIME)
    assert result.status == "failed"
    assert result.position_pct is None
    assert result.problem is not None
    assert result.problem.code == "invalid"


def test_managed_advice_reader_allows_boundary_pcts_and_prior_day_available_at() -> None:
    clock = FakeClock()
    prev_evening = datetime(2026, 12, 9, 20, 30, tzinfo=BEIJING)
    valid_cases = [
        PositionAdviceObservation(
            "complete", position_pct=Decimal(0), received_at=OPEN_TIME, available_at=prev_evening
        ),
        PositionAdviceObservation(
            "complete", position_pct=Decimal("0.65"), received_at=OPEN_TIME, available_at=OPEN_TIME
        ),
        PositionAdviceObservation("complete", position_pct=Decimal(1), received_at=OPEN_TIME, available_at=CLOSE_TIME),
    ]
    for expected in valid_cases:
        reader = ManagedAdviceReader("demo_adv", FakeAdviceCapability(lambda *_a, e=expected: e), clock)
        assert reader.read(DAY, OPEN_TIME, CLOSE_TIME) == expected


@pytest.mark.parametrize("exc_factory", [lambda: RuntimeError("SECRET_TOKEN_XYZ"), lambda: SystemExit("CANARY_EXIT")])
def test_managed_advice_reader_sanitizes_untrusted_exceptions_and_bad_return_types(
    exc_factory: Callable[[], BaseException],
) -> None:
    clock = FakeClock()

    def raising_read(*_args: object) -> PositionAdviceObservation:
        raise exc_factory()

    reader = ManagedAdviceReader("demo_adv", FakeAdviceCapability(raising_read), clock)
    obs = reader.read(DAY, OPEN_TIME, CLOSE_TIME)
    assert obs.status == "failed"
    assert obs.problem is not None
    assert obs.problem.code == "read_failed"
    assert "SECRET_TOKEN_XYZ" not in obs.problem.message
    assert "CANARY_EXIT" not in obs.problem.message

    bad_return_reader = ManagedAdviceReader(
        "demo_adv",
        FakeAdviceCapability(lambda *_args: cast(PositionAdviceObservation, {"pct": 0.5})),
        clock,
    )
    bad_obs = bad_return_reader.read(DAY, OPEN_TIME, CLOSE_TIME)
    assert bad_obs.status == "failed"
    assert bad_obs.problem is not None and bad_obs.problem.code == "invalid"


def test_managed_advice_reader_stop_drain_revoke_and_in_flight() -> None:
    clock = FakeClock()
    entered = Event()
    release = Event()
    saw_stop = Event()
    drained = Event()

    def blocking_read(
        _day: date,
        _as_of: datetime,
        _deadline: datetime,
        _mode: AdviceReadMode,
        stop: StopSignal | None,
    ) -> PositionAdviceObservation:
        entered.set()
        assert release.wait(timeout=5.0)
        if stop is not None and stop.is_set():
            saw_stop.set()
        return PositionAdviceObservation(
            "complete",
            position_pct=Decimal("0.4"),
            received_at=OPEN_TIME,
            available_at=OPEN_TIME,
        )

    reader = ManagedAdviceReader("demo_adv", FakeAdviceCapability(blocking_read), clock)
    assert reader.has_in_flight is False

    result_box: list[PositionAdviceObservation] = []
    worker = Thread(
        target=lambda: result_box.append(reader.read(DAY, OPEN_TIME, CLOSE_TIME)),
        daemon=True,
    )
    worker.start()
    assert entered.wait(timeout=5.0)
    assert reader.has_in_flight is True

    drainer = Thread(target=lambda: (reader.drain(), drained.set()), daemon=True)
    drainer.start()
    assert not drained.wait(timeout=0.05)

    release.set()
    worker.join(timeout=5.0)
    drainer.join(timeout=5.0)
    assert drained.is_set()
    assert saw_stop.is_set()
    assert reader.has_in_flight is False
    assert len(result_box) == 1 and result_box[0].status == "complete"

    with pytest.raises(Rejected) as closed_err:
        reader.read(DAY, OPEN_TIME, CLOSE_TIME)
    assert closed_err.value.problem.code == "read_failed"

    revoked_reader = ManagedAdviceReader(
        "demo_adv",
        FakeAdviceCapability(lambda *_args: PositionAdviceObservation("pending")),
        clock,
    )
    revoked_reader.revoke()
    with pytest.raises(Rejected) as revoked_err:
        revoked_reader.read(DAY, OPEN_TIME, CLOSE_TIME)
    assert revoked_err.value.problem.code == "read_failed"


def test_source_history_cache_store_persists_advice_tables_upgrades_v1_and_clears(tmp_path: Path) -> None:
    v1_db = tmp_path / SOURCE_HISTORY_DATABASE_NAME
    conn = sqlite3.connect(v1_db)
    try:
        conn.execute("PRAGMA user_version=1")
        conn.execute(
            """
            CREATE TABLE source_snapshots (
                plugin_id TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                trading_date TEXT NOT NULL,
                snapshot_id TEXT NOT NULL,
                available_at TEXT NOT NULL,
                members TEXT NOT NULL,
                stored_at TEXT NOT NULL,
                PRIMARY KEY (plugin_id, strategy_id, trading_date)
            )
            """
        )
        conn.commit()
    finally:
        conn.close()

    available = datetime(2026, 12, 10, 9, 25, tzinfo=BEIJING)
    snap = CachedAdviceSnapshot(
        plugin_id="adv_a",
        trading_date=DAY,
        snapshot_id="adv-snap-1",
        available_at=available,
        position_pct=Decimal("0.625"),
    )
    progress = AdviceProgress(
        position_pct=None,
        received_at=OPEN_TIME,
        next_read_at=OPEN_TIME + timedelta(seconds=10),
        available_at=None,
        snapshot_id=None,
        problem=Problem("read_failed", "临时重试"),
        cutoff=CLOSE_TIME,
        plugin_id="adv_a",
    )

    store = SourceHistoryCacheStore(tmp_path, synchronous="OFF")
    try:
        assert store.get_advice_snapshot("adv_a", DAY) is None
        assert store.get_advice_progress("adv_a", DAY) is None
        store.put_advice_snapshot(snap)
        store.save_advice_progress("adv_a", DAY, progress)
        assert store.get_advice_snapshot("adv_a", DAY) == snap
        assert store.get_advice_progress("adv_a", DAY) == progress
    finally:
        store.close()

    reopened = SourceHistoryCacheStore(tmp_path, synchronous="OFF")
    try:
        assert reopened.get_advice_snapshot("adv_a", DAY) == snap
        assert reopened.get_advice_progress("adv_a", DAY) == progress
        reopened.clear()
        assert reopened.get_advice_snapshot("adv_a", DAY) is None
        assert reopened.get_advice_progress("adv_a", DAY) is None
    finally:
        reopened.close()


def test_advice_service_unselected_and_unavailable_plugin_behavior() -> None:
    clock = FakeClock()
    unselected = AdviceService(clock, None)
    assert unselected.status() == AdviceCapabilityStatus(
        selected=False,
        available=False,
        plugin_id=None,
        plugin_name=None,
        point_in_time=None,
        reason="未选用仓位建议插件",
        last_checked_at=None,
        last_ok=None,
    )
    for call in (
        lambda: unselected.read(DAY, CLOSE_TIME),
        lambda: unselected.read_ephemeral(DAY, CLOSE_TIME),
        lambda: unselected.read_at(DAY, OPEN_TIME, CLOSE_TIME),
    ):
        with pytest.raises(Rejected) as exc:
            call()
        assert exc.value.problem == Problem("missing_input", "未选用仓位建议插件")

    unavailable = AdviceService(clock, None, plugin_id="broken_adv", plugin_name="故障仓位", reason="启动失败")
    assert unavailable.status() == AdviceCapabilityStatus(
        selected=True,
        available=False,
        plugin_id="broken_adv",
        plugin_name="故障仓位",
        point_in_time=None,
        reason="启动失败",
        last_checked_at=None,
        last_ok=None,
    )
    with pytest.raises(Rejected) as unavail_exc:
        unavailable.read(DAY, CLOSE_TIME)
    assert unavail_exc.value.problem.code == "read_failed"
    assert "启动失败" in unavail_exc.value.problem.message


def test_advice_service_live_pending_failed_complete_and_archive(tmp_path: Path) -> None:
    clock = FakeClock(OPEN_TIME)
    store = SourceHistoryCacheStore(tmp_path, synchronous="OFF")
    t1 = OPEN_TIME + timedelta(seconds=10)
    t2 = OPEN_TIME + timedelta(seconds=20)
    outcomes = [
        PositionAdviceObservation("pending", received_at=OPEN_TIME, next_check_at=t1, cutoff=CLOSE_TIME),
        PositionAdviceObservation(
            "failed",
            received_at=t1,
            next_check_at=t2,
            cutoff=CLOSE_TIME,
            problem=Problem("read_failed", "上游临时超时"),
        ),
        PositionAdviceObservation(
            "complete",
            position_pct=Decimal("0.75"),
            received_at=t2,
            available_at=t2,
            cutoff=CLOSE_TIME,
        ),
    ]
    calls = 0

    def handler(*_args: object) -> PositionAdviceObservation:
        nonlocal calls
        calls += 1
        return outcomes.pop(0)

    service = AdviceService(
        clock,
        ManagedAdviceReader("adv_live", FakeAdviceCapability(handler), clock),
        plugin_id="adv_live",
        plugin_name="实时仓位",
        store=store,
    )
    try:
        r0 = service.read(DAY, CLOSE_TIME)
        assert r0.status == "pending" and r0.position_pct is None and r0.snapshot_id is None
        assert r0.next_check_at == t1 and r0.problem is None
        assert service.observation == (OPEN_TIME, True)
        assert service.read(DAY, CLOSE_TIME) == r0 and calls == 1

        clock.at = t1
        r1 = service.read(DAY, CLOSE_TIME)
        assert r1.status == "pending" and r1.position_pct is None and r1.snapshot_id is None
        assert r1.next_check_at == t2
        assert r1.problem == Problem("read_failed", "上游临时超时")
        assert service.observation == (t1, False)

        clock.at = t2
        r2 = service.read(DAY, CLOSE_TIME)
        assert r2.status == "complete"
        assert r2.position_pct == Decimal("0.75")
        assert r2.available_at == t2
        assert r2.snapshot_id is not None
        assert r2.problem is None
        assert service.observation == (t2, True)
        assert calls == 3

        cached = store.get_advice_snapshot("adv_live", DAY)
        assert cached is not None
        assert cached.snapshot_id == r2.snapshot_id
        assert cached.position_pct == Decimal("0.75")
        assert cached.available_at == t2

        clock.at = t2 + timedelta(seconds=30)
        reused = service.read(DAY, CLOSE_TIME)
        assert reused.status == "complete"
        assert reused.snapshot_id == r2.snapshot_id
        assert reused.position_pct == Decimal("0.75")
        assert calls == 3
    finally:
        service.close()
        store.close()


def test_advice_service_replay_archive_and_available_at_anti_lookahead(tmp_path: Path) -> None:
    release_at = datetime(2026, 12, 10, 14, 30, tzinfo=BEIJING)
    clock = FakeClock(datetime(2026, 12, 15, 16, 0, tzinfo=BEIJING))
    store = SourceHistoryCacheStore(tmp_path, synchronous="OFF")
    calls = 0

    def cold_replay_handler(
        _day: date, _as_of: datetime, _deadline: datetime, mode: AdviceReadMode, _stop: StopSignal | None
    ) -> PositionAdviceObservation:
        nonlocal calls
        calls += 1
        assert mode == "replay"
        return PositionAdviceObservation(
            "complete",
            position_pct=Decimal("0.8"),
            received_at=clock.now(),
            available_at=release_at,
        )

    service = AdviceService(
        clock,
        ManagedAdviceReader("adv_pit", FakeAdviceCapability(cold_replay_handler, pit=True), clock),
        plugin_id="adv_pit",
        store=store,
    )
    try:
        ephemeral = EphemeralAdviceProgress()
        deadline = clock.now() + timedelta(seconds=30)

        early = service.read_at(DAY, datetime(2026, 12, 10, 9, 30, tzinfo=BEIJING), deadline, ephemeral)
        assert early.status == "pending"
        assert early.position_pct is None
        assert early.snapshot_id is None
        assert early.next_check_at == release_at
        assert calls == 1

        still_early = service.read_at(DAY, datetime(2026, 12, 10, 14, 29, 59, tzinfo=BEIJING), deadline, ephemeral)
        assert still_early.status == "pending"
        assert still_early.position_pct is None
        assert still_early.next_check_at == release_at
        assert calls == 1

        at_release = service.read_at(DAY, release_at, deadline, ephemeral)
        assert at_release.status == "complete"
        assert at_release.position_pct == Decimal("0.8")
        assert at_release.available_at == release_at
        assert at_release.snapshot_id is not None
        assert calls == 1
    finally:
        service.close()

    second_service = AdviceService(
        clock,
        ManagedAdviceReader(
            "adv_pit",
            FakeAdviceCapability(lambda *_args: pytest.fail("已归档快照不得重复调用插件"), pit=True),
            clock,
        ),
        plugin_id="adv_pit",
        store=store,
    )
    try:
        fresh_ephemeral = EphemeralAdviceProgress()
        deadline = clock.now() + timedelta(seconds=30)
        before = second_service.read_at(DAY, datetime(2026, 12, 10, 10, 0, tzinfo=BEIJING), deadline, fresh_ephemeral)
        assert before.status == "pending"
        assert before.position_pct is None
        assert before.next_check_at == release_at

        after = second_service.read_at(DAY, datetime(2026, 12, 10, 14, 35, tzinfo=BEIJING), deadline, fresh_ephemeral)
        assert after.status == "complete"
        assert after.position_pct == Decimal("0.8")
        assert after.snapshot_id == at_release.snapshot_id

        clock.at = datetime(2026, 12, 10, 14, 0, tzinfo=BEIJING)
        live_early = second_service.read(DAY, CLOSE_TIME)
        assert live_early.status == "pending"
        assert live_early.next_check_at == release_at

        clock.at = datetime(2026, 12, 10, 14, 30, tzinfo=BEIJING)
        live_ready = second_service.read(DAY, CLOSE_TIME)
        assert live_ready.status == "complete"
        assert live_ready.position_pct == Decimal("0.8")
        assert live_ready.snapshot_id == at_release.snapshot_id

        trial_ready = second_service.read_ephemeral(DAY, CLOSE_TIME)
        assert trial_ready.status == "complete"
        assert trial_ready.snapshot_id == at_release.snapshot_id
    finally:
        second_service.close()
        store.close()


def test_advice_service_prior_day_available_at_visible_at_open_and_non_pit_gating() -> None:
    clock = FakeClock(datetime(2026, 12, 15, 10, 0, tzinfo=BEIJING))
    store = MemoryAdviceResponseStore()
    prev_evening = datetime(2026, 12, 9, 21, 0, tzinfo=BEIJING)

    pit_service = AdviceService(
        clock,
        FakeAdviceCapability(
            lambda *_args: PositionAdviceObservation(
                "complete",
                position_pct=Decimal("0.5"),
                received_at=prev_evening,
                available_at=prev_evening,
            ),
            pit=True,
        ),
        plugin_id="adv_prior",
        store=store,
    )
    try:
        at_open = pit_service.read_at(
            DAY, datetime(2026, 12, 10, 9, 15, tzinfo=BEIJING), clock.now() + timedelta(seconds=30)
        )
        assert at_open.status == "complete"
        assert at_open.position_pct == Decimal("0.5")
        assert at_open.available_at == prev_evening
    finally:
        pit_service.close()

    non_pit_service = AdviceService(
        clock,
        FakeAdviceCapability(
            lambda *_args: PositionAdviceObservation(
                "complete",
                position_pct=Decimal("0.3"),
                received_at=OPEN_TIME,
                available_at=OPEN_TIME,
            ),
            pit=False,
        ),
        plugin_id="adv_non_pit",
        store=store,
    )
    try:
        with pytest.raises(Rejected) as rejected:
            non_pit_service.read_at(DAY, OPEN_TIME, clock.now() + timedelta(seconds=30))
        assert rejected.value.problem.code == "unsupported"

        allowed = non_pit_service.read_at(DAY, OPEN_TIME, clock.now() + timedelta(seconds=30), allow_non_pit=True)
        assert allowed.status == "complete"
        assert allowed.position_pct == Decimal("0.3")
        assert store.get_advice_snapshot("adv_non_pit", DAY) is None
    finally:
        non_pit_service.close()


def test_advice_service_coalesces_concurrent_reads_and_repairs_corrupted_snapshot() -> None:
    clock = FakeClock(OPEN_TIME)
    store = MemoryAdviceResponseStore()
    store.put_advice_snapshot(
        CachedAdviceSnapshot(
            plugin_id="adv_repair",
            trading_date=DAY,
            snapshot_id="bad-snap",
            available_at=datetime(2026, 12, 11, 9, 30, tzinfo=BEIJING),
            position_pct=Decimal("0.9"),
        )
    )
    entered = Event()
    release = Event()
    calls = 0

    def slow_handler(*_args: object) -> PositionAdviceObservation:
        nonlocal calls
        calls += 1
        entered.set()
        assert release.wait(timeout=5.0)
        return PositionAdviceObservation(
            "complete",
            position_pct=Decimal("0.45"),
            received_at=OPEN_TIME,
            available_at=OPEN_TIME,
        )

    service = AdviceService(
        clock,
        FakeAdviceCapability(slow_handler, pit=True),
        plugin_id="adv_repair",
        store=store,
    )
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(service.read, DAY, CLOSE_TIME)
            assert entered.wait(timeout=5.0)
            second = pool.submit(service.read, DAY, CLOSE_TIME)
            release.set()
            r1 = first.result(timeout=5.0)
            r2 = second.result(timeout=5.0)
        assert calls == 1
        assert r1.status == "complete" and r2.status == "complete"
        assert r1.position_pct == Decimal("0.45")
        assert r1.snapshot_id == r2.snapshot_id
        repaired = store.get_advice_snapshot("adv_repair", DAY)
        assert repaired is not None and repaired.position_pct == Decimal("0.45")
    finally:
        service.close()


def test_advice_router_pin_swap_observation_revoke_and_close() -> None:
    clock = FakeClock(OPEN_TIME)
    store = MemoryAdviceResponseStore()
    released: list[str] = []

    def make_acquire(label: str) -> Callable[[], Callable[[], None]]:
        def acquire() -> Callable[[], None]:
            return lambda: released.append(label)

        return acquire

    svc_a = AdviceService(
        clock,
        ManagedAdviceReader(
            "adv_a",
            FakeAdviceCapability(
                lambda *_args: PositionAdviceObservation(
                    "complete",
                    position_pct=Decimal("0.2"),
                    received_at=OPEN_TIME,
                    available_at=OPEN_TIME,
                )
            ),
            clock,
        ),
        plugin_id="adv_a",
        store=store,
    )
    svc_b = AdviceService(
        clock,
        ManagedAdviceReader(
            "adv_b",
            FakeAdviceCapability(
                lambda *_args: PositionAdviceObservation(
                    "complete",
                    position_pct=Decimal("0.9"),
                    received_at=OPEN_TIME,
                    available_at=OPEN_TIME,
                )
            ),
            clock,
        ),
        plugin_id="adv_b",
        store=store,
    )
    router = AdviceRouter(svc_a, acquire=make_acquire("gen_a"))
    try:
        assert router.plugin_id == "adv_a"
        assert router.observation is None

        with router.pin() as pinned_a:
            res_a = pinned_a.read(DAY, CLOSE_TIME)
            assert res_a.position_pct == Decimal("0.2")
            assert router.observation == (OPEN_TIME, True)

            router.swap(svc_b, acquire=make_acquire("gen_b"))
            assert released == []
            assert router.plugin_id == "adv_b"
            assert router.observation is None

            res_b = router.read(DAY, CLOSE_TIME)
            assert res_b.position_pct == Decimal("0.9")
            assert router.observation == (OPEN_TIME, True)
            assert pinned_a.read(DAY, CLOSE_TIME).position_pct == Decimal("0.2")

        assert released == ["gen_a"]

        with router.pin() as pinned_b:
            svc_c = AdviceService(clock, None)
            router.swap(svc_c, revoke_previous=True)
            with pytest.raises(Rejected) as revoked_exc:
                pinned_b.read(DAY, CLOSE_TIME)
            assert revoked_exc.value.problem.code == "read_failed"

        assert released == ["gen_a", "gen_b"]
        with pytest.raises(Rejected) as missing_exc:
            router.read(DAY, CLOSE_TIME)
        assert missing_exc.value.problem == Problem("missing_input", "未选用仓位建议插件")
    finally:
        router.revoke()
        router.close()
        svc_a.close()
        svc_b.close()


def test_plugin_manager_registers_and_attaches_advice_capability(tmp_path: Path) -> None:
    clock = FakeClock(OPEN_TIME)
    db = WorkbenchDatabase.initialize(tmp_path)
    settings = Settings(db)

    class MemoryAdviceCap(AdviceCapability):
        def read(
            self,
            trading_date: date,
            as_of: datetime,
            deadline: datetime,
            *,
            mode: AdviceReadMode = "live",
            stop: StopSignal | None = None,
        ) -> PositionAdviceObservation:
            del trading_date, as_of, deadline, mode, stop
            return PositionAdviceObservation(
                "complete",
                position_pct=Decimal("0.6"),
                received_at=OPEN_TIME,
                available_at=OPEN_TIME,
            )

    class MemoryAdvicePlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cap: MemoryAdviceCap | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            self._cap = MemoryAdviceCap()

        def capability(self, capability_id: str) -> object | None:
            if capability_id == ADVICE_CAPABILITY_ID:
                return self._cap
            return None

        def close(self) -> None:
            self._cap = None

    descriptor = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="mem_advice",
            name="内存仓位插件",
            version="1.0.0",
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities={ADVICE_CAPABILITY_ID: ADVICE_API_VERSION},
        ),
        plugin_class=MemoryAdvicePlugin,
    )
    assert advice_capability_spec().selection == "single"

    manager = PluginManager(settings, clock, plugins=(descriptor,))
    try:
        assert manager.single_capability(ADVICE_CAPABILITY_ID) is None
        manager.set_capability_selection(ADVICE_CAPABILITY_ID, "mem_advice")
        attached = manager.single_capability(ADVICE_CAPABILITY_ID)
        assert isinstance(attached, ManagedAdviceReader)
        obs = attached.read(DAY, OPEN_TIME, CLOSE_TIME)
        assert obs.status == "complete"
        assert obs.position_pct == Decimal("0.6")
        assert obs.available_at == OPEN_TIME
    finally:
        manager.close()
