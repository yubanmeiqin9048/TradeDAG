from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, Lock
from time import monotonic, sleep
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import (
    BEIJING,
    FRAMEWORK_VERSION,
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
from tradedag_sdk.market import MARKET_API_VERSION, MARKET_CAPABILITY_ID, MarketCapability
from tradedag_sdk.sources import (
    SOURCES_API_VERSION,
    SOURCES_CAPABILITY_ID,
    ObservedMember,
    SourceObservation,
    SourcesCapability,
    SourceStrategy,
)

from tests.support.memory_uow import MemoryUnitOfWork
from tradedag.market import MarketRouter, MarketService
from tradedag.platform.db import Settings, WorkbenchDatabase
from tradedag.plugin_host import (
    CapabilityRegistry,
    CapabilitySpec,
    ManagedCapability,
    PluginManager,
    PluginSwitchPlan,
)
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.sources import MultiSourceService, PublicationKey, SourcePluginEntry, SourcesRouter
from tradedag.sources._sql import SourceStore


class _AlphaCap(ABC):
    @abstractmethod
    def value(self) -> str: ...


class _BetaCap(ABC):
    @abstractmethod
    def value(self) -> str: ...


class _MemorySettings:
    def __init__(
        self,
        *,
        configs: dict[str, Any] | None = None,
        singles: dict[str, str | None] | None = None,
        multiples: dict[str, tuple[str, ...]] | None = None,
    ) -> None:
        self._lock = Lock()
        self._configs: dict[str, Any] = {k: dict(v) if isinstance(v, dict) else v for k, v in (configs or {}).items()}
        self._singles: dict[str, str | None] = dict(singles or {})
        self._multiples: dict[str, tuple[str, ...]] = dict(multiples or {})

    def plugin_config(self, plugin_id: str) -> Any:
        with self._lock:
            raw = self._configs.get(plugin_id, {})
            return dict(raw) if isinstance(raw, dict) else raw

    def save_plugin_config(self, plugin_id: str, values: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        with self._lock:
            self._configs[plugin_id] = dict(values)
            return dict(values)

    def update_plugin_config(
        self,
        plugin_id: str,
        updater: Callable[[Any], dict[str, ConfigValue]],
    ) -> dict[str, ConfigValue]:
        with self._lock:
            updated = updater(self.plugin_config(plugin_id))
            self._configs[plugin_id] = dict(updated)
            return dict(updated)

    def remove_plugin_config_key(self, plugin_id: str, key: str) -> bool:
        with self._lock:
            raw = self._configs.get(plugin_id)
            if not isinstance(raw, dict) or key not in raw:
                return False
            del raw[key]
            return True

    def delete_plugin_config(self, plugin_id: str) -> bool:
        with self._lock:
            return self._configs.pop(plugin_id, None) is not None

    def single_selection(self, capability_id: str) -> str | None:
        with self._lock:
            return self._singles.get(capability_id)

    def multiple_selection(self, capability_id: str) -> tuple[str, ...]:
        with self._lock:
            return self._multiples.get(capability_id, ())

    def set_single_selection(self, capability_id: str, plugin_id: str | None) -> str | None:
        with self._lock:
            self._singles[capability_id] = plugin_id
            return plugin_id

    def update_multiple_selection(
        self, capability_id: str, updater: Callable[[tuple[str, ...]], Sequence[str]]
    ) -> tuple[str, ...]:
        with self._lock:
            result = tuple(dict.fromkeys(updater(self._multiples.get(capability_id, ()))))
            self._multiples[capability_id] = result
            return result


class _RevocableAlpha(_AlphaCap):
    def __init__(self, label: str, log: list[str]) -> None:
        self._label = label
        self._log = log
        self._closed = False

    def value(self) -> str:
        if self._closed:
            raise Rejected(Problem("read_failed", "能力已撤销"))
        return self._label

    def drain(self) -> None:
        self._closed = True
        self._log.append(f"drain:alpha:{self._label}")


class _RevocableBeta(_BetaCap):
    def __init__(self, label: str, log: list[str]) -> None:
        self._label = label
        self._log = log
        self._closed = False

    def value(self) -> str:
        if self._closed:
            raise Rejected(Problem("read_failed", "能力已撤销"))
        return self._label

    def drain(self) -> None:
        self._closed = True
        self._log.append(f"drain:beta:{self._label}")


def _registry(log: list[str]) -> CapabilityRegistry:
    del log
    return CapabilityRegistry(
        (
            CapabilitySpec(
                capability_id="alpha",
                name="甲能力",
                api_version=1,
                selection="single",
                interface=_AlphaCap,
                wrap=lambda _pid, cap, _clock: ManagedCapability(value=cap, drain=cap.drain),
            ),
            CapabilitySpec(
                capability_id="beta",
                name="乙能力",
                api_version=1,
                selection="multiple",
                interface=_BetaCap,
                wrap=lambda _pid, cap, _clock: ManagedCapability(value=cap, drain=cap.drain),
            ),
        )
    )


def _desc(plugin_cls: type[Plugin], plugin_id: str, version: str, capabilities: dict[str, int]) -> PluginDescriptor:
    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id=plugin_id,
            name=plugin_id,
            version=version,
            framework_version=FRAMEWORK_VERSION,
            requires_python=">=3.14",
            capabilities=capabilities,
        ),
        plugin_class=plugin_cls,
    )


def _make_combo_plugin(
    log: list[str],
    *,
    fail_on: set[str] | None = None,
    fail_beta_on: set[str] | None = None,
    start_entered: Event | None = None,
    start_release: Event | None = None,
    secret_required: bool = True,
) -> type[Plugin]:
    bad_modes = fail_on or set()
    bad_beta = fail_beta_on or set()

    class _Combo(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._cfg = dict(config)
            self._label = f"{config['mode']}:{config.get('token', '')}"
            self._tag = str(config["mode"])
            log.append(f"init:{self._tag}")

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (
                ConfigField("mode", "模式", "text", "运行模式", default="v1"),
                ConfigField("token", "凭据", "secret", "访问凭据", required=secret_required),
            )

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            log.append(f"start:{self._tag}")
            if start_entered is not None:
                start_entered.set()
            if start_release is not None:
                assert start_release.wait(timeout=5.0)
            if self._tag in bad_modes:
                raise RuntimeError(f"boom:{self._cfg.get('token', '')}")

        def capability(self, capability_id: str) -> object | None:
            if capability_id == "alpha":
                return _RevocableAlpha(self._label, log)
            if capability_id == "beta":
                if self._tag in bad_beta:
                    raise RuntimeError("beta boom")
                return _RevocableBeta(self._label, log)
            return None

        def close(self) -> None:
            log.append(f"close:{self._tag}")

    return _Combo


def test_config_digest_includes_version_and_hides_secret() -> None:
    log: list[str] = []
    cls = _make_combo_plugin(log)
    settings_v1 = _MemorySettings(
        configs={"combo": {"mode": "v1", "token": "TOP_SECRET_999"}}, singles={"alpha": "combo"}
    )
    settings_v2 = _MemorySettings(
        configs={"combo": {"mode": "v1", "token": "TOP_SECRET_999"}}, singles={"alpha": "combo"}
    )
    m1 = PluginManager(
        settings_v1, SystemClock(), capabilities=_registry(log), plugins=(_desc(cls, "combo", "1.0.0", {"alpha": 1}),)
    )
    m1_same = PluginManager(
        settings_v1, SystemClock(), capabilities=_registry(log), plugins=(_desc(cls, "combo", "1.0.0", {"alpha": 1}),)
    )
    m2 = PluginManager(
        settings_v2, SystemClock(), capabilities=_registry(log), plugins=(_desc(cls, "combo", "2.0.0", {"alpha": 1}),)
    )
    try:
        d1 = m1.config_digest("combo")
        d1_same = m1_same.config_digest("combo")
        d2 = m2.config_digest("combo")
        assert d1 is not None and d2 is not None
        assert d1 == d1_same
        assert d1 != d2
        assert "TOP_SECRET_999" not in d1
        assert "TOP_SECRET_999" not in d2
    finally:
        m1.close()
        m1_same.close()
        m2.close()


def _assert_alpha(manager: PluginManager, expected: str) -> None:
    cap = manager.single_capability("alpha")
    assert cap is not None
    assert cap.value() == expected


def _assert_state(manager: PluginManager, plugin_id: str, expected: str) -> None:
    rec = manager.record(plugin_id)
    assert rec is not None
    assert rec.state == expected


def test_save_switches_all_capabilities_atomically_rolls_back_on_failure_and_closes_each_instance() -> None:
    log: list[str] = []
    cls = _make_combo_plugin(log, fail_on={"bad"}, fail_beta_on={"bad_beta"})
    settings = _MemorySettings(
        configs={"combo": {"mode": "v1", "token": "SEC_1"}},
        singles={"alpha": "combo"},
        multiples={"beta": ("combo",)},
    )
    manager = PluginManager(
        settings,
        SystemClock(),
        capabilities=_registry(log),
        plugins=(_desc(cls, "combo", "1.0.0", {"alpha": 1, "beta": 1}),),
    )
    try:
        _assert_alpha(manager, "v1:SEC_1")
        assert manager.multiple_capabilities("beta")["combo"].value() == "v1:SEC_1"

        manager.save_plugin_config("combo", {"mode": "v2"})
        _assert_alpha(manager, "v2:SEC_1")
        assert manager.multiple_capabilities("beta")["combo"].value() == "v2:SEC_1"
        assert settings.plugin_config("combo") == {"mode": "v2", "token": "SEC_1"}
        assert "close:v1" in log

        with pytest.raises(Rejected):
            manager.save_plugin_config("combo", {"mode": "bad"})
        _assert_alpha(manager, "v2:SEC_1")
        assert manager.multiple_capabilities("beta")["combo"].value() == "v2:SEC_1"
        assert settings.plugin_config("combo") == {"mode": "v2", "token": "SEC_1"}
        _assert_state(manager, "combo", "available")
        assert "close:bad" in log

        with pytest.raises(Rejected):
            manager.save_plugin_config("combo", {"mode": "bad_beta"})
        _assert_alpha(manager, "v2:SEC_1")
        assert manager.multiple_capabilities("beta")["combo"].value() == "v2:SEC_1"
        assert settings.plugin_config("combo") == {"mode": "v2", "token": "SEC_1"}
        _assert_state(manager, "combo", "available")
        assert "close:bad_beta" in log

        manager.save_plugin_config("combo", {"mode": "v2"})
        assert log.count("start:v2") == 1
    finally:
        manager.close()

    assert log.count("close:v1") == 1
    assert log.count("close:v2") == 1
    assert log.count("close:bad") == 1
    assert log.count("close:bad_beta") == 1


def test_concurrent_duplicate_saves_start_candidate_once_and_keep_consistent_state() -> None:
    log: list[str] = []
    entered = Event()
    release = Event()
    cls = _make_combo_plugin(log, start_entered=entered, start_release=release)
    settings = _MemorySettings(
        configs={"combo": {"mode": "v1", "token": "SEC"}},
        singles={"alpha": "combo"},
    )
    manager = PluginManager(
        settings,
        SystemClock(),
        capabilities=_registry(log),
        plugins=(_desc(cls, "combo", "1.0.0", {"alpha": 1}),),
    )
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(manager.save_plugin_config, "combo", {"mode": "v2"})
            assert entered.wait(timeout=3.0)
            f2 = pool.submit(manager.save_plugin_config, "combo", {"mode": "v2"})
            release.set()
            assert f1.result() == {"mode": "v2", "token": "SEC"}
            assert f2.result() == {"mode": "v2", "token": "SEC"}
        assert log.count("start:v2") == 1
        _assert_alpha(manager, "v2:SEC")
    finally:
        manager.close()


def test_clear_required_secret_revokes_old_instance_enters_pending_config_and_auto_recovers() -> None:
    log: list[str] = []
    cls = _make_combo_plugin(log, secret_required=True)
    settings = _MemorySettings(
        configs={"combo": {"mode": "v1", "token": "OLD_SECRET"}},
        singles={"alpha": "combo"},
        multiples={"beta": ("combo",)},
    )
    manager = PluginManager(
        settings,
        SystemClock(),
        capabilities=_registry(log),
        plugins=(_desc(cls, "combo", "1.0.0", {"alpha": 1, "beta": 1}),),
    )
    try:
        old_alpha = manager.single_capability("alpha")
        assert old_alpha is not None
        old_beta = manager.multiple_capabilities("beta")["combo"]
        assert old_alpha.value() == "v1:OLD_SECRET"

        manager.clear_plugin_secret("combo", "token")
        assert "token" not in settings.plugin_config("combo")
        assert settings.single_selection("alpha") == "combo"
        assert settings.multiple_selection("beta") == ("combo",)
        assert manager.single_capability("alpha") is None
        assert "combo" not in manager.multiple_capabilities("beta")
        _assert_state(manager, "combo", "pending_config")
        with pytest.raises(Rejected):
            old_alpha.value()
        with pytest.raises(Rejected):
            old_beta.value()

        manager.save_plugin_config("combo", {"mode": "v1", "token": "NEW_SECRET"})
        _assert_alpha(manager, "v1:NEW_SECRET")
        assert manager.multiple_capabilities("beta")["combo"].value() == "v1:NEW_SECRET"
        _assert_state(manager, "combo", "available")
    finally:
        manager.close()


@pytest.mark.parametrize("deselect", [True, False])
def test_clear_revokes_all_pinned_generations_even_when_unselected(deselect: bool) -> None:
    log: list[str] = []
    settings = _MemorySettings(configs={"combo": {"mode": "v1", "token": "OLD"}}, singles={"alpha": "combo"})
    manager = PluginManager(
        settings,
        SystemClock(),
        capabilities=_registry(log),
        plugins=(_desc(_make_combo_plugin(log), "combo", "1.0.0", {"alpha": 1}),),
    )
    handle = manager.active_generation("combo")
    assert handle is not None
    release = handle.acquire()
    try:
        pinned = manager.single_capability("alpha")
        assert pinned is not None
        manager.save_plugin_config("combo", {"mode": "v2"})
        if deselect:
            manager.set_capability_selection("alpha", None)
        assert pinned.value() == "v1:OLD"
        manager.clear_plugin_secret("combo", "token")
        with pytest.raises(Rejected):
            pinned.value()
    finally:
        release()
        manager.close()


def test_before_switch_veto_aborts_switch_and_cleans_candidate() -> None:
    log: list[str] = []
    seen_plans: list[PluginSwitchPlan] = []
    cls = _make_combo_plugin(log, secret_required=False)
    settings = _MemorySettings(
        configs={"combo": {"mode": "v1", "token": "SEC"}},
        singles={"alpha": "combo"},
    )
    manager = PluginManager(
        settings,
        SystemClock(),
        capabilities=_registry(log),
        plugins=(_desc(cls, "combo", "1.0.0", {"alpha": 1}),),
    )

    def veto(plan: PluginSwitchPlan) -> None:
        seen_plans.append(plan)
        raise Rejected(Problem("blocked", "原生调用未结束，暂不能切换"))

    manager.set_switch_hooks(before_switch=veto)
    try:
        with pytest.raises(Rejected) as exc:
            manager.save_plugin_config("combo", {"mode": "v2"})
        assert exc.value.problem.code == "blocked"
        assert seen_plans and seen_plans[0].replaced_plugins == ("combo",)
        _assert_alpha(manager, "v1:SEC")
        assert settings.plugin_config("combo") == {"mode": "v1", "token": "SEC"}
        assert "init:v2" not in log
        assert "start:v2" not in log
        old = manager.single_capability("alpha")
        assert old is not None
        with pytest.raises(Rejected):
            manager.clear_plugin_secret("combo", "token")
        assert "token" not in settings.plugin_config("combo")
        with pytest.raises(Rejected):
            old.value()
        assert log.count("start:v1") == 1
    finally:
        manager.close()


class _FixedClock:
    def __init__(self, now: datetime) -> None:
        self._now = now
        self._mono = 100.0

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono


class _StubMarketReader(MarketCapability):
    def __init__(self, price: Decimal, label: str, calls: list[str]) -> None:
        self._price = price
        self._label = label
        self._calls = calls

    def quote(self, security: Security, deadline: datetime, *, stop: Any = None) -> Quote:
        del stop
        self._calls.append(self._label)
        now = deadline - timedelta(seconds=5)
        stamp = Stamp(f"{self._label}-q", now, None, now.astimezone(BEIJING).date(), self._label)
        return Quote(
            security=security,
            stamp=stamp,
            last=self._price,
            open=None,
            previous_close=Decimal("10.00"),
            change_pct=None,
            upper_limit=None,
            lower_limit=None,
            bids=(),
            asks=(),
            book_stamp=stamp,
            high=None,
            volume_shares=None,
            amount=None,
            low=None,
            problems=(),
        )

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop: Any = None
    ) -> dict[Security, Quote | Problem]:
        del fields
        return {sec: self.quote(sec, deadline, stop=stop) for sec in securities}

    def facts(
        self, security: Security, deadline: datetime, *, financial: bool = False, stop: Any = None
    ) -> SecurityFacts:
        raise NotImplementedError

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop: Any = None
    ) -> dict[Security, SecurityFacts | Problem]:
        raise NotImplementedError

    def history(
        self, security: Security, spec: InputSpec, as_of: datetime, deadline: datetime, *, stop: Any = None
    ) -> History:
        raise NotImplementedError

    def intraday_bars(self, security: Security, trading_date: date, deadline: datetime, *, stop: Any = None) -> Any:
        raise NotImplementedError

    def daily_bars_range(
        self, security: Security, start_date: date, end_date: date, deadline: datetime, *, stop: Any = None
    ) -> Any:
        raise NotImplementedError

    def capital_changes(self, security: Security, deadline: datetime, *, stop: Any = None) -> Any:
        raise NotImplementedError


def test_market_router_isolates_caches_pins_old_service_keeps_calendar_and_revokes() -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    clock = _FixedClock(now)
    sec = Security("SZ", "000001")
    calls: list[str] = []
    released: list[str] = []

    empty_router = MarketRouter(MarketService(clock, reader=None, source=""))
    assert empty_router.trading_day(date(2026, 11, 20)) == "open"

    alpha = MarketService(clock, _StubMarketReader(Decimal("10.50"), "alpha", calls), source="alpha")
    beta = MarketService(clock, _StubMarketReader(Decimal("12.25"), "beta", calls), source="beta")
    router = MarketRouter(alpha, acquire=lambda: lambda: released.append("alpha"))

    assert router.quote(sec, now + timedelta(seconds=5)).last == Decimal("10.50")
    assert calls == ["alpha"]

    with router.pin() as pinned_alpha:
        router.swap(beta, acquire=lambda: lambda: released.append("beta"))
        assert router.trading_day(date(2026, 11, 20)) == "open"
        assert router.observation is None
        assert router.quote(sec, now + timedelta(seconds=5)).last == Decimal("12.25")
        assert calls == ["alpha", "beta"]
        assert pinned_alpha.quote(sec, now + timedelta(seconds=5)).last == Decimal("10.50")

        alpha.revoke()
        with pytest.raises(Rejected):
            pinned_alpha.collect_quote(sec, now + timedelta(seconds=5), refresh=True)

    assert "alpha" in released


class _ControlledSourceReader:
    def __init__(self, label: str, first_entered: Event, release: Event, seen: list[str]) -> None:
        self._label = label
        self._first_entered = first_entered
        self._release = release
        self._seen = seen

    def strategies(self) -> tuple[SourceStrategy, ...]:
        return (SourceStrategy("s1", "策略一"),)

    def read(
        self,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        *,
        observed: tuple[ObservedMember, ...] = (),
    ) -> SourceObservation:
        del strategy_id, trading_date, as_of, observed
        self._seen.append(self._label)
        if self._label == "gen1":
            self._first_entered.set()
            assert self._release.wait(timeout=5.0)
            return SourceObservation(
                "complete", members=(Security("SZ", "000001"),), received_at=deadline - timedelta(seconds=10)
            )
        return SourceObservation(
            "complete", members=(Security("SH", "600000"),), received_at=deadline - timedelta(seconds=10)
        )


def test_sources_router_isolates_in_flight_reads_late_results_and_keeps_unrelated_plugin() -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)
    clock = _FixedClock(now)
    uow = MemoryUnitOfWork()
    store = SourceStore()
    day = date(2026, 11, 20)
    deadline = now + timedelta(seconds=30)

    gen1_entered = Event()
    gen1_release = Event()
    seen: list[str] = []
    other_reader = _ControlledSourceReader("beta", Event(), Event(), seen)
    gen1_reader = _ControlledSourceReader("gen1", gen1_entered, gen1_release, seen)
    gen2_reader = _ControlledSourceReader("gen2", Event(), Event(), seen)

    initial_multi = MultiSourceService(
        clock,
        uow,
        (
            SourcePluginEntry("alpha", "甲", reader=gen1_reader, config_digest="digest-v1"),
            SourcePluginEntry("beta", "乙", reader=other_reader, config_digest="digest-beta"),
        ),
    )
    router = SourcesRouter(initial_multi)
    beta_service_before = initial_multi.publication_service("beta")
    assert beta_service_before is not None

    with router.pin() as pinned_old, ThreadPoolExecutor(max_workers=1) as pool:
        f_old = pool.submit(pinned_old.candidates, "alpha", "s1", day, deadline)
        assert gen1_entered.wait(timeout=3.0)

        next_multi = MultiSourceService(
            clock,
            uow,
            (
                SourcePluginEntry("alpha", "甲", reader=gen2_reader, config_digest="digest-v2"),
                SourcePluginEntry("beta", "乙", reader=other_reader, config_digest="digest-beta"),
            ),
            existing_services={"beta": beta_service_before},
        )
        router.swap(next_multi)
        assert next_multi.publication_service("beta") is beta_service_before

        res_new = router.candidates("alpha", "s1", day, deadline)
        assert res_new.status == "ready"
        assert res_new.members == (Security("SH", "600000"),)

        gen1_release.set()
        res_old = f_old.result(timeout=3.0)
        assert res_old.status == "ready"
        assert res_old.members == (Security("SZ", "000001"),)

    with uow.read() as tx:
        pubs: dict[PublicationKey, tuple[Security, ...]] = {
            key: tuple(m.security for m in pub.members) for key, pub in store.list_publications(tx)
        }
    assert pubs[("alpha", "digest-v1", day.isoformat(), "s1")] == (Security("SZ", "000001"),)
    assert pubs[("alpha", "digest-v2", day.isoformat(), "s1")] == (Security("SH", "600000"),)
    router.close()


class _MutableClock:
    def __init__(self, now: datetime) -> None:
        self._now = now
        self._mono = 1000.0
        self.scheduler_wake = Event()

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono


def _host_http(app: Any) -> TestClient:
    base = "http://127.0.0.1:9001"
    return TestClient(app, base_url=base + "/api/workbench/", client=("127.0.0.1", 3214), headers={"Origin": base})


def _host_call(http: TestClient, method: str, path: str, body: Any = None) -> Any:
    headers = {"Idempotency-Key": uuid4().hex}
    reply = (
        http.request(method, path, headers=headers, json=body)
        if body is not None
        else http.request(method, path, headers=headers)
    )
    assert reply.status_code < 400, f"{method} {path} -> {reply.status_code}: {reply.text}"
    return reply.json()


def _wait_for_run(http: TestClient, clock: _MutableClock, run_id: str, expected: str) -> dict[str, Any]:
    deadline = monotonic() + 5.0
    last: dict[str, Any] = {}
    while monotonic() < deadline:
        last = _host_call(http, "GET", f"runs/{run_id}")
        if last["status"] == expected:
            return last
        clock.scheduler_wake.set()
        sleep(0.01)
    raise AssertionError(f"轮次 {run_id} 未达到 {expected}，最后状态：{last}")


def _make_host_market(plugin_id: str, price: Decimal, clock: _MutableClock, closed: list[str]) -> PluginDescriptor:
    class _MktCap(MarketCapability):
        def _stamp(self) -> Stamp:
            now = clock.now()
            return Stamp(f"{plugin_id}-s", now, None, now.astimezone(BEIJING).date(), plugin_id)

        def quote(self, security: Security, deadline: datetime, *, stop: Any = None) -> Quote:
            del deadline, stop
            st = self._stamp()
            return Quote(
                security=security,
                stamp=st,
                last=price,
                open=price,
                previous_close=Decimal("10.00"),
                change_pct=None,
                upper_limit=None,
                lower_limit=None,
                bids=(),
                asks=(),
                book_stamp=st,
                high=price,
                volume_shares=None,
                amount=None,
                low=price,
                problems=(),
            )

        def quote_many(
            self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop: Any = None
        ) -> dict[Security, Quote | Problem]:
            del fields
            return {sec: self.quote(sec, deadline, stop=stop) for sec in securities}

        def facts(
            self, security: Security, deadline: datetime, *, financial: bool = False, stop: Any = None
        ) -> SecurityFacts:
            del deadline, financial, stop
            return SecurityFacts(security, self._stamp(), False, False, False)

        def facts_many(
            self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...], stop: Any = None
        ) -> dict[Security, SecurityFacts | Problem]:
            del fields
            return {sec: self.facts(sec, deadline, stop=stop) for sec in securities}

        def history(
            self, security: Security, spec: InputSpec, as_of: datetime, deadline: datetime, *, stop: Any = None
        ) -> History:
            del as_of, deadline, stop
            return History(security, spec, self._stamp(), ())

        def intraday_bars(self, security: Security, trading_date: date, deadline: datetime, *, stop: Any = None) -> Any:
            raise NotImplementedError

        def daily_bars_range(
            self, security: Security, start_date: date, end_date: date, deadline: datetime, *, stop: Any = None
        ) -> Any:
            raise NotImplementedError

        def capital_changes(self, security: Security, deadline: datetime, *, stop: Any = None) -> Any:
            raise NotImplementedError

    class _MktPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return _MktCap() if capability_id == MARKET_CAPABILITY_ID else None

        def close(self) -> None:
            closed.append(plugin_id)

    return _desc(_MktPlugin, plugin_id, "1.0.0", {MARKET_CAPABILITY_ID: MARKET_API_VERSION})


def _make_hot_source(
    plugin_id: str,
    clock: _MutableClock,
    *,
    v1_entered: Event,
    v1_release: Event,
    closed: list[str],
    calls: list[tuple[str, str]],
) -> PluginDescriptor:
    class _SrcCap(SourcesCapability):
        def __init__(self, mode: str, token: str) -> None:
            self._mode = mode
            self._token = token

        def strategies(self) -> tuple[SourceStrategy, ...]:
            return (SourceStrategy("s1", "策略一"),)

        def read(
            self,
            strategy_id: str,
            trading_date: date,
            as_of: datetime,
            deadline: datetime,
            *,
            observed: tuple[ObservedMember, ...] = (),
            stop: Any = None,
        ) -> SourceObservation:
            del trading_date, as_of, deadline, observed, stop
            calls.append((self._mode, strategy_id))
            if self._mode == "v1":
                v1_entered.set()
                assert v1_release.wait(timeout=5.0)
                return SourceObservation("complete", members=(Security("SZ", "000001"),), received_at=clock.now())
            return SourceObservation("complete", members=(Security("SH", "600000"),), received_at=clock.now())

    class _SrcPlugin(Plugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            self._mode = str(config["mode"])
            self._token = str(config["token"])

        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (
                ConfigField("mode", "模式", "text", "观测模式", default="v1"),
                ConfigField("token", "凭据", "secret", "访问凭据", required=True),
            )

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            if self._mode == "fail":
                raise RuntimeError(f"boom:{self._token}")

        def capability(self, capability_id: str) -> object | None:
            return _SrcCap(self._mode, self._token) if capability_id == SOURCES_CAPABILITY_ID else None

        def close(self) -> None:
            closed.append(f"{plugin_id}:{self._mode}")

    return _desc(_SrcPlugin, plugin_id, "1.0.0", {SOURCES_CAPABILITY_ID: SOURCES_API_VERSION})


def test_host_cross_round_hot_switch_secret_clear_and_failed_save_reopen(tmp_path: Path) -> None:
    data_dir = tmp_path / "live"
    clock = _MutableClock(datetime(2026, 11, 20, 9, 31, tzinfo=BEIJING))
    v1_entered = Event()
    v1_release = Event()
    closed: list[str] = []
    calls: list[tuple[str, str]] = []

    src_desc = _make_hot_source(
        "src_hot", clock, v1_entered=v1_entered, v1_release=v1_release, closed=closed, calls=calls
    )
    mkt_a = _make_host_market("mkt_a", Decimal("10.50"), clock, closed)
    mkt_b = _make_host_market("mkt_b", Decimal("12.25"), clock, closed)

    settings = Settings(
        replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.save_plugin_config("src_hot", {"mode": "v1", "token": "SECRET_LIVE_1"})
    settings.set_multiple_selection(SOURCES_CAPABILITY_ID, ("src_hot",))
    settings.set_single_selection(MARKET_CAPABILITY_ID, "mkt_a")

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(src_desc, mkt_a, mkt_b),
            synchronous="OFF",
        ) as app,
        _host_http(app) as http,
    ):
        graph = {
            "nodes": [
                {
                    "node_id": "entry",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "trigger", "name": "手动入口", "schedule": {"mode": "manual"}},
                },
                {
                    "node_id": "src",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {"kind": "source", "plugin_id": "src_hot", "strategy_id": "s1"},
                },
                {
                    "node_id": "calc",
                    "x": 0,
                    "y": 0,
                    "enabled": True,
                    "config": {
                        "kind": "compute",
                        "fields": [
                            {
                                "kind": "field",
                                "name": "价",
                                "unit": "yuan",
                                "value": {"kind": "expression", "text": "DYNAINFO(7)"},
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "edge_id": "start-src",
                    "source_node_id": "entry",
                    "source_port_id": "start",
                    "target_node_id": "src",
                    "target_port_id": "start",
                    "kind": "start",
                },
                {
                    "edge_id": "data-calc",
                    "source_node_id": "src",
                    "source_port_id": "out",
                    "target_node_id": "calc",
                    "target_port_id": "in",
                    "kind": "data",
                },
            ],
        }
        wf = _host_call(http, "POST", "workflows", {"name": "热切换测试"})
        wid = wf["workflow_id"]
        saved = _host_call(
            http, "POST", f"workflows/{wid}/revisions", {"expected_revision_id": wf["revision_id"], "graph": graph}
        )
        rev = saved["revision_id"]
        _host_call(http, "POST", f"workflows/{wid}/resume")
        _host_call(http, "POST", f"workflows/{wid}/entries/entry/resume")

        wf2 = _host_call(http, "POST", "workflows", {"name": "热切换测试2"})
        wid2 = wf2["workflow_id"]
        saved2 = _host_call(
            http, "POST", f"workflows/{wid2}/revisions", {"expected_revision_id": wf2["revision_id"], "graph": graph}
        )
        rev2 = saved2["revision_id"]
        _host_call(http, "POST", f"workflows/{wid2}/resume")
        _host_call(http, "POST", f"workflows/{wid2}/entries/entry/resume")

        r1 = _host_call(http, "POST", f"workflows/{wid}/entries/entry/runs", {"revision_id": rev})["run_id"]
        assert v1_entered.wait(timeout=3.0)

        try:
            _host_call(http, "PUT", "plugins/src_hot/config", {"values": {"mode": "v2"}})
            _host_call(http, "PUT", f"plugins/capabilities/{MARKET_CAPABILITY_ID}", {"plugin_id": "mkt_b"})
            assert "src_hot:v1" not in closed
            assert "mkt_a" not in closed

            r2 = _host_call(http, "POST", f"workflows/{wid2}/entries/entry/runs", {"revision_id": rev2})["run_id"]
            _wait_for_run(http, clock, r2, "succeeded")
            r2_results = {item["node_id"]: item for item in _host_call(http, "GET", f"runs/{r2}/results")["items"]}
            assert any(stamp["source"] == "mkt_b" for stamp in r2_results["calc"]["inputs"])
            r2_calc_members = _host_call(http, "GET", f"runs/{r2}/nodes/calc/ports/out/members")["items"]
            assert [m["subject"]["code"] for m in r2_calc_members] == ["600000"]
            r2_price = next(item["value"] for item in r2_calc_members[0]["computed_fields"] if item["name"] == "价")
            assert r2_price == 12.25
        finally:
            v1_release.set()

        _wait_for_run(http, clock, r1, "succeeded")
        r1_results = {item["node_id"]: item for item in _host_call(http, "GET", f"runs/{r1}/results")["items"]}
        assert any(stamp["source"] == "mkt_a" for stamp in r1_results["calc"]["inputs"])
        r1_calc_members = _host_call(http, "GET", f"runs/{r1}/nodes/calc/ports/out/members")["items"]
        assert [m["subject"]["code"] for m in r1_calc_members] == ["000001"]
        r1_price = next(item["value"] for item in r1_calc_members[0]["computed_fields"] if item["name"] == "价")
        assert r1_price == 10.5

        close_deadline = monotonic() + 3.0
        while ("src_hot:v1" not in closed or "mkt_a" not in closed) and monotonic() < close_deadline:
            sleep(0.01)
        assert "src_hot:v1" in closed
        assert "mkt_a" in closed

        failed_save = http.put("plugins/src_hot/config", json={"values": {"mode": "fail", "token": "TOP_SECRET_BAD"}})
        assert failed_save.status_code == 503
        assert "TOP_SECRET_BAD" not in failed_save.text
        assert "SECRET_LIVE_1" not in failed_save.text

        cleared = _host_call(http, "DELETE", "plugins/src_hot/secrets/token")
        assert cleared["secrets"] == {"token": False}
        assert "SECRET_LIVE_1" not in str(cleared)
        overview = _host_call(http, "GET", "plugins")
        src_view = next(item for item in overview["plugins"] if item["plugin_id"] == "src_hot")
        assert src_view["state"] == "pending_config"

        recovered = _host_call(
            http, "PUT", "plugins/src_hot/config", {"values": {"mode": "v2", "token": "SECRET_LIVE_2"}}
        )
        assert recovered["secrets"] == {"token": True}
        assert "SECRET_LIVE_2" not in str(recovered)
        overview_after = _host_call(http, "GET", "plugins")
        src_after = next(item for item in overview_after["plugins"] if item["plugin_id"] == "src_hot")
        assert src_after["state"] == "available"

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            scheduler_wake=clock.scheduler_wake,
            plugins=(src_desc, mkt_a, mkt_b),
            synchronous="OFF",
        ) as app,
        _host_http(app) as http,
    ):
        cfg = _host_call(http, "GET", "plugins/src_hot/config")
        assert cfg["values"] == {"mode": "v2"}
        assert cfg["secrets"] == {"token": True}
        assert "SECRET_LIVE_2" not in str(cfg)
        caps = {c["capability_id"]: c for c in _host_call(http, "GET", "plugins")["capabilities"]}
        assert caps[MARKET_CAPABILITY_ID]["active_selection"] == ["mkt_b"]
        assert caps[SOURCES_CAPABILITY_ID]["active_selection"] == ["src_hot"]

    for log_path in data_dir.rglob("*.log"):
        content = log_path.read_text(encoding="utf-8", errors="ignore")
        assert "SECRET_LIVE_1" not in content
        assert "SECRET_LIVE_2" not in content
        assert "TOP_SECRET_BAD" not in content
