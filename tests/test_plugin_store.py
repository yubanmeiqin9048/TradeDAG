from pathlib import Path

import pytest

from app.plugin_api import (
    PLUGIN_MANIFEST_NAME,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginDescriptor,
    PluginManifest,
    SystemClock,
)
from app.plugin_store import PLUGIN_REGISTRY_NAME, PluginStore
from app.plugins import CapabilityRegistry, CapabilitySpec, ManagedCapability, PluginManager
from contracts.common import Clock, Rejected


def _make_source_plugin(
    root: Path,
    plugin_id: str = "demo_local",
    *,
    version: str = "1.0.0",
    framework_version: int = 2,
    requires_python: str = ">=3.14",
    capabilities: str = "alpha = 1",
    dependencies: str = '["demo-dep>=1.0"]',
    write_manifest: bool = True,
    marker: Path | None = None,
    extra_init: str = "",
) -> Path:
    plugin_dir = root / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    if write_manifest:
        lines = [
            f'plugin_id = "{plugin_id}"',
            f'name = "本地示例 {plugin_id}"',
            f'version = "{version}"',
            f"framework_version = {framework_version}",
            f'requires_python = "{requires_python}"',
            f"dependencies = {dependencies}",
            "",
            "[capabilities]",
            capabilities,
        ]
        (plugin_dir / PLUGIN_MANIFEST_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")
    touch = (
        f'        Path({str(marker)!r}).write_text("started", encoding="utf-8")\n'
        if marker is not None
        else "        return None\n"
    )
    (plugin_dir / "__init__.py").write_text(
        f"""from pathlib import Path
from app.plugin_api import ConfigField, ConfigValue, Plugin as BasePlugin

{extra_init}

class Plugin(BasePlugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (ConfigField("endpoint", "地址", "text", "服务地址", default="https://example.invalid"),)

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
{touch}
    def capability(self, capability_id: str) -> object | None:
        return None

    def close(self) -> None:
        return None
""",
        encoding="utf-8",
    )
    (plugin_dir / "assets").mkdir(exist_ok=True)
    (plugin_dir / "assets" / "data.txt").write_text("asset-ok", encoding="utf-8")
    cache_dir = plugin_dir / "__pycache__"
    cache_dir.mkdir(exist_ok=True)
    (cache_dir / "junk.pyc").write_bytes(b"pyc")
    git_dir = plugin_dir / ".git"
    git_dir.mkdir(exist_ok=True)
    (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return plugin_dir


class _MemorySettings:
    def __init__(self) -> None:
        self._configs: dict[str, dict[str, ConfigValue]] = {}
        self._singles: dict[str, str | None] = {}
        self._multiples: dict[str, tuple[str, ...]] = {}

    def plugin_config(self, plugin_id: str) -> dict[str, ConfigValue]:
        return dict(self._configs.get(plugin_id, {}))

    def save_plugin_config(self, plugin_id: str, values: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        self._configs[plugin_id] = dict(values)
        return dict(values)

    def update_plugin_config(self, plugin_id: str, updater) -> dict[str, ConfigValue]:
        updated = dict(updater(self.plugin_config(plugin_id)))
        self._configs[plugin_id] = updated
        return dict(updated)

    def remove_plugin_config_key(self, plugin_id: str, key: str) -> bool:
        current = self._configs.get(plugin_id)
        if not current or key not in current:
            return False
        del current[key]
        return True

    def delete_plugin_config(self, plugin_id: str) -> bool:
        return self._configs.pop(plugin_id, None) is not None

    def single_selection(self, capability_id: str) -> str | None:
        return self._singles.get(capability_id)

    def multiple_selection(self, capability_id: str) -> tuple[str, ...]:
        return self._multiples.get(capability_id, ())

    def set_single_selection(self, capability_id: str, plugin_id: str | None) -> str | None:
        self._singles[capability_id] = plugin_id
        return plugin_id

    def update_multiple_selection(self, capability_id: str, updater) -> tuple[str, ...]:
        deduped = tuple(dict.fromkeys(updater(self.multiple_selection(capability_id))))
        self._multiples[capability_id] = deduped
        return deduped


class _AlphaCap:
    pass


def _registry() -> CapabilityRegistry:
    def wrap(_pid: str, cap: _AlphaCap, _clock: Clock) -> ManagedCapability[_AlphaCap]:
        return ManagedCapability(value=cap, drain=lambda: None)

    return CapabilityRegistry((CapabilitySpec("alpha", "测试能力", 1, "single", _AlphaCap, wrap),))


def _offline_deps(tmp_path: Path):
    from app.plugin_deps import DependencyManager

    class _Inspector:
        def installed_distributions(self):
            return {"demo-dep": "1.0.0"}

        def distribution_top_modules(self, dist_name: str):
            return frozenset()

        def loaded_modules(self):
            return frozenset()

        def environment(self):
            return {"sys_platform": "win32", "python_version": "3.14", "os_name": "nt"}

    class _Installer:
        def install(self, specs, *, upgrade: bool = False) -> None:
            raise AssertionError("不应调用真实 pip")

        def uninstall(self, packages) -> None:
            raise AssertionError("不应调用真实 pip")

    pyproject = tmp_path / "empty_pyproject.toml"
    pyproject.write_text("[project]\ndependencies = []\n", encoding="utf-8")
    return DependencyManager(inspector=_Inspector(), installer=_Installer(), host_pyproject=pyproject)


def test_local_install_preview_and_install_copy_without_auto_select_or_start(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    src_root = tmp_path / "downloads"
    marker = tmp_path / "started.txt"
    source_dir = _make_source_plugin(src_root, "demo_local", version="1.2.0", marker=marker)

    settings = _MemorySettings()
    manager = PluginManager(
        settings,
        SystemClock(),
        capabilities=_registry(),
        install_root=store_root,
        dependency_manager=_offline_deps(tmp_path),
    )
    try:
        preview = manager.preview_install_source("local", directory=str(source_dir))
        assert preview.plugin_id == "demo_local"
        assert preview.version == "1.2.0"
        assert preview.framework_version == 2
        assert preview.requires_python == ">=3.14"
        assert preview.compatible is True
        assert preview.already_installed is False
        assert preview.can_install is True
        assert preview.dependencies == ("demo-dep>=1.0",)
        assert not (store_root / "demo_local").exists()
        assert not marker.exists()

        outcome = manager.install_from_source("local", directory=str(source_dir))
        assert outcome.status == "installed" and outcome.plugin is not None
        record = outcome.plugin
        assert record.plugin_id == "demo_local"
        assert record.version == "1.2.0"
        assert record.framework_version == 2
        assert record.requires_python == ">=3.14"
        assert record.state == "unselected"
        assert record.capabilities["alpha"].state == "unselected"
        assert record.capabilities["alpha"].selected is False
        assert manager.configured_selection("alpha") is None
        assert manager.active_selection("alpha") is None
        assert manager.is_configurable("demo_local") is True
        assert not marker.exists()

        installed_dir = store_root / "demo_local"
        assert (installed_dir / "assets" / "data.txt").read_text(encoding="utf-8") == "asset-ok"
        assert not (installed_dir / "__pycache__" / "junk.pyc").exists()
        assert not (installed_dir / ".git").exists()
        assert (store_root / PLUGIN_REGISTRY_NAME).is_file()
        assert (source_dir / PLUGIN_MANIFEST_NAME).is_file()
        assert (source_dir / ".git").is_dir()

        dup_preview = manager.preview_install_source(
            "local",
            directory=str(_make_source_plugin(tmp_path / "downloads_v2", "demo_local", version="2.0.0")),
        )
        assert dup_preview.already_installed is True
        assert dup_preview.installed_version == "1.2.0"
        assert dup_preview.can_install is False
        assert dup_preview.reason is not None and "升级" in dup_preview.reason

        with pytest.raises(Rejected) as conflict:
            manager.install_from_source("local", directory=str(tmp_path / "downloads_v2" / "demo_local"))
        assert conflict.value.problem.code == "reference_conflict"
        assert "升级" in conflict.value.problem.message
        existing_record = manager.record("demo_local")
        assert existing_record is not None and existing_record.version == "1.2.0"
    finally:
        manager.close()


def test_local_install_rejects_v1_incompatible_and_broken_plugins_without_polluting_store(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    src_root = tmp_path / "src"
    v1_dir = _make_source_plugin(src_root, "legacy_v1", write_manifest=False)
    bad_fw_dir = _make_source_plugin(src_root, "bad_fw", framework_version=1)
    bad_py_dir = _make_source_plugin(src_root, "bad_py", requires_python=">=99.0")
    bad_cap_dir = _make_source_plugin(src_root, "bad_cap", capabilities="alpha = 9")
    broken_dir = _make_source_plugin(
        src_root,
        "broken_mod",
        extra_init='raise RuntimeError("CANARY_INSTALL_SECRET")\n',
    )

    store = PluginStore(store_root, clock=SystemClock())
    caps = {"alpha": 1}

    for invalid_dir in (v1_dir, broken_dir):
        with pytest.raises(Rejected) as exc:
            store.preview_staged(invalid_dir, source_kind="local", existing_ids={}, capability_versions=caps)
        assert exc.value.problem.code == "invalid"
        assert "CANARY_INSTALL_SECRET" not in exc.value.problem.message

    for incompatible_dir in (bad_fw_dir, bad_py_dir, bad_cap_dir):
        preview = store.preview_staged(incompatible_dir, source_kind="local", existing_ids={}, capability_versions=caps)
        assert preview.compatible is False
        assert preview.can_install is False
        assert preview.reason is not None
        with pytest.raises(Rejected) as exc:
            store.load_staged_manifest_and_descriptor(incompatible_dir, capability_versions=caps)
        assert exc.value.problem.code == "invalid"

    assert not (store_root / "legacy_v1").exists()
    assert not (store_root / "bad_fw").exists()
    assert not (store_root / "bad_py").exists()
    assert not (store_root / "bad_cap").exists()
    assert not (store_root / "broken_mod").exists()


def test_memory_descriptor_plugin_manager_uses_manifest_only() -> None:
    class _Stub(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return ()

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            return None

        def capability(self, capability_id: str) -> object | None:
            return _AlphaCap() if capability_id == "alpha" else None

        def close(self) -> None:
            return None

    descriptor = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="mem_alpha",
            name="内存插件",
            version="1.0.0",
            framework_version=2,
            requires_python=">=3.14",
            capabilities={"alpha": 1},
        ),
        plugin_class=_Stub,
    )
    settings = _MemorySettings()
    settings.set_single_selection("alpha", "mem_alpha")
    manager = PluginManager(settings, SystemClock(), capabilities=_registry(), plugins=(descriptor,))
    try:
        rec = manager.record("mem_alpha")
        assert rec is not None and rec.state == "available"
        assert rec.requires_python == ">=3.14"
        assert isinstance(manager.single_capability("alpha"), _AlphaCap)
    finally:
        manager.close()


def test_store_recovers_interrupted_transaction_and_orphan_staging(tmp_path: Path) -> None:
    import json

    store_root = tmp_path / "store"
    src_v1 = _make_source_plugin(tmp_path / "src_v1", "rec_pkg", version="1.0.0")
    store = PluginStore(store_root, clock=SystemClock())
    src_desc = store.load_staged_manifest_and_descriptor(src_v1, capability_versions={"alpha": 1})
    store.commit_install(
        src_v1,
        src_desc.manifest,
        source_kind="local",
        source_location=None,
        source_ref=None,
        installed_commit=None,
        existing_ids={},
        capability_versions={"alpha": 1},
    )

    backup_dir = store_root / ".rollback" / "rec_pkg"
    backup_dir.parent.mkdir(parents=True, exist_ok=True)
    (store_root / "rec_pkg").rename(backup_dir)
    partial_dir = store_root / "rec_pkg"
    partial_dir.mkdir()
    (partial_dir / "broken.txt").write_text("partial", encoding="utf-8")
    orphan = store_root / ".staging_rec_pkg_orphan"
    orphan.mkdir()
    (orphan / "junk.txt").write_text("junk", encoding="utf-8")
    pending_keep = store_root / ".pending" / "keep_me"
    pending_keep.mkdir(parents=True)
    (pending_keep / "ok.txt").write_text("keep", encoding="utf-8")

    registry_path = store_root / PLUGIN_REGISTRY_NAME
    doc = json.loads(registry_path.read_text(encoding="utf-8"))
    doc["active_transaction"] = {
        "kind": "upgrade",
        "plugin_id": "rec_pkg",
        "backup_name": "rec_pkg",
        "started_at": "2026-12-23T00:00:00+00:00",
    }
    doc["pending_upgrades"] = [
        {
            "plugin_id": "other_pkg",
            "operation": "install",
            "version": "1.0.0",
            "source_kind": "zip",
            "source_location": "other.zip",
            "source_ref": None,
            "installed_commit": None,
            "staging_name": "keep_me",
            "packages": ["live-lib>=2.0"],
            "previous_packages": {"live-lib": "1.0.0"},
            "created_at": "2026-12-23T00:00:00+00:00",
        }
    ]
    registry_path.write_text(json.dumps(doc), encoding="utf-8")

    recovered_store = PluginStore(store_root, clock=SystemClock())
    recovered_store.recover_interrupted()

    assert (store_root / "rec_pkg" / PLUGIN_MANIFEST_NAME).is_file()
    assert not (store_root / "rec_pkg" / "broken.txt").exists()
    assert not orphan.exists()
    assert (pending_keep / "ok.txt").is_file()
    after = json.loads(registry_path.read_text(encoding="utf-8"))
    assert after["active_transaction"] is None


def test_store_reads_legacy_v1_registry_and_protects_dev_source_worktree(tmp_path: Path) -> None:
    import json

    store_root = tmp_path / "store"
    store_root.mkdir()
    (store_root / PLUGIN_REGISTRY_NAME).write_text(
        json.dumps(
            {
                "format": "trading.workbench.plugin_registry/1",
                "plugins": {
                    "old_local": {
                        "version": "1.0.0",
                        "source_kind": "local",
                        "installed_at": "2026-12-20T00:00:00+00:00",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    store = PluginStore(store_root, clock=SystemClock())
    entries = store.list_entries()
    assert entries["old_local"].version == "1.0.0"
    assert store.developer_mode() is False

    dev_dir = _make_source_plugin(tmp_path / "dev_worktree", "dev_pkg", version="0.1.0")
    with pytest.raises(Rejected):
        store.register_dev_source(dev_dir, existing_ids={}, capability_versions={"alpha": 1})

    store.set_developer_mode(True)
    assert store.developer_mode() is True
    desc, entry = store.register_dev_source(dev_dir, existing_ids={}, capability_versions={"alpha": 1})
    assert desc.manifest.plugin_id == "dev_pkg"
    assert entry.source_kind == "dev_source"
    assert Path(entry.source_location or "") == dev_dir.resolve()
    assert not (store_root / "dev_pkg").exists()

    removed, deleted_files = store.uninstall("dev_pkg")
    assert removed is True
    assert deleted_files is False
    assert (dev_dir / PLUGIN_MANIFEST_NAME).is_file()
    assert (dev_dir / ".git" / "HEAD").is_file()
    assert "dev_pkg" not in store.list_entries()


@pytest.mark.parametrize("before_move", [True, False])
def test_interrupted_third_version_restores_second_and_keeps_first_for_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before_move: bool
) -> None:
    import shutil

    import app.plugin_store as storage
    from app.plugin_api import load_plugin_manifest

    root = tmp_path / "store"
    snapshot = tmp_path / "crash"
    manager = PluginManager(
        _MemorySettings(),
        SystemClock(),
        capabilities=_registry(),
        install_root=root,
        dependency_manager=_offline_deps(tmp_path),
    )
    try:
        first, second, third = [
            _make_source_plugin(tmp_path / str(version), version=f"{version}.0.0") for version in (1, 2, 3)
        ]
        manager.install_from_source("local", directory=str(first))
        manager.upgrade_plugin("demo_local", "local", directory=str(second))
        move = storage._move_dir

        def snapshot_move(src: Path, dst: Path) -> None:
            if before_move and src == root / "demo_local":
                shutil.copytree(root, snapshot, ignore=shutil.ignore_patterns(".store.lock"))
            move(src, dst)

        monkeypatch.setattr(storage, "_move_dir", snapshot_move)
        assert manager.store is not None
        staged = tmp_path / "stage" / "demo_local"
        shutil.copytree(third, staged, ignore=shutil.ignore_patterns(".git"))
        with manager.store.prepare_upgrade(
            staged,
            load_plugin_manifest(staged),
            source_kind="local",
            source_location=None,
            source_ref=None,
            installed_commit=None,
            capability_versions={"alpha": 1},
        ) as (_, commit):
            if not before_move:
                shutil.copytree(root, snapshot, ignore=shutil.ignore_patterns(".store.lock"))
            commit(2)
    finally:
        manager.close()
    recovered = PluginStore(snapshot)
    recovered.recover_interrupted()
    assert recovered.list_entries()["demo_local"].version == "2.0.0"
    assert load_plugin_manifest(snapshot / "demo_local").version == "2.0.0"
    assert (
        recovered.load_rollback_descriptor("demo_local", capability_versions={"alpha": 1}).manifest.version == "1.0.0"
    )
