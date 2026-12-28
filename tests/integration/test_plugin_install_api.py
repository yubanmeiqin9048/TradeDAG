from __future__ import annotations

import base64
import io
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from tradedag_sdk import FRAMEWORK_VERSION, PLUGIN_MANIFEST_NAME
from tradedag_sdk.sources import SOURCES_API_VERSION

from tests.support.scenes import Clock as FakeClock
from tradedag.platform.db import Backups, Settings, WorkbenchDatabase
from tradedag.plugin_host import DependencyManager, IsolatedPackageBackend
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS

BASE = "http://127.0.0.1:9001"


def _client(app: Any) -> TestClient:
    return TestClient(
        app,
        base_url=BASE + "/api/workbench/",
        client=("127.0.0.1", 3214),
        headers={"Origin": BASE},
    )


def _write_local_plugin(
    root: Path,
    plugin_id: str,
    *,
    version: str = "1.0.0",
    framework_version: int = FRAMEWORK_VERSION,
    requires_python: str = ">=3.14",
    capabilities: str = f"sources = {SOURCES_API_VERSION}",
    write_manifest: bool = True,
) -> Path:
    plugin_dir = root / f"tradedag-{plugin_id}"
    pkg_mod = f"pkg_{plugin_id}"
    pkg_dir = plugin_dir / pkg_mod
    pkg_dir.mkdir(parents=True, exist_ok=True)
    if write_manifest:
        (plugin_dir / PLUGIN_MANIFEST_NAME).write_text(
            "\n".join(
                [
                    "[project]",
                    f'name = "tradedag-{plugin_id}"',
                    f'version = "{version}"',
                    f'requires-python = "{requires_python}"',
                    'dependencies = ["demo-dep>=1.0"]',
                    "",
                    '[project.entry-points."tradedag.plugins"]',
                    f'{plugin_id} = "{pkg_mod}:Plugin"',
                    "",
                    "[tool.tradedag]",
                    f'plugin_id = "{plugin_id}"',
                    f'name = "测试选股 {plugin_id}"',
                    f"framework_version = {framework_version}",
                    "",
                    "[tool.tradedag.capabilities]",
                    capabilities,
                    "",
                ]
            ),
            encoding="utf-8",
        )
    (pkg_dir / "__init__.py").write_text(
        """from tradedag_sdk import ConfigField, ConfigValue, Plugin as BasePlugin, Problem
from tradedag_sdk.sources import SourceObservation, SourceStrategy, SourcesCapability


class _Sources(SourcesCapability):
    def strategies(self) -> tuple[SourceStrategy, ...]:
        return (SourceStrategy("s1", "策略一"),)

    def read(self, strategy_id, trading_date, as_of, deadline, *, observed=(), mode="live", stop=None):
        del as_of, mode, stop
        return SourceObservation(status="failed", received_at=deadline, problem=Problem("unsupported", "offline"))


class Plugin(BasePlugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (
            ConfigField("endpoint", "地址", "text", "服务地址", default="https://example.invalid"),
            ConfigField("token", "令牌", "secret", "访问令牌", required=False),
        )

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
        self._cap = _Sources()

    def capability(self, capability_id: str) -> object | None:
        return self._cap if capability_id == "sources" else None

    def close(self) -> None:
        return None
""",
        encoding="utf-8",
    )
    return plugin_dir


def _zip_payload(directory: Path, filename: str = "plugin.zip") -> dict[str, str]:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(directory.rglob("*")):
            if file_path.is_file():
                zf.write(file_path, arcname=file_path.relative_to(directory).as_posix())
    return {
        "source_kind": "zip",
        "filename": filename,
        "content_base64": base64.b64encode(buf.getvalue()).decode("ascii"),
    }


def _offline_deps(tmp_path: Path) -> DependencyManager:
    class _Inspector:
        def installed_distributions(self) -> Mapping[str, str]:
            return {"demo-dep": "1.0.0"}

        def distribution_top_modules(self, dist_name: str) -> frozenset[str]:
            del dist_name
            return frozenset()

        def loaded_modules(self) -> frozenset[str]:
            return frozenset()

        def environment(self) -> Mapping[str, str]:
            return {"sys_platform": "win32", "python_version": "3.14", "os_name": "nt"}

    class _Installer:
        def install(self, specs: Sequence[str], *, upgrade: bool = False) -> None:
            del specs, upgrade
            raise AssertionError("不应调用真实 pip")

        def uninstall(self, packages: Sequence[str]) -> None:
            del packages
            raise AssertionError("不应调用真实 pip")

    pyproject = tmp_path / "empty_pyproject.toml"
    pyproject.write_text("[project]\ndependencies = []\n", encoding="utf-8")
    return DependencyManager(inspector=_Inspector(), installer=_Installer(), host_pyproject=pyproject)


def test_zip_install_api_preview_presave_duplicate_and_reopen(tmp_path: Path) -> None:
    state_root = tmp_path / "shared_state"
    backend = IsolatedPackageBackend(tmp_path / "shared_site")
    data_a = tmp_path / "data_a"
    src_v1 = _write_local_plugin(tmp_path / "src_v1", "alpha_src", version="1.2.3")
    src_v2 = _write_local_plugin(tmp_path / "src_v2", "alpha_src", version="2.0.0")
    legacy_v1 = _write_local_plugin(tmp_path / "src_legacy", "legacy_src", write_manifest=False)
    deps = _offline_deps(tmp_path)

    with (
        open_workbench(
            data_a,
            port=9001,
            clock=FakeClock(),
            plugin_state_root=state_root,
            package_backend=backend,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        removed_local = http.post("plugins/install", json={"source_kind": "local", "directory": str(src_v1)})
        assert removed_local.status_code == 422

        legacy = http.post("plugins/install", json=_zip_payload(legacy_v1, "legacy.zip"))
        assert legacy.status_code == 422
        assert "pyproject.toml" in legacy.json()["message"]

        preview = http.post("plugins/install/preview", json=_zip_payload(src_v1, "alpha-1.2.3.zip"))
        assert preview.status_code == 200
        preview_body = preview.json()
        assert preview_body["plugin_id"] == "alpha_src"
        assert preview_body["package_name"] == "tradedag-alpha_src"
        assert preview_body["version"] == "1.2.3"
        assert preview_body["framework_version"] == FRAMEWORK_VERSION
        assert preview_body["requires_python"] == ">=3.14"
        assert preview_body["compatible"] is True
        assert preview_body["already_installed"] is False
        assert preview_body["can_install"] is True

        installed = http.post("plugins/install", json=_zip_payload(src_v1, "alpha-1.2.3.zip"))
        assert installed.status_code == 200
        installed_body = installed.json()["plugin"]
        assert installed_body["plugin_id"] == "alpha_src"
        assert installed_body["package_name"] == "tradedag-alpha_src"
        assert installed_body["version"] == "1.2.3"
        assert installed_body["requires_python"] == ">=3.14"
        assert installed_body["state"] == "unselected"
        assert installed_body["configurable"] is True

        overview = http.get("plugins").json()
        sources_cap = next(c for c in overview["capabilities"] if c["capability_id"] == "sources")
        assert sources_cap["active_selection"] == []
        assert sources_cap["configured_selection"] == []

        saved = http.put(
            "plugins/alpha_src/config",
            json={"values": {"endpoint": "https://a.example.invalid", "token": "SECRET_A"}},
        )
        assert saved.status_code == 200
        assert saved.json()["values"]["endpoint"] == "https://a.example.invalid"
        assert saved.json()["secrets"]["token"] is True
        assert "SECRET_A" not in saved.text

        dup_preview = http.post("plugins/install/preview", json=_zip_payload(src_v2, "alpha-2.0.0.zip"))
        assert dup_preview.status_code == 200
        assert dup_preview.json()["already_installed"] is True
        assert dup_preview.json()["installed_version"] == "1.2.3"
        assert dup_preview.json()["can_install"] is False
        assert "升级" in dup_preview.json()["reason"]

        dup_install = http.post("plugins/install", json=_zip_payload(src_v2, "alpha-2.0.0.zip"))
        assert dup_install.status_code == 409
        assert "升级" in dup_install.json()["message"]

        selected = http.put("plugins/capabilities/sources", json={"plugin_ids": ["alpha_src"]})
        assert selected.status_code == 200

    with (
        open_workbench(
            data_a,
            port=9001,
            clock=FakeClock(),
            plugin_state_root=state_root,
            package_backend=backend,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        overview = http.get("plugins").json()
        alpha = next(p for p in overview["plugins"] if p["plugin_id"] == "alpha_src")
        assert alpha["version"] == "1.2.3"
        assert alpha["state"] == "available"
        cfg = http.get("plugins/alpha_src/config").json()
        assert cfg["values"]["endpoint"] == "https://a.example.invalid"
        assert cfg["secrets"]["token"] is True


def test_shared_packages_isolate_data_dirs_and_backup_restore_handles_missing_plugin(tmp_path: Path) -> None:
    state_root = tmp_path / "shared_state"
    backend = IsolatedPackageBackend(tmp_path / "shared_site")
    empty_state = tmp_path / "empty_state"
    empty_backend = IsolatedPackageBackend(tmp_path / "empty_site")
    data_a = tmp_path / "data_a"
    data_b = tmp_path / "data_b"
    restored_dir = tmp_path / "restored"
    src = _write_local_plugin(tmp_path / "src", "shared_src", version="1.4.0")
    deps = _offline_deps(tmp_path)

    with (
        open_workbench(
            data_a,
            port=9001,
            clock=FakeClock(),
            plugin_state_root=state_root,
            package_backend=backend,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert http.post("plugins/install", json=_zip_payload(src, "shared_src.zip")).status_code == 200
        assert (
            http.put(
                "plugins/shared_src/config",
                json={"values": {"endpoint": "https://dir-a.example.invalid", "token": "TOKEN_A"}},
            ).status_code
            == 200
        )
        assert http.put("plugins/capabilities/sources", json={"plugin_ids": ["shared_src"]}).status_code == 200

    db_a = replace(WorkbenchDatabase.open(data_a, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    backups = Backups(db_a, Settings(db_a))
    backup = backups.create()
    backups.restore(backup.backup_id, str(restored_dir))

    with (
        open_workbench(
            data_b,
            port=9001,
            clock=FakeClock(),
            plugin_state_root=state_root,
            package_backend=backend,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        overview = http.get("plugins").json()
        shared = next(p for p in overview["plugins"] if p["plugin_id"] == "shared_src")
        assert shared["version"] == "1.4.0"
        assert shared["state"] == "unselected"
        cfg_b = http.get("plugins/shared_src/config").json()
        assert cfg_b["values"]["endpoint"] == "https://example.invalid"
        assert cfg_b["secrets"]["token"] is False

    with (
        open_workbench(
            restored_dir,
            port=9001,
            clock=FakeClock(),
            plugin_state_root=empty_state,
            package_backend=empty_backend,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        overview = http.get("plugins").json()
        missing = next(p for p in overview["plugins"] if p["plugin_id"] == "shared_src")
        assert missing["state"] == "not_found"
        sources_cap = next(c for c in overview["capabilities"] if c["capability_id"] == "sources")
        assert sources_cap["active_selection"] == ["shared_src"]
        assert sources_cap["plugin_state"] == "unavailable"

    with (
        open_workbench(
            restored_dir,
            port=9001,
            clock=FakeClock(),
            plugin_state_root=state_root,
            package_backend=backend,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        overview = http.get("plugins").json()
        restored = next(p for p in overview["plugins"] if p["plugin_id"] == "shared_src")
        assert restored["version"] == "1.4.0"
        assert restored["state"] == "available"
        cfg_r = http.get("plugins/shared_src/config").json()
        assert cfg_r["values"]["endpoint"] == "https://dir-a.example.invalid"
        assert cfg_r["secrets"]["token"] is True
