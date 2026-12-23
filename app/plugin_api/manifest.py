"""
框架 v2 插件静态清单 `plugin.toml` 的解析、版本约束校验与内存描述符定义；仅依赖标准库。
"""

from __future__ import annotations

import re
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlparse

from .plugin import FRAMEWORK_VERSION, Plugin

PLUGIN_MANIFEST_NAME = "plugin.toml"

_ALLOWED_TOP_KEYS = frozenset(
    {
        "plugin_id",
        "name",
        "version",
        "framework_version",
        "requires_python",
        "capabilities",
        "dependencies",
    }
)
_REQUIRED_TOP_KEYS = frozenset(
    {
        "plugin_id",
        "name",
        "version",
        "framework_version",
        "requires_python",
        "capabilities",
    }
)
_PLUGIN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_CAPABILITY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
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
    插件清单缺失、格式无效、导入失败、导出不合规、目录身份不一致或字段声明无效。
    """


class PluginIncompatibleError(ValueError):
    """
    插件声明的框架主版本、Python 版本要求或能力接口主版本与宿主不兼容。
    """


@dataclass(frozen=True)
class PluginManifest:
    """
    插件目录 `plugin.toml` 的不可变静态声明。
    """

    plugin_id: str
    name: str
    version: str
    framework_version: int
    requires_python: str
    capabilities: Mapping[str, int]
    dependencies: tuple[str, ...] = field(default=())

    def __post_init__(self) -> None:
        object.__setattr__(self, "capabilities", MappingProxyType(dict(self.capabilities)))
        object.__setattr__(self, "dependencies", tuple(self.dependencies))


@dataclass(frozen=True)
class PluginDescriptor:
    """
    绑定静态清单与运行期 `Plugin` 类的描述符；离线内存替身与目录加载共用同一套 v2 校验契约。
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


def parse_semver(version: str) -> tuple[tuple[int, int, int], tuple[str, ...] | None] | None:
    """
    解析 SemVer 2.0.0 版本字符串为 `(主次修订三元组, 可选预发布标识元组)`，无效时返回 None。
    """
    match = _SEMVER_RE.fullmatch(version.strip())
    if match is None:
        return None
    core = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    prerelease = tuple(match.group(4).split(".")) if match.group(4) is not None else None
    return core, prerelease


def _parse_pep440_version(text: str) -> _ParsedVersion | None:
    stripped = text.strip()
    match = _PEP440_VERSION_RE.match(stripped)
    if match is None:
        return None
    epoch = int(match.group("epoch") or 0)
    release = tuple(int(part) for part in match.group("release").split("."))
    pre_label = match.group("pre_l")
    pre = (_PRE_LABELS[pre_label.lower()], int(match.group("pre_n") or 0)) if pre_label else None
    post_n1 = match.group("post_n1")
    post_l = match.group("post_l")
    if post_n1 is not None:
        post: int | None = int(post_n1)
    elif post_l is not None:
        post = int(match.group("post_n2") or 0)
    else:
        post = None
    dev_l = match.group("dev_l")
    dev = int(match.group("dev_n") or 0) if dev_l is not None else None
    local = match.group("local")
    return _ParsedVersion(epoch=epoch, release=release, pre=pre, post=post, dev=dev, local=local, raw=stripped)


def _trim_release(release: tuple[int, ...]) -> tuple[int, ...]:
    items = list(release)
    while len(items) > 1 and items[-1] == 0:
        items.pop()
    return tuple(items)


def _compare_key(version: _ParsedVersion) -> tuple[Any, ...]:
    release = _trim_release(version.release)
    if version.pre is None and version.post is None and version.dev is not None:
        pre_key: tuple[int, Any] = (-1, -1)
    elif version.pre is None:
        pre_key = (1, ("", 0))
    else:
        pre_key = (0, version.pre)
    post_key: tuple[int, int] = (-1, -1) if version.post is None else (1, version.post)
    dev_key: tuple[int, int] = (1, 0) if version.dev is None else (0, version.dev)
    return (version.epoch, release, pre_key, post_key, dev_key)


def _parse_pep440_specifiers(raw: str, *, allow_empty: bool) -> tuple[_VersionClause, ...] | None:
    stripped = raw.strip()
    if not stripped:
        return () if allow_empty else None
    clauses: list[_VersionClause] = []
    for item in stripped.split(","):
        part = item.strip()
        if not part:
            return None
        match = _PEP440_CLAUSE_RE.match(part)
        if match is None:
            return None
        op, version_text = match.group(1), match.group(2).strip()
        if op == "===":
            if not version_text or any(ch.isspace() for ch in version_text):
                return None
            clauses.append(_VersionClause(op, _ParsedVersion(0, (0,), None, None, None, None, version_text), False))
            continue
        wildcard = version_text.endswith(".*")
        if wildcard:
            if op not in ("==", "!="):
                return None
            base_text = version_text[:-2]
            parsed = _parse_pep440_version(base_text)
            if (
                parsed is None
                or parsed.pre is not None
                or parsed.post is not None
                or parsed.dev is not None
                or parsed.local is not None
            ):
                return None
        else:
            parsed = _parse_pep440_version(version_text)
            if parsed is None:
                return None
            if op == "~=" and len(parsed.release) < 2:
                return None
            if op in ("<", "<=", ">", ">=", "~=") and parsed.local is not None:
                return None
        clauses.append(_VersionClause(op, parsed, wildcard))
    return tuple(clauses)


def _release_matches_prefix(candidate: tuple[int, ...], prefix: tuple[int, ...]) -> bool:
    padded = candidate + (0,) * max(0, len(prefix) - len(candidate))
    return padded[: len(prefix)] == prefix


def _clause_matches(candidate: _ParsedVersion, clause: _VersionClause) -> bool:
    op = clause.operator
    target = clause.version
    if op == "===":
        return candidate.raw == target.raw
    if clause.wildcard:
        matched = candidate.epoch == target.epoch and _release_matches_prefix(candidate.release, target.release)
        return matched if op == "==" else not matched
    cand_key = _compare_key(candidate)
    targ_key = _compare_key(target)
    if op in ("==", "!="):
        matched = cand_key == targ_key and (target.local is None or target.local == candidate.local)
        return matched if op == "==" else not matched
    if op == "<":
        return cand_key < targ_key
    if op == "<=":
        return cand_key <= targ_key
    if op == ">":
        return cand_key > targ_key
    if op == ">=":
        return cand_key >= targ_key
    if op == "~=":
        prefix = target.release[:-1]
        return (
            cand_key >= targ_key
            and candidate.epoch == target.epoch
            and _release_matches_prefix(candidate.release, prefix)
        )
    return False


def _matches_python_specifier(specifier: str, python_version: tuple[int, int, int]) -> bool:
    clauses = _parse_pep440_specifiers(specifier, allow_empty=False)
    if clauses is None:
        return False
    candidate = _ParsedVersion(
        epoch=0,
        release=python_version,
        pre=None,
        post=None,
        dev=None,
        local=None,
        raw=".".join(str(part) for part in python_version),
    )
    return all(_clause_matches(candidate, clause) for clause in clauses)


def _split_requirement_marker(text: str) -> tuple[str, str | None] | None:
    quote: str | None = None
    for index, ch in enumerate(text):
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == ";":
            return text[:index].strip(), text[index + 1 :].strip()
    if quote is not None:
        return None
    return text.strip(), None


def _tokenize_marker(text: str) -> list[tuple[str, str]] | None:
    tokens: list[tuple[str, str]] = []
    pos = 0
    while pos < len(text):
        if text[pos:].isspace():
            break
        match = _MARKER_TOKEN_RE.match(text, pos)
        if match is None:
            return None
        pos = match.end()
        if match.group("op") is not None:
            tokens.append(("op", match.group("op")))
        elif match.group("string") is not None:
            tokens.append(("string", match.group("string")))
        elif match.group("word") is not None:
            tokens.append(("word", match.group("word")))
    return tokens if tokens else None


def _is_valid_marker(marker: str) -> bool:
    tokens = _tokenize_marker(marker)
    if tokens is None:
        return False
    pos = 0

    def peek() -> tuple[str, str] | None:
        return tokens[pos] if pos < len(tokens) else None

    def consume() -> tuple[str, str]:
        nonlocal pos
        token = tokens[pos]
        pos += 1
        return token

    def parse_value() -> bool:
        token = peek()
        if token is None:
            return False
        kind, value = token
        if kind == "string":
            consume()
            return True
        if kind == "word" and value in _MARKER_VARS:
            consume()
            return True
        return False

    def parse_factor() -> bool:
        token = peek()
        if token is None:
            return False
        if token == ("op", "("):
            consume()
            if not parse_expr():
                return False
            closing = peek()
            if closing != ("op", ")"):
                return False
            consume()
            return True
        if not parse_value():
            return False
        op_token = peek()
        if op_token is None:
            return False
        if (
            op_token[0] == "op"
            and op_token[1] in ("===", "==", "!=", "<=", ">=", "<", ">", "~=")
            or op_token == ("word", "in")
        ):
            consume()
        elif op_token == ("word", "not"):
            consume()
            next_token = peek()
            if next_token != ("word", "in"):
                return False
            consume()
        else:
            return False
        return parse_value()

    def parse_term() -> bool:
        if not parse_factor():
            return False
        while peek() == ("word", "and"):
            consume()
            if not parse_factor():
                return False
        return True

    def parse_expr() -> bool:
        if not parse_term():
            return False
        while peek() == ("word", "or"):
            consume()
            if not parse_term():
                return False
        return True

    return parse_expr() and pos == len(tokens)


def _is_valid_pep508(requirement: str) -> bool:
    if not isinstance(requirement, str) or not requirement.strip():
        return False
    split = _split_requirement_marker(requirement)
    if split is None:
        return False
    req_part, marker_part = split
    if marker_part is not None and not _is_valid_marker(marker_part):
        return False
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


def _validate_manifest_fields(
    *,
    plugin_id: Any,
    name: Any,
    version: Any,
    framework_version: Any,
    requires_python: Any,
    capabilities: Any,
    dependencies: Any,
    expected_plugin_id: str | None = None,
) -> PluginManifest:
    if not isinstance(plugin_id, str) or _PLUGIN_ID_RE.fullmatch(plugin_id) is None:
        raise PluginLoadError("插件身份格式无效")
    if expected_plugin_id is not None and plugin_id != expected_plugin_id:
        raise PluginLoadError("插件身份须与目录名一致")
    if not isinstance(name, str) or not name.strip():
        raise PluginLoadError("插件名称不能为空")
    if not isinstance(version, str) or _SEMVER_RE.fullmatch(version) is None:
        raise PluginLoadError("插件版本须为有效的语义化版本号")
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
    return PluginManifest(
        plugin_id=plugin_id,
        name=name.strip(),
        version=version,
        framework_version=framework_version,
        requires_python=requires_python.strip(),
        capabilities=parsed_caps,
        dependencies=tuple(parsed_deps),
    )


def parse_plugin_manifest(data: Mapping[str, Any], *, expected_plugin_id: str | None = None) -> PluginManifest:
    """
    校验并解析 `plugin.toml` 的映射内容，拒绝未知顶层字段与非法格式。

    :param data: 由 TOML 解析得到的顶层映射。
    :param expected_plugin_id: 可选目录名，提供时要求与 `plugin_id` 完全一致。
    :return: 不可变的插件静态清单。
    :raises PluginLoadError: 缺少必填字段、存在未知字段或字段格式无效时抛出。
    """
    if not isinstance(data, Mapping):
        raise PluginLoadError("plugin.toml 顶层结构无效")
    keys = set(data.keys())
    if keys - _ALLOWED_TOP_KEYS:
        raise PluginLoadError("plugin.toml 包含未定义的字段")
    if _REQUIRED_TOP_KEYS - keys:
        raise PluginLoadError("plugin.toml 缺少必填字段")
    return _validate_manifest_fields(
        plugin_id=data["plugin_id"],
        name=data["name"],
        version=data["version"],
        framework_version=data["framework_version"],
        requires_python=data["requires_python"],
        capabilities=data["capabilities"],
        dependencies=data.get("dependencies", ()),
        expected_plugin_id=expected_plugin_id,
    )


def load_plugin_manifest(directory: Path, *, require_matching_dir_name: bool = True) -> PluginManifest:
    """
    在导入任何插件 Python 代码之前读取并校验 `<directory>/plugin.toml`。

    框架 v2 不再支持缺少 `plugin.toml` 的旧版类属性声明插件。

    :param directory: 插件源码目录路径。
    :param require_matching_dir_name: 为真时要求 `plugin_id` 与目录名完全一致。
    :return: 不可变的插件静态清单。
    :raises PluginLoadError: 清单缺失、无法读取、TOML 无效或字段不符合 v2 契约时抛出。
    """
    manifest_path = directory / PLUGIN_MANIFEST_NAME
    if not manifest_path.is_file():
        raise PluginLoadError("插件目录缺少 plugin.toml，框架 v2 仅支持通过 plugin.toml 声明插件元数据")
    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PluginLoadError("无法读取 plugin.toml") from exc
    try:
        parsed = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        raise PluginLoadError("plugin.toml 不是有效的 TOML 文件") from exc
    return parse_plugin_manifest(parsed, expected_plugin_id=directory.name if require_matching_dir_name else None)


def validate_manifest(
    manifest: PluginManifest,
    *,
    expected_plugin_id: str | None = None,
    capability_versions: Mapping[str, int] | None = None,
    python_version: tuple[int, int, int] | None = None,
) -> None:
    """
    核验静态清单字段合法性、目录身份、框架主版本、Python 版本要求及可选能力主版本。

    :param manifest: 待核验的插件静态清单。
    :param expected_plugin_id: 可选期望插件标识（如目录名）。
    :param capability_versions: 可选宿主已注册能力标识到接口主版本的映射；为空时不在此处逐项拒绝能力。
    :param python_version: 可选运行环境 Python `(major, minor, micro)`；为空时读取当前解释器版本。
    :raises PluginLoadError: 清单字段无效或身份不符时抛出。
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
        expected_plugin_id=expected_plugin_id,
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
