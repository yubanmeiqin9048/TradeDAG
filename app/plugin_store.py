"""
工作台共享插件安装目录与本地目录安装登记表；仅管理安装与版本，不存储各数据目录的配置或选用。
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Literal
from uuid import uuid4

from app.plugin_api import (
    Clock,
    PluginDescriptor,
    PluginIncompatibleError,
    PluginManifest,
    SystemClock,
    format_plugin_failure,
    load_plugin_descriptor,
    load_plugin_manifest,
    validate_manifest,
)
from app.plugin_api.loading import cleanup_plugin_modules
from contracts.boundaries import capture_untrusted
from contracts.common import Problem, Rejected

PLUGIN_REGISTRY_NAME = ".registry.json"
PLUGIN_REGISTRY_FORMAT = "trading.workbench.plugin_registry/1"

_IGNORE_PATTERNS = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".git",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
)
_DUPLICATE_ID_MESSAGE = "插件已安装，请通过同 ID 升级流程更新版本"


@dataclass(frozen=True)
class InstalledPluginEntry:
    """
    工作台共享安装登记表中的单条安装记录。
    """

    plugin_id: str
    version: str
    source_kind: Literal["local"]
    installed_at: str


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
    从本地源码目录安装插件前的离线核验结果；不复制文件，也不调用 `start()`。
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


class PluginStore:
    """
    工作台级共享插件安装存储；通过原子暂存复制维护已安装插件目录与登记表。
    """

    def __init__(self, root: Path, *, clock: Clock | None = None) -> None:
        self.root = root.resolve()
        self._clock = clock if clock is not None else SystemClock()
        self._lock = RLock()

    def _registry_path(self) -> Path:
        return self.root / PLUGIN_REGISTRY_NAME

    def list_entries(self) -> dict[str, InstalledPluginEntry]:
        """
        读取工作台共享安装登记表；登记文件不存在时返回空字典。

        :return: 插件标识到安装记录的映射。
        """
        with self._lock:
            path = self._registry_path()
            if not path.is_file():
                return {}
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except OSError, ValueError:
                return {}
            if not isinstance(raw, dict) or raw.get("format") != PLUGIN_REGISTRY_FORMAT:
                return {}
            plugins = raw.get("plugins")
            if not isinstance(plugins, dict):
                return {}
            entries: dict[str, InstalledPluginEntry] = {}
            for plugin_id, item in plugins.items():
                if not isinstance(plugin_id, str) or not isinstance(item, dict):
                    continue
                version = item.get("version")
                source_kind = item.get("source_kind")
                installed_at = item.get("installed_at")
                if isinstance(version, str) and source_kind == "local" and isinstance(installed_at, str):
                    entries[plugin_id] = InstalledPluginEntry(
                        plugin_id=plugin_id,
                        version=version,
                        source_kind="local",
                        installed_at=installed_at,
                    )
            return entries

    def _save_entries(self, entries: Mapping[str, InstalledPluginEntry]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        document = {
            "format": PLUGIN_REGISTRY_FORMAT,
            "plugins": {
                plugin_id: {
                    "version": entry.version,
                    "source_kind": entry.source_kind,
                    "installed_at": entry.installed_at,
                }
                for plugin_id, entry in sorted(entries.items())
            },
        }
        tmp = self._registry_path().with_name(f".{uuid4().hex}.tmp")
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(self._registry_path())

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

    def preview_local(
        self,
        source_directory: Path,
        *,
        existing_ids: Mapping[str, str | None],
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> LocalInstallPreview:
        """
        离线核验本地插件目录的 `plugin.toml`、兼容性及重复安装状态；不复制文件也不调用 `start()`。

        :param source_directory: 待检查的本地插件源码目录。
        :param existing_ids: 当前工作台已登记或已发现的插件标识到版本的映射（不含 `not_found`）。
        :param capability_versions: 宿主已注册的能力标识到接口主版本映射。
        :param python_version: 可选目标 Python `(major, minor, micro)`。
        :return: 安装前预览结果。
        :raises Rejected: 目录不可访问、`plugin.toml` 缺失或无效、或新插件入口类无法加载时抛出。
        """
        resolved = _resolve_source_dir(source_directory)
        loaded_manifest = capture_untrusted(lambda: load_plugin_manifest(resolved))
        if loaded_manifest.failure is not None:
            raise Rejected(Problem("invalid", format_plugin_failure(loaded_manifest.failure)))
        manifest = loaded_manifest.value
        assert manifest is not None

        caps, caps_ok, caps_reason = _capability_preview(manifest, capability_versions)
        env_check = capture_untrusted(
            lambda: validate_manifest(
                manifest,
                expected_plugin_id=resolved.name,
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

        if compatible and not already_installed:
            descriptor_outcome = capture_untrusted(
                lambda: load_plugin_descriptor(
                    resolved,
                    capability_versions=capability_versions,
                    python_version=python_version,
                )
            )
            if descriptor_outcome.failure is not None:
                raise Rejected(Problem("invalid", format_plugin_failure(descriptor_outcome.failure)))
            _cleanup_descriptor(descriptor_outcome.value)

        if already_installed:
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
            )
        return LocalInstallPreview(
            plugin_id=manifest.plugin_id,
            name=manifest.name,
            version=manifest.version,
            framework_version=manifest.framework_version,
            requires_python=manifest.requires_python,
            capabilities=caps,
            dependencies=manifest.dependencies,
            compatible=compatible,
            already_installed=False,
            installed_version=None,
            can_install=compatible,
            reason=compat_reason,
        )

    def install_local(
        self,
        source_directory: Path,
        *,
        existing_ids: Mapping[str, str | None],
        capability_versions: Mapping[str, int],
        python_version: tuple[int, int, int] | None = None,
    ) -> PluginDescriptor:
        """
        核验并将本地插件目录复制到工作台共享安装存储中，源目录保持原样不变。

        安装前在暂存目录完成清单与类校验，不调用 `start()`；重复 `plugin_id` 将返回 `conflict` 引导升级。

        :param source_directory: 待安装的本地插件源码目录。
        :param existing_ids: 当前工作台已登记或已发现的插件标识到版本的映射（不含 `not_found`）。
        :param capability_versions: 宿主已注册的能力标识到接口主版本映射。
        :param python_version: 可选目标 Python `(major, minor, micro)`。
        :return: 从最终安装目录加载并校验通过的插件描述符。
        :raises Rejected: 重复 ID 返回 `conflict`；清单、兼容性或入口类校验失败返回 `invalid`。
        """
        resolved = _resolve_source_dir(source_directory)
        with self._lock:
            manifest_outcome = capture_untrusted(lambda: load_plugin_manifest(resolved))
            if manifest_outcome.failure is not None:
                raise Rejected(Problem("invalid", format_plugin_failure(manifest_outcome.failure)))
            manifest = manifest_outcome.value
            assert manifest is not None

            validation = capture_untrusted(
                lambda: validate_manifest(
                    manifest,
                    expected_plugin_id=resolved.name,
                    capability_versions=capability_versions,
                    python_version=python_version,
                )
            )
            if validation.failure is not None:
                raise Rejected(Problem("invalid", format_plugin_failure(validation.failure)))

            entries = self.list_entries()
            already_installed, _ = self._existing_version(manifest.plugin_id, existing_ids, entries)
            if already_installed:
                raise Rejected(Problem("reference_conflict", _DUPLICATE_ID_MESSAGE))

            if resolved == self.root or self.root.is_relative_to(resolved) or resolved.is_relative_to(self.root):
                raise Rejected(Problem("invalid", "插件源目录不能与工作台安装目录重叠"))

            self.root.mkdir(parents=True, exist_ok=True)
            staging_root = self.root / f".staging_{manifest.plugin_id}_{uuid4().hex}"
            staging_plugin_dir = staging_root / manifest.plugin_id
            destination = self.root / manifest.plugin_id
            moved = False
            registry_saved = False
            previous_entries = dict(entries)
            try:
                try:
                    shutil.copytree(resolved, staging_plugin_dir, ignore=_IGNORE_PATTERNS)
                except OSError as exc:
                    raise Rejected(Problem("read_failed", "复制插件目录失败，请检查权限与磁盘空间")) from exc

                staged_outcome = capture_untrusted(
                    lambda: load_plugin_descriptor(
                        staging_plugin_dir,
                        capability_versions=capability_versions,
                        python_version=python_version,
                    )
                )
                if staged_outcome.failure is not None:
                    raise Rejected(Problem("invalid", format_plugin_failure(staged_outcome.failure)))
                _cleanup_descriptor(staged_outcome.value)

                try:
                    staging_plugin_dir.replace(destination)
                    moved = True
                except OSError as exc:
                    raise Rejected(Problem("read_failed", "写入工作台插件目录失败，请检查目录权限")) from exc

                next_entries = dict(previous_entries)
                next_entries[manifest.plugin_id] = InstalledPluginEntry(
                    plugin_id=manifest.plugin_id,
                    version=manifest.version,
                    source_kind="local",
                    installed_at=self._clock.now().isoformat(),
                )
                try:
                    self._save_entries(next_entries)
                    registry_saved = True
                except OSError as exc:
                    raise Rejected(Problem("read_failed", "保存插件安装登记表失败，请检查目录权限")) from exc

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
                return descriptor
            except BaseException:
                if registry_saved:
                    with contextlib.suppress(OSError):
                        self._save_entries(previous_entries)
                if moved and destination.exists():
                    shutil.rmtree(destination, ignore_errors=True)
                raise
            finally:
                if staging_root.exists():
                    shutil.rmtree(staging_root, ignore_errors=True)


__all__ = [
    "PLUGIN_REGISTRY_FORMAT",
    "PLUGIN_REGISTRY_NAME",
    "InstalledPluginEntry",
    "LocalInstallPreview",
    "PluginStore",
    "PreviewCapability",
]
