from __future__ import annotations

import contextlib
import importlib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Any, Literal, Protocol
from uuid import uuid4

from tradedag_sdk import (
    PLUGIN_ENTRY_POINT_GROUP,
    PLUGIN_MANIFEST_NAME,
    DirectUrlInfo,
    PluginDescriptor,
    PluginIncompatibleError,
    PluginLoadError,
    PluginManifest,
    PluginSourceKind,
    SystemClock,
    canonicalize_package_name,
    cleanup_plugin_modules,
    format_plugin_failure,
    load_distribution_manifest,
    load_distribution_plugin,
    load_plugin_descriptor,
    load_plugin_manifest,
    parse_pyproject_text,
    read_direct_url,
)
from tradedag_sdk.loading import _parse_entry_point_value, _resolve_package_location

from tradedag.kernel.errors import capture_untrusted
from tradedag.kernel.types import Clock, Problem, Rejected

from .deps import DependencyManager, DependencyPlan
from .sources import GitUpdateInfo

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

PLUGIN_STATE_NAME = "plugin-state.json"
_LOCK_NAME = ".plugin-state.lock"
_PENDING_DIR_NAME = "pending"
_ROLLBACK_DIR_NAME = "rollback"
_STAGING_DIR_NAME = "staging"
_STATE_VERSION = 1

type ManagedInstallSource = Literal["zip", "git"]
type PreviewSourceKind = Literal["zip", "git", "editable"]


@dataclass(frozen=True)
class PackageSourceMeta:
    """
    通过工作台安装时补充保留的来源元数据与 `pyproject.toml` 文本，使非可编辑 wheel 仍可静态解析清单与原始来源。
    """

    plugin_id: str
    package_name: str
    version: str
    source_kind: PluginSourceKind
    source_location: str | None = None
    source_ref: str | None = None
    installed_commit: str | None = None
    pyproject_text: str | None = None
    installed_at: str = ""


@dataclass(frozen=True)
class UpdateCheckRecord:
    """
    最近一次检查上游 Git 仓库版本标签的结果缓存。
    """

    latest_version: str | None = None
    latest_tag: str | None = None
    latest_commit: str | None = None
    checked_at: str | None = None


@dataclass(frozen=True)
class RollbackSnapshot:
    """
    非可编辑插件升级前保留的单步回退快照（存储上一版本的源码目录副本与来源信息）。
    """

    plugin_id: str
    package_name: str
    version: str
    snapshot_dir: str
    source_kind: PluginSourceKind
    source_location: str | None = None
    source_ref: str | None = None
    installed_commit: str | None = None
    pyproject_text: str | None = None


@dataclass(frozen=True)
class PendingPluginUpgrade:
    """
    因需要替换已加载的共享依赖而排队等待用户重启时应用的插件安装或升级任务。
    """

    plugin_id: str
    operation: Literal["install", "upgrade"]
    package_name: str
    version: str
    source_kind: ManagedInstallSource
    source_location: str | None
    source_ref: str | None
    installed_commit: str | None
    staged_dir: str
    dependencies_to_apply: tuple[str, ...]
    packages: tuple[str, ...]
    created_at: str
    pyproject_text: str | None = None


@dataclass(frozen=True)
class UpgradeNotice:
    """
    重启应用待处理插件升级或失败回退后保留的脱敏用户通知。
    """

    plugin_id: str
    version: str | None
    message: str
    created_at: str


@dataclass(frozen=True)
class DiscoveredPackage:
    """
    从当前 Python 环境 `entry_points(group="tradedag.plugins")` 发现的单个已安装插件包记录。
    """

    plugin_id: str
    package_name: str
    distribution: importlib.metadata.Distribution
    manifest: PluginManifest | None
    load_error: str | None
    source_kind: PluginSourceKind
    source_location: str | None
    source_ref: str | None
    installed_commit: str | None
    repository_url: str | None
    editable: bool
    update: UpdateCheckRecord | None = None
    rollback: RollbackSnapshot | None = None


@dataclass(frozen=True)
class LocalInstallPreview:
    """
    安装或升级前对候选插件包完成的静态清单、兼容性、依赖冲突与重复安装核验结果。
    """

    plugin_id: str
    name: str
    version: str
    package_name: str
    framework_version: int
    requires_python: str
    capabilities: tuple[tuple[str, int, Literal["discovered", "incompatible"], str | None], ...]
    dependencies: tuple[str, ...]
    compatible: bool
    already_installed: bool
    installed_version: str | None
    can_install: bool
    reason: str | None
    source_kind: PreviewSourceKind = "zip"
    dependency_conflicts: tuple[str, ...] = ()
    dependencies_to_install: tuple[str, ...] = ()
    restart_packages: tuple[str, ...] = ()


@dataclass
class _StoreState:
    developer_mode: bool
    sources: dict[str, PackageSourceMeta]
    updates: dict[str, UpdateCheckRecord]
    rollbacks: dict[str, RollbackSnapshot]
    pending_upgrades: list[PendingPluginUpgrade]
    upgrade_notices: list[UpgradeNotice]


class PluginPackageBackend(Protocol):
    """
    标准 Python 包环境的发现、安装与卸载边界接口；默认使用 `importlib.metadata` + `pip`，测试可注入隔离实现。
    """

    def distributions(self) -> tuple[importlib.metadata.Distribution, ...]:
        """
        返回当前运行环境中全部已安装的 Python 发行版。
        """
        ...

    def install(self, source_directory: Path, *, editable: bool = False) -> None:
        """
        将指定本地目录以标准 Python 包（或可编辑链接 `-e`）方式安装进当前虚拟环境（不自动安装第三方依赖，由依赖管理器统一处理）。
        """
        ...

    def uninstall(self, package_name: str) -> None:
        """
        从当前虚拟环境卸载指定 Python 发行版；对可编辑安装仅移除链接，不修改原源码目录。
        """
        ...


class PipPackageBackend:
    """
    基于当前解释器 `importlib.metadata` 与 `python -m pip` 的标准 Python 包后端。
    """

    def __init__(self, *, timeout_seconds: float = 300.0) -> None:
        self._timeout = timeout_seconds

    def distributions(self) -> tuple[importlib.metadata.Distribution, ...]:
        """
        刷新导入缓存并返回当前环境全部已安装发行版。
        """
        importlib.invalidate_caches()
        return tuple(importlib.metadata.distributions())

    def install(self, source_directory: Path, *, editable: bool = False) -> None:
        """
        使用 `pip install --no-deps` 安装或以 `-e` 链接指定目录。
        """
        resolved = source_directory.expanduser().resolve()
        cmd = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--disable-pip-version-check",
            "--no-input",
        ]
        if editable:
            cmd.extend(["-e", str(resolved)])
        else:
            cmd.extend(["--force-reinstall", str(resolved)])
        try:
            completed = subprocess.run(
                cmd,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise Rejected(Problem("timeout", "安装插件包超时，请稍后重试")) from exc
        except OSError as exc:
            raise Rejected(Problem("read_failed", "无法启动 Python 包安装器，请检查项目虚拟环境")) from exc
        if completed.returncode != 0:
            raise Rejected(Problem("read_failed", "安装插件包失败，请检查 pyproject.toml 构建配置与环境依赖"))
        importlib.invalidate_caches()

    def uninstall(self, package_name: str) -> None:
        """
        使用 `pip uninstall -y` 卸载指定发行版。
        """
        cmd = [
            sys.executable,
            "-m",
            "pip",
            "uninstall",
            "-y",
            "--disable-pip-version-check",
            "--",
            package_name,
        ]
        try:
            completed = subprocess.run(
                cmd,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise Rejected(Problem("timeout", "卸载插件包超时，请稍后重试")) from exc
        except OSError as exc:
            raise Rejected(Problem("read_failed", "无法启动 Python 包卸载器，请检查项目虚拟环境")) from exc
        if completed.returncode != 0:
            raise Rejected(Problem("read_failed", "卸载插件包失败，请检查项目虚拟环境权限"))
        importlib.invalidate_caches()


class IsolatedPackageBackend:
    """
    轻量级隔离 site-packages 后端，将插件包以标准 `.dist-info` + PEP 610 `direct_url.json` 形态安装到指定目录，
    用于离线集成测试与无副作用验证，不污染宿主真实虚拟环境。
    """

    def __init__(self, site_dir: Path) -> None:
        self.site_dir = site_dir.resolve()
        self.site_dir.mkdir(parents=True, exist_ok=True)
        self.install_calls: list[tuple[Path, bool]] = []
        self.uninstall_calls: list[str] = []

    def distributions(self) -> tuple[importlib.metadata.Distribution, ...]:
        """
        扫描隔离目录内的 `.dist-info` 发行版列表。
        """
        if not self.site_dir.is_dir():
            return ()
        return tuple(
            importlib.metadata.PathDistribution(entry)
            for entry in sorted(self.site_dir.iterdir(), key=lambda p: p.name)
            if entry.is_dir() and entry.name.endswith(".dist-info")
        )

    def _remove_existing(self, canonical_name: str) -> None:
        if not self.site_dir.is_dir():
            return
        for dist in self.distributions():
            dist_name = dist.metadata.get("Name") or ""
            if canonicalize_package_name(dist_name) != canonical_name:
                continue
            direct = read_direct_url(dist)
            if not direct.editable and dist.files:
                for rel in dist.files:
                    top = rel.parts[0] if rel.parts else ""
                    if top and not top.endswith(".dist-info"):
                        target = self.site_dir / top
                        if target.is_dir():
                            shutil.rmtree(target, ignore_errors=True)
                        elif target.is_file():
                            with contextlib.suppress(OSError):
                                target.unlink()
            dist_path = getattr(dist, "_path", None)
            if isinstance(dist_path, Path) and dist_path.exists():
                shutil.rmtree(dist_path, ignore_errors=True)

    def install(self, source_directory: Path, *, editable: bool = False) -> None:
        """
        在隔离目录生成 `.dist-info` 元数据并按需复制非可编辑源码。
        """
        resolved = source_directory.expanduser().resolve()
        self.install_calls.append((resolved, editable))
        manifest_path = resolved / PLUGIN_MANIFEST_NAME
        if not manifest_path.is_file():
            raise Rejected(Problem("invalid", "插件目录缺少 pyproject.toml"))
        raw_text = manifest_path.read_text(encoding="utf-8")
        manifest, raw_toml = parse_pyproject_text(raw_text)
        canonical = canonicalize_package_name(manifest.package_name)
        self._remove_existing(canonical)

        dist_dir_name = f"{canonical.replace('-', '_')}-{manifest.version}.dist-info"
        dist_dir = self.site_dir / dist_dir_name
        dist_dir.mkdir(parents=True, exist_ok=True)

        record_lines: list[str] = []
        top_module, _, _ = _parse_entry_point_value(manifest.entry_point)
        if not editable:
            located = _resolve_package_location(resolved, top_module, raw_toml)
            if located is None:
                raise Rejected(Problem("invalid", "无法定位插件入口模块源码"))
            src_path, is_pkg = located
            if is_pkg:
                dst_pkg = self.site_dir / top_module
                if dst_pkg.exists():
                    shutil.rmtree(dst_pkg, ignore_errors=True)
                shutil.copytree(
                    src_path,
                    dst_pkg,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".git"),
                )
                record_lines.extend(
                    f"{file_path.relative_to(self.site_dir).as_posix()},,"
                    for file_path in dst_pkg.rglob("*")
                    if file_path.is_file()
                )
                pkg_manifest = dst_pkg / PLUGIN_MANIFEST_NAME
                if not pkg_manifest.exists():
                    pkg_manifest.write_text(raw_text, encoding="utf-8")
                    record_lines.append(f"{pkg_manifest.relative_to(self.site_dir).as_posix()},,")
            else:
                dst_file = self.site_dir / f"{top_module}.py"
                shutil.copy2(src_path, dst_file)
                record_lines.append(f"{dst_file.relative_to(self.site_dir).as_posix()},,")

        metadata_lines = [
            "Metadata-Version: 2.1",
            f"Name: {manifest.package_name}",
            f"Version: {manifest.version}",
            f"Requires-Python: {manifest.requires_python}",
            *(f"Requires-Dist: {dep}" for dep in manifest.dependencies),
        ]
        if manifest.repository_url:
            metadata_lines.append(f"Project-URL: Repository, {manifest.repository_url}")
        (dist_dir / "METADATA").write_text("\n".join(metadata_lines) + "\n", encoding="utf-8")
        (dist_dir / "entry_points.txt").write_text(
            f"[{PLUGIN_ENTRY_POINT_GROUP}]\n{manifest.plugin_id} = {manifest.entry_point}\n",
            encoding="utf-8",
        )
        direct_url_payload = {
            "url": resolved.as_uri(),
            "dir_info": {"editable": editable},
        }
        (dist_dir / "direct_url.json").write_text(
            json.dumps(direct_url_payload, ensure_ascii=False),
            encoding="utf-8",
        )
        record_lines.extend(
            f"{dist_dir_name}/{meta_file},,"
            for meta_file in ("METADATA", "entry_points.txt", "direct_url.json", "RECORD")
        )
        (dist_dir / "RECORD").write_text("\n".join(record_lines) + "\n", encoding="utf-8")

    def uninstall(self, package_name: str) -> None:
        """
        从隔离目录移除指定发行版记录及非可编辑文件。
        """
        self.uninstall_calls.append(package_name)
        self._remove_existing(canonicalize_package_name(package_name))


def _opt_str(raw: Mapping[str, Any], key: str) -> str | None:
    value = raw.get(key)
    return value if isinstance(value, str) and value else None


def _opt_source_kind(raw: Mapping[str, Any], key: str) -> PluginSourceKind | None:
    value = raw.get(key)
    if value in ("git", "zip", "local", "editable", "package", "memory"):
        return value
    return None


def _parse_state(raw: object) -> _StoreState:
    if not isinstance(raw, Mapping):
        return _StoreState(False, {}, {}, {}, [], [])
    developer_mode = raw.get("developer_mode") is True

    sources: dict[str, PackageSourceMeta] = {}
    raw_sources = raw.get("sources")
    if isinstance(raw_sources, Mapping):
        for key, item in raw_sources.items():
            if not isinstance(key, str) or not isinstance(item, Mapping):
                continue
            plugin_id = _opt_str(item, "plugin_id") or key
            package_name = _opt_str(item, "package_name") or ""
            version = _opt_str(item, "version") or ""
            source_kind = _opt_source_kind(item, "source_kind")
            if not package_name or not version or source_kind is None:
                continue
            sources[plugin_id] = PackageSourceMeta(
                plugin_id=plugin_id,
                package_name=package_name,
                version=version,
                source_kind=source_kind,
                source_location=_opt_str(item, "source_location"),
                source_ref=_opt_str(item, "source_ref"),
                installed_commit=_opt_str(item, "installed_commit"),
                pyproject_text=_opt_str(item, "pyproject_text"),
                installed_at=_opt_str(item, "installed_at") or "",
            )

    updates: dict[str, UpdateCheckRecord] = {}
    raw_updates = raw.get("updates")
    if isinstance(raw_updates, Mapping):
        for key, item in raw_updates.items():
            if not isinstance(key, str) or not isinstance(item, Mapping):
                continue
            updates[key] = UpdateCheckRecord(
                latest_version=_opt_str(item, "latest_version"),
                latest_tag=_opt_str(item, "latest_tag"),
                latest_commit=_opt_str(item, "latest_commit"),
                checked_at=_opt_str(item, "checked_at"),
            )

    rollbacks: dict[str, RollbackSnapshot] = {}
    raw_rollbacks = raw.get("rollbacks")
    if isinstance(raw_rollbacks, Mapping):
        for key, item in raw_rollbacks.items():
            if not isinstance(key, str) or not isinstance(item, Mapping):
                continue
            package_name = _opt_str(item, "package_name")
            version = _opt_str(item, "version")
            snapshot_dir = _opt_str(item, "snapshot_dir")
            source_kind = _opt_source_kind(item, "source_kind")
            if not package_name or not version or not snapshot_dir or source_kind is None:
                continue
            rollbacks[key] = RollbackSnapshot(
                plugin_id=key,
                package_name=package_name,
                version=version,
                snapshot_dir=snapshot_dir,
                source_kind=source_kind,
                source_location=_opt_str(item, "source_location"),
                source_ref=_opt_str(item, "source_ref"),
                installed_commit=_opt_str(item, "installed_commit"),
                pyproject_text=_opt_str(item, "pyproject_text"),
            )

    pending_upgrades: list[PendingPluginUpgrade] = []
    raw_pending = raw.get("pending_upgrades")
    if isinstance(raw_pending, list):
        for item in raw_pending:
            if not isinstance(item, Mapping):
                continue
            plugin_id = _opt_str(item, "plugin_id")
            operation = item.get("operation")
            package_name = _opt_str(item, "package_name")
            version = _opt_str(item, "version")
            source_kind = item.get("source_kind")
            staged_dir = _opt_str(item, "staged_dir")
            created_at = _opt_str(item, "created_at")
            raw_deps = item.get("dependencies_to_apply")
            raw_pkgs = item.get("packages")
            if (
                not plugin_id
                or operation not in ("install", "upgrade")
                or not package_name
                or not version
                or source_kind not in ("zip", "git")
                or not staged_dir
                or not created_at
                or not isinstance(raw_deps, list)
                or not isinstance(raw_pkgs, list)
            ):
                continue
            pending_upgrades.append(
                PendingPluginUpgrade(
                    plugin_id=plugin_id,
                    operation=operation,
                    package_name=package_name,
                    version=version,
                    source_kind=source_kind,
                    source_location=_opt_str(item, "source_location"),
                    source_ref=_opt_str(item, "source_ref"),
                    installed_commit=_opt_str(item, "installed_commit"),
                    staged_dir=staged_dir,
                    dependencies_to_apply=tuple(str(x) for x in raw_deps if isinstance(x, str)),
                    packages=tuple(str(x) for x in raw_pkgs if isinstance(x, str)),
                    created_at=created_at,
                    pyproject_text=_opt_str(item, "pyproject_text"),
                )
            )

    upgrade_notices: list[UpgradeNotice] = []
    raw_notices = raw.get("upgrade_notices")
    if isinstance(raw_notices, list):
        for item in raw_notices:
            if not isinstance(item, Mapping):
                continue
            plugin_id = _opt_str(item, "plugin_id")
            message = _opt_str(item, "message")
            created_at = _opt_str(item, "created_at")
            if not plugin_id or not message or not created_at:
                continue
            upgrade_notices.append(
                UpgradeNotice(
                    plugin_id=plugin_id,
                    version=_opt_str(item, "version"),
                    message=message,
                    created_at=created_at,
                )
            )

    return _StoreState(
        developer_mode=developer_mode,
        sources=sources,
        updates=updates,
        rollbacks=rollbacks,
        pending_upgrades=pending_upgrades,
        upgrade_notices=upgrade_notices,
    )


def _dump_state(state: _StoreState) -> dict[str, Any]:
    return {
        "version": _STATE_VERSION,
        "developer_mode": state.developer_mode,
        "sources": {
            pid: {
                "plugin_id": item.plugin_id,
                "package_name": item.package_name,
                "version": item.version,
                "source_kind": item.source_kind,
                "source_location": item.source_location,
                "source_ref": item.source_ref,
                "installed_commit": item.installed_commit,
                "pyproject_text": item.pyproject_text,
                "installed_at": item.installed_at,
            }
            for pid, item in sorted(state.sources.items())
        },
        "updates": {
            pid: {
                "latest_version": item.latest_version,
                "latest_tag": item.latest_tag,
                "latest_commit": item.latest_commit,
                "checked_at": item.checked_at,
            }
            for pid, item in sorted(state.updates.items())
        },
        "rollbacks": {
            pid: {
                "package_name": item.package_name,
                "version": item.version,
                "snapshot_dir": item.snapshot_dir,
                "source_kind": item.source_kind,
                "source_location": item.source_location,
                "source_ref": item.source_ref,
                "installed_commit": item.installed_commit,
                "pyproject_text": item.pyproject_text,
            }
            for pid, item in sorted(state.rollbacks.items())
        },
        "pending_upgrades": [
            {
                "plugin_id": item.plugin_id,
                "operation": item.operation,
                "package_name": item.package_name,
                "version": item.version,
                "source_kind": item.source_kind,
                "source_location": item.source_location,
                "source_ref": item.source_ref,
                "installed_commit": item.installed_commit,
                "staged_dir": item.staged_dir,
                "dependencies_to_apply": list(item.dependencies_to_apply),
                "packages": list(item.packages),
                "created_at": item.created_at,
                "pyproject_text": item.pyproject_text,
            }
            for item in state.pending_upgrades
        ],
        "upgrade_notices": [
            {
                "plugin_id": item.plugin_id,
                "version": item.version,
                "message": item.message,
                "created_at": item.created_at,
            }
            for item in state.upgrade_notices
        ],
    }


def default_plugin_state_root() -> Path:
    """
    返回工作台级插件状态目录（与默认数据目录 `~/.config/tradedag` 隔离，仅存放状态 JSON、待重启暂存与回退快照）。
    """
    return Path.home() / ".config" / "tradedag-plugins"


class PluginPackageStore:
    """
    基于标准 Python 包（`entry_points` + `pyproject.toml` + `pip`）的插件发现与安装存储。
    """

    def __init__(
        self,
        state_root: Path | None = None,
        *,
        backend: PluginPackageBackend | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.root = (state_root or default_plugin_state_root()).resolve()
        self.backend: PluginPackageBackend = backend if backend is not None else PipPackageBackend()
        self._clock = clock if clock is not None else SystemClock()
        self._lock = RLock()
        self._lock_depth = 0

    def _state_path(self) -> Path:
        return self.root / PLUGIN_STATE_NAME

    def _pending_root(self) -> Path:
        return self.root / _PENDING_DIR_NAME

    def _rollback_root(self) -> Path:
        return self.root / _ROLLBACK_DIR_NAME

    def _staging_root(self) -> Path:
        return self.root / _STAGING_DIR_NAME

    @contextmanager
    def _store_lock(self, *, write: bool) -> Generator[None]:
        with self._lock:
            if self._lock_depth > 0:
                self._lock_depth += 1
                try:
                    yield
                finally:
                    self._lock_depth -= 1
                return
            self.root.mkdir(parents=True, exist_ok=True)
            lock_path = self.root / _LOCK_NAME
            handle = lock_path.open("a+b")
            try:
                if sys.platform == "win32":
                    handle.seek(0)
                    handle.write(b"0")
                    handle.flush()
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    mode = fcntl.LOCK_EX if write else fcntl.LOCK_SH
                    fcntl.flock(handle.fileno(), mode)
                self._lock_depth = 1
                try:
                    yield
                finally:
                    self._lock_depth = 0
            finally:
                try:
                    if sys.platform == "win32":
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                finally:
                    handle.close()

    def _load_state_unlocked(self) -> _StoreState:
        path = self._state_path()
        if not path.is_file():
            return _StoreState(False, {}, {}, {}, [], [])
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return _StoreState(False, {}, {}, {}, [], [])
        return _parse_state(raw)

    def _save_state_unlocked(self, state: _StoreState) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._state_path()
        payload = json.dumps(_dump_state(state), ensure_ascii=False, indent=2)
        fd, tmp_name = tempfile.mkstemp(prefix=".plugin-state-", suffix=".tmp", dir=self.root)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            tmp_path.replace(path)
        finally:
            if tmp_path.exists():
                with contextlib.suppress(OSError):
                    tmp_path.unlink()

    def _cached_pyproject_map(self, state: _StoreState) -> dict[tuple[str, str], str]:
        result: dict[tuple[str, str], str] = {}
        for meta in state.sources.values():
            if meta.pyproject_text:
                result[(canonicalize_package_name(meta.package_name), meta.version)] = meta.pyproject_text
        return result

    def _build_discovered(
        self,
        dist: importlib.metadata.Distribution,
        plugin_id: str,
        state: _StoreState,
        cached_pyprojects: Mapping[tuple[str, str], str],
    ) -> DiscoveredPackage:
        package_name = dist.metadata.get("Name") or plugin_id
        direct: DirectUrlInfo = read_direct_url(dist)
        manifest_probe = capture_untrusted(
            lambda: load_distribution_manifest(dist, cached_pyproject_texts=cached_pyprojects)
        )
        manifest = manifest_probe.value if manifest_probe.failure is None else None
        load_error = format_plugin_failure(manifest_probe.failure) if manifest_probe.failure is not None else None

        meta = state.sources.get(plugin_id)
        meta_matches = (
            meta is not None
            and canonicalize_package_name(meta.package_name) == canonicalize_package_name(package_name)
            and meta.version == dist.version
        )

        editable = direct.editable
        if editable:
            source_kind: PluginSourceKind = "editable"
            source_location = str(direct.local_path) if direct.local_path is not None else direct.url
            source_ref = None
            installed_commit = None
        elif meta_matches and meta is not None:
            source_kind = meta.source_kind
            source_location = meta.source_location
            source_ref = meta.source_ref
            installed_commit = meta.installed_commit
        else:
            source_kind = direct.source_kind
            source_location = str(direct.local_path) if direct.local_path is not None else direct.url
            source_ref = direct.requested_revision
            installed_commit = direct.commit_id

        repository_url: str | None = None
        if source_kind == "git" and source_location:
            repository_url = source_location
        elif manifest is not None and manifest.repository_url:
            repository_url = manifest.repository_url
        else:
            for item in dist.metadata.get_all("Project-URL") or ():
                label, _, url_val = item.partition(",")
                if label.strip().lower() in ("repository", "source", "source code", "homepage"):
                    cleaned = url_val.strip()
                    if cleaned.startswith(("https://", "http://", "ssh://", "git://")):
                        repository_url = cleaned
                        break

        rollback = state.rollbacks.get(plugin_id)
        if rollback is not None:
            snap_path = self._rollback_root() / rollback.snapshot_dir
            if not snap_path.is_dir():
                rollback = None

        return DiscoveredPackage(
            plugin_id=plugin_id,
            package_name=package_name,
            distribution=dist,
            manifest=manifest,
            load_error=load_error,
            source_kind=source_kind,
            source_location=source_location,
            source_ref=source_ref,
            installed_commit=installed_commit,
            repository_url=repository_url,
            editable=editable,
            update=state.updates.get(plugin_id),
            rollback=rollback,
        )

    def discover(self) -> tuple[DiscoveredPackage, ...]:
        """
        通过标准 `entry_points(group="tradedag.plugins")` 发现当前虚拟环境中已安装的全部插件包。
        """
        with self._store_lock(write=False):
            state = self._load_state_unlocked()
            cached_pyprojects = self._cached_pyproject_map(state)
            by_id: dict[str, list[importlib.metadata.Distribution]] = {}
            for dist in self.backend.distributions():
                eps = [ep for ep in dist.entry_points if ep.group == PLUGIN_ENTRY_POINT_GROUP]
                for ep in eps:
                    by_id.setdefault(ep.name, []).append(dist)

            discovered: list[DiscoveredPackage] = []
            for plugin_id in sorted(by_id):
                dists = by_id[plugin_id]
                if len(dists) > 1:
                    first = dists[0]
                    discovered.append(
                        DiscoveredPackage(
                            plugin_id=plugin_id,
                            package_name=first.metadata.get("Name") or plugin_id,
                            distribution=first,
                            manifest=None,
                            load_error="存在多个已安装 Python 包重复声明同一 plugin_id，请卸载冲突包",
                            source_kind="package",
                            source_location=None,
                            source_ref=None,
                            installed_commit=None,
                            repository_url=None,
                            editable=False,
                        )
                    )
                    continue
                discovered.append(self._build_discovered(dists[0], plugin_id, state, cached_pyprojects))
            return tuple(discovered)

    def discover_one(self, plugin_id: str) -> DiscoveredPackage | None:
        """
        按插件标识查找单个已安装插件包；未找到返回 None。
        """
        for item in self.discover():
            if item.plugin_id == plugin_id:
                return item
        return None

    def load_descriptor_for_package(
        self,
        pkg: DiscoveredPackage,
        *,
        capability_versions: Mapping[str, int] | None = None,
        python_version: tuple[int, int, int] | None = None,
        fresh_source: bool = False,
    ) -> PluginDescriptor:
        """
        对已发现的插件包执行静态兼容校验并导入 `Plugin` 类。
        """
        with self._store_lock(write=False):
            state = self._load_state_unlocked()
            cached = self._cached_pyproject_map(state)
        return load_distribution_plugin(
            pkg.distribution,
            capability_versions=capability_versions,
            python_version=python_version,
            fresh_source=fresh_source,
            cached_pyproject_texts=cached,
        )

    def developer_mode(self) -> bool:
        """
        读取工作台级开发者模式开关状态。
        """
        with self._store_lock(write=False):
            return self._load_state_unlocked().developer_mode

    def set_developer_mode(self, enabled: bool) -> bool:
        """
        保存工作台级开发者模式开关状态。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            state.developer_mode = bool(enabled)
            self._save_state_unlocked(state)
            return state.developer_mode

    def pending_upgrades(self) -> tuple[PendingPluginUpgrade, ...]:
        """
        返回当前待重启应用的插件升级任务元组。
        """
        with self._store_lock(write=False):
            return tuple(self._load_state_unlocked().pending_upgrades)

    def upgrade_notices(self) -> tuple[UpgradeNotice, ...]:
        """
        返回重启依赖更新或失败回退产生的脱敏通知元组。
        """
        with self._store_lock(write=False):
            return tuple(self._load_state_unlocked().upgrade_notices)

    def clear_upgrade_notices(self) -> None:
        """
        清空所有保留的升级与回退通知。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            state.upgrade_notices.clear()
            self._save_state_unlocked(state)

    def has_rollback(self, plugin_id: str) -> bool:
        """
        判断指定插件是否存在有效可恢复的上一版本快照。
        """
        with self._store_lock(write=False):
            state = self._load_state_unlocked()
            snap = state.rollbacks.get(plugin_id)
            if snap is None:
                return False
            return (self._rollback_root() / snap.snapshot_dir).is_dir()

    def record_git_update(self, plugin_id: str, update: GitUpdateInfo | None) -> None:
        """
        记录指定插件最近一次上游 Git 更新检查结果。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            now_iso = self._clock.now().isoformat()
            if update is None:
                state.updates[plugin_id] = UpdateCheckRecord(checked_at=now_iso)
            else:
                state.updates[plugin_id] = UpdateCheckRecord(
                    latest_version=update.latest_version,
                    latest_tag=update.latest_tag,
                    latest_commit=update.latest_commit,
                    checked_at=now_iso,
                )
            self._save_state_unlocked(state)

    @contextmanager
    def staging_area(self) -> Generator[Path]:
        """
        分配并在退出时清理用于解包或浅克隆插件源码的临时暂存目录。
        """
        root = self._staging_root()
        root.mkdir(parents=True, exist_ok=True)
        area = root / f"stage_{uuid4().hex}"
        area.mkdir(parents=True, exist_ok=True)
        try:
            yield area
        finally:
            if area.exists():
                shutil.rmtree(area, ignore_errors=True)

    def preview_source(
        self,
        source_directory: Path,
        *,
        source_kind: PreviewSourceKind,
        capability_versions: Mapping[str, int],
        dependency_manager: DependencyManager | None = None,
        existing_dependencies: Mapping[str, tuple[str, ...]] | None = None,
        upgrade_target: str | None = None,
        python_version: tuple[int, int, int] | None = None,
    ) -> tuple[LocalInstallPreview, DependencyPlan | None]:
        """
        预览候选源码目录的 `pyproject.toml` 清单、兼容性、依赖冲突、待重启依赖与重复安装状态，不修改虚拟环境。
        """
        manifest_probe = capture_untrusted(lambda: load_plugin_manifest(source_directory))
        if manifest_probe.failure is not None:
            raise Rejected(Problem("invalid", format_plugin_failure(manifest_probe.failure)))
        manifest = manifest_probe.value
        assert manifest is not None

        if upgrade_target is not None and manifest.plugin_id != upgrade_target:
            raise Rejected(Problem("reference_conflict", "升级包的 plugin_id 与目标插件不一致"))

        cap_rows: list[tuple[str, int, Literal["discovered", "incompatible"], str | None]] = []
        compat_reasons: list[str] = []
        for cap_id, declared_ver in sorted(manifest.capabilities.items()):
            expected = capability_versions.get(cap_id)
            if expected is None:
                cap_rows.append((cap_id, declared_ver, "incompatible", "宿主未注册该能力类型"))
                compat_reasons.append(f"宿主未注册能力 {cap_id}")
            elif declared_ver != expected:
                cap_rows.append(
                    (cap_id, declared_ver, "incompatible", f"要求接口 v{expected}，当前声明 v{declared_ver}")
                )
                compat_reasons.append(f"能力 {cap_id} 接口主版本不兼容（要求 v{expected}）")
            else:
                cap_rows.append((cap_id, declared_ver, "discovered", None))

        desc_probe = capture_untrusted(
            lambda: load_plugin_descriptor(
                source_directory,
                capability_versions=capability_versions,
                python_version=python_version,
                fresh_source=True,
            )
        )
        descriptor = desc_probe.value
        if descriptor is not None:
            prefix = descriptor.plugin_class.__module__.split(".")[0]
            if prefix.startswith("_plugin_"):
                cleanup_plugin_modules(prefix)

        compatible = desc_probe.failure is None
        reason: str | None = None
        if desc_probe.failure is not None:
            if isinstance(desc_probe.failure, PluginIncompatibleError):
                reason = format_plugin_failure(desc_probe.failure)
            elif isinstance(desc_probe.failure, PluginLoadError):
                raise Rejected(Problem("invalid", format_plugin_failure(desc_probe.failure)))
            else:
                reason = format_plugin_failure(desc_probe.failure)

        existing_pkg = self.discover_one(manifest.plugin_id)
        already_installed = existing_pkg is not None
        installed_version = (
            existing_pkg.manifest.version
            if existing_pkg is not None and existing_pkg.manifest is not None
            else (existing_pkg.distribution.version if existing_pkg is not None else None)
        )

        dep_plan: DependencyPlan | None = None
        dep_conflicts: tuple[str, ...] = ()
        deps_to_install: tuple[str, ...] = ()
        restart_pkgs: tuple[str, ...] = ()
        if dependency_manager is not None:
            plugin_deps = dict(existing_dependencies or {})
            plugin_deps[manifest.plugin_id] = manifest.dependencies
            dep_plan = dependency_manager.plan(plugin_deps)
            dep_conflicts = tuple(conflict.message for conflict in dep_plan.conflicts)
            deps_to_install = (*dep_plan.to_install, *dep_plan.to_upgrade)
            restart_pkgs = dep_plan.restart_required

        if source_kind == "editable":
            if existing_pkg is not None and not existing_pkg.editable:
                can_install = False
                reason = reason or "该 plugin_id 已存在非可编辑安装版本，请先卸载后再链接本地源码"
            elif dep_conflicts:
                can_install = False
                reason = dep_conflicts[0]
            elif not compatible:
                can_install = False
                reason = reason or ("；".join(compat_reasons) if compat_reasons else "插件与当前宿主环境不兼容")
            else:
                can_install = True
        elif upgrade_target is None and already_installed:
            can_install = False
            reason = reason or "插件已安装，请通过同 ID 升级流程更新版本"
        elif dep_conflicts:
            can_install = False
            reason = dep_conflicts[0]
        elif not compatible:
            can_install = False
            reason = reason or ("；".join(compat_reasons) if compat_reasons else "插件与当前宿主环境不兼容")
        else:
            can_install = True

        preview = LocalInstallPreview(
            plugin_id=manifest.plugin_id,
            name=manifest.name,
            version=manifest.version,
            package_name=manifest.package_name,
            framework_version=manifest.framework_version,
            requires_python=manifest.requires_python,
            capabilities=tuple(cap_rows),
            dependencies=manifest.dependencies,
            compatible=compatible,
            already_installed=already_installed,
            installed_version=installed_version,
            can_install=can_install,
            reason=reason,
            source_kind=source_kind,
            dependency_conflicts=dep_conflicts,
            dependencies_to_install=deps_to_install,
            restart_packages=restart_pkgs,
        )
        return preview, dep_plan

    def _validate_candidate_directory(
        self,
        staged_directory: Path,
        *,
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> tuple[PluginManifest, str]:
        pyproject_path = staged_directory / PLUGIN_MANIFEST_NAME
        if not pyproject_path.is_file():
            raise Rejected(Problem("invalid", "插件目录缺少 pyproject.toml"))
        raw_text = pyproject_path.read_text(encoding="utf-8")
        probe = capture_untrusted(
            lambda: load_plugin_descriptor(
                staged_directory,
                capability_versions=capability_versions,
                python_version=python_version,
                fresh_source=True,
            )
        )
        if probe.failure is not None:
            raise Rejected(Problem("invalid", format_plugin_failure(probe.failure)))
        descriptor = probe.value
        assert descriptor is not None
        prefix = descriptor.plugin_class.__module__.split(".")[0]
        if prefix.startswith("_plugin_"):
            cleanup_plugin_modules(prefix)
        return descriptor.manifest, raw_text

    def _snapshot_installed_for_rollback(
        self,
        pkg: DiscoveredPackage,
        state: _StoreState,
    ) -> RollbackSnapshot | None:
        if pkg.editable or pkg.manifest is None:
            return None
        top_module, _, _ = _parse_entry_point_value(pkg.manifest.entry_point)
        dist = pkg.distribution
        cached = self._cached_pyproject_map(state)
        raw_text = cached.get((canonicalize_package_name(pkg.package_name), pkg.manifest.version))
        if raw_text is None and dist.files:
            for rel in dist.files:
                if rel.name == PLUGIN_MANIFEST_NAME:
                    located = Path(str(dist.locate_file(rel)))
                    if located.is_file():
                        with contextlib.suppress(OSError, UnicodeDecodeError):
                            raw_text = located.read_text(encoding="utf-8")
                        break
        if raw_text is None:
            return None

        src_pkg_dir: Path | None = None
        src_single_file: Path | None = None
        if dist.files:
            for rel in dist.files:
                if rel.parts == (top_module, "__init__.py"):
                    src_pkg_dir = Path(str(dist.locate_file(rel))).parent
                    break
                if rel.parts == (f"{top_module}.py",):
                    src_single_file = Path(str(dist.locate_file(rel)))
                    break
        if src_pkg_dir is None and src_single_file is None:
            return None

        snap_name = f"{pkg.plugin_id}_{uuid4().hex[:10]}"
        snap_root = self._rollback_root() / snap_name
        snap_root.mkdir(parents=True, exist_ok=True)
        try:
            (snap_root / PLUGIN_MANIFEST_NAME).write_text(raw_text, encoding="utf-8")
            if src_pkg_dir is not None:
                shutil.copytree(
                    src_pkg_dir,
                    snap_root / top_module,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
                )
            elif src_single_file is not None:
                shutil.copy2(src_single_file, snap_root / f"{top_module}.py")
        except OSError:
            shutil.rmtree(snap_root, ignore_errors=True)
            return None

        return RollbackSnapshot(
            plugin_id=pkg.plugin_id,
            package_name=pkg.package_name,
            version=pkg.manifest.version,
            snapshot_dir=snap_name,
            source_kind=pkg.source_kind,
            source_location=pkg.source_location,
            source_ref=pkg.source_ref,
            installed_commit=pkg.installed_commit,
            pyproject_text=raw_text,
        )

    def _cleanup_snapshot_dir(self, snapshot: RollbackSnapshot | None) -> None:
        if snapshot is None:
            return
        target = self._rollback_root() / snapshot.snapshot_dir
        if target.exists():
            shutil.rmtree(target, ignore_errors=True)

    def install_new(
        self,
        staged_directory: Path,
        *,
        source_kind: ManagedInstallSource,
        source_location: str | None,
        source_ref: str | None,
        installed_commit: str | None,
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> DiscoveredPackage:
        """
        将通过校验的暂存插件包安装进当前 Python 环境；重复 plugin_id 返回冲突。
        """
        manifest, raw_text = self._validate_candidate_directory(
            staged_directory,
            capability_versions=capability_versions,
            python_version=python_version,
        )
        with self._store_lock(write=True):
            if self.discover_one(manifest.plugin_id) is not None:
                raise Rejected(Problem("reference_conflict", "插件已安装，请通过同 ID 升级流程更新版本"))
            self.backend.install(staged_directory, editable=False)
            state = self._load_state_unlocked()
            state.sources[manifest.plugin_id] = PackageSourceMeta(
                plugin_id=manifest.plugin_id,
                package_name=manifest.package_name,
                version=manifest.version,
                source_kind=source_kind,
                source_location=source_location,
                source_ref=source_ref,
                installed_commit=installed_commit,
                pyproject_text=raw_text,
                installed_at=self._clock.now().isoformat(),
            )
            state.updates.pop(manifest.plugin_id, None)
            self._save_state_unlocked(state)

        installed = self.discover_one(manifest.plugin_id)
        if installed is None:
            raise Rejected(
                Problem("read_failed", "插件包已安装但未能通过 entry_points 发现，请检查 pyproject.toml 入口点")
            )
        return installed

    def install_editable(
        self,
        source_directory: Path,
        *,
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> DiscoveredPackage:
        """
        开发者模式下以标准可编辑方式（`pip install -e`）链接本机插件源码目录，绝不复制或修改原目录。
        """
        resolved = source_directory.expanduser().resolve()
        if not resolved.is_dir():
            raise Rejected(Problem("invalid", "插件源码目录不存在或不是有效目录"))
        manifest, _ = self._validate_candidate_directory(
            resolved,
            capability_versions=capability_versions,
            python_version=python_version,
        )
        with self._store_lock(write=True):
            existing = self.discover_one(manifest.plugin_id)
            if existing is not None and not existing.editable:
                raise Rejected(
                    Problem("reference_conflict", "该 plugin_id 已存在非可编辑安装版本，请先卸载后再链接本地源码")
                )
            self.backend.install(resolved, editable=True)
            state = self._load_state_unlocked()
            state.sources.pop(manifest.plugin_id, None)
            self._cleanup_snapshot_dir(state.rollbacks.pop(manifest.plugin_id, None))
            self._save_state_unlocked(state)

        installed = self.discover_one(manifest.plugin_id)
        if installed is None:
            raise Rejected(Problem("read_failed", "可编辑链接后未能发现插件，请检查 pyproject.toml 入口点声明"))
        return installed

    @contextmanager
    def upgrade_installed(
        self,
        plugin_id: str,
        staged_directory: Path,
        *,
        source_kind: ManagedInstallSource,
        source_location: str | None,
        source_ref: str | None,
        installed_commit: str | None,
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> Generator[DiscoveredPackage]:
        """
        事务式升级已安装的同 ID 插件包；若宿主运行态验证失败自动重装旧快照恢复，成功则保留单步回退快照。
        """
        manifest, raw_text = self._validate_candidate_directory(
            staged_directory,
            capability_versions=capability_versions,
            python_version=python_version,
        )
        if manifest.plugin_id != plugin_id:
            raise Rejected(Problem("reference_conflict", "升级包的 plugin_id 与目标插件不一致"))

        with self._store_lock(write=True):
            prev_pkg = self.discover_one(plugin_id)
            if prev_pkg is None:
                raise Rejected(Problem("not_found", "未找到目标已安装插件"))
            if prev_pkg.editable:
                raise Rejected(
                    Problem(
                        "unsupported", "当前插件为可编辑本地源码链接，请直接更新源码后手动重载，或先卸载再安装托管包"
                    )
                )
            state = self._load_state_unlocked()
            prev_source = state.sources.get(plugin_id)
            prev_rollback = state.rollbacks.get(plugin_id)
            new_snapshot = self._snapshot_installed_for_rollback(prev_pkg, state)

            renamed_pkg = canonicalize_package_name(prev_pkg.package_name) != canonicalize_package_name(
                manifest.package_name
            )
            try:
                if renamed_pkg:
                    self.backend.uninstall(prev_pkg.package_name)
                self.backend.install(staged_directory, editable=False)
                state.sources[plugin_id] = PackageSourceMeta(
                    plugin_id=plugin_id,
                    package_name=manifest.package_name,
                    version=manifest.version,
                    source_kind=source_kind,
                    source_location=source_location,
                    source_ref=source_ref,
                    installed_commit=installed_commit,
                    pyproject_text=raw_text,
                    installed_at=self._clock.now().isoformat(),
                )
                if new_snapshot is not None:
                    state.rollbacks[plugin_id] = new_snapshot
                state.updates.pop(plugin_id, None)
                self._save_state_unlocked(state)

                upgraded = self.discover_one(plugin_id)
                if upgraded is None:
                    raise Rejected(Problem("read_failed", "升级后未能发现新版本插件包"))
                yield upgraded
            except BaseException:
                if renamed_pkg:
                    with contextlib.suppress(Exception):
                        self.backend.uninstall(manifest.package_name)
                if new_snapshot is not None:
                    snap_dir = self._rollback_root() / new_snapshot.snapshot_dir
                    if snap_dir.is_dir():
                        with contextlib.suppress(Exception):
                            self.backend.install(snap_dir, editable=False)
                    self._cleanup_snapshot_dir(new_snapshot)
                if prev_source is not None:
                    state.sources[plugin_id] = prev_source
                else:
                    state.sources.pop(plugin_id, None)
                if prev_rollback is not None:
                    state.rollbacks[plugin_id] = prev_rollback
                else:
                    state.rollbacks.pop(plugin_id, None)
                self._save_state_unlocked(state)
                raise
            else:
                if prev_rollback is not None and (
                    new_snapshot is None or prev_rollback.snapshot_dir != new_snapshot.snapshot_dir
                ):
                    self._cleanup_snapshot_dir(prev_rollback)

    @contextmanager
    def rollback_installed(self, plugin_id: str) -> Generator[DiscoveredPackage]:
        """
        将指定插件单步回退至上一可用版本快照；若回退后宿主启动核验失败，自动恢复当前版本。
        """
        with self._store_lock(write=True):
            current_pkg = self.discover_one(plugin_id)
            if current_pkg is None:
                raise Rejected(Problem("not_found", "未找到目标已安装插件"))
            if current_pkg.editable:
                raise Rejected(Problem("unsupported", "可编辑本地源码不支持单步回退"))
            state = self._load_state_unlocked()
            target_snap = state.rollbacks.get(plugin_id)
            if target_snap is None:
                raise Rejected(Problem("not_found", "该插件没有可回退的上一版本快照"))
            target_dir = self._rollback_root() / target_snap.snapshot_dir
            if not target_dir.is_dir():
                state.rollbacks.pop(plugin_id, None)
                self._save_state_unlocked(state)
                raise Rejected(Problem("not_found", "上一版本回退快照已缺失，无法回退"))

            current_source = state.sources.get(plugin_id)
            safety_snap = self._snapshot_installed_for_rollback(current_pkg, state)
            renamed_pkg = canonicalize_package_name(current_pkg.package_name) != canonicalize_package_name(
                target_snap.package_name
            )
            try:
                if renamed_pkg:
                    self.backend.uninstall(current_pkg.package_name)
                self.backend.install(target_dir, editable=False)
                state.sources[plugin_id] = PackageSourceMeta(
                    plugin_id=plugin_id,
                    package_name=target_snap.package_name,
                    version=target_snap.version,
                    source_kind=target_snap.source_kind,
                    source_location=target_snap.source_location,
                    source_ref=target_snap.source_ref,
                    installed_commit=target_snap.installed_commit,
                    pyproject_text=target_snap.pyproject_text,
                    installed_at=self._clock.now().isoformat(),
                )
                state.rollbacks.pop(plugin_id, None)
                state.updates.pop(plugin_id, None)
                self._save_state_unlocked(state)

                rolled = self.discover_one(plugin_id)
                if rolled is None:
                    raise Rejected(Problem("read_failed", "回退后未能发现上一版本插件包"))
                yield rolled
            except BaseException:
                if renamed_pkg:
                    with contextlib.suppress(Exception):
                        self.backend.uninstall(target_snap.package_name)
                if safety_snap is not None:
                    safety_dir = self._rollback_root() / safety_snap.snapshot_dir
                    if safety_dir.is_dir():
                        with contextlib.suppress(Exception):
                            self.backend.install(safety_dir, editable=False)
                    self._cleanup_snapshot_dir(safety_snap)
                if current_source is not None:
                    state.sources[plugin_id] = current_source
                state.rollbacks[plugin_id] = target_snap
                self._save_state_unlocked(state)
                raise
            else:
                self._cleanup_snapshot_dir(target_snap)
                self._cleanup_snapshot_dir(safety_snap)

    def uninstall_installed(self, plugin_id: str) -> tuple[bool, bool]:
        """
        从当前 Python 环境卸载插件包；返回 `(是否已移除虚拟环境包, 是否为托管包)`。
        对可编辑本地源码包仅移除虚拟环境链接，不触碰原源码目录。
        """
        with self._store_lock(write=True):
            pkg = self.discover_one(plugin_id)
            state = self._load_state_unlocked()
            removed = False
            was_managed = False
            if pkg is not None:
                was_managed = not pkg.editable
                self.backend.uninstall(pkg.package_name)
                removed = True
            state.sources.pop(plugin_id, None)
            state.updates.pop(plugin_id, None)
            self._cleanup_snapshot_dir(state.rollbacks.pop(plugin_id, None))
            remaining_pending: list[PendingPluginUpgrade] = []
            for item in state.pending_upgrades:
                if item.plugin_id == plugin_id:
                    pending_dir = self._pending_root() / item.staged_dir
                    if pending_dir.exists():
                        shutil.rmtree(pending_dir, ignore_errors=True)
                else:
                    remaining_pending.append(item)
            state.pending_upgrades = remaining_pending
            self._save_state_unlocked(state)
            return removed, was_managed

    def stage_pending_upgrade(
        self,
        *,
        plugin_id: str,
        operation: Literal["install", "upgrade"],
        manifest: PluginManifest,
        staged_directory: Path,
        source_kind: ManagedInstallSource,
        source_location: str | None,
        source_ref: str | None,
        installed_commit: str | None,
        dep_plan: DependencyPlan,
    ) -> PendingPluginUpgrade:
        """
        将需要替换已加载共享依赖的插件包暂存到待重启队列，保留当前运行版本直到用户确认重启。
        """
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            pending_root = self._pending_root()
            pending_root.mkdir(parents=True, exist_ok=True)
            for existing in list(state.pending_upgrades):
                if existing.plugin_id == plugin_id:
                    old_dir = pending_root / existing.staged_dir
                    if old_dir.exists():
                        shutil.rmtree(old_dir, ignore_errors=True)
                    state.pending_upgrades.remove(existing)

            staged_name = f"{plugin_id}_{uuid4().hex[:10]}"
            target_dir = pending_root / staged_name
            shutil.copytree(staged_directory, target_dir)
            pyproject_text = (target_dir / PLUGIN_MANIFEST_NAME).read_text(encoding="utf-8")
            item = PendingPluginUpgrade(
                plugin_id=plugin_id,
                operation=operation,
                package_name=manifest.package_name,
                version=manifest.version,
                source_kind=source_kind,
                source_location=source_location,
                source_ref=source_ref,
                installed_commit=installed_commit,
                staged_dir=staged_name,
                dependencies_to_apply=dep_plan.restart_packages,
                packages=dep_plan.restart_required,
                created_at=self._clock.now().isoformat(),
                pyproject_text=pyproject_text,
            )
            state.pending_upgrades.append(item)
            self._save_state_unlocked(state)
            return item

    def apply_pending_upgrades(self, dependency_manager: DependencyManager) -> tuple[str, ...]:
        """
        启动引导阶段在导入任何插件前执行待重启队列：先安装依赖再安装暂存包，失败时记录脱敏通知。
        """
        applied: list[str] = []
        with self._store_lock(write=True):
            state = self._load_state_unlocked()
            if not state.pending_upgrades:
                return ()
            pending_items = list(state.pending_upgrades)
            state.pending_upgrades.clear()
            for item in pending_items:
                staged_dir = self._pending_root() / item.staged_dir
                try:
                    if not staged_dir.is_dir():
                        raise Rejected(Problem("not_found", "待重启安装包目录已丢失"))
                    if item.dependencies_to_apply:
                        dependency_manager.apply_restart_packages(item.dependencies_to_apply, {})
                    prev_pkg = self.discover_one(item.plugin_id)
                    snap = self._snapshot_installed_for_rollback(prev_pkg, state) if prev_pkg is not None else None
                    self.backend.install(staged_dir, editable=False)
                    state.sources[item.plugin_id] = PackageSourceMeta(
                        plugin_id=item.plugin_id,
                        package_name=item.package_name,
                        version=item.version,
                        source_kind=item.source_kind,
                        source_location=item.source_location,
                        source_ref=item.source_ref,
                        installed_commit=item.installed_commit,
                        pyproject_text=item.pyproject_text,
                        installed_at=self._clock.now().isoformat(),
                    )
                    if snap is not None:
                        old_snap = state.rollbacks.get(item.plugin_id)
                        state.rollbacks[item.plugin_id] = snap
                        self._cleanup_snapshot_dir(old_snap)
                    state.updates.pop(item.plugin_id, None)
                    applied.append(item.plugin_id)
                except Rejected, OSError, ValueError:
                    state.upgrade_notices.append(
                        UpgradeNotice(
                            plugin_id=item.plugin_id,
                            version=item.version,
                            message="重启期间应用插件依赖升级失败，已保留原有运行环境",
                            created_at=self._clock.now().isoformat(),
                        )
                    )
                finally:
                    if staged_dir.exists():
                        shutil.rmtree(staged_dir, ignore_errors=True)
            self._save_state_unlocked(state)
        return tuple(applied)


__all__ = [
    "PLUGIN_STATE_NAME",
    "DiscoveredPackage",
    "IsolatedPackageBackend",
    "LocalInstallPreview",
    "ManagedInstallSource",
    "PackageSourceMeta",
    "PendingPluginUpgrade",
    "PipPackageBackend",
    "PluginPackageBackend",
    "PluginPackageStore",
    "PreviewSourceKind",
    "RollbackSnapshot",
    "UpdateCheckRecord",
    "UpgradeNotice",
    "default_plugin_state_root",
]
