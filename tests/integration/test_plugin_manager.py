from __future__ import annotations

import json
import weakref
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, RLock, Thread
from typing import Any
from uuid import uuid4

import pytest
from tradedag_sdk import (
    BEIJING,
    FRAMEWORK_VERSION,
    PLUGIN_MANIFEST_NAME,
    BookLevel,
    Clock,
    ConfigField,
    ConfigValue,
    History,
    InputSpec,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginManifest,
    Problem,
    Quote,
    Rejected,
    Security,
    SecurityFacts,
    Stamp,
    SystemClock,
)
from tradedag_sdk.market import MARKET_API_VERSION, MARKET_CAPABILITY_ID, MarketCapability, StopSignal
from tradedag_sdk.sources import (
    SOURCES_API_VERSION,
    SOURCES_CAPABILITY_ID,
    ObservedMember,
    SourceObservation,
    SourceReadMode,
    SourcesCapability,
    SourceStrategy,
)
from tradedag_sdk.terminal import TERMINAL_API_VERSION, TERMINAL_CAPABILITY_ID

from tests.support.terminal_fake import OfflineTerminal
from tradedag.market import MarketService
from tradedag.platform.db import CONFIG_NAME, Settings, WorkbenchDatabase
from tradedag.plugin_host import (
    CapabilityRegistry,
    CapabilitySpec,
    IsolatedPackageBackend,
    ManagedCapability,
    ManagedMarketReader,
    PluginManager,
    default_capability_registry,
)
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS

START = datetime(2026, 11, 20, 9, 27, tzinfo=BEIJING)
END = START + timedelta(minutes=3)
STOCK = Security("SZ", "000001")


class _MarketClock:
    def __init__(self) -> None:
        self.at = START

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return (self.at - START).total_seconds()


def _desc(
    plugin_cls: type[Plugin],
    *,
    plugin_id: str,
    name: str,
    version: str = "1.0.0",
    capabilities: dict[str, int],
    framework_version: int = FRAMEWORK_VERSION,
    dependencies: tuple[str, ...] = (),
    requires_python: str = ">=3.14",
) -> PluginDescriptor:
    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id=plugin_id,
            name=name,
            version=version,
            framework_version=framework_version,
            requires_python=requires_python,
            capabilities=capabilities,
            dependencies=dependencies,
        ),
        plugin_class=plugin_cls,
    )


def _install_pkg(
    backend: IsolatedPackageBackend,
    root: Path,
    directory_name: str,
    init_source: str,
    *,
    plugin_id: str | None = None,
    name: str = "示例插件",
    version: str = "1.0.0",
    framework_version: int = FRAMEWORK_VERSION,
    requires_python: str = ">=3.14",
    capabilities: str = "alpha = 1",
    dependencies: str = "",
    repository_url: str | None = None,
) -> Path:
    plugin_dir = root / directory_name
    pid = directory_name if plugin_id is None else plugin_id
    pkg_mod = f"pkg_{directory_name.replace('-', '_')}"
    pkg_dir = plugin_dir / pkg_mod
    pkg_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "[project]",
        f'name = "tradedag-{directory_name}"',
        f'version = "{version}"',
        f'requires-python = "{requires_python}"',
    ]
    if dependencies:
        lines.append(f"dependencies = {dependencies}")
    if repository_url:
        lines.extend(["", "[project.urls]", f'Repository = "{repository_url}"'])
    lines.extend(
        [
            "",
            '[project.entry-points."tradedag.plugins"]',
            f'{pid} = "{pkg_mod}:Plugin"',
            "",
            "[tool.tradedag]",
            f'plugin_id = "{pid}"',
            f'name = "{name}"',
            f"framework_version = {framework_version}",
            "",
            "[tool.tradedag.capabilities]",
            capabilities,
        ]
    )
    (plugin_dir / PLUGIN_MANIFEST_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    (pkg_dir / "__init__.py").write_text(init_source, encoding="utf-8")
    backend.install(plugin_dir, editable=False)
    return plugin_dir


class FakeSingleCap(ABC):
    @abstractmethod
    def ping(self) -> str: ...


class FakeMultiCap(ABC):
    @abstractmethod
    def tag(self) -> str: ...


class _MemorySettings:
    def __init__(
        self,
        *,
        configs: dict[str, dict[str, ConfigValue]] | None = None,
        singles: dict[str, str | None] | None = None,
        multiples: dict[str, tuple[str, ...]] | None = None,
    ) -> None:
        self._lock = RLock()
        self._configs: dict[str, dict[str, ConfigValue]] = {k: dict(v) for k, v in (configs or {}).items()}
        self._singles: dict[str, str | None] = dict(singles or {})
        self._multiples: dict[str, tuple[str, ...]] = dict(multiples or {})

    def plugin_config(self, plugin_id: str) -> Any:
        with self._lock:
            return dict(self._configs.get(plugin_id, {}))

    def save_plugin_config(self, plugin_id: str, values: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        with self._lock:
            self._configs[plugin_id] = dict(values)
            return dict(values)

    def update_plugin_config(
        self,
        plugin_id: str,
        updater: Any,
    ) -> dict[str, ConfigValue]:
        with self._lock:
            current = dict(self._configs.get(plugin_id, {}))
            updated = dict(updater(current))
            self._configs[plugin_id] = updated
            return dict(updated)

    def remove_plugin_config_key(self, plugin_id: str, key: str) -> bool:
        with self._lock:
            current = self._configs.get(plugin_id)
            if not isinstance(current, dict) or key not in current:
                return False
            current.pop(key, None)
            return True

    def delete_plugin_config(self, plugin_id: str) -> bool:
        with self._lock:
            return self._configs.pop(plugin_id, None) is not None

    def single_selection(self, capability_id: str) -> str | None:
        return self._singles.get(capability_id)

    def multiple_selection(self, capability_id: str) -> tuple[str, ...]:
        with self._lock:
            return self._multiples.get(capability_id, ())

    def set_single_selection(self, capability_id: str, plugin_id: str | None) -> str | None:
        self._singles[capability_id] = plugin_id
        return plugin_id

    def update_multiple_selection(
        self, capability_id: str, updater: Callable[[tuple[str, ...]], Sequence[str]]
    ) -> tuple[str, ...]:
        with self._lock:
            deduped = tuple(dict.fromkeys(updater(self.multiple_selection(capability_id))))
            self._multiples[capability_id] = deduped
            return deduped


def _registry(events: list[str] | None = None) -> CapabilityRegistry:
    log = events if events is not None else []

    def wrap_single(plugin_id: str, cap: FakeSingleCap, _clock: Clock) -> ManagedCapability[FakeSingleCap]:
        return ManagedCapability(value=cap, drain=lambda: log.append(f"drain:alpha:{plugin_id}"))

    def wrap_multi(plugin_id: str, cap: FakeMultiCap, _clock: Clock) -> ManagedCapability[FakeMultiCap]:
        return ManagedCapability(value=cap, drain=lambda: log.append(f"drain:beta:{plugin_id}"))

    return CapabilityRegistry(
        (
            CapabilitySpec("alpha", "单选能力", 1, "single", FakeSingleCap, wrap_single),
            CapabilitySpec("beta", "多选能力", 2, "multiple", FakeMultiCap, wrap_multi),
        )
    )


def test_discovery_isolates_broken_plugins_and_exposes_discovered_before_start(tmp_path: Path) -> None:
    plugins_dir = tmp_path / "plugins_src"
    backend = IsolatedPackageBackend(tmp_path / "site")
    _install_pkg(
        backend,
        plugins_dir,
        "broken_import",
        'raise RuntimeError("SECRET_IMPORT_DETAIL")\n',
    )
    old_fw_marker = tmp_path / "old_fw_imported.txt"
    _install_pkg(
        backend,
        plugins_dir,
        "old_fw",
        f'from pathlib import Path\nPath({str(old_fw_marker)!r}).write_text("yes", encoding="utf-8")\n',
        name="旧框架插件",
        version="0.9.0",
        framework_version=99,
    )
    _install_pkg(
        backend,
        plugins_dir,
        "good",
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin
class Plugin(Plugin):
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
""",
        name="正常插件",
        version="1.2.3",
        dependencies='["foo>=1.0"]',
    )

    manager = PluginManager(
        _MemorySettings(),
        SystemClock(),
        capabilities=_registry(),
        state_root=tmp_path / "state",
        package_backend=backend,
        auto_start=False,
    )
    by_id = {rec.plugin_id: rec for rec in manager.records()}
    assert by_id["broken_import"].state == "load_failed"
    assert by_id["broken_import"].reason is not None
    assert "SECRET_IMPORT_DETAIL" not in by_id["broken_import"].reason
    assert by_id["old_fw"].state == "incompatible"
    assert by_id["old_fw"].capabilities["alpha"].state == "incompatible"
    assert not old_fw_marker.exists()
    assert by_id["good"].state == "discovered"
    assert by_id["good"].dependencies == ("foo>=1.0",)
    assert by_id["good"].requires_python == ">=3.14"

    manager.start()
    good = manager.record("good")
    assert good is not None and good.state == "unselected"
    manager.close()


def test_capability_version_mismatch_and_unknown_capability_only_affect_that_capability() -> None:
    class SingleImpl(FakeSingleCap):
        def ping(self) -> str:
            return "pong"

    class PartialPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return SingleImpl() if capability_id == "alpha" else None

        def close(self) -> None:
            return None

    settings = _MemorySettings(singles={"alpha": "partial"}, multiples={"beta": ("partial",)})
    descriptor = _desc(
        PartialPlugin,
        plugin_id="partial",
        name="部分兼容插件",
        capabilities={"alpha": 1, "beta": 99, "mystery": 1},
    )
    manager = PluginManager(settings, SystemClock(), capabilities=_registry(), plugins=(descriptor,))
    try:
        record = manager.record("partial")
        assert record is not None
        assert record.state == "available"
        assert record.capabilities["alpha"].state == "available"
        assert record.capabilities["beta"].state == "incompatible"
        assert record.capabilities["mystery"].state == "incompatible"
        cap = manager.single_capability("alpha")
        assert cap is not None and cap.ping() == "pong"
        assert manager.multiple_capabilities("beta") == {}
    finally:
        manager.close()


def test_declared_but_unprovided_capability_marks_only_that_capability_incompatible() -> None:
    events: list[str] = []

    class SingleImpl(FakeSingleCap):
        def ping(self) -> str:
            return "ok"

    class MissingBetaPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            events.append("start:half")

        def capability(self, capability_id: str) -> object | None:
            return SingleImpl() if capability_id == "alpha" else None

        def close(self) -> None:
            events.append("close:half")

    class MissingOnlyPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            events.append("start:empty_cap")

        def capability(self, capability_id: str) -> object | None:
            return None

        def close(self) -> None:
            events.append("close:empty_cap")

    settings = _MemorySettings(singles={"alpha": "half"}, multiples={"beta": ("half", "empty_cap")})
    manager = PluginManager(
        settings,
        SystemClock(),
        capabilities=_registry(events),
        plugins=(
            _desc(MissingBetaPlugin, plugin_id="half", name="缺能力对象", capabilities={"alpha": 1, "beta": 2}),
            _desc(MissingOnlyPlugin, plugin_id="empty_cap", name="全缺能力对象", capabilities={"beta": 2}),
        ),
    )
    try:
        half = manager.record("half")
        assert half is not None
        assert half.state == "available"
        assert half.capabilities["alpha"].state == "available"
        assert half.capabilities["beta"].state == "incompatible"

        empty = manager.record("empty_cap")
        assert empty is not None
        assert empty.state == "incompatible"
        assert empty.capabilities["beta"].state == "incompatible"
        assert "close:empty_cap" in events
    finally:
        manager.close()
    assert events.count("close:empty_cap") == 1
    assert events.count("close:half") == 1


def test_multi_capability_plugin_constructed_once_attached_per_capability_and_shutdown_order() -> None:
    events: list[str] = []

    class SingleImpl(FakeSingleCap):
        def ping(self) -> str:
            return "multi-ping"

    class MultiImpl(FakeMultiCap):
        def tag(self) -> str:
            return "multi-tag"

    class ComboPlugin(Plugin):
        init_count = 0

        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            type(self).init_count += 1
            events.append("init:combo")

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (ConfigField("token", "密钥", "secret", "令牌"),)

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            events.append("start:combo")

        def capability(self, capability_id: str) -> object | None:
            events.append(f"capability:{capability_id}")
            if capability_id == "alpha":
                return SingleImpl()
            if capability_id == "beta":
                return MultiImpl()
            return None

        def close(self) -> None:
            events.append("close:combo")

    settings = _MemorySettings(
        configs={"combo": {"token": "abc"}},
        singles={"alpha": "combo"},
        multiples={"beta": ("combo",)},
    )
    combo_desc = _desc(
        ComboPlugin,
        plugin_id="combo",
        name="组合插件",
        version="2.0.0",
        capabilities={"alpha": 1, "beta": 2},
    )
    manager = PluginManager(settings, SystemClock(), capabilities=_registry(events), plugins=(combo_desc,))
    assert ComboPlugin.init_count == 1
    alpha_cap = manager.single_capability("alpha")
    assert alpha_cap is not None and alpha_cap.ping() == "multi-ping"
    assert manager.multiple_capabilities("beta")["combo"].tag() == "multi-tag"
    digest = manager.config_digest("combo")
    assert digest is not None and "abc" not in digest

    events.append("business:stop")
    manager.drain()
    manager.close()
    manager.close()

    assert events == [
        "init:combo",
        "start:combo",
        "capability:alpha",
        "capability:beta",
        "business:stop",
        "drain:alpha:combo",
        "drain:beta:combo",
        "close:combo",
    ]


@pytest.mark.parametrize("fail_at", ["start", "capability"])
def test_start_or_capability_exception_still_closes_instance_once(fail_at: str) -> None:
    events: list[str] = []

    class SingleImpl(FakeSingleCap):
        def ping(self) -> str:
            return "ok"

    class FailingPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            events.append("start")
            if fail_at == "start":
                raise RuntimeError("PRIVATE_DRIVER_SECRET")

        def capability(self, capability_id: str) -> object | None:
            events.append(f"cap:{capability_id}")
            if fail_at == "capability" and capability_id == "beta":
                raise RuntimeError("PRIVATE_CAP_SECRET")
            return SingleImpl()

        def close(self) -> None:
            events.append("close")

    settings = _MemorySettings(singles={"alpha": "boom"}, multiples={"beta": ("boom",)})
    fail_desc = _desc(FailingPlugin, plugin_id="boom", name="失败插件", capabilities={"alpha": 1, "beta": 2})
    manager = PluginManager(settings, SystemClock(), capabilities=_registry(events), plugins=(fail_desc,))
    record = manager.record("boom")
    assert record is not None
    assert record.state == "start_failed"
    assert record.reason is not None
    assert "PRIVATE_" not in record.reason
    assert record.capabilities["alpha"].state == "unavailable"
    assert record.capabilities["beta"].state == "unavailable"
    assert manager.single_capability("alpha") is None
    assert manager.multiple_capabilities("beta") == {}
    if fail_at == "capability":
        assert "drain:alpha:boom" in events
        assert events.index("drain:alpha:boom") < events.index("close")
    assert events.count("close") == 1
    manager.close()
    assert events.count("close") == 1


def test_close_failed_instance_remains_held_by_manager_and_not_closed_twice() -> None:
    refs: list[weakref.ref[Any]] = []
    close_calls = 0

    class SingleImpl(FakeSingleCap):
        def ping(self) -> str:
            return "ok"

    class StickyPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            refs.append(weakref.ref(self))

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return SingleImpl()

        def close(self) -> None:
            nonlocal close_calls
            close_calls += 1
            raise RuntimeError("RAW_HANDLE_LEAK")

    settings = _MemorySettings(singles={"alpha": "sticky"})
    sticky_desc = _desc(StickyPlugin, plugin_id="sticky", name="关闭失败插件", capabilities={"alpha": 1})
    manager = PluginManager(settings, SystemClock(), capabilities=_registry(), plugins=(sticky_desc,))
    sticky_before = manager.record("sticky")
    assert sticky_before is not None and sticky_before.state == "available"

    manager.close()
    manager.close()

    assert close_calls == 1
    record = manager.record("sticky")
    assert record is not None and record.state == "close_failed"
    assert record.reason is not None and "RAW_HANDLE_LEAK" not in record.reason
    assert manager.held_close_failed_ids() == ("sticky",)
    assert refs[0]() is not None


def test_not_found_invalid_config_and_secret_preservation_and_clear(tmp_path: Path) -> None:
    class SingleImpl(FakeSingleCap):
        def ping(self) -> str:
            return "ok"

    class AuthPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (
                ConfigField("host", "主机", "text", "服务地址"),
                ConfigField("token", "令牌", "secret", "访问令牌"),
            )

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            if not str(config["host"]).startswith("https://"):
                raise ValueError("host 须为 https")
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return SingleImpl()

        def close(self) -> None:
            return None

    auth_desc = _desc(AuthPlugin, plugin_id="auth", name="鉴权插件", capabilities={"alpha": 1})
    db = replace(WorkbenchDatabase.initialize(tmp_path / "live", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    settings.set_single_selection("alpha", "ghost")
    manager = PluginManager(settings, SystemClock(), capabilities=_registry(), plugins=(auth_desc,))
    try:
        ghost = manager.record("ghost")
        assert ghost is not None and ghost.state == "not_found"
        auth = manager.record("auth")
        assert auth is not None and auth.state == "unselected"

        with pytest.raises(Rejected) as exc:
            manager.save_plugin_config("auth", {"host": "http://bad", "token": "TOP_SECRET"})
        assert exc.value.problem.code == "invalid"
        assert "TOP_SECRET" not in exc.value.problem.message

        manager.save_plugin_config("auth", {"host": "https://ok.invalid", "token": "TOP_SECRET"})
        public_vals, secrets = manager.plugin_config_view("auth")
        assert public_vals == {"host": "https://ok.invalid"}
        assert secrets == {"token": True}

        manager.save_plugin_config("auth", {"host": "https://updated.invalid", "token": ""})
        assert settings.plugin_config("auth") == {"host": "https://updated.invalid", "token": "TOP_SECRET"}

        manager.clear_plugin_secret("auth", "token")
        _, secrets_after = manager.plugin_config_view("auth")
        assert secrets_after == {"token": False}
        assert "token" not in settings.plugin_config("auth")
    finally:
        manager.close()

    settings.set_single_selection("alpha", "auth")
    doc = json.loads((db.directory / CONFIG_NAME).read_text(encoding="utf-8"))
    doc["plugins"]["auth"] = {"host": "http://corrupted-on-disk", "token": "still-here"}
    (db.directory / CONFIG_NAME).write_text(json.dumps(doc), encoding="utf-8")

    reopened = Settings(
        replace(WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    manager2 = PluginManager(reopened, SystemClock(), capabilities=_registry(), plugins=(auth_desc,))
    try:
        rec = manager2.record("auth")
        assert rec is not None and rec.state == "invalid_config"
        assert rec.capabilities["alpha"].state == "unavailable"
        assert manager2.single_capability("alpha") is None
    finally:
        manager2.close()


def test_default_registry_market_single_selection_and_multi_capability_drain_order() -> None:
    registry = default_capability_registry()
    market_spec = registry.get(MARKET_CAPABILITY_ID)
    assert market_spec is not None
    assert market_spec.api_version == MARKET_API_VERSION
    assert market_spec.selection == "single"

    clock = _MarketClock()
    events: list[str] = []
    entered, release, stop_seen = Event(), Event(), Event()

    class FakeMarketCap(MarketCapability):
        def quotes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, Quote | Problem]:
            del deadline, fields
            out: dict[Security, Quote | Problem] = {}
            for security in securities:
                if security == Security("SZ", "000002"):
                    entered.set()
                    release.wait(5)
                    if stop is not None and stop.is_set():
                        stop_seen.set()
                    events.append("in_flight_finished")
                now = clock.now()
                evidence = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), "ignored")
                out[security] = Quote(
                    security=security,
                    stamp=evidence,
                    last=Decimal("10.0"),
                    open=Decimal("10.0"),
                    previous_close=Decimal("10.0"),
                    change_pct=Decimal(0),
                    upper_limit=Decimal("11.0"),
                    lower_limit=Decimal("9.0"),
                    bids=(BookLevel(1, Decimal("10.0"), Decimal(100)),),
                    asks=(BookLevel(1, Decimal("10.0"), Decimal(100)),),
                    book_stamp=evidence,
                    high=Decimal("10.2"),
                    volume_shares=Decimal(10000),
                    amount=Decimal(100000),
                    low=Decimal("9.8"),
                    problems=(),
                )
            return out

        def facts(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            fields: tuple[str, ...],
            stop: StopSignal | None = None,
        ) -> dict[Security, SecurityFacts | Problem]:
            del deadline, fields, stop
            now = clock.now()
            evidence = Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), "ignored")
            return {
                security: SecurityFacts(replace(security, name="平安银行"), evidence, True, False, False)
                for security in securities
            }

        def histories(
            self,
            securities: tuple[Security, ...],
            spec: InputSpec,
            as_of: datetime,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, History | Problem]:
            raise NotImplementedError

        def intraday_bars(
            self,
            securities: tuple[Security, ...],
            trading_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

        def daily_bars_range(
            self,
            securities: tuple[Security, ...],
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

        def capital_changes(
            self,
            securities: tuple[Security, ...],
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> dict[Security, Any]:
            raise NotImplementedError

    class ComboMarketTerminalPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            events.append("init")
            self._term: OfflineTerminal | None = None
            self._mkt: FakeMarketCap | None = None

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            events.append("start")
            self._term = OfflineTerminal({"account_id": "test"}, self.context.clock)
            self._mkt = FakeMarketCap()

        def capability(self, capability_id: str) -> object | None:
            if capability_id == TERMINAL_CAPABILITY_ID:
                return self._term
            if capability_id == MARKET_CAPABILITY_ID:
                return self._mkt
            return None

        def close(self) -> None:
            events.append("close")

    settings = _MemorySettings(singles={TERMINAL_CAPABILITY_ID: "combo_mt", MARKET_CAPABILITY_ID: "combo_mt"})
    combo_mt_desc = _desc(
        ComboMarketTerminalPlugin,
        plugin_id="combo_mt",
        name="终端行情合一",
        capabilities={
            TERMINAL_CAPABILITY_ID: TERMINAL_API_VERSION,
            MARKET_CAPABILITY_ID: MARKET_API_VERSION,
        },
    )
    manager = PluginManager(settings, clock, plugins=(combo_mt_desc,))

    assert events == ["init", "start"]
    with pytest.raises(Rejected):
        manager.set_capability_selection(MARKET_CAPABILITY_ID, ["combo_mt", "other"])
    with pytest.raises(Rejected):
        manager.set_capability_selection(MARKET_CAPABILITY_ID, "other")
    assert manager.active_selection(MARKET_CAPABILITY_ID) == "combo_mt"
    assert manager.set_capability_selection(MARKET_CAPABILITY_ID, None) is None
    assert manager.single_capability(MARKET_CAPABILITY_ID) is None
    assert manager.single_capability(TERMINAL_CAPABILITY_ID) is not None
    assert manager.set_capability_selection(MARKET_CAPABILITY_ID, "combo_mt") == "combo_mt"
    events.clear()

    reader = manager.single_capability(MARKET_CAPABILITY_ID)
    assert isinstance(reader, ManagedMarketReader)
    assert reader.plugin_id == "combo_mt"
    service = MarketService(clock, reader, source=reader.plugin_id)
    assert manager.single_capability(TERMINAL_CAPABILITY_ID) is not None
    quote = service.quote(STOCK, END)
    assert quote.stamp.source == "combo_mt"
    assert quote.book_stamp is not None and quote.book_stamp.source == "combo_mt"

    with pytest.raises(Rejected) as timed_out:
        service.quote(Security("SZ", "000002"), START + timedelta(milliseconds=80))
    assert timed_out.value.problem.code == "timeout"
    assert entered.wait(2)

    close_done = Event()
    closer = Thread(target=lambda: (manager.close(), close_done.set()))
    closer.start()
    try:
        assert not close_done.wait(0.1)
        assert "close" not in events
    finally:
        release.set()
        closer.join(timeout=2)

    assert close_done.is_set()
    assert stop_seen.is_set()
    assert events == ["in_flight_finished", "close"]


def test_multiple_capabilities_preserves_configured_selection_order() -> None:
    class _StubSource(SourcesCapability):
        def __init__(self, tag: str) -> None:
            self.tag = tag

        def strategies(self) -> tuple[SourceStrategy, ...]:
            return (SourceStrategy(self.tag, self.tag),)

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
            del strategy_id, trading_date, deadline, observed, mode, stop
            return SourceObservation("complete", members=(), received_at=as_of, available_at=as_of)

    def _make_source_plugin(pid: str) -> PluginDescriptor:
        class _SourcePlugin(Plugin):
            @classmethod
            def config_fields(cls) -> tuple[ConfigField, ...]:
                return ()

            @classmethod
            def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
                return dict(config)

            def start(self) -> None:
                self._cap = _StubSource(pid)

            def capability(self, capability_id: str) -> object | None:
                return self._cap if capability_id == "sources" else None

            def close(self) -> None:
                return None

        return _desc(_SourcePlugin, plugin_id=pid, name=pid, capabilities={"sources": SOURCES_API_VERSION})

    plugin_a = _make_source_plugin("a_src")
    plugin_z = _make_source_plugin("z_src")
    settings = _MemorySettings(multiples={SOURCES_CAPABILITY_ID: ("z_src", "a_src")})
    manager = PluginManager(settings, SystemClock(), plugins=(plugin_a, plugin_z))
    try:
        attached = manager.multiple_capabilities(SOURCES_CAPABILITY_ID)
        assert list(attached.keys()) == ["z_src", "a_src"]
    finally:
        manager.close()


@pytest.mark.parametrize(
    "corrupt_entry",
    [
        {"path": [], "token": "TOP_SECRET_KEEP"},
        "bad-not-a-dict",
        {"path": "ok.exe", "retries": 1.5},
    ],
)
def test_corrupt_single_plugin_config_isolated_as_invalid_config_without_blocking_others(
    tmp_path: Path, corrupt_entry: object
) -> None:
    class _SingleCapImpl(FakeSingleCap):
        def ping(self) -> str:
            return "pong"

    class _MultiCapImpl(FakeMultiCap):
        def tag(self) -> str:
            return "healthy"

    class _CorruptTarget(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (
                ConfigField("path", "路径", "path", "执行路径", default="default.exe"),
                ConfigField("retries", "重试", "integer", "重试次数", default=2),
                ConfigField("token", "令牌", "secret", "访问令牌", required=False),
            )

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return _SingleCapImpl() if capability_id == "alpha" else None

        def close(self) -> None:
            return None

    class _HealthyPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return _MultiCapImpl() if capability_id == "beta" else None

        def close(self) -> None:
            return None

    db = replace(WorkbenchDatabase.initialize(tmp_path / "live", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    config_path = db.directory / CONFIG_NAME
    doc = json.loads(config_path.read_text(encoding="utf-8"))
    doc["capabilities"] = {"alpha": "corrupt_target", "beta": ["healthy"]}
    doc["plugins"] = {"corrupt_target": corrupt_entry, "healthy": {}}
    config_path.write_text(json.dumps(doc), encoding="utf-8")

    settings = Settings(db)
    manager = PluginManager(
        settings,
        SystemClock(),
        capabilities=_registry(),
        plugins=(
            _desc(_CorruptTarget, plugin_id="corrupt_target", name="配置损坏插件", capabilities={"alpha": 1}),
            _desc(_HealthyPlugin, plugin_id="healthy", name="健康插件", capabilities={"beta": 2}),
        ),
    )
    try:
        corrupt_rec = manager.record("corrupt_target")
        healthy_rec = manager.record("healthy")
        assert corrupt_rec is not None and corrupt_rec.state == "invalid_config"
        assert corrupt_rec.reason is not None and "TOP_SECRET_KEEP" not in corrupt_rec.reason
        assert healthy_rec is not None and healthy_rec.state == "available"
        assert manager.single_capability("alpha") is None
        assert "healthy" in manager.multiple_capabilities("beta")

        public_values, secrets = manager.plugin_config_view("corrupt_target")
        assert isinstance(public_values.get("path"), str)
        assert isinstance(public_values.get("retries"), int) and not isinstance(public_values.get("retries"), bool)
        assert isinstance(secrets.get("token"), bool)

        manager.save_plugin_config("corrupt_target", {"path": "repaired.exe", "retries": 3})
        repaired_rec = manager.record("corrupt_target")
        assert repaired_rec is not None and repaired_rec.state == "available"
        assert manager.single_capability("alpha") is not None
    finally:
        manager.close()


def test_concurrent_save_and_clear_secret_never_resurrects_cleared_secret(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    entered_validate = Event()
    proceed_validate = Event()
    pause_enabled = Event()

    class _RacePlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (
                ConfigField("host", "地址", "text", "服务地址", default="https://a.invalid"),
                ConfigField("token", "令牌", "secret", "访问令牌", required=False),
            )

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            if pause_enabled.is_set():
                entered_validate.set()
                assert proceed_validate.wait(timeout=5.0)
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return None

        def close(self) -> None:
            return None

    db = replace(WorkbenchDatabase.initialize(tmp_path / "live", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    race_desc = _desc(_RacePlugin, plugin_id="race_auth", name="并发凭据测试插件", capabilities={"alpha": 1})
    manager = PluginManager(settings, SystemClock(), capabilities=_registry(), plugins=(race_desc,))
    try:
        manager.save_plugin_config("race_auth", {"host": "https://a.invalid", "token": "TOP_SECRET"})
        pause_enabled.set()

        with ThreadPoolExecutor(max_workers=2) as pool:
            save_future = pool.submit(manager.save_plugin_config, "race_auth", {"host": "https://b.invalid"})
            try:
                assert entered_validate.wait(timeout=5.0)
                clear_future = pool.submit(manager.clear_plugin_secret, "race_auth", "token")
                assert not clear_future.done()
            finally:
                proceed_validate.set()
            save_future.result(timeout=5.0)
            clear_future.result(timeout=5.0)

        assert "token" not in settings.plugin_config("race_auth")
        reopened = Settings(
            replace(WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
        )
        assert "token" not in reopened.plugin_config("race_auth")
        _, secrets = manager.plugin_config_view("race_auth")
        assert secrets == {"token": False}
    finally:
        manager.close()


@pytest.mark.parametrize("fail_stage", ["start", "capability"])
def test_startup_failure_followed_by_close_failure_reports_close_failed_state(fail_stage: str) -> None:
    class _BrokenCleanupPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            if fail_stage == "start":
                raise RuntimeError("START_SECRET_CANARY")

        def capability(self, capability_id: str) -> object | None:
            if fail_stage == "capability":
                raise RuntimeError("CAP_SECRET_CANARY")
            return None

        def close(self) -> None:
            raise RuntimeError("CLOSE_SECRET_CANARY")

    settings = _MemorySettings(singles={"alpha": "broken_cleanup"})
    broken_desc = _desc(
        _BrokenCleanupPlugin, plugin_id="broken_cleanup", name="清理失败插件", capabilities={"alpha": 1}
    )
    manager = PluginManager(settings, SystemClock(), capabilities=_registry(), plugins=(broken_desc,))
    try:
        record = manager.record("broken_cleanup")
        assert record is not None
        assert record.state == "close_failed"
        assert record.reason is not None
        assert "START_SECRET_CANARY" not in record.reason
        assert "CAP_SECRET_CANARY" not in record.reason
        assert "CLOSE_SECRET_CANARY" not in record.reason
        assert manager.held_close_failed_ids() == ("broken_cleanup",)
    finally:
        manager.close()


def test_discovery_isolates_system_exit_during_import_and_config_fields(tmp_path: Path) -> None:
    plugins_dir = tmp_path / "plugins_src"
    backend = IsolatedPackageBackend(tmp_path / "site")
    _install_pkg(
        backend,
        plugins_dir,
        "exit_on_import",
        'import sys\nsys.exit("CANARY_EXIT_IMPORT")\n',
    )
    _install_pkg(
        backend,
        plugins_dir,
        "exit_on_fields",
        """import sys
from tradedag_sdk import ConfigField, ConfigValue, Plugin

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        sys.exit("CANARY_EXIT_FIELDS")

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        name="字段退出插件",
    )
    _install_pkg(
        backend,
        plugins_dir,
        "good",
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin

class Plugin(Plugin):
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
""",
        name="健康插件",
    )

    manager = PluginManager(
        _MemorySettings(),
        SystemClock(),
        capabilities=_registry(),
        state_root=tmp_path / "state",
        package_backend=backend,
    )
    try:
        by_id = {rec.plugin_id: rec for rec in manager.records()}
        assert by_id["exit_on_import"].state == "load_failed"
        assert "CANARY_EXIT_IMPORT" not in (by_id["exit_on_import"].reason or "")
        assert by_id["exit_on_fields"].state == "load_failed"
        assert "CANARY_EXIT_FIELDS" not in (by_id["exit_on_fields"].reason or "")
        assert by_id["good"].state == "unselected"
    finally:
        manager.close()


@pytest.mark.parametrize(("corrupt_bool", "repaired_bool"), [(1, True), (0, False)])
def test_repairing_boolean_from_corrupt_int_activates_immediately(
    tmp_path: Path, corrupt_bool: int, repaired_bool: bool
) -> None:
    class _CapImpl(FakeSingleCap):
        def ping(self) -> str:
            return "ok"

    class _BoolPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (ConfigField("enabled", "启用", "boolean", "布尔开关", default=True),)

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return _CapImpl() if capability_id == "alpha" else None

        def close(self) -> None:
            return None

    db = replace(WorkbenchDatabase.initialize(tmp_path / "live", components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    config_path = db.directory / CONFIG_NAME
    doc = json.loads(config_path.read_text(encoding="utf-8"))
    doc["capabilities"] = {"alpha": "bool_cfg"}
    doc["plugins"] = {"bool_cfg": {"enabled": corrupt_bool}}
    config_path.write_text(json.dumps(doc), encoding="utf-8")

    bool_desc = _desc(_BoolPlugin, plugin_id="bool_cfg", name="布尔配置插件", capabilities={"alpha": 1})
    manager = PluginManager(Settings(db), SystemClock(), capabilities=_registry(), plugins=(bool_desc,))
    try:
        record = manager.record("bool_cfg")
        assert record is not None and record.state == "invalid_config"

        manager.save_plugin_config("bool_cfg", {"enabled": repaired_bool})
        repaired = manager.record("bool_cfg")
        assert repaired is not None and repaired.state == "available"
        assert manager.single_capability("alpha") is not None
    finally:
        manager.close()


def test_check_git_updates_logs_rejected_as_warning_and_unexpected_as_error(tmp_path: Path) -> None:
    from tradedag_sdk._logger import capture_logs

    from tradedag.plugin_host.sources import GitRunner

    backend = IsolatedPackageBackend(tmp_path / "env")
    _install_pkg(
        backend,
        tmp_path / "src",
        "git_check_demo",
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin


class Plugin(Plugin):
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
""",
        name="更新检查插件",
        repository_url="https://example.invalid/git_check_demo.git",
    )

    class _FailingGitRunner(GitRunner):
        def __init__(self, exc: BaseException) -> None:
            self.exc = exc

        def clone(self, repo_url: str, ref: str, destination: Path) -> str:
            raise AssertionError("not called")

        def ls_remote_tags(self, repo_url: str) -> tuple[tuple[str, str], ...]:
            raise self.exc

    runner = _FailingGitRunner(Rejected(Problem("timeout", "访问 Git 仓库超时")))
    manager = PluginManager(
        _MemorySettings(),
        SystemClock(),
        capabilities=_registry(),
        state_root=tmp_path / "state",
        package_backend=backend,
        git_runner=runner,
    )
    try:
        records: list[dict[str, Any]] = []
        with capture_logs(records.append, debug=False):
            assert manager.check_git_updates() == {"git_check_demo": None}
            runner.exc = RuntimeError("unexpected")
            assert manager.check_git_updates() == {"git_check_demo": None}

        events = [rec for rec in records if rec.get("event") == "plugin.git_update_check_failed"]
        assert len(events) == 2
        assert events[0]["level"] == "WARNING"
        assert events[0]["plugin_id"] == "git_check_demo"
        assert events[0]["error_code"] == "timeout"
        assert "stack" not in events[0]
        assert events[1]["level"] == "ERROR"
        assert events[1]["plugin_id"] == "git_check_demo"
        assert events[1]["error_type"] == "RuntimeError"
    finally:
        manager.close()
