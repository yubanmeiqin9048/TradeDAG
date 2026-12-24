"""
标准 Python 包插件存储（`PluginPackageStore` + `IsolatedPackageBackend`）单元测试：
验证 `entry_points` 发现、`pyproject.toml` 静态读取、PEP 610 来源绑定、可编辑链接、升级回退与重启队列。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

from app.plugin_api import ConfigValue, PluginManifest
from app.plugin_deps import DependencyManager
from app.plugin_packages import IsolatedPackageBackend, PluginPackageStore
from contracts.common import Rejected
from tests.test_execution import Clock as FakeClock


def _make_package_source(
    root: Path,
    *,
    plugin_id: str,
    version: str = "1.0.0",
    package_name: str | None = None,
    repository_url: str | None = None,
    dependencies: tuple[str, ...] = (),
    marker_value: str = "v1",
) -> Path:
    pkg_name = package_name or f"tradedag-{plugin_id}"
    mod_name = pkg_name.replace("-", "_")
    src_dir = root / pkg_name
    pkg_dir = src_dir / mod_name
    pkg_dir.mkdir(parents=True, exist_ok=True)
    dep_list = ", ".join(f'"{d}"' for d in dependencies)
    url_block = f'\n[project.urls]\nRepository = "{repository_url}"\n' if repository_url else ""
    (src_dir / "pyproject.toml").write_text(
        "[project]\n"
        f'name = "{pkg_name}"\n'
        f'version = "{version}"\n'
        'requires-python = ">=3.14"\n'
        f"dependencies = [{dep_list}]\n"
        f"{url_block}\n"
        '[project.entry-points."tradedag.plugins"]\n'
        f'{plugin_id} = "{mod_name}:Plugin"\n\n'
        "[tool.tradedag]\n"
        f'plugin_id = "{plugin_id}"\n'
        f'name = "插件 {plugin_id}"\n'
        "framework_version = 2\n\n"
        "[tool.tradedag.capabilities]\n"
        "sources = 1\n",
        encoding="utf-8",
    )
    (pkg_dir / "__init__.py").write_text(
        f"""from app.plugin_api import ConfigField, ConfigValue, Plugin as BasePlugin

MARKER = {marker_value!r}


class Plugin(BasePlugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (ConfigField("token", "令牌", "secret", "令牌", required=False),)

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
    return src_dir


def test_install_discover_upgrade_rollback_and_uninstall_standard_package(tmp_path: Path) -> None:
    backend = IsolatedPackageBackend(tmp_path / "site")
    store = PluginPackageStore(tmp_path / "state", backend=backend, clock=FakeClock())

    src_v1 = _make_package_source(
        tmp_path / "src_v1",
        plugin_id="alpha",
        version="1.0.0",
        repository_url="https://github.com/org/tradedag-alpha.git",
        marker_value="m1",
    )
    src_v2 = _make_package_source(
        tmp_path / "src_v2",
        plugin_id="alpha",
        version="2.0.0",
        repository_url="https://github.com/org/tradedag-alpha.git",
        marker_value="m2",
    )

    installed = store.install_new(
        src_v1,
        source_kind="zip",
        source_location="alpha-1.0.0.zip",
        source_ref=None,
        installed_commit=None,
        capability_versions={"sources": 1},
    )
    assert installed.plugin_id == "alpha"
    assert installed.package_name == "tradedag-alpha"
    assert installed.manifest is not None and installed.manifest.version == "1.0.0"
    assert installed.source_kind == "zip"
    assert installed.repository_url == "https://github.com/org/tradedag-alpha.git"
    assert installed.editable is False
    assert store.has_rollback("alpha") is False

    # 同 ID 重复安装被拒绝
    with pytest.raises(Rejected) as dup:
        store.install_new(
            src_v2,
            source_kind="zip",
            source_location="alpha-2.0.0.zip",
            source_ref=None,
            installed_commit=None,
            capability_versions={"sources": 1},
        )
    assert dup.value.problem.code == "reference_conflict"

    # 升级并保留单步回退快照
    with store.upgrade_installed(
        "alpha",
        src_v2,
        source_kind="git",
        source_location="https://github.com/org/tradedag-alpha.git",
        source_ref="v2.0.0",
        installed_commit="deadbeef1234",
        capability_versions={"sources": 1},
    ) as upgraded:
        assert upgraded.manifest is not None and upgraded.manifest.version == "2.0.0"
        assert upgraded.source_kind == "git"
        assert upgraded.source_ref == "v2.0.0"
        assert upgraded.installed_commit == "deadbeef1234"

    assert store.has_rollback("alpha") is True

    # 手动单步回退至 1.0.0
    with store.rollback_installed("alpha") as rolled:
        assert rolled.manifest is not None and rolled.manifest.version == "1.0.0"
        assert rolled.source_kind == "zip"
    assert store.has_rollback("alpha") is False

    # 卸载从虚拟环境移除
    removed, was_managed = store.uninstall_installed("alpha")
    assert removed is True
    assert was_managed is True
    assert store.discover() == ()


def test_editable_link_protects_source_and_never_resurrects_on_uninstall(tmp_path: Path) -> None:
    backend = IsolatedPackageBackend(tmp_path / "site")
    store = PluginPackageStore(tmp_path / "state", backend=backend, clock=FakeClock())

    dev_src = _make_package_source(
        tmp_path / "workspace",
        plugin_id="dev_alpha",
        version="1.0.0",
        repository_url="https://github.com/org/tradedag-dev-alpha.git",
    )
    # 即使源码目录内包含独立 .git 或自定义目录名，宿主也完全无感且不触碰
    (dev_src / ".git").mkdir()
    (dev_src / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    linked = store.install_editable(dev_src, capability_versions={"sources": 1})
    assert linked.plugin_id == "dev_alpha"
    assert linked.source_kind == "editable"
    assert linked.editable is True
    assert linked.source_location == str(dev_src.resolve())
    assert linked.repository_url == "https://github.com/org/tradedag-dev-alpha.git"

    # 可编辑安装允许再次预览重连，且禁止托管覆盖升级
    editable_preview, _ = store.preview_source(dev_src, source_kind="editable", capability_versions={"sources": 1})
    assert editable_preview.source_kind == "editable"
    assert editable_preview.already_installed is True
    assert editable_preview.can_install is True

    with (
        pytest.raises(Rejected) as upg_err,
        store.upgrade_installed(
            "dev_alpha",
            dev_src,
            source_kind="zip",
            source_location="dev_alpha.zip",
            source_ref=None,
            installed_commit=None,
            capability_versions={"sources": 1},
        ),
    ):
        pass
    assert upg_err.value.problem.code == "unsupported"

    # 卸载仅移除虚拟环境链接：源码与 .git 毫发无损，且重新发现不再复活
    removed, was_managed = store.uninstall_installed("dev_alpha")
    assert removed is True
    assert was_managed is False
    assert (dev_src / ".git" / "HEAD").is_file()
    assert (dev_src / "pyproject.toml").is_file()
    assert store.discover() == ()


def test_pending_restart_upgrades_apply_and_clear_on_boot(tmp_path: Path) -> None:
    backend = IsolatedPackageBackend(tmp_path / "site")
    store = PluginPackageStore(tmp_path / "state", backend=backend, clock=FakeClock())
    src_v1 = _make_package_source(
        tmp_path / "v1", plugin_id="dep_plug", version="1.0.0", dependencies=("live-lib>=2.0",)
    )

    installed_specs: list[tuple[tuple[str, ...], bool]] = []

    class _Inspector:
        def installed_distributions(self) -> Mapping[str, str]:
            return {"live-lib": "1.0.0"}

        def distribution_top_modules(self, dist_name: str) -> frozenset[str]:
            return frozenset({"live_lib"}) if dist_name == "live-lib" else frozenset()

        def loaded_modules(self) -> frozenset[str]:
            return frozenset({"live_lib"})

        def environment(self) -> Mapping[str, str]:
            return {"sys_platform": "win32", "python_version": "3.14", "os_name": "nt"}

    class _Installer:
        def install(self, specs: Sequence[str], *, upgrade: bool = False) -> None:
            installed_specs.append((tuple(specs), upgrade))

        def uninstall(self, packages: Sequence[str]) -> None:
            return None

    host_py = tmp_path / "host_pyproject.toml"
    host_py.write_text("[project]\ndependencies = []\n", encoding="utf-8")
    dep_mgr = DependencyManager(inspector=_Inspector(), installer=_Installer(), host_pyproject=host_py)
    preview, plan = store.preview_source(
        src_v1,
        source_kind="zip",
        capability_versions={"sources": 1},
        dependency_manager=dep_mgr,
    )
    assert preview.restart_packages == ("live-lib>=2.0",)
    assert plan is not None

    manifest = PluginManifest(
        plugin_id="dep_plug",
        name="插件 dep_plug",
        version="1.0.0",
        framework_version=2,
        requires_python=">=3.14",
        capabilities={"sources": 1},
        dependencies=("live-lib>=2.0",),
        package_name="tradedag-dep_plug",
        entry_point="tradedag_dep_plug:Plugin",
    )
    store.stage_pending_upgrade(
        plugin_id="dep_plug",
        operation="install",
        manifest=manifest,
        staged_directory=src_v1,
        source_kind="zip",
        source_location="dep_plug-1.0.0.zip",
        source_ref=None,
        installed_commit=None,
        dep_plan=plan,
    )
    assert len(store.pending_upgrades()) == 1

    applied = store.apply_pending_upgrades(dep_mgr)
    assert applied == ("dep_plug",)
    assert store.pending_upgrades() == ()
    assert installed_specs == [(("live-lib>=2.0",), True)]
    found = store.discover_one("dep_plug")
    assert found is not None and found.manifest is not None and found.manifest.version == "1.0.0"


class _MemorySettings:
    def __init__(self) -> None:
        self.configs: dict[str, dict[str, ConfigValue]] = {}
        self.single: dict[str, str | None] = {}
        self.multiple: dict[str, tuple[str, ...]] = {}

    def plugin_config(self, plugin_id: str) -> dict[str, ConfigValue]:
        return dict(self.configs.get(plugin_id, {}))

    def save_plugin_config(self, plugin_id: str, values: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        self.configs[plugin_id] = dict(values)
        return dict(values)

    def update_plugin_config(
        self,
        plugin_id: str,
        transform: Callable[[dict[str, ConfigValue]], dict[str, ConfigValue]],
    ) -> dict[str, ConfigValue]:
        updated = dict(transform(dict(self.configs.get(plugin_id, {}))))
        self.configs[plugin_id] = updated
        return dict(updated)

    def remove_plugin_config_key(self, plugin_id: str, key: str) -> bool:
        cfg = self.configs.get(plugin_id)
        if cfg is None or key not in cfg:
            return False
        del cfg[key]
        return True

    def delete_plugin_config(self, plugin_id: str) -> bool:
        return self.configs.pop(plugin_id, None) is not None

    def single_selection(self, capability_id: str) -> str | None:
        return self.single.get(capability_id)

    def multiple_selection(self, capability_id: str) -> tuple[str, ...]:
        return self.multiple.get(capability_id, ())

    def set_single_selection(self, capability_id: str, plugin_id: str | None) -> str | None:
        self.single[capability_id] = plugin_id
        return plugin_id

    def update_multiple_selection(
        self,
        capability_id: str,
        transform: Callable[[tuple[str, ...]], tuple[str, ...]],
    ) -> tuple[str, ...]:
        updated = tuple(transform(self.multiple.get(capability_id, ())))
        self.multiple[capability_id] = updated
        return updated
