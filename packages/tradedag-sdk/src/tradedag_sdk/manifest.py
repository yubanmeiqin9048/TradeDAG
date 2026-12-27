"""
框架 v3 标准 Python 包插件静态清单 `pyproject.toml` 解析、PEP 610 来源读取与版本约束校验。
"""

from __future__ import annotations

import importlib.metadata
import json
import re
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal
from urllib.parse import unquote, urlparse, urlunparse

from packaging.markers import InvalidMarker, Marker
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from .plugin import FRAMEWORK_VERSION, Plugin

PLUGIN_MANIFEST_NAME = "pyproject.toml"
PLUGIN_ENTRY_POINT_GROUP = "tradedag.plugins"

type PluginSourceKind = Literal["git", "zip", "local", "editable", "package", "memory"]

_ALLOWED_TOOL_KEYS = frozenset({"plugin_id", "name", "framework_version", "capabilities"})
_REQUIRED_TOOL_KEYS = frozenset({"plugin_id", "name", "framework_version", "capabilities"})
_PLUGIN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_CAPABILITY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_PACKAGE_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")
_ENTRY_POINT_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$"
)
_SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
_REPO_URL_SCHEMES = frozenset({"https", "http", "ssh", "git"})
_REPO_URL_KEYS = ("Repository", "repository", "Source", "source", "Source Code", "Homepage", "homepage")


class PluginLoadError(ValueError):
    """
    插件清单缺失、格式无效、导入失败、导出不合规、入口点不一致或字段声明无效。
    """


class PluginIncompatibleError(ValueError):
    """
    插件声明的框架主版本、Python 版本要求或能力接口主版本与宿主不兼容。
    """


@dataclass(frozen=True)
class PluginManifest:
    """
    标准 Python 包插件在 `pyproject.toml` 中的不可变静态声明。
    """

    plugin_id: str
    name: str
    version: str
    framework_version: int
    requires_python: str
    capabilities: Mapping[str, int]
    dependencies: tuple[str, ...] = field(default=())
    package_name: str = ""
    entry_point: str = ""
    repository_url: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "capabilities", MappingProxyType(dict(self.capabilities)))
        object.__setattr__(self, "dependencies", tuple(self.dependencies))


@dataclass(frozen=True)
class DirectUrlInfo:
    """
    PEP 610 `direct_url.json` 解析后的安装来源描述。
    """

    source_kind: PluginSourceKind
    url: str | None = None
    local_path: Path | None = None
    editable: bool = False
    requested_revision: str | None = None
    commit_id: str | None = None


@dataclass(frozen=True)
class PluginDescriptor:
    """
    绑定静态清单与运行期 `Plugin` 类的描述符；离线内存替身与已安装 Python 包共用同一套 v3 校验契约。
    """

    manifest: PluginManifest
    plugin_class: type[Plugin]


def canonicalize_package_name(name: str) -> str:
    """
    按 PEP 503 规范化 Python 发行版包名。
    """
    return str(canonicalize_name(name))


def _sanitize_url(raw: str) -> str | None:
    cleaned = raw.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in _REPO_URL_SCHEMES:
        return None
    if parsed.username is not None or parsed.password is not None:
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return urlunparse((parsed.scheme, host, parsed.path, parsed.params, parsed.query, parsed.fragment))
    return cleaned


def _file_url_to_path(raw: str) -> Path | None:
    parsed = urlparse(raw)
    if parsed.scheme.lower() != "file":
        return None
    path_str = unquote(parsed.path)
    if parsed.netloc and parsed.netloc not in ("", "localhost"):
        path_str = f"//{parsed.netloc}{path_str}"
    elif sys.platform == "win32" and len(path_str) >= 3 and path_str[0] == "/" and path_str[2] == ":":
        path_str = path_str[1:]
    if not path_str:
        return None
    return Path(path_str)


def read_direct_url(dist: importlib.metadata.Distribution) -> DirectUrlInfo:
    """
    读取已安装 Python 发行版的 PEP 610 `direct_url.json`，识别 Git / 可编辑 / 本地 / 归档来源。
    """
    raw = dist.read_text("direct_url.json")
    if not raw:
        return DirectUrlInfo(source_kind="package")
    try:
        payload = json.loads(raw)
    except ValueError, TypeError:
        return DirectUrlInfo(source_kind="package")
    if not isinstance(payload, dict):
        return DirectUrlInfo(source_kind="package")
    url = payload.get("url")
    url_str = url.strip() if isinstance(url, str) and url.strip() else None

    vcs_info = payload.get("vcs_info")
    if isinstance(vcs_info, dict) and vcs_info.get("vcs") == "git":
        commit_id = vcs_info.get("commit_id")
        requested_rev = vcs_info.get("requested_revision")
        return DirectUrlInfo(
            source_kind="git",
            url=_sanitize_url(url_str) if url_str else None,
            requested_revision=requested_rev if isinstance(requested_rev, str) and requested_rev else None,
            commit_id=commit_id if isinstance(commit_id, str) and commit_id else None,
        )

    dir_info = payload.get("dir_info")
    if isinstance(dir_info, dict):
        editable = dir_info.get("editable") is True
        local_path = _file_url_to_path(url_str) if url_str else None
        return DirectUrlInfo(
            source_kind="editable" if editable else "local",
            url=str(local_path) if local_path is not None else url_str,
            local_path=local_path,
            editable=editable,
        )

    archive_info = payload.get("archive_info")
    if isinstance(archive_info, dict):
        local_path = _file_url_to_path(url_str) if url_str else None
        display = local_path.name if local_path is not None else (_sanitize_url(url_str) if url_str else None)
        return DirectUrlInfo(source_kind="zip", url=display, local_path=local_path)

    return DirectUrlInfo(source_kind="package", url=_sanitize_url(url_str) if url_str else None)


def parse_semver(version: str) -> tuple[tuple[int, int, int], tuple[str, ...] | None] | None:
    """
    解析 SemVer 2.0.0 版本字符串为 `(主次修订三元组, 可选预发布标识元组)`，无效时返回 None。
    """
    match = _SEMVER_RE.fullmatch(version.strip())
    if match is None:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    prerelease = tuple(match.group(4).split(".")) if match.group(4) is not None else None
    return (major, minor, patch), prerelease


def _is_valid_version(version: str) -> bool:
    cleaned = version.strip()
    if not cleaned:
        return False
    if _SEMVER_RE.fullmatch(cleaned) is not None:
        return True
    try:
        Version(cleaned)
    except InvalidVersion:
        return False
    return True


def compare_version_strings(left: str, right: str) -> int:
    """
    比较两个版本号字符串（优先按 SemVer 2.0.0 规则忽略 `+build`，否则按 PEP 440）；
    `left < right` 返回 -1，相等返回 0，大于返回 1。
    """
    sem_left = parse_semver(left)
    sem_right = parse_semver(right)
    if sem_left is not None and sem_right is not None:
        if sem_left[0] != sem_right[0]:
            return -1 if sem_left[0] < sem_right[0] else 1
        lp, rp = sem_left[1], sem_right[1]
        if lp is None and rp is None:
            return 0
        if lp is None:
            return 1
        if rp is None:
            return -1
        for a, b in zip(lp, rp, strict=False):
            if a == b:
                continue
            if a.isdigit() and b.isdigit():
                return -1 if int(a) < int(b) else 1
            if a.isdigit():
                return -1
            if b.isdigit():
                return 1
            return -1 if a < b else 1
        return -1 if len(lp) < len(rp) else (1 if len(lp) > len(rp) else 0)
    try:
        parsed_left = Version(left.strip())
        parsed_right = Version(right.strip())
    except InvalidVersion as exc:
        raise ValueError("版本号格式无效") from exc
    if parsed_left < parsed_right:
        return -1
    if parsed_left > parsed_right:
        return 1
    return 0


def _parse_specifier_set(spec_text: str) -> SpecifierSet | None:
    cleaned = spec_text.strip()
    if not cleaned or any(not part.strip() for part in cleaned.split(",")):
        return None
    try:
        spec = SpecifierSet(cleaned)
    except InvalidSpecifier:
        return None
    return spec if len(spec) > 0 else None


def _matches_python_specifier(spec_text: str, python_version: tuple[int, int, int]) -> bool:
    spec = _parse_specifier_set(spec_text)
    if spec is None:
        return False
    candidate = Version(".".join(str(part) for part in python_version))
    return spec.contains(candidate, prereleases=True)


def _is_valid_pep508(requirement: str) -> bool:
    cleaned = requirement.strip()
    if not cleaned:
        return False
    try:
        req = Requirement(cleaned)
    except InvalidRequirement:
        return False
    if req.marker is not None:
        try:
            Marker(str(req.marker))
        except InvalidMarker:
            return False
    return True


def _extract_repository_url(urls: Any) -> str | None:
    if not isinstance(urls, Mapping):
        return None
    for key in _REPO_URL_KEYS:
        raw = urls.get(key)
        if isinstance(raw, str):
            sanitized = _sanitize_url(raw)
            if sanitized is not None:
                return sanitized
    return None


def _validate_manifest_fields(
    *,
    plugin_id: Any,
    name: Any,
    version: Any,
    framework_version: Any,
    requires_python: Any,
    capabilities: Any,
    dependencies: Any,
    package_name: Any = "",
    entry_point: Any = "",
    repository_url: str | None = None,
    require_package_metadata: bool = False,
) -> PluginManifest:
    if not isinstance(plugin_id, str) or _PLUGIN_ID_RE.fullmatch(plugin_id) is None:
        raise PluginLoadError("插件身份格式无效")
    if not isinstance(name, str) or not name.strip():
        raise PluginLoadError("插件名称不能为空")
    if not isinstance(version, str) or not _is_valid_version(version):
        raise PluginLoadError("插件版本须为有效的版本号")
    if type(framework_version) is not int or framework_version <= 0:
        raise PluginLoadError("插件框架主版本须为正整数")
    if not isinstance(requires_python, str) or _parse_specifier_set(requires_python) is None:
        raise PluginLoadError("插件 Python 版本要求格式无效")
    if not isinstance(capabilities, Mapping) or not capabilities:
        raise PluginLoadError("插件须声明至少一项能力及接口主版本")
    parsed_caps: dict[str, int] = {}
    for cap_id, cap_version in capabilities.items():
        if (
            not isinstance(cap_id, str)
            or _CAPABILITY_ID_RE.fullmatch(cap_id) is None
            or type(cap_version) is not int
            or cap_version <= 0
        ):
            raise PluginLoadError("插件能力声明格式无效")
        parsed_caps[cap_id] = cap_version
    if isinstance(dependencies, (str, bytes)) or not isinstance(dependencies, Sequence):
        raise PluginLoadError("插件依赖声明须为有效的 PEP 508 字符串序列")
    parsed_deps: list[str] = []
    for dep in dependencies:
        if not isinstance(dep, str) or not _is_valid_pep508(dep):
            raise PluginLoadError("插件依赖声明须为有效的 PEP 508 字符串序列")
        parsed_deps.append(dep)
    pkg_name = package_name.strip() if isinstance(package_name, str) else ""
    if require_package_metadata and (not pkg_name or _PACKAGE_NAME_RE.fullmatch(pkg_name) is None):
        raise PluginLoadError("pyproject.toml 缺少有效的 [project].name 包名")
    ep_value = entry_point.strip() if isinstance(entry_point, str) else ""
    if require_package_metadata and (not ep_value or _ENTRY_POINT_RE.fullmatch(ep_value) is None):
        raise PluginLoadError("pyproject.toml 缺少有效的 tradedag.plugins 入口点声明")
    clean_repo = _sanitize_url(repository_url) if isinstance(repository_url, str) and repository_url.strip() else None
    return PluginManifest(
        plugin_id=plugin_id,
        name=name.strip(),
        version=version.strip(),
        framework_version=framework_version,
        requires_python=requires_python.strip(),
        capabilities=parsed_caps,
        dependencies=tuple(parsed_deps),
        package_name=pkg_name,
        entry_point=ep_value,
        repository_url=clean_repo,
    )


def parse_plugin_manifest(data: Mapping[str, Any]) -> PluginManifest:
    """
    校验并解析 `pyproject.toml` 中的 `[project]` 与 `[tool.tradedag]` 插件声明。

    :param data: 由 TOML 解析得到的 `pyproject.toml` 顶层映射。
    :return: 不可变的插件静态清单。
    :raises PluginLoadError: 缺少必填段或字段、存在未定义插件字段或格式无效时抛出。
    """
    if not isinstance(data, Mapping):
        raise PluginLoadError("pyproject.toml 顶层结构无效")
    project = data.get("project")
    if not isinstance(project, Mapping):
        raise PluginLoadError("pyproject.toml 缺少 [project] 声明")
    tool = data.get("tool")
    tradedag = tool.get("tradedag") if isinstance(tool, Mapping) else None
    if not isinstance(tradedag, Mapping):
        raise PluginLoadError("pyproject.toml 缺少 [tool.tradedag] 插件声明")
    tool_keys = set(tradedag.keys())
    if tool_keys - _ALLOWED_TOOL_KEYS:
        raise PluginLoadError("[tool.tradedag] 包含未定义的字段")
    if _REQUIRED_TOOL_KEYS - tool_keys:
        raise PluginLoadError("[tool.tradedag] 缺少必填字段")

    plugin_id = tradedag["plugin_id"]
    if not isinstance(plugin_id, str) or _PLUGIN_ID_RE.fullmatch(plugin_id) is None:
        raise PluginLoadError("插件身份格式无效")

    entry_points = project.get("entry-points")
    group_eps = entry_points.get(PLUGIN_ENTRY_POINT_GROUP) if isinstance(entry_points, Mapping) else None
    if not isinstance(group_eps, Mapping) or plugin_id not in group_eps or len(group_eps) != 1:
        raise PluginLoadError(
            'pyproject.toml 须在 [project.entry-points."tradedag.plugins"] 声明唯一且与 plugin_id 一致的入口点'
        )

    for req_key in ("name", "version", "requires-python"):
        if req_key not in project:
            raise PluginLoadError("pyproject.toml [project] 缺少必填字段")

    return _validate_manifest_fields(
        plugin_id=plugin_id,
        name=tradedag["name"],
        version=project["version"],
        framework_version=tradedag["framework_version"],
        requires_python=project["requires-python"],
        capabilities=tradedag["capabilities"],
        dependencies=project.get("dependencies", ()),
        package_name=project["name"],
        entry_point=group_eps[plugin_id],
        repository_url=_extract_repository_url(project.get("urls")),
        require_package_metadata=True,
    )


def parse_pyproject_text(raw_text: str) -> tuple[PluginManifest, dict[str, Any]]:
    """
    解析 `pyproject.toml` 原始文本，返回 `(PluginManifest, 原始 TOML 字典)`。
    """
    try:
        parsed = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        raise PluginLoadError("pyproject.toml 不是有效的 TOML 文件") from exc
    return parse_plugin_manifest(parsed), parsed


def load_plugin_manifest(directory: Path) -> PluginManifest:
    """
    在导入任何插件 Python 代码之前读取并校验 `<directory>/pyproject.toml`。

    :param directory: 插件包根目录路径。
    :return: 不可变的插件静态清单。
    :raises PluginLoadError: 清单缺失、无法读取、TOML 无效或字段不符合 v3 契约时抛出。
    """
    manifest_path = directory / PLUGIN_MANIFEST_NAME
    if not manifest_path.is_file():
        raise PluginLoadError("插件目录缺少 pyproject.toml")
    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PluginLoadError("无法读取 pyproject.toml") from exc
    manifest, _ = parse_pyproject_text(raw_text)
    return manifest


def load_distribution_manifest(
    dist: importlib.metadata.Distribution,
    *,
    cached_pyproject_texts: Mapping[tuple[str, str], str] | None = None,
) -> PluginManifest:
    """
    在不导入插件代码的前提下，从已安装 Python 发行版静态读取 `pyproject.toml` 插件声明。

    读取优先级：
    1. PEP 610 本地源码目录（如可编辑安装 `-e`）根目录的 `pyproject.toml`；
    2. 发行版随包分发的 `pyproject.toml`；
    3. 工作台状态缓存中与 `(规范化包名, 版本)` 匹配的 `pyproject.toml` 原始文本。
    """
    direct = read_direct_url(dist)
    raw_text: str | None = None
    if direct.local_path is not None:
        candidate = direct.local_path / PLUGIN_MANIFEST_NAME
        if candidate.is_file():
            try:
                raw_text = candidate.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                raise PluginLoadError("无法读取 pyproject.toml") from exc
    if raw_text is None and dist.files:
        for file in dist.files:
            if file.name == PLUGIN_MANIFEST_NAME:
                located = Path(str(dist.locate_file(file)))
                if located.is_file():
                    try:
                        raw_text = located.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError) as exc:
                        raise PluginLoadError("无法读取 pyproject.toml") from exc
                    break
    if raw_text is None and cached_pyproject_texts is not None:
        dist_name = dist.metadata.get("Name") or ""
        if dist_name:
            raw_text = cached_pyproject_texts.get((canonicalize_package_name(dist_name), dist.version))
    if raw_text is None:
        raise PluginLoadError("已安装插件包缺少 pyproject.toml 插件声明")

    manifest, _ = parse_pyproject_text(raw_text)
    dist_eps = [ep for ep in dist.entry_points if ep.group == PLUGIN_ENTRY_POINT_GROUP]
    if len(dist_eps) != 1 or dist_eps[0].name != manifest.plugin_id or dist_eps[0].value != manifest.entry_point:
        raise PluginLoadError("已安装插件包的 entry_points 与 pyproject.toml 声明不一致")
    return manifest


def validate_manifest(
    manifest: PluginManifest,
    *,
    capability_versions: Mapping[str, int] | None = None,
    python_version: tuple[int, int, int] | None = None,
) -> None:
    """
    核验静态清单字段合法性、框架主版本、Python 版本要求及可选能力主版本。

    :param manifest: 待核验的插件静态清单。
    :param capability_versions: 可选宿主已注册能力标识到接口主版本的映射；为空时不在此处逐项拒绝能力。
    :param python_version: 可选运行环境 Python `(major, minor, micro)`；为空时读取当前解释器版本。
    :raises PluginLoadError: 清单字段无效时抛出。
    :raises PluginIncompatibleError: 框架主版本、Python 版本或能力接口主版本不兼容时抛出。
    """
    checked = _validate_manifest_fields(
        plugin_id=manifest.plugin_id,
        name=manifest.name,
        version=manifest.version,
        framework_version=manifest.framework_version,
        requires_python=manifest.requires_python,
        capabilities=manifest.capabilities,
        dependencies=manifest.dependencies,
        package_name=manifest.package_name,
        entry_point=manifest.entry_point,
        repository_url=manifest.repository_url,
        require_package_metadata=False,
    )
    if checked.framework_version != FRAMEWORK_VERSION:
        raise PluginIncompatibleError("插件框架主版本不兼容")
    current_python = (
        python_version
        if python_version is not None
        else (
            sys.version_info.major,
            sys.version_info.minor,
            sys.version_info.micro,
        )
    )
    if not _matches_python_specifier(checked.requires_python, current_python):
        raise PluginIncompatibleError("插件要求的 Python 版本与当前运行环境不兼容")
    if capability_versions is not None:
        if any(cap_id not in capability_versions for cap_id in checked.capabilities):
            raise PluginIncompatibleError("存在宿主未注册的能力声明")
        if any(capability_versions[cap_id] != cap_ver for cap_id, cap_ver in checked.capabilities.items()):
            raise PluginIncompatibleError("存在接口主版本不兼容的能力声明")


__all__ = [
    "PLUGIN_ENTRY_POINT_GROUP",
    "PLUGIN_MANIFEST_NAME",
    "DirectUrlInfo",
    "PluginDescriptor",
    "PluginIncompatibleError",
    "PluginLoadError",
    "PluginManifest",
    "PluginSourceKind",
    "canonicalize_package_name",
    "compare_version_strings",
    "load_distribution_manifest",
    "load_plugin_manifest",
    "parse_plugin_manifest",
    "parse_pyproject_text",
    "parse_semver",
    "read_direct_url",
    "validate_manifest",
]
