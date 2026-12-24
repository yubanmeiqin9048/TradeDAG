"""
框架 v2 标准 Python 包插件静态清单 `pyproject.toml` 解析、PEP 610 来源读取与版本约束校验；仅依赖标准库。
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
_PEP440_VERSION_RE = re.compile(
    r"^v?"
    r"(?:(?P<epoch>[0-9]+)!)?"
    r"(?P<release>[0-9]+(?:\.[0-9]+)*)"
    r"(?:[-_.]?(?P<pre_l>alpha|a|beta|b|preview|pre|c|rc)[-_.]?(?P<pre_n>[0-9]+)?)?"
    r"(?:(?:-(?P<post_n1>[0-9]+))|(?:[-_.]?(?P<post_l>post|rev|r)[-_.]?(?P<post_n2>[0-9]+)?))?"
    r"(?:[-_.]?(?P<dev_l>dev)[-_.]?(?P<dev_n>[0-9]+)?)?"
    r"(?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?$",
    re.IGNORECASE,
)
_PEP440_CLAUSE_RE = re.compile(r"^(===|==|!=|<=|>=|~=|<|>)\s*(.+)$")
_PEP508_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")
_CANONICAL_RE = re.compile(r"[-_.]+")
_REPO_URL_SCHEMES = frozenset({"https", "http", "ssh", "git"})
_REPO_URL_KEYS = ("Repository", "repository", "Source", "source", "Source Code", "Homepage", "homepage")
_MARKER_VARS = frozenset(
    {
        "python_version",
        "python_full_version",
        "os_name",
        "sys_platform",
        "platform_release",
        "platform_system",
        "platform_version",
        "platform_machine",
        "platform_python_implementation",
        "implementation_name",
        "implementation_version",
        "extra",
    }
)
_MARKER_TOKEN_RE = re.compile(
    r"""\s*(?:
        (?P<op>===|==|!=|<=|>=|~=|<|>|\(|\))
        | (?P<string>'[^']*'|"[^"]*")
        | (?P<word>[A-Za-z_][A-Za-z0-9_.]*)
    )""",
    re.VERBOSE,
)
_PRE_LABELS = {
    "a": "a",
    "alpha": "a",
    "b": "b",
    "beta": "b",
    "c": "rc",
    "pre": "rc",
    "preview": "rc",
    "rc": "rc",
}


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
    绑定静态清单与运行期 `Plugin` 类的描述符；离线内存替身与已安装 Python 包共用同一套 v2 校验契约。
    """

    manifest: PluginManifest
    plugin_class: type[Plugin]


@dataclass(frozen=True)
class _ParsedVersion:
    epoch: int
    release: tuple[int, ...]
    pre: tuple[str, int] | None
    post: int | None
    dev: int | None
    local: str | None
    raw: str


@dataclass(frozen=True)
class _VersionClause:
    operator: str
    version: _ParsedVersion
    wildcard: bool


def canonicalize_package_name(name: str) -> str:
    """
    按 PEP 503 规范化 Python 发行版包名。
    """
    return _CANONICAL_RE.sub("-", name).lower()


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


def _parse_pep440_version(text: str) -> _ParsedVersion | None:
    cleaned = text.strip()
    match = _PEP440_VERSION_RE.fullmatch(cleaned)
    if match is None:
        return None
    epoch = int(match.group("epoch")) if match.group("epoch") is not None else 0
    release = tuple(int(part) for part in match.group("release").split("."))
    pre: tuple[str, int] | None = None
    if match.group("pre_l") is not None:
        pre_label = _PRE_LABELS[match.group("pre_l").lower()]
        pre_num = int(match.group("pre_n")) if match.group("pre_n") is not None else 0
        pre = (pre_label, pre_num)
    post: int | None = None
    if match.group("post_n1") is not None:
        post = int(match.group("post_n1"))
    elif match.group("post_l") is not None:
        post = int(match.group("post_n2")) if match.group("post_n2") is not None else 0
    dev: int | None = None
    if match.group("dev_l") is not None:
        dev = int(match.group("dev_n")) if match.group("dev_n") is not None else 0
    local = match.group("local")
    return _ParsedVersion(
        epoch=epoch,
        release=release,
        pre=pre,
        post=post,
        dev=dev,
        local=local,
        raw=cleaned,
    )


def _trim_release(release: tuple[int, ...]) -> tuple[int, ...]:
    items = list(release)
    while len(items) > 1 and items[-1] == 0:
        items.pop()
    return tuple(items)


def _version_sort_key(version: _ParsedVersion) -> tuple[Any, ...]:
    pre_rank = {"a": 0, "b": 1, "rc": 2}
    if version.pre is None and version.post is None and version.dev is not None:
        phase = (0, 0, 0, version.dev)
    elif version.pre is not None:
        pre_phase = pre_rank[version.pre[0]]
        if version.post is not None:
            phase = (
                1,
                pre_phase,
                version.pre[1],
                2,
                version.post,
                0 if version.dev is not None else 1,
                version.dev or 0,
            )
        elif version.dev is not None:
            phase = (1, pre_phase, version.pre[1], 0, version.dev)
        else:
            phase = (1, pre_phase, version.pre[1], 1, 0)
    elif version.post is not None:
        phase = (3, version.post, 0 if version.dev is not None else 1, version.dev or 0)
    else:
        phase = (2, 0, 0, 0)
    local_key: tuple[tuple[int, Any], ...] = ()
    if version.local is not None:
        local_key = tuple(
            (1, int(part)) if part.isdigit() else (0, part.lower()) for part in re.split(r"[-_.]", version.local)
        )
    return (version.epoch, _trim_release(version.release), phase, 1 if local_key else 0, local_key)


def _compare_versions(left: _ParsedVersion, right: _ParsedVersion) -> int:
    lk = _version_sort_key(left)
    rk = _version_sort_key(right)
    if lk < rk:
        return -1
    if lk > rk:
        return 1
    return 0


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
    parsed_left = _parse_pep440_version(left)
    parsed_right = _parse_pep440_version(right)
    if parsed_left is not None and parsed_right is not None:
        return _compare_versions(parsed_left, parsed_right)
    raise ValueError("版本号格式无效")


def _parse_pep440_specifiers(spec_text: str, *, allow_empty: bool = False) -> tuple[_VersionClause, ...] | None:
    cleaned = spec_text.strip()
    if not cleaned:
        return () if allow_empty else None
    clauses: list[_VersionClause] = []
    for raw_part in cleaned.split(","):
        part = raw_part.strip()
        if not part:
            return None
        match = _PEP440_CLAUSE_RE.fullmatch(part)
        if match is None:
            return None
        op = match.group(1)
        ver_text = match.group(2).strip()
        if not ver_text:
            return None
        if op == "===":
            if any(ch.isspace() for ch in ver_text):
                return None
            clauses.append(
                _VersionClause(
                    operator=op,
                    version=_ParsedVersion(0, (0,), None, None, None, None, ver_text),
                    wildcard=False,
                )
            )
            continue
        wildcard = ver_text.endswith(".*")
        if wildcard:
            if op not in ("==", "!="):
                return None
            base_text = ver_text[:-2]
            parsed = _parse_pep440_version(base_text)
            if (
                parsed is None
                or parsed.pre is not None
                or parsed.post is not None
                or parsed.dev is not None
                or parsed.local is not None
            ):
                return None
            clauses.append(_VersionClause(operator=op, version=parsed, wildcard=True))
            continue
        parsed = _parse_pep440_version(ver_text)
        if parsed is None:
            return None
        if op == "~=" and (len(parsed.release) < 2 or parsed.local is not None):
            return None
        if op in ("<", "<=", ">", ">=") and parsed.local is not None:
            return None
        clauses.append(_VersionClause(operator=op, version=parsed, wildcard=False))
    return tuple(clauses)


def _matches_wildcard(candidate: _ParsedVersion, prefix: _ParsedVersion) -> bool:
    if candidate.epoch != prefix.epoch:
        return False
    width = len(prefix.release)
    padded = candidate.release + (0,) * max(0, width - len(candidate.release))
    return padded[:width] == prefix.release


def _matches_clause(candidate: _ParsedVersion, clause: _VersionClause) -> bool:
    op = clause.operator
    target = clause.version
    if op == "===":
        return candidate.raw.lower() == target.raw.lower()
    if clause.wildcard:
        matched = _matches_wildcard(candidate, target)
        return matched if op == "==" else not matched
    if op == "~=":
        upper_release = list(target.release[:-1])
        upper_release[-1] += 1
        upper = _ParsedVersion(target.epoch, tuple(upper_release), None, None, None, None, "")
        return _compare_versions(candidate, target) >= 0 and _compare_versions(candidate, upper) < 0
    cmp_val = _compare_versions(candidate, target)
    if op == "==":
        return cmp_val == 0
    if op == "!=":
        return cmp_val != 0
    if op == "<=":
        return cmp_val <= 0
    if op == ">=":
        return cmp_val >= 0
    if op == "<":
        return cmp_val < 0
    if op == ">":
        return cmp_val > 0
    return False


def _matches_python_specifier(spec_text: str, python_version: tuple[int, int, int]) -> bool:
    clauses = _parse_pep440_specifiers(spec_text, allow_empty=False)
    if clauses is None:
        return False
    candidate = _ParsedVersion(
        epoch=0,
        release=python_version,
        pre=None,
        post=None,
        dev=None,
        local=None,
        raw=".".join(str(x) for x in python_version),
    )
    return all(_matches_clause(candidate, clause) for clause in clauses)


def _tokenize_marker(text: str) -> list[tuple[str, str]] | None:
    tokens: list[tuple[str, str]] = []
    pos = 0
    length = len(text)
    while pos < length:
        if text[pos].isspace():
            pos += 1
            continue
        match = _MARKER_TOKEN_RE.match(text, pos)
        if match is None:
            return None
        pos = match.end()
        if match.group("op") is not None:
            op = match.group("op")
            tokens.append(("LPAREN" if op == "(" else "RPAREN" if op == ")" else "OP", op))
        elif match.group("string") is not None:
            tokens.append(("STR", match.group("string")))
        else:
            word = match.group("word")
            if word in ("and", "or", "in", "not"):
                tokens.append((word.upper(), word))
            elif word in _MARKER_VARS:
                tokens.append(("VAR", word))
            else:
                return None
    return tokens


def _is_valid_marker(marker_text: str) -> bool:
    tokens = _tokenize_marker(marker_text)
    if not tokens:
        return False
    idx = 0

    def parse_or() -> bool:
        if not parse_and():
            return False
        while idx < len(tokens) and tokens[idx][0] == "OR":
            nonlocal_bump()
            if not parse_and():
                return False
        return True

    def nonlocal_bump() -> None:
        nonlocal idx
        idx += 1

    def parse_and() -> bool:
        if not parse_item():
            return False
        while idx < len(tokens) and tokens[idx][0] == "AND":
            nonlocal_bump()
            if not parse_item():
                return False
        return True

    def parse_item() -> bool:
        if idx >= len(tokens):
            return False
        if tokens[idx][0] == "LPAREN":
            nonlocal_bump()
            if not parse_or():
                return False
            if idx >= len(tokens) or tokens[idx][0] != "RPAREN":
                return False
            nonlocal_bump()
            return True
        if tokens[idx][0] not in ("VAR", "STR"):
            return False
        nonlocal_bump()
        if idx >= len(tokens):
            return False
        if tokens[idx][0] == "OP" or tokens[idx][0] == "IN":
            nonlocal_bump()
        elif tokens[idx][0] == "NOT":
            nonlocal_bump()
            if idx >= len(tokens) or tokens[idx][0] != "IN":
                return False
            nonlocal_bump()
        else:
            return False
        if idx >= len(tokens) or tokens[idx][0] not in ("VAR", "STR"):
            return False
        nonlocal_bump()
        return True

    return parse_or() and idx == len(tokens)


def _is_valid_pep508(requirement: str) -> bool:
    cleaned = requirement.strip()
    if not cleaned:
        return False
    if ";" in cleaned:
        req_part, marker_part = cleaned.split(";", 1)
        if not _is_valid_marker(marker_part.strip()):
            return False
    else:
        req_part = cleaned
    req_part = req_part.strip()
    name_match = _PEP508_NAME_RE.match(req_part)
    if name_match is None:
        return False
    rest = req_part[name_match.end() :].lstrip()
    if rest.startswith("["):
        end_idx = rest.find("]")
        if end_idx < 0:
            return False
        extras_text = rest[1:end_idx].strip()
        if extras_text:
            for extra in extras_text.split(","):
                extra_name = extra.strip()
                if _PEP508_NAME_RE.fullmatch(extra_name) is None:
                    return False
        rest = rest[end_idx + 1 :].lstrip()
    if not rest:
        return True
    if rest.startswith("@"):
        url = rest[1:].strip()
        if not url or any(ch.isspace() for ch in url):
            return False
        parsed_url = urlparse(url)
        return bool(parsed_url.scheme)
    if rest.startswith("("):
        if not rest.endswith(")"):
            return False
        spec_text = rest[1:-1]
    else:
        spec_text = rest
    return _parse_pep440_specifiers(spec_text, allow_empty=False) is not None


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
    if not isinstance(version, str) or (
        _parse_pep440_version(version) is None and _SEMVER_RE.fullmatch(version) is None
    ):
        raise PluginLoadError("插件版本须为有效的版本号")
    if type(framework_version) is not int or framework_version <= 0:
        raise PluginLoadError("插件框架主版本须为正整数")
    if not isinstance(requires_python, str) or _parse_pep440_specifiers(requires_python, allow_empty=False) is None:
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
    :raises PluginLoadError: 清单缺失、无法读取、TOML 无效或字段不符合 v2 契约时抛出。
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
