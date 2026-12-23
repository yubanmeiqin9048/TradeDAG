from __future__ import annotations

import contextlib
import importlib
import json
import os
import shutil
import sys
from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from threading import RLock
from time import monotonic, sleep
from typing import Any, BinaryIO, Literal
from uuid import uuid4

from app.plugin_api import (
    Clock,
    PluginDescriptor,
    PluginIncompatibleError,
    PluginManifest,
    SystemClock,
    cleanup_plugin_modules,
    format_plugin_failure,
    load_plugin_descriptor,
    load_plugin_manifest,
    validate_manifest,
)
from app.plugin_deps import DependencyManager, DependencyPlan
from app.plugin_sources import GitUpdateInfo
from contracts.boundaries import capture_untrusted
from contracts.common import Problem, Rejected

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

PLUGIN_REGISTRY_NAME = ".registry.json"
PLUGIN_REGISTRY_FORMAT = "trading.workbench.plugin_registry/2"
_LEGACY_REGISTRY_FORMAT = "trading.workbench.plugin_registry/1"
_STORE_LOCK_NAME = ".store.lock"
_ROLLBACK_DIR_NAME = ".rollback"
_PENDING_DIR_NAME = ".pending"
_DUPLICATE_ID_MESSAGE = "插件已安装，请通过同 ID 升级流程更新版本"
_LOCK_TIMEOUT_SECONDS = 15.0

type InstallSourceKind = Literal["local", "zip", "git", "dev_source"]
type ManagedSourceKind = Literal["local", "zip", "git"]


@dataclass(frozen=True)
class InstalledPluginEntry:
    """
    工作台共享安装登记表中的单条插件记录。
    """

    plugin_id: str
    version: str
    source_kind: InstallSourceKind
    installed_at: str
    source_location: str | None = None
    source_ref: str | None = None
    installed_commit: str | None = None
    backup_name: str | None = None
    previous_version: str | None = None
    previous_source_kind: InstallSourceKind | None = None
    previous_source_location: str | None = None
    previous_source_ref: str | None = None
    previous_commit: str | None = None
    latest_version: str | None = None
    latest_tag: str | None = None
    latest_commit: str | None = None
    update_checked_at: str | None = None
    verify_after_restart: bool = False
    previous_packages: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PendingPluginUpgrade:
    """
    需要重启工作台以替换已加载共享依赖的待完成安装或升级记录。
    """

    plugin_id: str
    operation: Literal["install", "upgrade"]
    version: str
    source_kind: ManagedSourceKind
    source_location: str | None
    source_ref: str | None
    installed_commit: str | None
    staging_name: str
    packages: tuple[str, ...]
    previous_packages: Mapping[str, str]
    created_at: str


@dataclass(frozen=True)
class UpgradeNotice:
    """
    重启后依赖安装或升级核验失败时保留的脱敏通知。
    """

    plugin_id: str
    version: str | None
    message: str
    created_at: str


@dataclass(frozen=True)
class ActiveTransaction:
    """
    用于中断恢复的当前共享安装目录变更事务。
    """

    kind: Literal["install", "upgrade", "rollback", "uninstall"]
    plugin_id: str
    backup_name: str | None
    started_at: str


@dataclass(frozen=True)
class PreviewCapability:
    """
    安装预览中单项声明能力的兼容性判断结果。
    """

    capability_id: str
    declared_version: int
    state: Literal["discovered", "incompatible"]
    reason: str | None = None


@dataclass(frozen=True)
class LocalInstallPreview:
    """
    安装或升级插件前的离线核验结果；不写入安装目录，也不调用 `start()`。
    """

    plugin_id: str
    name: str
    version: str
    framework_version: int
    requires_python: str
    capabilities: tuple[PreviewCapability, ...]
    dependencies: tuple[str, ...]
    compatible: bool
    already_installed: bool
    installed_version: str | None
    can_install: bool
    reason: str | None
    source_kind: InstallSourceKind = "local"
    dependency_conflicts: tuple[str, ...] = ()
    dependencies_to_install: tuple[str, ...] = ()
    restart_packages: tuple[str, ...] = ()


@dataclass
class _RegistryState:
    developer_mode: bool
    entries: dict[str, InstalledPluginEntry]
    pending_upgrades: list[PendingPluginUpgrade]
    upgrade_notices: list[UpgradeNotice]
    active_transaction: ActiveTransaction | None
    disabled_checkouts: set[str] = field(default_factory=set)
    epochs: dict[str, int] = field(default_factory=dict)


def _resolve_source_dir(source_directory: Path) -> Path:
    try:
        resolved = source_directory.expanduser().resolve()
        is_dir = resolved.is_dir()
    except OSError as exc:
        raise Rejected(Problem("invalid", "插件源码目录不存在或无法访问")) from exc
    if not is_dir:
        raise Rejected(Problem("invalid", "插件源码目录不存在或不是有效目录"))
    return resolved


def _capability_preview(
    manifest: PluginManifest,
    capability_versions: Mapping[str, int],
) -> tuple[tuple[PreviewCapability, ...], bool, str | None]:
    items: list[PreviewCapability] = []
    first_error: str | None = None
    for cap_id, cap_ver in sorted(manifest.capabilities.items()):
        expected = capability_versions.get(cap_id)
        if expected is None:
            reason = "声明了宿主未注册的能力类型"
            items.append(PreviewCapability(cap_id, cap_ver, "incompatible", reason))
            first_error = first_error or reason
        elif expected != cap_ver:
            reason = "能力接口主版本不兼容"
            items.append(PreviewCapability(cap_id, cap_ver, "incompatible", reason))
            first_error = first_error or reason
        else:
            items.append(PreviewCapability(cap_id, cap_ver, "discovered", None))
    return tuple(items), first_error is None, first_error


def _cleanup_descriptor(descriptor: PluginDescriptor | None) -> None:
    if descriptor is None:
        return
    prefix = descriptor.plugin_class.__module__.split(".")[0]
    if prefix.startswith("_plugin_"):
        cleanup_plugin_modules(prefix)


def _try_lock_file(stream: BinaryIO) -> bool:
    try:
        if sys.platform == "win32":
            if stream.seek(0, os.SEEK_END) == 0:
                stream.write(b"\0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _opt_str(raw: Mapping[str, Any], key: str) -> str | None:
    val = raw.get(key)
    return val if isinstance(val, str) else None


def _opt_source_kind(raw: Mapping[str, Any], key: str) -> InstallSourceKind | None:
    val = raw.get(key)
    if val in ("local", "zip", "git", "dev_source"):
        return val
    return None


def _parse_entry(plugin_id: str, item: Mapping[str, Any]) -> InstalledPluginEntry | None:
    version = item.get("version")
    source_kind = _opt_source_kind(item, "source_kind")
    installed_at = item.get("installed_at")
    if not isinstance(version, str) or source_kind is None or not isinstance(installed_at, str):
        return None
    raw_prev_pkgs = item.get("previous_packages")
    prev_pkgs = (
        {str(k): str(v) for k, v in raw_prev_pkgs.items() if isinstance(k, str) and isinstance(v, str)}
        if isinstance(raw_prev_pkgs, dict)
        else {}
    )
    return InstalledPluginEntry(
        plugin_id=plugin_id,
        version=version,
        source_kind=source_kind,
        installed_at=installed_at,
        source_location=_opt_str(item, "source_location"),
        source_ref=_opt_str(item, "source_ref"),
        installed_commit=_opt_str(item, "installed_commit"),
        backup_name=_opt_str(item, "backup_name"),
        previous_version=_opt_str(item, "previous_version"),
        previous_source_kind=_opt_source_kind(item, "previous_source_kind"),
        previous_source_location=_opt_str(item, "previous_source_location"),
        previous_source_ref=_opt_str(item, "previous_source_ref"),
        previous_commit=_opt_str(item, "previous_commit"),
        latest_version=_opt_str(item, "latest_version"),
        latest_tag=_opt_str(item, "latest_tag"),
        latest_commit=_opt_str(item, "latest_commit"),
        update_checked_at=_opt_str(item, "update_checked_at"),
        verify_after_restart=bool(item.get("verify_after_restart", False)),
        previous_packages=prev_pkgs,
    )


def _serialize_entry(entry: InstalledPluginEntry) -> dict[str, Any]:
    return {
        "version": entry.version,
        "source_kind": entry.source_kind,
        "installed_at": entry.installed_at,
        "source_location": entry.source_location,
        "source_ref": entry.source_ref,
        "installed_commit": entry.installed_commit,
        "backup_name": entry.backup_name,
        "previous_version": entry.previous_version,
        "previous_source_kind": entry.previous_source_kind,
        "previous_source_location": entry.previous_source_location,
        "previous_source_ref": entry.previous_source_ref,
        "previous_commit": entry.previous_commit,
        "latest_version": entry.latest_version,
        "latest_tag": entry.latest_tag,
        "latest_commit": entry.latest_commit,
        "update_checked_at": entry.update_checked_at,
        "verify_after_restart": entry.verify_after_restart,
        "previous_packages": dict(entry.previous_packages),
    }


def _parse_pending(item: Any) -> PendingPluginUpgrade | None:
    if not isinstance(item, dict):
        return None
    plugin_id = item.get("plugin_id")
    operation = item.get("operation")
    version = item.get("version")
    source_kind = item.get("source_kind")
    staging_name = item.get("staging_name")
    packages = item.get("packages")
    prev_pkgs = item.get("previous_packages")
    created_at = item.get("created_at")
    if (
        not isinstance(plugin_id, str)
        or operation not in ("install", "upgrade")
        or not isinstance(version, str)
        or source_kind not in ("local", "zip", "git")
        or not isinstance(staging_name, str)
        or not isinstance(packages, list)
        or not isinstance(prev_pkgs, dict)
        or not isinstance(created_at, str)
    ):
        return None
    return PendingPluginUpgrade(
        plugin_id=plugin_id,
        operation=operation,
        version=version,
        source_kind=source_kind,
        source_location=_opt_str(item, "source_location"),
        source_ref=_opt_str(item, "source_ref"),
        installed_commit=_opt_str(item, "installed_commit"),
        staging_name=staging_name,
        packages=tuple(str(p) for p in packages if isinstance(p, str)),
        previous_packages={str(k): str(v) for k, v in prev_pkgs.items() if isinstance(k, str) and isinstance(v, str)},
        created_at=created_at,
    )


def _serialize_pending(item: PendingPluginUpgrade) -> dict[str, Any]:
    return {
        "plugin_id": item.plugin_id,
        "operation": item.operation,
        "version": item.version,
        "source_kind": item.source_kind,
        "source_location": item.source_location,
        "source_ref": item.source_ref,
        "installed_commit": item.installed_commit,
        "staging_name": item.staging_name,
        "packages": list(item.packages),
        "previous_packages": dict(item.previous_packages),
        "created_at": item.created_at,
    }


def _parse_notice(item: Any) -> UpgradeNotice | None:
    if not isinstance(item, dict):
        return None
    plugin_id = item.get("plugin_id")
    message = item.get("message")
    created_at = item.get("created_at")
    if not isinstance(plugin_id, str) or not isinstance(message, str) or not isinstance(created_at, str):
        return None
    return UpgradeNotice(
        plugin_id=plugin_id,
        version=_opt_str(item, "version"),
        message=message,
        created_at=created_at,
    )


def _parse_transaction(raw: Any) -> ActiveTransaction | None:
    if not isinstance(raw, dict):
        return None
    kind = raw.get("kind")
    plugin_id = raw.get("plugin_id")
    started_at = raw.get("started_at")
    if kind not in ("install", "upgrade", "rollback", "uninstall") or not isinstance(plugin_id, str):
        return None
    if not isinstance(started_at, str):
        return None
    return ActiveTransaction(
        kind=kind,
        plugin_id=plugin_id,
        backup_name=_opt_str(raw, "backup_name"),
        started_at=started_at,
    )


def _is_git_checkout(path: Path) -> bool:
    return (path / ".git").exists()


def _remove_dir_if_exists(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)


def _move_dir(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        shutil.rmtree(dst)
    try:
        src.replace(dst)
    except OSError:
        shutil.move(str(src), str(dst))


class PluginStore:
    """
    工作台级共享插件安装存储；协调跨进程文件锁、原子目录切换、中断恢复与单步回退快照。
    """

    def __init__(self, root: Path, *, clock: Clock | None = None) -> None:
        self.root = root.resolve()
        self._clock = clock if clock is not None else SystemClock()
        self._lock = RLock()

    def _registry_path(self) -> Path:
        return self.root / PLUGIN_REGISTRY_NAME

    def _rollback_root(self) -> Path:
        return self.root / _ROLLBACK_DIR_NAME

    def _pending_root(self) -> Path:
        return self.root / _PENDING_DIR_NAME

    def _rollback_path(self, name: str) -> Path:
        return self._rollback_root() / name

    def _new_backup(self, plugin_id: str) -> Path:
        return self._rollback_root() / f"{uuid4().hex}_{plugin_id}"

    @contextlib.contextmanager
    def _store_lock(self, *, write: bool) -> Generator[None]:
        with self._lock:
            if not write and not self.root.exists():
                yield
                return
            self.root.mkdir(parents=True, exist_ok=True)
            lock_path = self.root / _STORE_LOCK_NAME
            stream = lock_path.open("a+b")
            acquired = False
            try:
                deadline = monotonic() + _LOCK_TIMEOUT_SECONDS
                while True:
                    if _try_lock_file(stream):
                        acquired = True
                        break
                    if monotonic() >= deadline:
                        raise Rejected(Problem("busy", "共享插件安装目录正由其他工作台操作，请稍后重试"))
                    sleep(0.02)
                yield
            finally:
                if acquired and sys.platform == "win32":
                    with contextlib.suppress(OSError):
                        stream.seek(0)
                        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                stream.close()

    def _load_state_unlocked(self) -> _RegistryState:
        path = self._registry_path()
        if not path.is_file():
            return _RegistryState(False, {}, [], [], None)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return _RegistryState(False, {}, [], [], None)
        if not isinstance(raw, dict):
            return _RegistryState(False, {}, [], [], None)
        fmt = raw.get("format")
        if fmt not in (PLUGIN_REGISTRY_FORMAT, _LEGACY_REGISTRY_FORMAT):
            return _RegistryState(False, {}, [], [], None)
        entries: dict[str, InstalledPluginEntry] = {}
        plugins = raw.get("plugins")
        if isinstance(plugins, dict):
            for plugin_id, item in plugins.items():
                if not isinstance(plugin_id, str) or not isinstance(item, dict):
                    continue
                parsed = _parse_entry(plugin_id, item)
                if parsed is not None:
                    entries[plugin_id] = parsed
        pending_list: list[PendingPluginUpgrade] = []
        raw_pending = raw.get("pending_upgrades")
        if isinstance(raw_pending, list):
            for item in raw_pending:
                parsed_pending = _parse_pending(item)
                if parsed_pending is not None:
                    pending_list.append(parsed_pending)
        notices: list[UpgradeNotice] = []
        raw_notices = raw.get("upgrade_notices")
        if isinstance(raw_notices, list):
            for item in raw_notices:
                parsed_notice = _parse_notice(item)
                if parsed_notice is not None:
                    notices.append(parsed_notice)
        disabled = raw.get("disabled_checkouts")
        epochs = raw.get("epochs")
        return _RegistryState(
            disabled_checkouts={key for key in disabled if isinstance(key, str)}
            if isinstance(disabled, list)
            else set(),
            epochs={key: value for key, value in epochs.items() if type(value) is int and value >= 0}
            if isinstance(epochs, dict)
            else {},
            developer_mode=bool(raw.get("developer_mode", False)),
            entries=entries,
            pending_upgrades=pending_list,
            upgrade_notices=notices,
            active_transaction=_parse_transaction(raw.get("active_transaction")),
        )

    def _save_state_unlocked(self, state: _RegistryState) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        document = {
            "format": PLUGIN_REGISTRY_FORMAT,
            "developer_mode": state.developer_mode,
            "disabled_checkouts": sorted(state.disabled_checkouts),
            "epochs": state.epochs,
            "plugins": {pid: _serialize_entry(entry) for pid, entry in sorted(state.entries.items())},
            "pending_upgrades": [_serialize_pending(item) for item in state.pending_upgrades],
            "upgrade_notices": [
                {
                    "plugin_id": item.plugin_id,
                    "version": item.version,
                    "message": item.message,
                    "created_at": item.created_at,
                }
                for item in state.upgrade_notices
            ],
            "active_transaction": (
                {
                    "kind": state.active_transaction.kind,
                    "plugin_id": state.active_transaction.plugin_id,
                    "backup_name": state.active_transaction.backup_name,
                    "started_at": state.active_transaction.started_at,
                }
                if state.active_transaction is not None
                else None
            ),
        }
        tmp = self._registry_path().with_name(f".{uuid4().hex}.tmp")
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(self._registry_path())

    def recover_interrupted(self) -> None:
        """
        恢复中断的安装、升级或回退事务，并清理无主暂存目录与临时文件；保留待重启升级队列。
        """
        if not self.root.exists():
            return
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            changed = False
            tx = state.active_transaction
            if tx is not None:
                dest = self.root / tx.plugin_id
                backup = self._rollback_path(tx.backup_name) if tx.backup_name else None
                if tx.kind == "install":
                    if dest.exists() and not _is_git_checkout(dest) and tx.plugin_id not in state.entries:
                        _remove_dir_if_exists(dest)
                elif tx.kind in ("upgrade", "rollback") and backup is not None and backup.is_dir():
                    if dest.exists() and not _is_git_checkout(dest):
                        current = state.entries.get(tx.plugin_id)
                        if tx.kind == "rollback" and current and tx.backup_name != tx.plugin_id:
                            _move_dir(dest, self._rollback_path(current.backup_name or tx.plugin_id))
                        else:
                            _remove_dir_if_exists(dest)
                    if not dest.exists():
                        _move_dir(backup, dest)
                state.active_transaction = None
                changed = True

            for child in tuple(self.root.iterdir()):
                if child.name.startswith(".staging_") and child.is_dir():
                    _remove_dir_if_exists(child)
                elif child.name.startswith(".") and child.name.endswith(".tmp") and child.is_file():
                    with contextlib.suppress(OSError):
                        child.unlink()

            active_pending_names = {item.staging_name for item in state.pending_upgrades}
            pending_root = self._pending_root()
            if pending_root.is_dir():
                for child in tuple(pending_root.iterdir()):
                    if child.name not in active_pending_names and child.is_dir():
                        _remove_dir_if_exists(child)

            backups = self._rollback_root()
            if backups.is_dir():
                retained = {entry.backup_name or key for key, entry in state.entries.items() if entry.previous_version}
                for path in backups.iterdir():
                    if path.name not in retained and path.is_dir() and not _is_git_checkout(path):
                        _remove_dir_if_exists(path)
            if changed:
                self._save_state_unlocked(state)

    def discovery_state(self) -> tuple[set[str], dict[str, int]]:
        with self._store_lock(write=False):
            state = self._load_state_unlocked()
            return state.disabled_checkouts, state.epochs

    def record_reload(self, plugin_id: str, epoch: int) -> None:
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            state.epochs[plugin_id] = epoch
            self._save_state_unlocked(state)

    def developer_mode(self) -> bool:
        """
        返回工作台级开发者模式开关状态。
        """
        with self._store_lock(write=False):
            return self._load_state_unlocked().developer_mode

    def set_developer_mode(self, enabled: bool) -> bool:
        """
        更新并持久化工作台级开发者模式开关。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            state.developer_mode = bool(enabled)
            self._save_state_unlocked(state)
            return state.developer_mode

    def list_entries(self) -> dict[str, InstalledPluginEntry]:
        """
        读取工作台共享安装登记表；登记文件不存在时返回空字典。
        """
        with self._store_lock(write=False):
            return dict(self._load_state_unlocked().entries)

    def pending_upgrades(self) -> tuple[PendingPluginUpgrade, ...]:
        """
        返回等待用户发起重启以替换已加载共享依赖的安装或升级列表。
        """
        with self._store_lock(write=False):
            return tuple(self._load_state_unlocked().pending_upgrades)

    def upgrade_notices(self) -> tuple[UpgradeNotice, ...]:
        """
        返回重启后升级或回退核验产生的脱敏通知列表。
        """
        with self._store_lock(write=False):
            return tuple(self._load_state_unlocked().upgrade_notices)

    def record_upgrade_notice(self, plugin_id: str, version: str | None, message: str) -> None:
        """
        追加一条脱敏后的升级或重启恢复通知。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            state.upgrade_notices.append(
                UpgradeNotice(
                    plugin_id=plugin_id,
                    version=version,
                    message=message,
                    created_at=self._clock.now().isoformat(),
                )
            )
            state.upgrade_notices = state.upgrade_notices[-20:]
            self._save_state_unlocked(state)

    def clear_upgrade_notices(self) -> None:
        """
        清空升级通知列表。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            state.upgrade_notices.clear()
            self._save_state_unlocked(state)

    def mark_restart_verified(self, plugin_id: str) -> None:
        """
        清除重启后待核验标记。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            entry = state.entries.get(plugin_id)
            if entry is None or (not entry.verify_after_restart and not entry.previous_packages):
                return
            state.entries[plugin_id] = replace(entry, verify_after_restart=False, previous_packages={})
            self._save_state_unlocked(state)

    def has_rollback(self, plugin_id: str) -> bool:
        """
        判断工作台是否保留了指定插件上一个可用版本的回退快照。
        """
        with self._store_lock(write=False):
            state = self._load_state_unlocked()
            entry = state.entries.get(plugin_id)
            if entry is None or not entry.previous_version:
                return False
            if entry.source_kind == "dev_source":
                return False
            return self._rollback_path(entry.backup_name or plugin_id).is_dir()

    def plugin_directory(self, plugin_id: str) -> Path | None:
        """
        返回插件实际加载目录；开发者模式直连源码指向原目录，其余指向共享安装目录。
        """
        entry = self.list_entries().get(plugin_id)
        if entry is not None and entry.source_kind == "dev_source" and entry.source_location:
            return Path(entry.source_location)
        candidate = self.root / plugin_id
        return candidate if candidate.is_dir() else None

    def _existing_version(
        self,
        plugin_id: str,
        existing_ids: Mapping[str, str | None],
        entries: Mapping[str, InstalledPluginEntry],
    ) -> tuple[bool, str | None]:
        if plugin_id in existing_ids:
            return True, existing_ids[plugin_id]
        if plugin_id in entries:
            return True, entries[plugin_id].version
        if (self.root / plugin_id).exists():
            return True, None
        return False, None

    def preview_staged(
        self,
        staged_directory: Path,
        *,
        source_kind: InstallSourceKind,
        existing_ids: Mapping[str, str | None],
        capability_versions: Mapping[str, int],
        upgrade_target: str | None = None,
        dependency_plan: DependencyPlan | None = None,
        python_version: tuple[int, int, int] | None = None,
        require_matching_dir_name: bool = True,
    ) -> LocalInstallPreview:
        """
        离线核验已物化暂存目录的 `plugin.toml`、兼容性、依赖状态与重复或跨 ID 冲突。
        """
        resolved = _resolve_source_dir(staged_directory)
        loaded_manifest = capture_untrusted(
            lambda: load_plugin_manifest(resolved, require_matching_dir_name=require_matching_dir_name)
        )
        if loaded_manifest.failure is not None:
            raise Rejected(Problem("invalid", format_plugin_failure(loaded_manifest.failure)))
        manifest = loaded_manifest.value
        assert manifest is not None

        if upgrade_target is not None and manifest.plugin_id != upgrade_target:
            raise Rejected(
                Problem("invalid", f"升级包 plugin_id（{manifest.plugin_id}）与目标插件（{upgrade_target}）不一致")
            )

        caps, caps_ok, caps_reason = _capability_preview(manifest, capability_versions)
        env_check = capture_untrusted(
            lambda: validate_manifest(
                manifest,
                expected_plugin_id=resolved.name if require_matching_dir_name else None,
                python_version=python_version,
            )
        )
        if env_check.failure is not None:
            if isinstance(env_check.failure, PluginIncompatibleError):
                compatible = False
                compat_reason: str | None = format_plugin_failure(env_check.failure)
            else:
                raise Rejected(Problem("invalid", format_plugin_failure(env_check.failure)))
        elif not caps_ok:
            compatible = False
            compat_reason = caps_reason
        else:
            compatible = True
            compat_reason = None

        entries = self.list_entries()
        already_installed, installed_version = self._existing_version(manifest.plugin_id, existing_ids, entries)

        if compatible and (upgrade_target is not None or not already_installed):
            importlib.invalidate_caches()
            descriptor_outcome = capture_untrusted(
                lambda: load_plugin_descriptor(
                    resolved,
                    capability_versions=capability_versions,
                    python_version=python_version,
                    require_matching_dir_name=require_matching_dir_name,
                )
            )
            if descriptor_outcome.failure is not None:
                raise Rejected(Problem("invalid", format_plugin_failure(descriptor_outcome.failure)))
            _cleanup_descriptor(descriptor_outcome.value)

        dep_conflicts = tuple(item.message for item in dependency_plan.conflicts) if dependency_plan else ()
        deps_to_install = (*dependency_plan.to_install, *dependency_plan.to_upgrade) if dependency_plan else ()
        restart_pkgs = dependency_plan.restart_required if dependency_plan else ()

        if upgrade_target is None and already_installed:
            return LocalInstallPreview(
                plugin_id=manifest.plugin_id,
                name=manifest.name,
                version=manifest.version,
                framework_version=manifest.framework_version,
                requires_python=manifest.requires_python,
                capabilities=caps,
                dependencies=manifest.dependencies,
                compatible=compatible,
                already_installed=True,
                installed_version=installed_version,
                can_install=False,
                reason=_DUPLICATE_ID_MESSAGE,
                source_kind=source_kind,
                dependency_conflicts=dep_conflicts,
                dependencies_to_install=deps_to_install,
                restart_packages=restart_pkgs,
            )

        reason = compat_reason
        can_proceed = compatible
        if dep_conflicts:
            can_proceed = False
            reason = "；".join(dep_conflicts)
        elif restart_pkgs and reason is None:
            reason = f"需要重启以替换已加载依赖：{'、'.join(restart_pkgs)}"

        return LocalInstallPreview(
            plugin_id=manifest.plugin_id,
            name=manifest.name,
            version=manifest.version,
            framework_version=manifest.framework_version,
            requires_python=manifest.requires_python,
            capabilities=caps,
            dependencies=manifest.dependencies,
            compatible=compatible,
            already_installed=already_installed,
            installed_version=installed_version,
            can_install=can_proceed,
            reason=reason,
            source_kind=source_kind,
            dependency_conflicts=dep_conflicts,
            dependencies_to_install=deps_to_install,
            restart_packages=restart_pkgs,
        )

    def load_staged_manifest_and_descriptor(
        self,
        staged_directory: Path,
        *,
        expected_plugin_id: str | None = None,
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
        fresh_source: bool = False,
        require_matching_dir_name: bool = True,
    ) -> PluginDescriptor:
        """
        从暂存目录读取并校验 `plugin.toml` 及入口 `Plugin` 类；不修改安装目录。
        """
        manifest_outcome = capture_untrusted(
            lambda: load_plugin_manifest(staged_directory, require_matching_dir_name=require_matching_dir_name)
        )
        if manifest_outcome.failure is not None:
            raise Rejected(Problem("invalid", format_plugin_failure(manifest_outcome.failure)))
        manifest = manifest_outcome.value
        assert manifest is not None
        if expected_plugin_id is not None and manifest.plugin_id != expected_plugin_id:
            raise Rejected(
                Problem("invalid", f"升级包 plugin_id（{manifest.plugin_id}）与目标插件（{expected_plugin_id}）不一致")
            )
        validation = capture_untrusted(
            lambda: validate_manifest(
                manifest,
                expected_plugin_id=staged_directory.name if require_matching_dir_name else None,
                capability_versions=capability_versions,
                python_version=python_version,
            )
        )
        if validation.failure is not None:
            raise Rejected(Problem("invalid", format_plugin_failure(validation.failure)))
        importlib.invalidate_caches()
        loaded = capture_untrusted(
            lambda: load_plugin_descriptor(
                staged_directory,
                capability_versions=capability_versions,
                python_version=python_version,
                fresh_source=fresh_source,
                require_matching_dir_name=require_matching_dir_name,
            )
        )
        if loaded.failure is not None:
            raise Rejected(Problem("invalid", format_plugin_failure(loaded.failure)))
        descriptor = loaded.value
        assert descriptor is not None
        return descriptor

    def stage_pending_upgrade(
        self,
        staged_directory: Path,
        manifest: PluginManifest,
        *,
        operation: Literal["install", "upgrade"],
        source_kind: ManagedSourceKind,
        source_location: str | None,
        source_ref: str | None,
        installed_commit: str | None,
        packages: Sequence[str],
        previous_packages: Mapping[str, str],
    ) -> PendingPluginUpgrade:
        """
        暂存因替换已加载共享依赖而延后至重启应用的安装包或升级包，不修改当前运行版本。
        """
        with self._store_lock(write=True):
            pending_root = self._pending_root()
            pending_root.mkdir(parents=True, exist_ok=True)
            staging_name = f"{manifest.plugin_id}_{uuid4().hex}"
            target_dir = pending_root / staging_name
            try:
                shutil.copytree(staged_directory, target_dir)
            except OSError as exc:
                raise Rejected(Problem("read_failed", "保存待重启插件暂存包失败，请检查目录权限")) from exc

            state = self._load_state_unlocked()
            retained: list[PendingPluginUpgrade] = []
            for item in state.pending_upgrades:
                if item.plugin_id == manifest.plugin_id:
                    _remove_dir_if_exists(pending_root / item.staging_name)
                else:
                    retained.append(item)
            pending = PendingPluginUpgrade(
                plugin_id=manifest.plugin_id,
                operation=operation,
                version=manifest.version,
                source_kind=source_kind,
                source_location=source_location,
                source_ref=source_ref,
                installed_commit=installed_commit,
                staging_name=staging_name,
                packages=tuple(packages),
                previous_packages=dict(previous_packages),
                created_at=self._clock.now().isoformat(),
            )
            retained.append(pending)
            state.pending_upgrades = retained
            self._save_state_unlocked(state)
            return pending

    def commit_install(
        self,
        staged_directory: Path,
        manifest: PluginManifest,
        *,
        source_kind: ManagedSourceKind,
        source_location: str | None,
        source_ref: str | None,
        installed_commit: str | None,
        existing_ids: Mapping[str, str | None],
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> tuple[PluginDescriptor, InstalledPluginEntry]:
        """
        将已校验的暂存插件目录原子写入工作台共享安装存储并更新登记表；重复 ID 返回冲突。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            already_installed, _ = self._existing_version(manifest.plugin_id, existing_ids, state.entries)
            if already_installed:
                raise Rejected(Problem("reference_conflict", _DUPLICATE_ID_MESSAGE))

            destination = self.root / manifest.plugin_id
            moved = False
            state.active_transaction = ActiveTransaction(
                kind="install",
                plugin_id=manifest.plugin_id,
                backup_name=None,
                started_at=self._clock.now().isoformat(),
            )
            self._save_state_unlocked(state)
            try:
                try:
                    _move_dir(staged_directory, destination)
                    moved = True
                except OSError as exc:
                    raise Rejected(Problem("read_failed", "写入工作台插件目录失败，请检查目录权限")) from exc

                entry = InstalledPluginEntry(
                    plugin_id=manifest.plugin_id,
                    version=manifest.version,
                    source_kind=source_kind,
                    installed_at=self._clock.now().isoformat(),
                    source_location=source_location,
                    source_ref=source_ref,
                    installed_commit=installed_commit,
                )
                importlib.invalidate_caches()
                final_outcome = capture_untrusted(
                    lambda: load_plugin_descriptor(
                        destination,
                        capability_versions=capability_versions,
                        python_version=python_version,
                    )
                )
                if final_outcome.failure is not None:
                    raise Rejected(Problem("invalid", format_plugin_failure(final_outcome.failure)))
                descriptor = final_outcome.value
                assert descriptor is not None
                state.entries[manifest.plugin_id] = entry
                state.disabled_checkouts.discard(manifest.plugin_id)
                state.active_transaction = None
                try:
                    self._save_state_unlocked(state)
                except OSError as exc:
                    raise Rejected(Problem("read_failed", "保存插件安装登记表失败，请检查目录权限")) from exc

                return descriptor, entry
            except BaseException:
                state = self._load_state_unlocked()
                state.active_transaction = None
                with contextlib.suppress(OSError):
                    self._save_state_unlocked(state)
                if moved and destination.exists() and not _is_git_checkout(destination):
                    _remove_dir_if_exists(destination)
                raise

    def _commit_version(self, state: _RegistryState, entry: InstalledPluginEntry, epoch: int) -> None:
        state.entries[entry.plugin_id] = entry
        state.epochs[entry.plugin_id] = epoch
        state.active_transaction = None
        self._save_state_unlocked(state)

    @contextlib.contextmanager
    def prepare_upgrade(
        self,
        staged_directory: Path,
        manifest: PluginManifest,
        *,
        source_kind: ManagedSourceKind,
        source_location: str | None,
        source_ref: str | None,
        installed_commit: str | None,
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> Generator[tuple[PluginDescriptor, Callable[[int], None]]]:
        """
        原子升级已安装插件并保留上一可用版本快照；若原为开发者直连源码或含独立 `.git`，绝不修改原目录。
        """
        plugin_id = manifest.plugin_id
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            prev_entry = state.entries.get(plugin_id)
            destination = self.root / plugin_id
            backup_path = self._new_backup(plugin_id)
            old_dir_backed_up = False
            was_dev_or_git = (prev_entry is not None and prev_entry.source_kind == "dev_source") or _is_git_checkout(
                destination
            )
            if was_dev_or_git:
                raise Rejected(
                    Problem("unsupported", "当前插件指向开发者源码或包含独立 .git 仓库，请先解除登记后再安装托管版本")
                )

            previous_version = prev_entry.version if prev_entry is not None else None
            if previous_version is None and destination.is_dir():
                old_manifest = capture_untrusted(lambda: load_plugin_manifest(destination))
                if old_manifest.failure is None and old_manifest.value is not None:
                    previous_version = old_manifest.value.version

            state.active_transaction = ActiveTransaction(
                kind="upgrade",
                plugin_id=plugin_id,
                backup_name=backup_path.name if destination.is_dir() else None,
                started_at=self._clock.now().isoformat(),
            )
            self._save_state_unlocked(state)
            try:
                if destination.is_dir():
                    _move_dir(destination, backup_path)
                    old_dir_backed_up = True
                _move_dir(staged_directory, destination)
                entry = InstalledPluginEntry(
                    plugin_id=plugin_id,
                    version=manifest.version,
                    source_kind=source_kind,
                    installed_at=self._clock.now().isoformat(),
                    source_location=source_location,
                    source_ref=source_ref,
                    installed_commit=installed_commit,
                    backup_name=backup_path.name,
                    previous_version=previous_version,
                    previous_source_kind=prev_entry.source_kind if prev_entry is not None else None,
                    previous_source_location=prev_entry.source_location if prev_entry is not None else None,
                    previous_source_ref=prev_entry.source_ref if prev_entry is not None else None,
                    previous_commit=prev_entry.installed_commit if prev_entry is not None else None,
                    latest_version=None,
                    latest_tag=None,
                    latest_commit=None,
                    update_checked_at=prev_entry.update_checked_at if prev_entry is not None else None,
                    verify_after_restart=False,
                )
                importlib.invalidate_caches()
                final_descriptor = self.load_staged_manifest_and_descriptor(
                    destination,
                    expected_plugin_id=plugin_id,
                    capability_versions=capability_versions,
                    python_version=python_version,
                )

                yield final_descriptor, partial(self._commit_version, state, entry)
                if state.active_transaction is not None:
                    raise RuntimeError("插件切换尚未验证")
                if prev_entry and prev_entry.previous_version:
                    _remove_dir_if_exists(self._rollback_path(prev_entry.backup_name or plugin_id))
            except BaseException:
                state = self._load_state_unlocked()
                if state.active_transaction is None:
                    raise
                if old_dir_backed_up and backup_path.is_dir():
                    _remove_dir_if_exists(destination)
                    _move_dir(backup_path, destination)
                if prev_entry is not None:
                    state.entries[plugin_id] = prev_entry
                else:
                    state.entries.pop(plugin_id, None)
                state.active_transaction = None
                with contextlib.suppress(OSError):
                    self._save_state_unlocked(state)
                raise

    def restore_previous_version(
        self,
        plugin_id: str,
        previous_entry: InstalledPluginEntry | None,
    ) -> bool:
        """
        将最近一次已提交升级或回退恢复至先前目录与登记记录；不修改数据目录配置与凭据。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            current = state.entries.get(plugin_id)
            backup_path = self._rollback_path(current.backup_name if current and current.backup_name else plugin_id)
            destination = self.root / plugin_id
            if not backup_path.is_dir():
                return False
            if destination.exists() and not _is_git_checkout(destination):
                _remove_dir_if_exists(destination)
            if not destination.exists():
                _move_dir(backup_path, destination)
            if previous_entry is not None:
                state.entries[plugin_id] = replace(previous_entry, verify_after_restart=False, previous_packages={})
            else:
                state.entries.pop(plugin_id, None)
            state.active_transaction = None
            self._save_state_unlocked(state)
            importlib.invalidate_caches()
            return True

    def load_rollback_descriptor(
        self,
        plugin_id: str,
        *,
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> PluginDescriptor:
        """
        在执行回退前加载并校验回退快照目录，不修改当前运行目录。
        """
        entry = self.list_entries().get(plugin_id)
        backup_path = self._rollback_path(entry.backup_name if entry and entry.backup_name else plugin_id)
        if not backup_path.is_dir():
            raise Rejected(Problem("not_found", "该插件没有可回退的上一可用版本"))
        return self.load_staged_manifest_and_descriptor(
            backup_path,
            require_matching_dir_name=False,
            expected_plugin_id=plugin_id,
            capability_versions=capability_versions,
            python_version=python_version,
        )

    @contextlib.contextmanager
    def prepare_rollback(
        self,
        plugin_id: str,
        *,
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> Generator[tuple[PluginDescriptor, Callable[[int], None]]]:
        """
        将当前安装目录替换为保留的上一可用版本快照，并清除单步回退记录。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            current_entry = state.entries.get(plugin_id)
            if current_entry is None or not current_entry.previous_version:
                raise Rejected(Problem("not_found", "该插件没有可回退的上一可用版本"))
            if current_entry.source_kind == "dev_source":
                raise Rejected(Problem("unsupported", "开发者直连源码插件不支持托管回退"))
            backup_path = self._rollback_path(current_entry.backup_name or plugin_id)
            destination = self.root / plugin_id
            if not backup_path.is_dir() or _is_git_checkout(destination):
                raise Rejected(Problem("not_found", "未找到可回退的上一版本快照"))

            temp_current = self._new_backup(plugin_id)
            state.active_transaction = ActiveTransaction(
                kind="rollback",
                plugin_id=plugin_id,
                backup_name=temp_current.name,
                started_at=self._clock.now().isoformat(),
            )
            self._save_state_unlocked(state)
            try:
                _move_dir(destination, temp_current)
                _move_dir(backup_path, destination)
                rolled_entry = InstalledPluginEntry(
                    plugin_id=plugin_id,
                    version=current_entry.previous_version,
                    source_kind=current_entry.previous_source_kind or current_entry.source_kind,
                    installed_at=self._clock.now().isoformat(),
                    source_location=current_entry.previous_source_location,
                    source_ref=current_entry.previous_source_ref,
                    installed_commit=current_entry.previous_commit,
                    latest_version=None,
                    latest_tag=None,
                    latest_commit=None,
                    update_checked_at=current_entry.update_checked_at,
                )
                importlib.invalidate_caches()
                final_descriptor = self.load_staged_manifest_and_descriptor(
                    destination,
                    expected_plugin_id=plugin_id,
                    capability_versions=capability_versions,
                    python_version=python_version,
                )

                yield final_descriptor, partial(self._commit_version, state, rolled_entry)
                if state.active_transaction is not None:
                    raise RuntimeError("插件切换尚未验证")
                _remove_dir_if_exists(temp_current)
            except BaseException:
                state = self._load_state_unlocked()
                if state.active_transaction is None:
                    raise
                if temp_current.is_dir():
                    if destination.is_dir():
                        _move_dir(destination, backup_path)
                    _move_dir(temp_current, destination)
                state.entries[plugin_id] = current_entry
                state.active_transaction = None
                with contextlib.suppress(OSError):
                    self._save_state_unlocked(state)
                raise

    def register_dev_source(
        self,
        source_directory: Path,
        *,
        existing_ids: Mapping[str, str | None],
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> tuple[PluginDescriptor, InstalledPluginEntry]:
        """
        在开发者模式下直接登记本地源码目录路径，不复制或修改原目录与版本库。
        """
        resolved = _resolve_source_dir(source_directory)
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            if not state.developer_mode:
                raise Rejected(Problem("unsupported", "请先开启开发者模式后再直接加载本地源码"))
            descriptor = self.load_staged_manifest_and_descriptor(
                resolved,
                capability_versions=capability_versions,
                python_version=python_version,
                fresh_source=True,
                require_matching_dir_name=False,
            )
            plugin_id = descriptor.manifest.plugin_id
            already_installed, _ = self._existing_version(plugin_id, existing_ids, state.entries)
            if plugin_id in state.disabled_checkouts and resolved == self.root / plugin_id:
                state.disabled_checkouts.remove(plugin_id)
                already_installed = False
            if already_installed:
                _cleanup_descriptor(descriptor)
                raise Rejected(Problem("reference_conflict", _DUPLICATE_ID_MESSAGE))
            entry = InstalledPluginEntry(
                plugin_id=plugin_id,
                version=descriptor.manifest.version,
                source_kind="dev_source",
                installed_at=self._clock.now().isoformat(),
                source_location=str(resolved),
            )
            state.entries[plugin_id] = entry
            self._save_state_unlocked(state)
            return descriptor, entry

    def uninstall(self, plugin_id: str) -> tuple[bool, bool]:
        """
        从共享登记表卸载插件并移除工作台拥有的目录与回退快照；绝不删除开发者源码目录或独立 `.git` 仓库。

        :return: `(是否移除了登记或目录, 是否实际删除了安装文件)`。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            entry = state.entries.pop(plugin_id, None)
            removed_entry = entry is not None

            pending_root = self._pending_root()
            next_pending: list[PendingPluginUpgrade] = []
            for item in state.pending_upgrades:
                if item.plugin_id == plugin_id:
                    _remove_dir_if_exists(pending_root / item.staging_name)
                    removed_entry = True
                else:
                    next_pending.append(item)
            state.pending_upgrades = next_pending

            if entry and entry.previous_version:
                _remove_dir_if_exists(self._rollback_path(entry.backup_name or plugin_id))
            if _is_git_checkout(self.root / plugin_id) or (
                entry and entry.source_kind == "dev_source" and (self.root / plugin_id).is_dir()
            ):
                state.disabled_checkouts.add(plugin_id)
                removed_entry = True

            deleted_files = False
            destination = self.root / plugin_id
            is_dev = entry is not None and entry.source_kind == "dev_source"
            if not is_dev and destination.is_dir() and not _is_git_checkout(destination):
                _remove_dir_if_exists(destination)
                deleted_files = True

            self._save_state_unlocked(state)
            return removed_entry or deleted_files, deleted_files

    def record_git_update(self, plugin_id: str, update: GitUpdateInfo | None, checked_at: str) -> None:
        """
        更新登记表中 Git 来源插件的最新可用版本标签及检查时间。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            entry = state.entries.get(plugin_id)
            if entry is None:
                return
            state.entries[plugin_id] = replace(
                entry,
                latest_version=update.latest_version if update is not None else None,
                latest_tag=update.latest_tag if update is not None else None,
                latest_commit=update.latest_commit if update is not None else None,
                update_checked_at=checked_at,
            )
            self._save_state_unlocked(state)

    def apply_pending_upgrades(self, deps_manager: DependencyManager) -> tuple[str, ...]:
        """
        在重启引导期（导入任何插件代码前）应用延后的依赖替换并落盘待重启插件包。

        失败时恢复先前依赖并保留旧插件版本，同时记录脱敏升级通知。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            if not state.pending_upgrades:
                return ()
            pending_root = self._pending_root()
            pending_items = list(state.pending_upgrades)
            applied: list[str] = []
            remaining: list[PendingPluginUpgrade] = []
            for idx, item in enumerate(pending_items):
                staged_dir = pending_root / item.staging_name
                if not staged_dir.is_dir():
                    state.upgrade_notices.append(
                        UpgradeNotice(
                            plugin_id=item.plugin_id,
                            version=item.version,
                            message="待重启的插件暂存包已缺失，已保留原版本",
                            created_at=self._clock.now().isoformat(),
                        )
                    )
                    state.pending_upgrades = [*remaining, *pending_items[idx + 1 :]]
                    state.upgrade_notices = state.upgrade_notices[-20:]
                    self._save_state_unlocked(state)
                    continue
                try:
                    deps_manager.apply_restart_packages(item.packages, item.previous_packages)
                except Rejected as exc:
                    state.upgrade_notices.append(
                        UpgradeNotice(
                            plugin_id=item.plugin_id,
                            version=item.version,
                            message=f"重启更新依赖失败，已保留原版本：{exc.problem.message}",
                            created_at=self._clock.now().isoformat(),
                        )
                    )
                    _remove_dir_if_exists(staged_dir)
                    state.pending_upgrades = [*remaining, *pending_items[idx + 1 :]]
                    state.upgrade_notices = state.upgrade_notices[-20:]
                    self._save_state_unlocked(state)
                    continue

                destination = self.root / item.plugin_id
                backup_path = self._new_backup(item.plugin_id)
                prev_entry = state.entries.get(item.plugin_id)
                if (
                    (prev_entry is not None and prev_entry.source_kind == "dev_source")
                    or _is_git_checkout(destination)
                    or (item.operation == "install" and destination.exists())
                ):
                    deps_manager.restore_packages(item.previous_packages)
                    state.upgrade_notices.append(
                        UpgradeNotice(
                            plugin_id=item.plugin_id,
                            version=item.version,
                            message="目标目录已被占用或属于开发者源码，已取消覆盖",
                            created_at=self._clock.now().isoformat(),
                        )
                    )
                    _remove_dir_if_exists(staged_dir)
                    state.pending_upgrades = [*remaining, *pending_items[idx + 1 :]]
                    state.upgrade_notices = state.upgrade_notices[-20:]
                    self._save_state_unlocked(state)
                    continue

                old_dir_backed_up = False
                dest_installed = False
                state.active_transaction = ActiveTransaction(
                    kind=item.operation,
                    plugin_id=item.plugin_id,
                    backup_name=(backup_path.name if item.operation == "upgrade" and destination.is_dir() else None),
                    started_at=self._clock.now().isoformat(),
                )
                self._save_state_unlocked(state)
                try:
                    if item.operation == "upgrade":
                        prev_version = prev_entry.version if prev_entry is not None else None
                        if prev_version is None and destination.is_dir():
                            old_manifest = capture_untrusted(lambda d=destination: load_plugin_manifest(d))
                            if old_manifest.failure is None and old_manifest.value is not None:
                                prev_version = old_manifest.value.version
                        if destination.is_dir():
                            _move_dir(destination, backup_path)
                            old_dir_backed_up = True
                        _move_dir(staged_dir, destination)
                        dest_installed = True
                        state.entries[item.plugin_id] = InstalledPluginEntry(
                            plugin_id=item.plugin_id,
                            version=item.version,
                            source_kind=item.source_kind,
                            installed_at=self._clock.now().isoformat(),
                            source_location=item.source_location,
                            source_ref=item.source_ref,
                            installed_commit=item.installed_commit,
                            backup_name=backup_path.name,
                            previous_version=prev_version,
                            previous_source_kind=prev_entry.source_kind if prev_entry is not None else None,
                            previous_source_location=prev_entry.source_location if prev_entry is not None else None,
                            previous_source_ref=prev_entry.source_ref if prev_entry is not None else None,
                            previous_commit=prev_entry.installed_commit if prev_entry is not None else None,
                            verify_after_restart=True,
                            previous_packages=dict(item.previous_packages),
                        )
                    else:
                        _move_dir(staged_dir, destination)
                        dest_installed = True
                        state.entries[item.plugin_id] = InstalledPluginEntry(
                            plugin_id=item.plugin_id,
                            version=item.version,
                            source_kind=item.source_kind,
                            installed_at=self._clock.now().isoformat(),
                            source_location=item.source_location,
                            source_ref=item.source_ref,
                            installed_commit=item.installed_commit,
                            verify_after_restart=True,
                            previous_packages=dict(item.previous_packages),
                        )
                except OSError:
                    recovered = True
                    if item.operation == "upgrade":
                        if old_dir_backed_up and backup_path.is_dir():
                            if (dest_installed or destination.exists()) and not _is_git_checkout(destination):
                                _remove_dir_if_exists(destination)
                            try:
                                if not destination.exists():
                                    _move_dir(backup_path, destination)
                            except OSError:
                                recovered = False
                    elif dest_installed and destination.exists() and not _is_git_checkout(destination):
                        _remove_dir_if_exists(destination)
                    deps_manager.restore_packages(item.previous_packages)
                    state.upgrade_notices.append(
                        UpgradeNotice(
                            plugin_id=item.plugin_id,
                            version=item.version,
                            message="重启切换插件目录失败，已保留原版本并恢复先前依赖",
                            created_at=self._clock.now().isoformat(),
                        )
                    )
                    if recovered:
                        state.active_transaction = None
                    remaining.extend(pending_items[idx + 1 :])
                    break

                state.active_transaction = None
                state.disabled_checkouts.discard(item.plugin_id)
                if item.operation == "upgrade":
                    state.epochs[item.plugin_id] = state.epochs.get(item.plugin_id, 0) + 1
                applied.append(item.plugin_id)
                state.pending_upgrades = [*remaining, *pending_items[idx + 1 :]]
                state.upgrade_notices = state.upgrade_notices[-20:]
                self._save_state_unlocked(state)

            state.pending_upgrades = remaining
            state.upgrade_notices = state.upgrade_notices[-20:]
            self._save_state_unlocked(state)
            importlib.invalidate_caches()
            return tuple(applied)


__all__ = [
    "PLUGIN_REGISTRY_FORMAT",
    "PLUGIN_REGISTRY_NAME",
    "ActiveTransaction",
    "InstallSourceKind",
    "InstalledPluginEntry",
    "LocalInstallPreview",
    "ManagedSourceKind",
    "PendingPluginUpgrade",
    "PluginStore",
    "PreviewCapability",
    "UpgradeNotice",
]
