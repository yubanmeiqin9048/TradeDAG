from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from threading import Event
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import (
    FRAMEWORK_VERSION,
    PLUGIN_MANIFEST_NAME,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginContext,
    PluginDescriptor,
    PluginManifest,
)
from tradedag_sdk.market import MARKET_API_VERSION
from tradedag_sdk.sources import SOURCES_API_VERSION
from tradedag_sdk.terminal import TERMINAL_API_VERSION, ReconciliationEvidence, StopSignal

from tests.support.scenes import Clock as FakeClock
from tests.support.terminal_fake import Control, OfflinePlugin, OfflineTerminal, offline_descriptor
from tradedag.http import openapi_contract
from tradedag.kernel.types import ChangeTopic
from tradedag.platform.db import CONFIG_NAME, Settings, WorkbenchDatabase
from tradedag.platform.events import ChangeFeed
from tradedag.plugin_host import (
    CapabilityRegistry,
    CapabilitySpec,
    IsolatedPackageBackend,
    ManagedCapability,
    terminal_capability_spec,
)
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS

BASE = "http://127.0.0.1:9001"


def _desc(
    plugin_cls: type[Plugin],
    *,
    plugin_id: str,
    name: str,
    version: str = "1.0.0",
    capabilities: dict[str, int],
    framework_version: int = FRAMEWORK_VERSION,
    dependencies: tuple[str, ...] = (),
) -> PluginDescriptor:
    return PluginDescriptor(
        manifest=PluginManifest(
            plugin_id=plugin_id,
            name=name,
            version=version,
            framework_version=framework_version,
            requires_python=">=3.14",
            capabilities=capabilities,
            dependencies=dependencies,
        ),
        plugin_class=plugin_cls,
    )


def _install_pkg_plugin(
    backend: IsolatedPackageBackend,
    src_root: Path,
    plugin_id: str,
    init_source: str,
    *,
    name: str,
    version: str = "1.0.0",
    framework_version: int = FRAMEWORK_VERSION,
    capabilities: str,
    dependencies: str = "",
    extra_files: dict[str, str] | None = None,
) -> Path:
    plugin_dir = src_root / f"tradedag-{plugin_id}"
    pkg_mod = f"pkg_{plugin_id}"
    pkg_dir = plugin_dir / pkg_mod
    pkg_dir.mkdir(parents=True, exist_ok=True)
    lines = [
        "[project]",
        f'name = "tradedag-{plugin_id}"',
        f'version = "{version}"',
        'requires-python = ">=3.14"',
    ]
    if dependencies:
        lines.append(f"dependencies = {dependencies}")
    lines.extend(
        [
            "",
            '[project.entry-points."tradedag.plugins"]',
            f'{plugin_id} = "{pkg_mod}:Plugin"',
            "",
            "[tool.tradedag]",
            f'plugin_id = "{plugin_id}"',
            f'name = "{name}"',
            f"framework_version = {framework_version}",
            "",
            "[tool.tradedag.capabilities]",
            capabilities,
        ]
    )
    (plugin_dir / PLUGIN_MANIFEST_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    (pkg_dir / "__init__.py").write_text(init_source, encoding="utf-8")
    for rel_name, content in (extra_files or {}).items():
        (pkg_dir / rel_name).write_text(content, encoding="utf-8")
    backend.install(plugin_dir, editable=False)
    return plugin_dir


class FakeSourcesCap(ABC):
    @abstractmethod
    def tag(self) -> str: ...


class FakeMarketCap(ABC):
    @abstractmethod
    def tag(self) -> str: ...


def _test_registry() -> CapabilityRegistry:
    return CapabilityRegistry(
        (
            terminal_capability_spec(),
            CapabilitySpec(
                capability_id="sources",
                name="选股来源",
                api_version=SOURCES_API_VERSION,
                selection="multiple",
                interface=FakeSourcesCap,
                wrap=lambda _pid, cap, _clock: ManagedCapability(value=cap, drain=lambda: None),
            ),
            CapabilitySpec(
                capability_id="market",
                name="行情来源",
                api_version=MARKET_API_VERSION,
                selection="single",
                interface=FakeMarketCap,
                wrap=lambda _pid, cap, _clock: ManagedCapability(value=cap, drain=lambda: None),
            ),
        )
    )


def _client(app: Any) -> TestClient:
    return TestClient(
        app,
        base_url=BASE + "/api/workbench/",
        client=("127.0.0.1", 3214),
        headers={"Origin": BASE},
    )


def test_list_plugins_exposes_states_capabilities_and_import_failure_dependencies(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    plugins_dir = tmp_path / "plugins_src"
    backend = IsolatedPackageBackend(tmp_path / "site")

    _install_pkg_plugin(
        backend,
        plugins_dir,
        "combo",
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin as BasePlugin

class Plugin(BasePlugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (ConfigField("host", "地址", "text", "服务地址", default="https://ok.invalid"),)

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
        name="全能插件",
        version="2.0.0",
        capabilities=f"terminal = {TERMINAL_API_VERSION}\nsources = {SOURCES_API_VERSION}\nmarket = {MARKET_API_VERSION}",
        dependencies='["demo-sdk>=1.0"]',
    )

    _install_pkg_plugin(
        backend,
        plugins_dir,
        "broken_dep",
        'raise ModuleNotFoundError("RAW_SECRET_IMPORT_ERR: missing_pkg")\n',
        name="缺依赖插件",
        version="1.0.0",
        capabilities=f"market = {MARKET_API_VERSION}",
        dependencies='["missing-pkg>=2.0", "extra-lib"]',
    )

    _install_pkg_plugin(
        backend,
        plugins_dir,
        "old_fw",
        'raise AssertionError("incompatible plugin must not be imported")\n',
        name="旧框架插件",
        version="0.5.0",
        framework_version=99,
        capabilities=f"sources = {SOURCES_API_VERSION}",
        dependencies='["legacy-pkg"]',
    )

    db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    settings.set_single_selection("market", "ghost")

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_state_root=tmp_path / "state",
            package_backend=backend,
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        reply = http.get("plugins")
        assert reply.status_code == 200
        body = reply.json()
        assert "restart_required" not in body
        assert body["directory_error"] is None

        by_id = {item["plugin_id"]: item for item in body["plugins"]}
        assert set(by_id) == {"broken_dep", "combo", "ghost", "old_fw"}

        combo = by_id["combo"]
        assert combo["name"] == "全能插件"
        assert combo["version"] == "2.0.0"
        assert combo["framework_version"] == FRAMEWORK_VERSION
        assert combo["state"] == "unselected"
        assert combo["dependencies"] == ["demo-sdk>=1.0"]
        assert combo["configurable"] is True
        combo_caps = {cap["capability_id"]: cap for cap in combo["capabilities"]}
        assert combo_caps["sources"]["declared_version"] == SOURCES_API_VERSION
        assert combo_caps["sources"]["state"] == "unselected"
        assert combo_caps["market"]["declared_version"] == MARKET_API_VERSION
        assert combo_caps["terminal"]["declared_version"] == TERMINAL_API_VERSION

        broken = by_id["broken_dep"]
        assert broken["state"] == "load_failed"
        assert broken["reason"] and "RAW_SECRET_IMPORT_ERR" not in broken["reason"]
        assert broken["dependencies"] == ["missing-pkg>=2.0", "extra-lib"]
        assert broken["configurable"] is False

        old_fw = by_id["old_fw"]
        assert old_fw["state"] == "incompatible"
        assert old_fw["framework_version"] == 99
        assert old_fw["dependencies"] == ["legacy-pkg"]
        assert old_fw["configurable"] is False
        assert old_fw["capabilities"][0]["state"] == "incompatible"

        ghost = by_id["ghost"]
        assert ghost["state"] == "not_found"
        assert ghost["configurable"] is False
        assert ghost["capabilities"][0]["capability_id"] == "market"
        assert ghost["capabilities"][0]["selected"] is True
        assert ghost["capabilities"][0]["state"] == "unavailable"

        caps = {cap["capability_id"]: cap for cap in body["capabilities"]}
        assert set(caps) == {"terminal", "sources", "market"}
        assert caps["terminal"]["selection"] == "single"
        assert caps["terminal"]["active_selection"] == []
        assert caps["terminal"]["configured_selection"] == []
        assert caps["terminal"]["plugin_state"] == "unselected"
        assert caps["terminal"]["service_state"] == "limited"
        assert caps["sources"]["selection"] == "multiple"
        assert caps["sources"]["active_selection"] == []
        assert caps["market"]["selection"] == "single"
        assert caps["market"]["active_selection"] == ["ghost"]
        assert caps["market"]["configured_selection"] == ["ghost"]
        assert caps["market"]["plugin_state"] == "unavailable"
        assert caps["market"]["service_state"] == "limited"


class _DualCapabilityPlugin(Plugin):
    seen_configs: ClassVar[list[dict[str, ConfigValue]]] = []

    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (
            ConfigField("endpoint", "接口地址", "text", "须以 https:// 开头", default="https://default.invalid"),
            ConfigField("work_dir", "工作目录", "path", "可选目录", required=False),
            ConfigField("timeout", "超时秒数", "integer", "正整数秒", default=5),
            ConfigField("use_gzip", "启用压缩", "boolean", "开启 gzip", default=True),
            ConfigField("mode", "模式", "choice", "运行模式", choices=("fast", "safe"), default="fast"),
            ConfigField("token", "访问令牌", "secret", "私密令牌", required=True),
        )

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        endpoint = str(config["endpoint"])
        token = str(config["token"])
        if not endpoint.startswith("https://"):
            raise ValueError(f"bad endpoint={endpoint} token={token}")
        if int(config["timeout"]) <= 0:
            raise ValueError(f"bad timeout with token={token}")
        return dict(config)

    def start(self) -> None:
        type(self).seen_configs.append(dict(self.config))

    def capability(self, capability_id: str) -> object | None:
        if capability_id == "sources":

            class _Src(FakeSourcesCap):
                def tag(self) -> str:
                    return "dual-src"

            return _Src()
        if capability_id == "market":

            class _Mkt(FakeMarketCap):
                def tag(self) -> str:
                    return "dual-mkt"

            return _Mkt()
        return None

    def close(self) -> None:
        return None


def _dual_desc(plugin_cls: type[Plugin] = _DualCapabilityPlugin) -> PluginDescriptor:
    return _desc(
        plugin_cls,
        plugin_id="dual",
        name="双能力插件",
        version="1.1.0",
        capabilities={"sources": SOURCES_API_VERSION, "market": MARKET_API_VERSION},
        dependencies=("dual-sdk>=1.0",),
    )


def test_plugin_config_read_validate_save_for_unselected_multi_capability_plugin(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    broken_backend = IsolatedPackageBackend(tmp_path / "broken_site")
    _install_pkg_plugin(
        broken_backend,
        tmp_path / "broken_src",
        "broken",
        'raise RuntimeError("boom")\n',
        name="损坏插件",
        capabilities=f"market = {MARKET_API_VERSION}",
    )

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(_dual_desc(),),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert http.get("plugins/nonexistent/config").status_code == 404
        assert http.put("plugins/nonexistent/config", json={"values": {}}).status_code == 404

        initial = http.get("plugins/dual/config")
        assert initial.status_code == 200
        cfg = initial.json()
        assert cfg["plugin_id"] == "dual"
        assert cfg["name"] == "双能力插件"
        assert [f["key"] for f in cfg["fields"]] == ["endpoint", "work_dir", "timeout", "use_gzip", "mode", "token"]
        assert cfg["values"] == {
            "endpoint": "https://default.invalid",
            "timeout": 5,
            "use_gzip": True,
            "mode": "fast",
        }
        assert "token" not in cfg["values"]
        assert cfg["secrets"] == {"token": False}
        assert "restart_required" not in cfg

        bad = http.put(
            "plugins/dual/config",
            json={"values": {"endpoint": "http://bad.invalid", "token": "SECRET_DO_NOT_ECHO"}},
        )
        assert bad.status_code == 422
        assert bad.json()["code"] == "invalid"
        assert "SECRET_DO_NOT_ECHO" not in bad.text
        assert "http://bad.invalid" not in bad.text

        extra = http.put(
            "plugins/dual/config",
            json={"values": {"endpoint": "https://ok.invalid", "token": "SECRET_DO_NOT_ECHO"}, "extra": 1},
        )
        assert extra.status_code == 422
        assert "SECRET_DO_NOT_ECHO" not in extra.text

        saved = http.put(
            "plugins/dual/config",
            json={
                "values": {
                    "endpoint": "https://api.example.invalid",
                    "timeout": 12,
                    "use_gzip": False,
                    "mode": "safe",
                    "token": "TOP_SECRET_VALUE",
                }
            },
        )
        assert saved.status_code == 200
        assert "TOP_SECRET_VALUE" not in saved.text
        saved_body = saved.json()
        assert saved_body["values"] == {
            "endpoint": "https://api.example.invalid",
            "timeout": 12,
            "use_gzip": False,
            "mode": "safe",
        }
        assert "token" not in saved_body["values"]
        assert saved_body["secrets"] == {"token": True}

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(_dual_desc(),),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        reloaded = http.get("plugins/dual/config")
        assert reloaded.status_code == 200
        assert "TOP_SECRET_VALUE" not in reloaded.text
        assert reloaded.json()["values"]["endpoint"] == "https://api.example.invalid"
        assert reloaded.json()["secrets"] == {"token": True}

    with (
        open_workbench(
            tmp_path / "broken_data",
            port=9001,
            clock=FakeClock(),
            plugin_state_root=tmp_path / "broken_state",
            package_backend=broken_backend,
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert http.get("plugins/broken/config").status_code == 422
        assert http.put("plugins/broken/config", json={"values": {}}).status_code == 422


def test_secret_preserved_on_omit_or_empty_and_cleared_only_explicitly(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    settings.save_plugin_config("dual", {"endpoint": "https://a.invalid", "token": "ORIGINAL_SECRET"})
    settings.set_single_selection("market", "dual")
    _DualCapabilityPlugin.seen_configs = []

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(_dual_desc(),),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert _DualCapabilityPlugin.seen_configs[-1]["token"] == "ORIGINAL_SECRET"

        omitted = http.put("plugins/dual/config", json={"values": {"endpoint": "https://b.invalid"}})
        assert omitted.status_code == 200
        assert "ORIGINAL_SECRET" not in omitted.text
        assert omitted.json()["secrets"] == {"token": True}
        assert "restart_required" not in omitted.json()
        assert _DualCapabilityPlugin.seen_configs[-1]["endpoint"] == "https://b.invalid"
        assert _DualCapabilityPlugin.seen_configs[-1]["token"] == "ORIGINAL_SECRET"

        empty = http.put("plugins/dual/config", json={"values": {"endpoint": "https://c.invalid", "token": ""}})
        assert empty.status_code == 200
        assert "ORIGINAL_SECRET" not in empty.text
        assert empty.json()["secrets"] == {"token": True}
        assert _DualCapabilityPlugin.seen_configs[-1]["endpoint"] == "https://c.invalid"
        assert _DualCapabilityPlugin.seen_configs[-1]["token"] == "ORIGINAL_SECRET"

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(_dual_desc(),),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert _DualCapabilityPlugin.seen_configs[-1]["endpoint"] == "https://c.invalid"
        assert _DualCapabilityPlugin.seen_configs[-1]["token"] == "ORIGINAL_SECRET"

        assert http.delete("plugins/dual/secrets/endpoint").status_code == 422
        assert http.delete("plugins/dual/secrets/missing_key").status_code == 422
        assert http.delete("plugins/nonexistent/secrets/token").status_code == 404

        cleared = http.delete("plugins/dual/secrets/token")
        assert cleared.status_code == 200
        assert cleared.json()["secrets"] == {"token": False}
        assert "restart_required" not in cleared.json()
        dual_now = next(item for item in http.get("plugins").json()["plugins"] if item["plugin_id"] == "dual")
        assert dual_now["state"] == "pending_config"

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(_dual_desc(),),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        dual = next(item for item in http.get("plugins").json()["plugins"] if item["plugin_id"] == "dual")
        assert dual["state"] == "pending_config"
        assert http.get("plugins/dual/config").json()["secrets"] == {"token": False}


def test_capability_selection_single_and_multiple_restart_and_single_instance(tmp_path: Path) -> None:
    events: list[str] = []

    class TrackedDual(_DualCapabilityPlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context)
            events.append("init:dual")

        def start(self) -> None:
            super().start()
            events.append("start:dual")

        def close(self) -> None:
            events.append("close:dual")

    class SourceOnly(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            events.append("start:src_only")

        def capability(self, capability_id: str) -> object | None:
            if capability_id == "sources":

                class _Src(FakeSourcesCap):
                    def tag(self) -> str:
                        return "src-only"

                return _Src()
            return None

        def close(self) -> None:
            events.append("close:src_only")

    src_only_desc = _desc(
        SourceOnly, plugin_id="src_only", name="纯选股来源", capabilities={"sources": SOURCES_API_VERSION}
    )

    data_dir = tmp_path / "data"
    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(_dual_desc(TrackedDual), src_only_desc),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert (
            http.put(
                "plugins/dual/config", json={"values": {"endpoint": "https://ok.invalid", "token": "t"}}
            ).status_code
            == 200
        )

        assert http.put("plugins/capabilities/unknown", json={"plugin_id": "dual"}).status_code == 404
        assert http.put("plugins/capabilities/market", json={"plugin_ids": ["dual"]}).status_code == 422
        assert http.put("plugins/capabilities/market", json={}).status_code == 422
        assert (
            http.put("plugins/capabilities/market", json={"plugin_id": "dual", "plugin_ids": ["dual"]}).status_code
            == 422
        )
        assert http.put("plugins/capabilities/market", json={"plugin_id": "src_only"}).status_code == 422
        assert http.put("plugins/capabilities/market", json={"plugin_id": "missing"}).status_code == 422

        selected_market = http.put("plugins/capabilities/market", json={"plugin_id": "dual"})
        assert selected_market.status_code == 200
        assert selected_market.json()["active_selection"] == ["dual"]
        assert selected_market.json()["configured_selection"] == ["dual"]
        assert selected_market.json()["plugin_state"] == "available"
        assert "restart_required" not in selected_market.json()

        cleared_market = http.put("plugins/capabilities/market", json={"plugin_id": None})
        assert cleared_market.status_code == 200
        assert cleared_market.json()["active_selection"] == []
        assert cleared_market.json()["configured_selection"] == []
        assert cleared_market.json()["plugin_state"] == "unselected"

        assert http.put("plugins/capabilities/market", json={"plugin_id": "dual"}).status_code == 200

        assert http.put("plugins/capabilities/sources", json={"plugin_id": "src_only"}).status_code == 422
        selected_sources = http.put("plugins/capabilities/sources", json={"plugin_ids": ["dual", "src_only", "dual"]})
        assert selected_sources.status_code == 200
        assert selected_sources.json()["active_selection"] == ["dual", "src_only"]
        assert selected_sources.json()["configured_selection"] == ["dual", "src_only"]
        assert selected_sources.json()["plugin_state"] == "available"

        cleared_sources = http.put("plugins/capabilities/sources", json={"plugin_ids": []})
        assert cleared_sources.status_code == 200
        assert cleared_sources.json()["active_selection"] == []
        assert cleared_sources.json()["configured_selection"] == []

        assert http.put("plugins/capabilities/sources", json={"plugin_ids": ["dual", "src_only"]}).status_code == 200

    events.clear()
    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(_dual_desc(TrackedDual), src_only_desc),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        overview = http.get("plugins").json()
        assert "restart_required" not in overview
        caps = {cap["capability_id"]: cap for cap in overview["capabilities"]}
        assert caps["market"]["active_selection"] == ["dual"]
        assert caps["market"]["configured_selection"] == ["dual"]
        assert caps["market"]["plugin_state"] == "available"
        assert caps["sources"]["active_selection"] == ["dual", "src_only"]
        assert caps["sources"]["configured_selection"] == ["dual", "src_only"]
        assert caps["sources"]["plugin_state"] == "available"
        assert events.count("init:dual") == 1
        assert events.count("start:dual") == 1
        assert events.count("start:src_only") == 1

    assert events.count("close:dual") == 1
    assert events.count("close:src_only") == 1


def test_multiple_capability_selection_keeps_configured_missing_plugin(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    settings = Settings(
        replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    )
    settings.set_multiple_selection("sources", ("missing",))

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(_dual_desc(),),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        path = "plugins/capabilities/sources"
        assert http.put(path, json={"plugin_ids": ["missing", "dual"]}).status_code == 422
        assert (
            http.put(
                "plugins/dual/config", json={"values": {"endpoint": "https://ok.invalid", "token": "t"}}
            ).status_code
            == 200
        )
        response = http.put(path, json={"plugin_ids": ["missing", "dual"]})
        assert response.status_code == 200
        assert response.json()["configured_selection"] == ["missing", "dual"]
        assert response.json()["active_selection"] == ["missing", "dual"]
        assert http.put(path, json={"plugin_ids": ["missing", "dual", "unknown"]}).status_code == 422
        overview = http.get("plugins").json()
        sources = next(cap for cap in overview["capabilities"] if cap["capability_id"] == "sources")
        assert sources["configured_selection"] == ["missing", "dual"]
        assert http.put(path, json={"plugin_ids": ["dual"]}).status_code == 200
        assert http.put(path, json={"plugin_ids": ["missing", "dual"]}).status_code == 422


def test_status_aggregates_capabilities_and_distinguishes_plugin_available_from_external_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    control = Control(clock)
    fail_terminal_read = False
    read_started, allow_read = Event(), Event()

    class ToggleTerminal(OfflineTerminal):
        def reconciliation(
            self,
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> ReconciliationEvidence:
            read_started.set()
            assert allow_read.wait(5), "测试未释放终端读取"
            if fail_terminal_read:
                raise RuntimeError("terminal disconnected")
            return super().reconciliation(start_date, end_date, deadline, stop=stop)

    class TermPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=control)

        def start(self) -> None:
            self._terminal = ToggleTerminal(self.config, self.context.clock, control=control)

    class StartFailMarket(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            raise RuntimeError("RAW_START_SECRET")

        def capability(self, capability_id: str) -> object | None:
            return None

        def close(self) -> None:
            return None

    class StartFailSource(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            raise RuntimeError("RAW_SOURCE_SECRET")

        def capability(self, capability_id: str) -> object | None:
            return None

        def close(self) -> None:
            return None

    unselected_dir = tmp_path / "unselected"
    with (
        open_workbench(
            unselected_dir,
            port=9001,
            clock=clock,
            plugins=(offline_descriptor(TermPlugin), _dual_desc()),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        rows = {row["service"]: row for row in http.get("status").json()}
        assert set(rows) == {"sources", "market", "terminal", "advice", "calendar", "scheduler", "reconciliation"}
        for cap_id in ("sources", "market", "terminal"):
            assert rows[cap_id]["state"] == "limited"
            assert rows[cap_id]["plugin_state"] == "unselected"
        assert rows["calendar"]["plugin_state"] is None
        assert http.get("connections").status_code == 404

    active_dir = tmp_path / "active"
    db = replace(WorkbenchDatabase.initialize(active_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings = Settings(db)
    settings.save_plugin_config("xiadan", {"path": str(tmp_path / "xiadan.exe"), "account_id": "test"})
    settings.set_single_selection("terminal", "xiadan")
    settings.save_plugin_config("dual", {"endpoint": "https://ok.invalid", "token": "t"})
    settings.set_single_selection("market", "dual")
    settings.set_multiple_selection("sources", ["dual"])

    feed = ChangeFeed()
    published: list[tuple[ChangeTopic, ...]] = []
    original_publish = feed.publish

    def record_publish(topics: tuple[ChangeTopic, ...]) -> None:
        published.append(topics)
        original_publish(topics)

    monkeypatch.setattr(feed, "publish", record_publish)

    with (
        open_workbench(
            active_dir,
            port=9001,
            clock=clock,
            plugins=(offline_descriptor(TermPlugin), _dual_desc()),
            capabilities=_test_registry(),
            change_feed=feed,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        try:
            assert read_started.wait(3), "启动未发起终端核对"
            rows = {row["service"]: row for row in http.get("status").json()}
            for cap_id in ("sources", "market", "terminal"):
                assert rows[cap_id]["plugin_state"] == "available"
                assert rows[cap_id]["state"] == "unknown"
                assert rows[cap_id]["checked_at"] is None
        finally:
            allow_read.set()

        connected = http.post("terminal/connect")
        assert connected.status_code == 200
        rows = {row["service"]: row for row in http.get("status").json()}
        assert rows["terminal"]["plugin_state"] == "available"
        assert rows["terminal"]["state"] == "available"
        assert rows["terminal"]["checked_at"] == connected.json()["checked_at"] is not None

        fail_terminal_read = True
        assert http.post("terminal/connect").status_code == 503
        rows = {row["service"]: row for row in http.get("status").json()}
        assert rows["terminal"]["plugin_state"] == "available"
        assert rows["terminal"]["state"] == "failed"
        assert rows["terminal"]["checked_at"] is not None
        terminal = next(c for c in http.get("plugins").json()["capabilities"] if c["capability_id"] == "terminal")
        assert terminal["plugin_state"] == "available"
        assert (terminal["service_state"], terminal["reason"], terminal["checked_at"]) == (
            rows["terminal"]["state"],
            rows["terminal"]["reason"],
            rows["terminal"]["checked_at"],
        )

        plugins = {item["plugin_id"]: item for item in http.get("plugins").json()["plugins"]}
        assert plugins["xiadan"]["state"] == "available"

        published.clear()
        assert http.put("plugins/capabilities/market", json={"plugin_id": None}).status_code == 200
        assert any("status" in topics for topics in published)
        rows = {row["service"]: row for row in http.get("status").json()}
        assert rows["market"]["state"] == "limited"

    degraded_dir = tmp_path / "degraded"
    db2 = replace(WorkbenchDatabase.initialize(degraded_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    settings2 = Settings(db2)
    settings2.save_plugin_config("dual", {"endpoint": "https://ok.invalid", "token": "t"})
    settings2.set_single_selection("market", "bad_market")
    settings2.set_multiple_selection("sources", ["dual", "bad_source"])

    with (
        open_workbench(
            degraded_dir,
            port=9001,
            clock=clock,
            plugins=(
                _dual_desc(),
                _desc(
                    StartFailMarket,
                    plugin_id="bad_market",
                    name="启动失败行情",
                    capabilities={"market": MARKET_API_VERSION},
                    dependencies=("market-dep>=3.0",),
                ),
                _desc(
                    StartFailSource,
                    plugin_id="bad_source",
                    name="启动失败来源",
                    capabilities={"sources": SOURCES_API_VERSION},
                    dependencies=("src-dep>=1.0",),
                ),
            ),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        rows = {row["service"]: row for row in http.get("status").json()}
        assert rows["market"]["plugin_state"] == "unavailable"
        assert rows["market"]["state"] == "limited"
        assert "RAW_START_SECRET" not in (rows["market"]["reason"] or "")
        assert rows["sources"]["plugin_state"] == "partial"
        assert rows["sources"]["state"] == "limited"

        plugins = {item["plugin_id"]: item for item in http.get("plugins").json()["plugins"]}
        assert plugins["bad_source"]["state"] == "start_failed"
        assert plugins["bad_source"]["dependencies"] == ["src-dep>=1.0"]
        assert "RAW_SOURCE_SECRET" not in (plugins["bad_source"]["reason"] or "")


def test_reexported_plugin_import_failure_preserves_dependencies_and_openapi_has_chinese_descriptions(
    tmp_path: Path,
) -> None:
    plugins_dir = tmp_path / "plugins_src"
    backend = IsolatedPackageBackend(tmp_path / "site")
    _install_pkg_plugin(
        backend,
        plugins_dir,
        "reexport_fail",
        "from .impl import CustomPlugin as Plugin\n",
        name="子模块失败插件",
        capabilities=f"market = {MARKET_API_VERSION}",
        dependencies='["submod-dep>=3.1"]',
        extra_files={"impl.py": 'raise ImportError("PRIVATE_SUBMODULE_TOKEN")\n'},
    )

    with (
        open_workbench(
            tmp_path / "data",
            port=9001,
            clock=FakeClock(),
            plugin_state_root=tmp_path / "state",
            package_backend=backend,
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        item = next(p for p in http.get("plugins").json()["plugins"] if p["plugin_id"] == "reexport_fail")
        assert item["state"] == "load_failed"
        assert item["dependencies"] == ["submod-dep>=3.1"]
        assert "PRIVATE_SUBMODULE_TOKEN" not in (item["reason"] or "")

    schema = openapi_contract()
    paths = schema["paths"]
    assert "get" in paths["/api/workbench/plugins"]
    assert "post" in paths["/api/workbench/plugins/install/preview"]
    assert "post" in paths["/api/workbench/plugins/install"]
    assert "delete" in paths["/api/workbench/plugins/notices"]
    assert "/api/workbench/plugins/install/local/preview" not in paths
    assert "/api/workbench/plugins/install/local" not in paths
    assert "get" in paths["/api/workbench/plugins/{plugin_id}/config"]
    assert "put" in paths["/api/workbench/plugins/{plugin_id}/config"]
    assert "delete" in paths["/api/workbench/plugins/{plugin_id}/secrets/{field_key}"]
    assert "put" in paths["/api/workbench/plugins/capabilities/{capability_id}"]

    models = schema["components"]["schemas"]
    for model_name in (
        "PluginCapabilityView",
        "PluginView",
        "CapabilitySummaryView",
        "PluginsOverview",
        "PluginConfigFieldView",
        "PluginConfigView",
        "PluginConfigUpdate",
        "LocalPluginInstallRequest",
        "PluginInstallCapabilityView",
        "PluginInstallPreview",
        "SingleCapabilitySelection",
        "MultipleCapabilitySelection",
        "ServiceStatus",
    ):
        props = models[model_name]["properties"]
        assert props, f"{model_name} 应包含字段定义"
        for prop_name, prop_schema in props.items():
            assert prop_schema.get("description"), f"{model_name}.{prop_name} 缺少中文 description"


@pytest.mark.parametrize(
    "corrupt_entry",
    [
        {"endpoint": [], "token": "TOP_SECRET_CANARY"},
        "not-a-dict",
    ],
)
def test_open_workbench_isolates_corrupt_single_plugin_config_and_allows_api_repair(
    tmp_path: Path, corrupt_entry: object
) -> None:
    class HealthySource(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            if capability_id == "sources":

                class _Src(FakeSourcesCap):
                    def tag(self) -> str:
                        return "ok"

                return _Src()
            return None

        def close(self) -> None:
            return None

    data_dir = tmp_path / "data"
    db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    config_path = db.directory / CONFIG_NAME
    doc = json.loads(config_path.read_text(encoding="utf-8"))
    doc["capabilities"] = {"market": "dual", "sources": ["healthy_src"]}
    doc["plugins"] = {"dual": corrupt_entry, "healthy_src": {}}
    config_path.write_text(json.dumps(doc), encoding="utf-8")

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(
                _dual_desc(),
                _desc(
                    HealthySource,
                    plugin_id="healthy_src",
                    name="健康来源",
                    capabilities={"sources": SOURCES_API_VERSION},
                ),
            ),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        overview = http.get("plugins").json()
        by_id = {item["plugin_id"]: item for item in overview["plugins"]}
        assert by_id["dual"]["state"] == "invalid_config"
        assert "TOP_SECRET_CANARY" not in (by_id["dual"]["reason"] or "")
        assert by_id["healthy_src"]["state"] == "available"

        cfg_reply = http.get("plugins/dual/config")
        assert cfg_reply.status_code == 200
        cfg_body = cfg_reply.json()
        assert cfg_body["values"]["endpoint"] == "https://default.invalid"
        assert cfg_body["values"]["timeout"] == 5
        assert "restart_required" not in cfg_body

        put_reply = http.put(
            "plugins/dual/config",
            json={
                "values": {
                    "endpoint": "https://repaired.invalid",
                    "timeout": 10,
                    "use_gzip": True,
                    "mode": "fast",
                    "token": "NEW_TOKEN",
                }
            },
        )
        assert put_reply.status_code == 200
        repaired = put_reply.json()
        assert repaired["values"]["endpoint"] == "https://repaired.invalid"
        assert repaired["secrets"]["token"] is True
        by_id_after = {item["plugin_id"]: item for item in http.get("plugins").json()["plugins"]}
        assert by_id_after["dual"]["state"] == "available"


def test_plugins_api_reports_close_failed_when_startup_cleanup_close_fails(tmp_path: Path) -> None:
    class _StartAndCloseFail(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            raise RuntimeError("RAW_START_FAIL")

        def capability(self, capability_id: str) -> object | None:
            return None

        def close(self) -> None:
            raise RuntimeError("RAW_CLOSE_FAIL")

    data_dir = tmp_path / "data"
    db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    Settings(db).set_single_selection("market", "broken_close")

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(
                _desc(
                    _StartAndCloseFail,
                    plugin_id="broken_close",
                    name="启动清理失败插件",
                    capabilities={"market": MARKET_API_VERSION},
                ),
            ),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        plugins = {item["plugin_id"]: item for item in http.get("plugins").json()["plugins"]}
        assert plugins["broken_close"]["state"] == "close_failed"
        assert "RAW_START_FAIL" not in (plugins["broken_close"]["reason"] or "")
        assert "RAW_CLOSE_FAIL" not in (plugins["broken_close"]["reason"] or "")


def test_plugins_api_repairing_corrupt_int_bool_and_null_zero_field_config_marks_restart_required(
    tmp_path: Path,
) -> None:
    class _ZeroFieldSource(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            if capability_id == "sources":

                class _Src(FakeSourcesCap):
                    def tag(self) -> str:
                        return "zero"

                return _Src()
            return None

        def close(self) -> None:
            return None

    data_dir = tmp_path / "data"
    db = replace(WorkbenchDatabase.initialize(data_dir, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    config_path = db.directory / CONFIG_NAME
    doc = json.loads(config_path.read_text(encoding="utf-8"))
    doc["capabilities"] = {"market": "dual", "sources": ["zero_field_src"]}
    doc["plugins"] = {
        "dual": {
            "endpoint": "https://default.invalid",
            "timeout": 5,
            "use_gzip": 1,
            "mode": "fast",
            "token": "KEEP_SECRET",
        },
        "zero_field_src": None,
    }
    config_path.write_text(json.dumps(doc), encoding="utf-8")

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugins=(
                _dual_desc(),
                _desc(
                    _ZeroFieldSource,
                    plugin_id="zero_field_src",
                    name="零字段来源插件",
                    capabilities={"sources": SOURCES_API_VERSION},
                ),
            ),
            capabilities=_test_registry(),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        overview = http.get("plugins").json()
        by_id = {item["plugin_id"]: item for item in overview["plugins"]}
        assert by_id["dual"]["state"] == "invalid_config"
        assert by_id["zero_field_src"]["state"] == "invalid_config"

        dual_put = http.put(
            "plugins/dual/config",
            json={
                "values": {
                    "endpoint": "https://default.invalid",
                    "timeout": 5,
                    "use_gzip": True,
                    "mode": "fast",
                }
            },
        )
        assert dual_put.status_code == 200
        by_id_after = {item["plugin_id"]: item for item in http.get("plugins").json()["plugins"]}
        assert by_id_after["dual"]["state"] == "available"

        zero_get = http.get("plugins/zero_field_src/config")
        assert zero_get.status_code == 200
        assert zero_get.json()["fields"] == []
        assert zero_get.json()["values"] == {}
        assert "restart_required" not in zero_get.json()

        zero_put = http.put("plugins/zero_field_src/config", json={"values": {}})
        assert zero_put.status_code == 200
        by_id_final = {item["plugin_id"]: item for item in http.get("plugins").json()["plugins"]}
        assert by_id_final["zero_field_src"]["state"] == "available"
