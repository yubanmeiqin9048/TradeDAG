"""
插件安装来源准备模块：统一将本地目录、ZIP 压缩包与 Git 仓库分支或标签物化至独立暂存目录。
"""

from __future__ import annotations

import base64
import binascii
import io
import os
import re
import shutil
import stat
import subprocess
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Protocol
from urllib.parse import urlparse, urlunparse
from uuid import uuid4

from app.plugin_api import PLUGIN_MANIFEST_NAME, parse_plugin_manifest
from contracts.common import Problem, Rejected

DEFAULT_MAX_ZIP_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_ZIP_ENTRIES = 5000

_IGNORE_NAMES = frozenset({"__pycache__", ".git", ".pytest_cache", ".ruff_cache", ".mypy_cache"})
_IGNORE_SUFFIXES = (".pyc", ".pyo")
_ALLOWED_GIT_SCHEMES = frozenset({"https", "http", "ssh", "git", "file"})
_SCP_STYLE_RE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[A-Za-z0-9._/\-]+$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,127}$")
_SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)


class GitRunner(Protocol):
    """
    Git 仓库访问边界接口，便于离线测试注入本地或内存替身。
    """

    def clone(self, repo_url: str, ref: str, destination: Path) -> str:
        """
        克隆指定分支或标签到目标空目录，并返回解析后的完整提交 SHA。
        """
        ...

    def ls_remote_tags(self, repo_url: str) -> tuple[tuple[str, str], ...]:
        """
        列出远端仓库标签及其指向的提交 SHA。
        """
        ...


@dataclass(frozen=True)
class GitUpdateInfo:
    """
    Git 来源自动检查到的更高语义化版本标签信息。
    """

    latest_tag: str
    latest_version: str
    latest_commit: str


def _parse_semver(version: str) -> tuple[tuple[int, int, int], tuple[str, ...] | None] | None:
    match = _SEMVER_RE.fullmatch(version.strip())
    if match is None:
        return None
    core = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    prerelease = tuple(match.group(4).split(".")) if match.group(4) is not None else None
    return core, prerelease


def _compare_prerelease(left: tuple[str, ...] | None, right: tuple[str, ...] | None) -> int:
    if left is None and right is None:
        return 0
    if left is None:
        return 1
    if right is None:
        return -1
    for l_part, r_part in zip(left, right, strict=False):
        if l_part == r_part:
            continue
        l_num = l_part.isdigit()
        r_num = r_part.isdigit()
        if l_num and r_num:
            return -1 if int(l_part) < int(r_part) else 1
        if l_num:
            return -1
        if r_num:
            return 1
        return -1 if l_part < r_part else 1
    if len(left) == len(right):
        return 0
    return -1 if len(left) < len(right) else 1


def compare_semver(left: str, right: str) -> int:
    """
    按 SemVer 2.0.0 规则比较两个语义化版本字符串，忽略构建元数据。

    :return: `left < right` 返回 `-1`，相等返回 `0`，`left > right` 返回 `1`。
    :raises ValueError: 任一版本不符合 SemVer 2.0.0 格式时抛出。
    """
    parsed_left = _parse_semver(left)
    parsed_right = _parse_semver(right)
    if parsed_left is None or parsed_right is None:
        raise ValueError("版本号不符合语义化版本规范")
    if parsed_left[0] != parsed_right[0]:
        return -1 if parsed_left[0] < parsed_right[0] else 1
    return _compare_prerelease(parsed_left[1], parsed_right[1])


def sanitize_repo_url(repo_url: str) -> str:
    """
    去除 Git 仓库地址中的凭据信息，供登记表和接口响应安全展示。
    """
    stripped = repo_url.strip()
    parsed = urlparse(stripped)
    if parsed.scheme in _ALLOWED_GIT_SCHEMES and (parsed.username is not None or parsed.password is not None):
        host = parsed.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return urlunparse((parsed.scheme, host, parsed.path, parsed.params, parsed.query, parsed.fragment))
    return stripped


def validate_git_repo_url(repo_url: str) -> str:
    """
    校验 Git 仓库地址并拒绝选项注入与不支持的协议。

    :raises Rejected: 地址为空、含控制字符、以 `-` 开头或协议不受支持时抛出。
    """
    cleaned = repo_url.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise Rejected(Problem("invalid", "Git 仓库地址无效"))
    if cleaned.startswith("-"):
        raise Rejected(Problem("invalid", "Git 仓库地址无效"))
    parsed = urlparse(cleaned)
    if parsed.scheme:
        if parsed.scheme.lower() in _ALLOWED_GIT_SCHEMES:
            return cleaned
        if len(parsed.scheme) == 1 and Path(cleaned).exists():
            return cleaned
        raise Rejected(Problem("invalid", "不支持的 Git 仓库协议"))
    if _SCP_STYLE_RE.fullmatch(cleaned):
        return cleaned
    candidate = Path(cleaned).expanduser()
    try:
        if candidate.exists():
            return str(candidate.resolve())
    except OSError:
        pass
    raise Rejected(Problem("invalid", "Git 仓库地址格式无效或本地仓库不存在"))


def validate_git_ref(ref: str) -> str:
    """
    校验 Git 分支或标签名称，拒绝空白、控制字符、路径越界与选项注入。
    """
    cleaned = ref.strip()
    if not cleaned or cleaned.startswith("-") or ".." in cleaned or "@{" in cleaned or cleaned.endswith("/"):
        raise Rejected(Problem("invalid", "Git 分支或标签名称无效"))
    if _REF_RE.fullmatch(cleaned) is None:
        raise Rejected(Problem("invalid", "Git 分支或标签名称无效"))
    return cleaned


class SubprocessGitRunner:
    """
    基于本机 `git` 可执行文件的仓库访问实现；禁用交互式凭据提示且不输出原始敏感 stderr。
    """

    def __init__(self, *, timeout_seconds: float = 120.0) -> None:
        self._timeout = timeout_seconds

    def _run(self, args: list[str], *, cwd: Path | None = None) -> str:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
        try:
            completed = subprocess.run(
                ["git", *args],
                cwd=cwd,
                env=env,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise Rejected(Problem("read_failed", "系统未找到 git 命令，请先安装 Git 后重试")) from exc
        except subprocess.TimeoutExpired as exc:
            raise Rejected(Problem("timeout", "访问 Git 仓库超时，请检查网络或仓库地址")) from exc
        except OSError as exc:
            raise Rejected(Problem("read_failed", "执行 Git 命令失败，请检查环境权限")) from exc
        if completed.returncode != 0:
            raise Rejected(Problem("read_failed", "拉取 Git 仓库或引用失败，请确认地址与分支/标签存在且可访问"))
        return completed.stdout

    def clone(self, repo_url: str, ref: str, destination: Path) -> str:
        safe_url = validate_git_repo_url(repo_url)
        safe_ref = validate_git_ref(ref)
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._run(
            [
                "-c",
                "core.longpaths=true",
                "clone",
                "--depth",
                "1",
                "--branch",
                safe_ref,
                "--single-branch",
                "--",
                safe_url,
                str(destination),
            ]
        )
        return self._run(["rev-parse", "HEAD"], cwd=destination).strip()

    def ls_remote_tags(self, repo_url: str) -> tuple[tuple[str, str], ...]:
        safe_url = validate_git_repo_url(repo_url)
        output = self._run(["ls-remote", "--tags", "--", safe_url])
        tags: dict[str, str] = {}
        peeled: dict[str, str] = {}
        for line in output.splitlines():
            parts = line.split("\t", 1)
            if len(parts) != 2:
                continue
            sha, ref_name = parts[0].strip(), parts[1].strip()
            if not ref_name.startswith("refs/tags/"):
                continue
            tag = ref_name[len("refs/tags/") :]
            if tag.endswith("^{}"):
                peeled[tag[:-3]] = sha
            else:
                tags[tag] = sha
        merged = [(name, peeled.get(name, sha)) for name, sha in tags.items()]
        return tuple(sorted(merged, key=lambda item: item[0]))


def find_latest_git_update(
    runner: GitRunner,
    repo_url: str,
    current_version: str | None,
) -> GitUpdateInfo | None:
    """
    比较远端仓库中的语义化版本标签与当前已安装版本，返回最高可用更新；无更新时返回 None。

    当前为正式版时忽略预发布标签；当前为预发布版时同时参与比较。
    """
    if not current_version:
        return None
    parsed_current = _parse_semver(current_version)
    if parsed_current is None:
        return None
    include_prerelease = parsed_current[1] is not None
    best: GitUpdateInfo | None = None
    for tag_name, commit in runner.ls_remote_tags(repo_url):
        candidate_version = tag_name.removeprefix("v")
        parsed_candidate = _parse_semver(candidate_version)
        if parsed_candidate is None:
            continue
        if parsed_candidate[1] is not None and not include_prerelease:
            continue
        if compare_semver(candidate_version, current_version) <= 0:
            continue
        if best is None or compare_semver(candidate_version, best.latest_version) > 0:
            best = GitUpdateInfo(latest_tag=tag_name, latest_version=candidate_version, latest_commit=commit)
    return best


def decode_zip_base64(content_base64: str, *, max_bytes: int = DEFAULT_MAX_ZIP_BYTES) -> bytes:
    """
    严格解码 Base64 编码的 ZIP 安装包内容并限制字节上限。
    """
    cleaned = "".join(content_base64.split())
    if not cleaned:
        raise Rejected(Problem("invalid", "ZIP 安装包内容不能为空"))
    if len(cleaned) > ((max_bytes + 2) // 3) * 4 + 4:
        raise Rejected(Problem("invalid", "ZIP 安装包超出大小上限"))
    try:
        raw = base64.b64decode(cleaned, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise Rejected(Problem("invalid", "ZIP 安装包编码无效")) from exc
    if not raw or len(raw) > max_bytes:
        raise Rejected(Problem("invalid", "ZIP 安装包为空或超出大小上限"))
    return raw


def _read_manifest_plugin_id(directory: Path) -> str:
    manifest_path = directory / PLUGIN_MANIFEST_NAME
    if not manifest_path.is_file():
        raise Rejected(Problem("invalid", "插件目录缺少 plugin.toml，框架 v2 仅支持通过 plugin.toml 声明插件元数据"))
    try:
        raw = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise Rejected(Problem("invalid", "plugin.toml 无法读取或不是有效的 TOML 文件")) from exc
    try:
        manifest = parse_plugin_manifest(raw)
    except ValueError as exc:
        raise Rejected(Problem("invalid", str(exc))) from exc
    return manifest.plugin_id


def _should_ignore_name(name: str) -> bool:
    return name in _IGNORE_NAMES or name.endswith(_IGNORE_SUFFIXES)


def _validate_zip_member_path(raw_name: str) -> PurePosixPath | None:
    if "\x00" in raw_name:
        raise Rejected(Problem("invalid", "ZIP 包含非法路径"))
    normalized = raw_name.replace("\\", "/")
    if normalized.startswith("/") or PureWindowsPath(normalized).drive:
        raise Rejected(Problem("invalid", "ZIP 包含绝对路径或驱动器路径，已拒绝解压"))
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise Rejected(Problem("invalid", "ZIP 包含越界路径，已拒绝解压"))
    if not parts:
        return None
    if parts[0] == "__MACOSX":
        return None
    return PurePosixPath(*parts)


def materialize_zip(
    zip_bytes: bytes,
    staging_root: Path,
    *,
    max_bytes: int = DEFAULT_MAX_ZIP_BYTES,
    max_uncompressed_bytes: int = DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES,
    max_entries: int = DEFAULT_MAX_ZIP_ENTRIES,
) -> Path:
    """
    安全校验并解压 ZIP 插件包到暂存目录；支持根层清单或单层同名目录布局。

    拒绝路径越界、绝对路径、符号链接、加密条目、缺失 `plugin.toml` 及超限压缩包。
    """
    if not zip_bytes or len(zip_bytes) > max_bytes:
        raise Rejected(Problem("invalid", "ZIP 安装包为空或超出大小上限"))
    try:
        archive = zipfile.ZipFile(io.BytesIO(zip_bytes), "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise Rejected(Problem("invalid", "上传文件不是有效的 ZIP 压缩包")) from exc

    staging_root.mkdir(parents=True, exist_ok=True)
    extract_root = (staging_root / f".extract_{uuid4().hex}").resolve()
    extract_root.mkdir(parents=True, exist_ok=True)
    try:
        with archive:
            infos = archive.infolist()
            if len(infos) > max_entries:
                raise Rejected(Problem("invalid", "ZIP 条目数量超出上限"))
            total_written = 0
            top_levels: set[str] = set()
            has_root_manifest = False
            for info in infos:
                if info.flag_bits & 0x1:
                    raise Rejected(Problem("invalid", "不支持加密的 ZIP 插件包"))
                unix_mode = info.external_attr >> 16
                if stat.S_ISLNK(unix_mode):
                    raise Rejected(Problem("invalid", "ZIP 插件包不允许包含符号链接"))
                rel_path = _validate_zip_member_path(info.filename)
                if rel_path is None:
                    continue
                if any(_should_ignore_name(part) for part in rel_path.parts):
                    continue
                if info.file_size > max_uncompressed_bytes or total_written + info.file_size > max_uncompressed_bytes:
                    raise Rejected(Problem("invalid", "ZIP 解压后体积超出上限"))
                if len(rel_path.parts) == 1 and rel_path.parts[0] == PLUGIN_MANIFEST_NAME:
                    has_root_manifest = True
                top_levels.add(rel_path.parts[0])
                target = (extract_root / Path(*rel_path.parts)).resolve()
                if not target.is_relative_to(extract_root):
                    raise Rejected(Problem("invalid", "ZIP 包含越界路径，已拒绝解压"))
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info, "r") as src, target.open("wb") as dst:
                    while True:
                        chunk = src.read(65536)
                        if not chunk:
                            break
                        total_written += len(chunk)
                        if total_written > max_uncompressed_bytes:
                            raise Rejected(Problem("invalid", "ZIP 解压后体积超出上限"))
                        dst.write(chunk)

        if has_root_manifest:
            plugin_id = _read_manifest_plugin_id(extract_root)
            staged = staging_root / plugin_id
            if staged.exists():
                shutil.rmtree(staged, ignore_errors=True)
            extract_root.replace(staged)
            return staged

        non_empty_roots = [name for name in sorted(top_levels) if (extract_root / name).is_dir()]
        if len(non_empty_roots) != 1:
            raise Rejected(Problem("invalid", "ZIP 插件包须在根目录或单一顶层目录中包含 plugin.toml"))
        wrapper = extract_root / non_empty_roots[0]
        if not (wrapper / PLUGIN_MANIFEST_NAME).is_file():
            raise Rejected(Problem("invalid", "ZIP 插件包缺少 plugin.toml"))
        plugin_dir = staging_root / wrapper.name
        if plugin_dir.exists():
            shutil.rmtree(plugin_dir, ignore_errors=True)
        wrapper.replace(plugin_dir)
        return plugin_dir
    finally:
        if extract_root.exists():
            shutil.rmtree(extract_root, ignore_errors=True)


def materialize_local(source_directory: Path, staging_root: Path) -> Path:
    """
    校验并复制本地插件源码目录至暂存目录；拒绝符号链接且排除 `.git` 与缓存文件。
    """
    try:
        resolved = source_directory.expanduser().resolve()
        is_dir = resolved.is_dir()
    except OSError as exc:
        raise Rejected(Problem("invalid", "插件源码目录不存在或无法访问")) from exc
    if not is_dir:
        raise Rejected(Problem("invalid", "插件源码目录不存在或不是有效目录"))

    raw_source = source_directory.expanduser()
    for root, dirnames, filenames in os.walk(raw_source, followlinks=False):
        root_path = Path(root)
        dirnames[:] = [name for name in dirnames if not _should_ignore_name(name)]
        for name in (*dirnames, *filenames):
            if _should_ignore_name(name):
                continue
            entry = root_path / name
            if entry.is_symlink():
                raise Rejected(Problem("invalid", "本地插件目录不允许包含符号链接"))

    staging_root.mkdir(parents=True, exist_ok=True)
    destination = staging_root / resolved.name
    if destination.exists():
        shutil.rmtree(destination, ignore_errors=True)
    ignore = shutil.ignore_patterns(
        "__pycache__", "*.pyc", "*.pyo", ".git", ".pytest_cache", ".ruff_cache", ".mypy_cache"
    )
    try:
        shutil.copytree(resolved, destination, ignore=ignore)
    except OSError as exc:
        raise Rejected(Problem("read_failed", "复制插件目录失败，请检查权限与磁盘空间")) from exc
    return destination


def materialize_git(
    runner: GitRunner,
    repo_url: str,
    ref: str,
    staging_root: Path,
) -> tuple[Path, str]:
    """
    通过 `GitRunner` 克隆指定分支或标签到暂存目录并去除 `.git`，返回 `(暂存插件目录, 提交 SHA)`。
    """
    safe_url = validate_git_repo_url(repo_url)
    safe_ref = validate_git_ref(ref)
    staging_root.mkdir(parents=True, exist_ok=True)
    clone_dir = staging_root / f".cl_{uuid4().hex[:12]}"
    try:
        commit = runner.clone(safe_url, safe_ref, clone_dir)
        plugin_id = _read_manifest_plugin_id(clone_dir)
        destination = staging_root / plugin_id
        if destination.exists():
            shutil.rmtree(destination, ignore_errors=True)
        ignore = shutil.ignore_patterns(
            "__pycache__", "*.pyc", "*.pyo", ".git", ".pytest_cache", ".ruff_cache", ".mypy_cache"
        )
        try:
            shutil.copytree(clone_dir, destination, ignore=ignore)
        except OSError as exc:
            raise Rejected(Problem("read_failed", "复制 Git 插件内容失败，请检查权限与磁盘空间")) from exc
        return destination, commit
    finally:
        if clone_dir.exists():
            shutil.rmtree(clone_dir, ignore_errors=True)


__all__ = [
    "DEFAULT_MAX_ZIP_BYTES",
    "DEFAULT_MAX_ZIP_ENTRIES",
    "DEFAULT_MAX_ZIP_UNCOMPRESSED_BYTES",
    "GitRunner",
    "GitUpdateInfo",
    "SubprocessGitRunner",
    "compare_semver",
    "decode_zip_base64",
    "find_latest_git_update",
    "materialize_git",
    "materialize_local",
    "materialize_zip",
    "sanitize_repo_url",
    "validate_git_ref",
    "validate_git_repo_url",
]
