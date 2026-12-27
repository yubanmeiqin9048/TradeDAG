from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app.plugin_api import (
    FRAMEWORK_VERSION,
    PLUGIN_MANIFEST_NAME,
    Bar,
    BookLevel,
    Clock,
    ConfigField,
    ConfigValue,
    History,
    InputSpec,
    Plugin,
    PluginConfigError,
    PluginContext,
    PluginDescriptor,
    PluginIncompatibleError,
    PluginLoadError,
    Problem,
    Quote,
    Rejected,
    Security,
    SecurityFacts,
    Stamp,
    StopSignal,
    SystemClock,
    check_plugin,
    load_plugin,
    load_plugin_descriptor,
    load_plugin_manifest,
    normalize_config,
    validate_manifest,
)
from app.plugin_api.terminal import (
    TERMINAL_API_VERSION,
    TERMINAL_CAPABILITY_ID,
    AccountEvidence,
    ActivityEvidence,
    ExternalOrderRef,
    OrderRequest,
    QueryEvidence,
    SendEvidence,
    SendGate,
    TerminalCapability,
    TerminalSecurity,
)
from execution_rules.session import TerminalCall, TerminalSession


class _SamplePlugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (
            ConfigField("endpoint", "地址", "text", "服务地址", default="https://example.invalid"),
            ConfigField("token", "令牌", "secret", "访问令牌", required=False),
            ConfigField("retries", "重试", "integer", "重试次数", default=2),
            ConfigField("enabled", "启用", "boolean", "是否启用", default=True),
            ConfigField("mode", "模式", "choice", "运行模式", choices=("fast", "safe"), default="fast"),
        )

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        endpoint = str(config["endpoint"]).strip()
        if not endpoint.startswith("https://"):
            raise ValueError("地址必须使用 https")
        updated = dict(config)
        updated["endpoint"] = endpoint
        return updated

    def start(self) -> None:
        return None

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None


def _write_manifest(
    plugin_dir: Path,
    *,
    plugin_id: str,
    name: str = "示例插件",
    version: str = "1.0.0",
    framework_version: int = 2,
    requires_python: str = ">=3.14",
    capabilities: dict[str, int] | None = None,
    dependencies: list[str] | None = None,
    extra: str = "",
    package_name: str | None = None,
    entry_point: str | None = None,
    repository_url: str | None = None,
) -> Path:
    pkg_mod = f"pkg_{plugin_id.replace('-', '_').replace('.', '_')}"
    pkg_dir = plugin_dir / pkg_mod
    pkg_dir.mkdir(parents=True, exist_ok=True)
    caps = {"terminal": 2} if capabilities is None else capabilities
    lines = [
        "[project]",
        f'name = "{package_name or f"tradedag-{plugin_id}"}"',
        f'version = "{version}"',
        f'requires-python = "{requires_python}"',
    ]
    if dependencies is not None:
        dep_items = ", ".join(f'"{item}"' for item in dependencies)
        lines.append(f"dependencies = [{dep_items}]")
    if repository_url is not None:
        lines.extend(["", "[project.urls]", f'Repository = "{repository_url}"'])
    lines.extend(
        [
            "",
            '[project.entry-points."tradedag.plugins"]',
            f'{plugin_id} = "{entry_point or f"{pkg_mod}:Plugin"}"',
            "",
            "[tool.tradedag]",
            f'plugin_id = "{plugin_id}"',
            f'name = "{name}"',
            f"framework_version = {framework_version}",
        ]
    )
    if extra:
        lines.append(extra)
    lines.append("")
    lines.append("[tool.tradedag.capabilities]")
    for cap_id, cap_ver in caps.items():
        lines.append(f"{cap_id} = {cap_ver}")
    (plugin_dir / PLUGIN_MANIFEST_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return pkg_dir


def test_plugin_api_exports_contracts_and_versions() -> None:
    assert FRAMEWORK_VERSION == 2
    assert PLUGIN_MANIFEST_NAME == "pyproject.toml"
    assert TERMINAL_CAPABILITY_ID == "terminal"
    assert TERMINAL_API_VERSION == 2
    for legacy_attr in ("plugin_id", "name", "version", "framework_version", "capabilities", "dependencies"):
        assert not hasattr(Plugin, legacy_attr)
    clock: Clock = SystemClock()
    context = PluginContext(clock=clock)
    assert context.clock.now().tzinfo is not None
    assert context.clock.monotonic() >= 0
    for exported in (
        Security,
        Problem,
        Rejected,
        InputSpec,
        Stamp,
        BookLevel,
        Quote,
        Bar,
        History,
        SecurityFacts,
        StopSignal,
        PluginDescriptor,
    ):
        assert exported is not None


def test_load_plugin_manifest_validates_strict_v2_schema_without_importing_code(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins" / "custom-repo-folder"
    pkg_dir = _write_manifest(
        plugin_dir,
        plugin_id="alpha-1_ok",
        name="Alpha",
        version="2.1.0rc1",
        requires_python=">=3.14,<3.16",
        capabilities={"terminal": 2, "sources": 2},
        dependencies=[
            "pywinauto>=0.6.9,<0.7; sys_platform == 'win32'",
            "numpy>=2,<3",
            "pkg[extra]~=1.4.2; python_version >= '3.14' and os_name != 'java'",
        ],
        repository_url="https://user:secret@github.com/org/alpha.git",
    )
    import_marker = tmp_path / "imported.txt"
    (pkg_dir / "__init__.py").write_text(
        f'from pathlib import Path\nPath({str(import_marker)!r}).write_text("yes", encoding="utf-8")\n',
        encoding="utf-8",
    )

    manifest = load_plugin_manifest(plugin_dir)
    assert manifest.plugin_id == "alpha-1_ok"
    assert manifest.name == "Alpha"
    assert manifest.version == "2.1.0rc1"
    assert manifest.package_name == "tradedag-alpha-1_ok"
    assert manifest.entry_point == "pkg_alpha_1_ok:Plugin"
    assert manifest.repository_url == "https://github.com/org/alpha.git"
    assert manifest.framework_version == 2
    assert manifest.requires_python == ">=3.14,<3.16"
    assert dict(manifest.capabilities) == {"terminal": 2, "sources": 2}
    assert len(manifest.dependencies) == 3
    validate_manifest(manifest, python_version=(3, 14, 10))
    assert not import_marker.exists()

    with pytest.raises(PluginIncompatibleError):
        validate_manifest(manifest, python_version=(3, 13, 9))
    with pytest.raises(PluginIncompatibleError):
        validate_manifest(manifest, python_version=(3, 16, 0))
    with pytest.raises(PluginIncompatibleError):
        validate_manifest(manifest, capability_versions={"terminal": 3, "sources": 2})

    legacy_dir = tmp_path / "plugins" / "legacy_v1"
    legacy_dir.mkdir(parents=True)
    legacy_marker = tmp_path / "legacy_imported.txt"
    (legacy_dir / "__init__.py").write_text(
        f'from pathlib import Path\nPath({str(legacy_marker)!r}).write_text("imported", encoding="utf-8")\n',
        encoding="utf-8",
    )
    with pytest.raises(PluginLoadError, match="pyproject.toml"):
        load_plugin_manifest(legacy_dir)
    ok_legacy, msg_legacy = check_plugin(legacy_dir)
    assert ok_legacy is False
    assert "pyproject.toml" in msg_legacy
    assert not legacy_marker.exists()

    unknown_key_dir = tmp_path / "plugins" / "extra_key"
    _write_manifest(unknown_key_dir, plugin_id="extra_key", extra='unexpected = "value"')
    with pytest.raises(PluginLoadError):
        load_plugin_manifest(unknown_key_dir)

    bad_ver_dir = tmp_path / "plugins" / "bad_ver"
    _write_manifest(bad_ver_dir, plugin_id="bad_ver", version="not-a-version")
    with pytest.raises(PluginLoadError):
        load_plugin_manifest(bad_ver_dir)

    bad_id_dir = tmp_path / "plugins" / "bad.id"
    _write_manifest(bad_id_dir, plugin_id="bad.id")
    with pytest.raises(PluginLoadError):
        load_plugin_manifest(bad_id_dir)

    bad_dep_dir = tmp_path / "plugins" / "bad_dep"
    _write_manifest(bad_dep_dir, plugin_id="bad_dep", dependencies=["not valid dep!!!"])
    with pytest.raises(PluginLoadError):
        load_plugin_manifest(bad_dep_dir)

    bad_py_dir = tmp_path / "plugins" / "bad_py"
    _write_manifest(bad_py_dir, plugin_id="bad_py", requires_python=">=invalid")
    with pytest.raises(PluginLoadError):
        load_plugin_manifest(bad_py_dir)

    bool_fw_dir = tmp_path / "plugins" / "bool_fw"
    bool_fw_dir.mkdir(parents=True)
    (bool_fw_dir / PLUGIN_MANIFEST_NAME).write_text(
        '[project]\nname = "tradedag-bool"\nversion = "1.0.0"\nrequires-python = ">=3.14"\n'
        '[project.entry-points."tradedag.plugins"]\nbool_fw = "pkg_bool:Plugin"\n'
        '[tool.tradedag]\nplugin_id = "bool_fw"\nname = "Bool"\n'
        "framework_version = true\n\n[tool.tradedag.capabilities]\nterminal = 2\n",
        encoding="utf-8",
    )
    with pytest.raises(PluginLoadError):
        load_plugin_manifest(bool_fw_dir)


def test_normalize_config_applies_defaults_validates_types_and_runs_plugin_validator() -> None:
    normalized = normalize_config(_SamplePlugin, {"endpoint": "  https://api.example.invalid  ", "token": "s3cr3t"})
    assert normalized == {
        "endpoint": "https://api.example.invalid",
        "token": "s3cr3t",
        "retries": 2,
        "enabled": True,
        "mode": "fast",
    }

    with pytest.raises(PluginConfigError):
        normalize_config(_SamplePlugin, {"unknown": "x"})
    with pytest.raises(PluginConfigError):
        normalize_config(_SamplePlugin, {"retries": True})
    with pytest.raises(PluginConfigError):
        normalize_config(_SamplePlugin, {"mode": "invalid"})
    with pytest.raises(PluginConfigError):
        normalize_config(_SamplePlugin, {"endpoint": "http://insecure.invalid"})


def test_secret_field_cannot_declare_default() -> None:
    class BadSecretPlugin(_SamplePlugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (ConfigField("token", "令牌", "secret", "令牌", default="hardcoded"),)

    with pytest.raises(PluginLoadError):
        normalize_config(BadSecretPlugin, {})


def test_load_plugin_and_offline_check_never_call_start(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins" / "alpha"
    pkg_dir = _write_manifest(
        plugin_dir,
        plugin_id="alpha",
        name="Alpha",
        version="2.0.0",
        capabilities={"terminal": 2},
    )
    marker = tmp_path / "started.txt"
    (pkg_dir / "__init__.py").write_text(
        f"""from pathlib import Path
from app.plugin_api import ConfigField, ConfigValue, Plugin

class Plugin(Plugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (ConfigField("account_id", "账号", "text", "账号"),)

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        Path({str(marker)!r}).write_text("started", encoding="utf-8")

    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        encoding="utf-8",
    )

    loaded = load_plugin(plugin_dir)
    assert loaded.manifest.plugin_id == "alpha"
    assert loaded.manifest.version == "2.0.0"
    assert loaded.manifest.framework_version == 2
    config_file = tmp_path / "cfg.json"
    config_file.write_text('{"account_id": "10001"}', encoding="utf-8")
    ok, message = check_plugin(plugin_dir, config_path=config_file)
    assert ok is True
    assert "alpha" in message
    assert not marker.exists()

    bad_config = tmp_path / "bad.json"
    bad_config.write_text('{"account_id": "", "secret_leak": "TOP_SECRET_VALUE"}', encoding="utf-8")
    ok_bad, msg_bad = check_plugin(plugin_dir, config_path=bad_config)
    assert ok_bad is False
    assert "TOP_SECRET_VALUE" not in msg_bad


def test_load_plugin_distinguishes_framework_incompatibility_from_load_error(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "plugins" / "old_fw"
    pkg_dir = _write_manifest(
        plugin_dir,
        plugin_id="old_fw",
        name="Old",
        version="1.0.0",
        framework_version=99,
        capabilities={"terminal": 2},
    )
    import_marker = tmp_path / "old_fw_imported.txt"
    (pkg_dir / "__init__.py").write_text(
        f'from pathlib import Path\nPath({str(import_marker)!r}).write_text("imported", encoding="utf-8")\n',
        encoding="utf-8",
    )
    manifest = load_plugin_manifest(plugin_dir)
    assert manifest.framework_version == 99
    with pytest.raises(PluginIncompatibleError):
        load_plugin_descriptor(plugin_dir)
    assert not import_marker.exists()
    with pytest.raises(PluginIncompatibleError):
        load_plugin(plugin_dir)
    assert not import_marker.exists()


def test_managed_session_close_drains_without_closing_terminal_capability() -> None:
    class DummyTerminal(TerminalCapability):
        def __init__(self) -> None:
            self.closed_called = False

        @property
        def account_id(self) -> str:
            return "acc-01"

        def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
            raise NotImplementedError

        def activity(
            self,
            start_date: date,
            end_date: date,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> ActivityEvidence:
            raise NotImplementedError

        def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
            gate.dispatch(lambda: None)
            return SendEvidence("echo", ExternalOrderRef("acc-01", request.order_date, "0007"), "回显")

        def query(
            self,
            reference: ExternalOrderRef,
            deadline: datetime,
            *,
            stop: StopSignal | None = None,
        ) -> QueryEvidence:
            del reference, deadline, stop
            return QueryEvidence()

        def cancel(self, request: OrderRequest, reference: ExternalOrderRef, gate: SendGate) -> SendEvidence:
            del request, gate
            return SendEvidence("not_sent", reference, "未发")

        def close(self) -> None:
            self.closed_called = True

    clock = SystemClock()
    cap = DummyTerminal()
    session = TerminalSession(cap, clock)
    req = OrderRequest("acc-01", date(2026, 5, 6), TerminalSecurity("SH", "600001"), "buy", Decimal(10), 100)
    proof = session.send(req, TerminalCall(clock.now() + timedelta(seconds=1), 1.0))
    assert proof.status == "echo"
    assert proof.reference is not None and proof.reference.contract_number == "0007"
    session.close()
    assert cap.closed_called is False


def test_sources_capability_api_cli_and_default_registry(tmp_path: Path) -> None:
    from datetime import UTC
    from threading import Event, Thread

    from app.plugin_api.__main__ import main as cli_main
    from app.plugin_api.sources import (
        SOURCES_API_VERSION,
        SOURCES_CAPABILITY_ID,
        ObservedMember,
        SourceObservation,
        SourcesCapability,
        SourceStrategy,
    )
    from app.plugins import ManagedSourceReader, default_capability_registry

    assert SOURCES_CAPABILITY_ID == "sources"
    assert SOURCES_API_VERSION == 2

    spec = default_capability_registry().get("sources")
    assert spec is not None
    assert spec.api_version == 2
    assert spec.selection == "multiple"
    assert spec.interface is SourcesCapability

    started = Event()
    release = Event()
    saw_stop = Event()

    class BlockingSources(SourcesCapability):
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
            stop=None,
        ) -> SourceObservation:
            del as_of
            started.set()
            release.wait(timeout=2.0)
            if stop is not None and stop.is_set():
                saw_stop.set()
            return SourceObservation("complete", members=(Security("SZ", "000001"),), received_at=deadline)

    managed = ManagedSourceReader(BlockingSources())
    assert managed.strategies() == (SourceStrategy("s1", "策略一"),)
    now = datetime(2026, 11, 20, 9, 30, tzinfo=UTC)
    result_box: list[SourceObservation] = []
    worker = Thread(target=lambda: result_box.append(managed.read("s1", now.date(), now, now)))
    worker.start()
    assert started.wait(timeout=2.0)
    drained = Event()

    def do_drain() -> None:
        managed.drain()
        drained.set()

    drainer = Thread(target=do_drain)
    drainer.start()
    assert not drained.wait(timeout=0.05)
    release.set()
    drainer.join(timeout=2.0)
    worker.join(timeout=2.0)
    assert drained.is_set()
    assert saw_stop.is_set()
    assert len(result_box) == 1
    with pytest.raises(Rejected) as closed:
        managed.read("s1", now.date(), now, now)
    assert closed.value.problem.code == "read_failed"

    plugin_dir = tmp_path / "plugins" / "demo_src"
    pkg_dir = _write_manifest(
        plugin_dir,
        plugin_id="demo_src",
        name="示例来源",
        version="1.0.0",
        capabilities={SOURCES_CAPABILITY_ID: SOURCES_API_VERSION},
    )
    (pkg_dir / "__init__.py").write_text(
        """from app.plugin_api import ConfigField, ConfigValue, Plugin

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
        encoding="utf-8",
    )
    assert cli_main(["check", str(plugin_dir)]) == 0


def test_market_capability_exports_and_cli_check(tmp_path: Path) -> None:
    from app.plugin_api.__main__ import main as cli_main
    from app.plugin_api.market import (
        MARKET_API_VERSION,
        MARKET_CAPABILITY_ID,
        MarketCapability,
    )
    from app.plugin_api.market import StopSignal as MarketStopSignal

    assert MARKET_CAPABILITY_ID == "market"
    assert MARKET_API_VERSION == 5
    assert callable(MarketCapability.auction)
    assert MarketStopSignal is StopSignal
    assert {
        "quote",
        "quote_many",
        "facts",
        "facts_many",
        "history",
        "intraday_bars",
        "daily_bars_range",
        "capital_changes",
    } <= set(MarketCapability.__abstractmethods__)

    good_dir = tmp_path / "plugins" / "quote_demo"
    good_pkg = _write_manifest(
        good_dir,
        plugin_id="quote_demo",
        name="行情演示",
        version="1.0.0",
        capabilities={MARKET_CAPABILITY_ID: MARKET_API_VERSION},
    )
    (good_pkg / "__init__.py").write_text(
        """from app.plugin_api import ConfigField, ConfigValue, Plugin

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
        encoding="utf-8",
    )
    assert cli_main(["check", str(good_dir)]) == 0

    bad_dir = tmp_path / "plugins" / "quote_old"
    bad_pkg = _write_manifest(
        bad_dir,
        plugin_id="quote_old",
        name="旧行情",
        version="1.0.0",
        capabilities={"market": 99},
    )
    (bad_pkg / "__init__.py").write_text(
        """from app.plugin_api import ConfigField, ConfigValue, Plugin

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
        encoding="utf-8",
    )
    assert cli_main(["check", str(bad_dir)]) == 1


def test_host_internal_layers_do_not_depend_on_plugin_api_or_domain_services() -> None:
    import ast

    root = Path(__file__).resolve().parents[1]
    allowed_plugin_api_adapters = {
        Path("execution_rules/session.py"),
        Path("execution_rules/terminal.py"),
        Path("market/service.py"),
        Path("sources/publication.py"),
    }
    domain_packages = (
        "account",
        "backtest",
        "contracts",
        "execution_rules",
        "factors",
        "market",
        "portfolio",
        "scheduler",
        "sources",
        "storage",
    )
    for package in domain_packages:
        for file in sorted((root / package).rglob("*.py")):
            rel = file.relative_to(root)
            if rel in allowed_plugin_api_adapters:
                continue
            tree = ast.parse(file.read_text(encoding="utf-8"), filename=str(rel))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith("app.plugin_api"), f"{rel} 不应导入 {alias.name}"
                elif isinstance(node, ast.ImportFrom) and node.module is not None:
                    assert not node.module.startswith("app.plugin_api"), f"{rel} 不应导入 {node.module}"

    plugins_tree = ast.parse((root / "app" / "plugins.py").read_text(encoding="utf-8"), filename="app/plugins.py")
    forbidden_prefixes = (
        "account",
        "execution_rules",
        "factors",
        "market",
        "portfolio",
        "scheduler",
        "sources",
        "storage",
    )
    for node in ast.walk(plugins_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".", 1)[0] not in forbidden_prefixes, f"app/plugins.py 不应导入 {alias.name}"
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            assert node.module.split(".", 1)[0] not in forbidden_prefixes, f"app/plugins.py 不应导入 {node.module}"
