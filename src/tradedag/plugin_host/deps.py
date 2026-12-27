from __future__ import annotations

import contextlib
import importlib.metadata
import subprocess
import sys
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from packaging.markers import default_environment
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from tradedag.kernel.types import Problem, Rejected

_HOST_LABEL = "宿主 TradeDAG"


def _resolve_default_pyproject() -> Path:
    current = Path(__file__).resolve()
    for parent in current.parents:
        candidate = parent / "pyproject.toml"
        if candidate.is_file():
            return candidate
    return current.parents[min(3, len(current.parents) - 1)] / "pyproject.toml"


_DEFAULT_PYPROJECT = _resolve_default_pyproject()


class EnvironmentInspector(Protocol):
    """
    共享虚拟环境只读探测边界接口。
    """

    def installed_distributions(self) -> Mapping[str, str]:
        """
        返回已安装发行版的规范化名称到版本字符串的映射。
        """
        ...

    def distribution_top_modules(self, dist_name: str) -> frozenset[str]:
        """
        返回指定发行版在运行期暴露的顶层 Python 模块名集合。
        """
        ...

    def loaded_modules(self) -> frozenset[str]:
        """
        返回当前进程 `sys.modules` 中已导入的模块名集合。
        """
        ...

    def environment(self) -> Mapping[str, str]:
        """
        返回用于计算 PEP 508 环境标记的当前运行环境字典。
        """
        ...


class PackageInstaller(Protocol):
    """
    共享虚拟环境包安装与卸载边界接口。
    """

    def install(self, specs: Sequence[str], *, upgrade: bool = False) -> None:
        """
        安装或升级指定的 PEP 508 依赖规范列表。
        """
        ...

    def uninstall(self, packages: Sequence[str]) -> None:
        """
        卸载指定的发行版名称列表，用于安装失败时的环境回滚。
        """
        ...


@dataclass(frozen=True)
class DependencyConflict:
    """
    两条依赖约束之间的版本冲突说明，指明冲突包及双方来源与版本要求。
    """

    package: str
    left_source: str
    left_spec: str
    right_source: str
    right_spec: str
    message: str


@dataclass(frozen=True)
class DependencyPlan:
    """
    联合解析宿主与全部插件约束后生成的共享环境变更计划。
    """

    satisfied: tuple[str, ...]
    to_install: tuple[str, ...]
    to_upgrade: tuple[str, ...]
    restart_required: tuple[str, ...]
    conflicts: tuple[DependencyConflict, ...]
    previous_versions: Mapping[str, str]

    @property
    def restart_packages(self) -> tuple[str, ...]:
        """
        返回需在重启引导阶段一并安装或升级的全部依赖规范元组。
        """
        return (*self.to_install, *self.to_upgrade, *self.restart_required)

    @property
    def rollback_versions(self) -> dict[str, str]:
        """
        返回失败回滚所需的包版本映射；空字符串表示应卸载的新增包。
        """
        return {**self.previous_versions, **{_package_name_from_spec(spec): "" for spec in self.to_install}}


@dataclass(frozen=True)
class _Bound:
    version: Version
    inclusive: bool
    source: str
    spec_text: str


@dataclass(frozen=True)
class _ActiveRequirement:
    source: str
    raw_name: str
    canonical: str
    spec_text: str
    specifier: SpecifierSet
    extras: frozenset[str]
    url: str | None


class _SystemEnvironmentInspector:
    def installed_distributions(self) -> Mapping[str, str]:
        installed: dict[str, str] = {}
        for dist in importlib.metadata.distributions():
            name = dist.metadata.get("Name")
            if name:
                installed[canonicalize_name(name)] = dist.version
        return installed

    def distribution_top_modules(self, dist_name: str) -> frozenset[str]:
        try:
            dist = importlib.metadata.distribution(dist_name)
        except importlib.metadata.PackageNotFoundError:
            return frozenset()
        modules: set[str] = set()
        top_level = dist.read_text("top_level.txt")
        if top_level:
            for line in top_level.splitlines():
                item = line.strip()
                if item:
                    modules.add(item)
        if dist.files:
            for file in dist.files:
                parts = file.parts
                if not parts:
                    continue
                head = parts[0]
                if head.endswith((".dist-info", ".egg-info")) or head == "..":
                    continue
                if len(parts) == 1 and head.endswith(".py"):
                    modules.add(head[:-3])
                elif len(parts) > 1 and head != "__pycache__":
                    modules.add(head.split(".")[0])
        return frozenset(modules)

    def loaded_modules(self) -> frozenset[str]:
        return frozenset(sys.modules.keys())

    def environment(self) -> Mapping[str, str]:
        return {key: str(value) for key, value in default_environment().items()}


class _PipInstaller:
    def __init__(self, *, timeout_seconds: float = 300.0) -> None:
        self._timeout = timeout_seconds

    def install(self, specs: Sequence[str], *, upgrade: bool = False) -> None:
        if not specs:
            return
        cmd = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
        if upgrade:
            cmd.append("--upgrade")
        cmd.append("--")
        cmd.extend(specs)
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
            raise Rejected(Problem("timeout", "安装插件依赖超时，已中止并尝试恢复原环境")) from exc
        except OSError as exc:
            raise Rejected(Problem("read_failed", "无法启动依赖安装器，请检查项目虚拟环境")) from exc
        if completed.returncode != 0:
            raise Rejected(Problem("read_failed", "安装插件依赖失败，请检查依赖源与版本约束"))

    def uninstall(self, packages: Sequence[str]) -> None:
        if not packages:
            return
        cmd = [sys.executable, "-m", "pip", "uninstall", "-y", "--disable-pip-version-check", "--", *packages]
        try:
            subprocess.run(
                cmd,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
                check=False,
            )
        except OSError, subprocess.TimeoutExpired:
            return


def _bump_release_prefix(version: Version) -> Version | None:
    release = list(version.release)
    if not release:
        return None
    release[-1] += 1
    return Version(".".join(str(part) for part in release))


def _compatible_upper_bound(version: Version) -> Version | None:
    release = list(version.release)
    if len(release) < 2:
        return None
    prefix = release[:-1]
    prefix[-1] += 1
    return Version(".".join(str(part) for part in prefix))


def _conflict_message(package: str, left_source: str, left_spec: str, right_source: str, right_spec: str) -> str:
    left_desc = f"{package}{left_spec}" if left_spec else package
    right_desc = f"{package}{right_spec}" if right_spec else package
    return f"依赖冲突（{package}）：{left_source} 要求 {left_desc}，{right_source} 要求 {right_desc}"


@dataclass(frozen=True)
class _ExtractedBounds:
    lowers: list[_Bound]
    uppers: list[_Bound]
    exacts: list[tuple[Version, str, str]]
    exclusions: list[tuple[Version, str, str]]
    arbitraries: list[tuple[str, str, str]]


def _extract_bounds(entry: _ActiveRequirement) -> _ExtractedBounds:
    lowers: list[_Bound] = []
    uppers: list[_Bound] = []
    exacts: list[tuple[Version, str, str]] = []
    exclusions: list[tuple[Version, str, str]] = []
    arbitraries: list[tuple[str, str, str]] = []
    spec_text = entry.spec_text or str(entry.specifier)
    for clause in entry.specifier:
        op = clause.operator
        raw_ver = clause.version
        if op == "===":
            arbitraries.append((raw_ver, entry.source, spec_text))
            continue
        if raw_ver.endswith(".*"):
            base_text = raw_ver[:-2]
            try:
                base_ver = Version(base_text)
            except InvalidVersion:
                continue
            upper_ver = _bump_release_prefix(base_ver)
            if op == "==":
                lowers.append(_Bound(base_ver, True, entry.source, spec_text))
                if upper_ver is not None:
                    uppers.append(_Bound(upper_ver, False, entry.source, spec_text))
            continue
        try:
            ver = Version(raw_ver)
        except InvalidVersion:
            continue
        if op == "==":
            exacts.append((ver, entry.source, spec_text))
            lowers.append(_Bound(ver, True, entry.source, spec_text))
            uppers.append(_Bound(ver, True, entry.source, spec_text))
        elif op == ">=":
            lowers.append(_Bound(ver, True, entry.source, spec_text))
        elif op == ">":
            lowers.append(_Bound(ver, False, entry.source, spec_text))
        elif op == "<=":
            uppers.append(_Bound(ver, True, entry.source, spec_text))
        elif op == "<":
            uppers.append(_Bound(ver, False, entry.source, spec_text))
        elif op == "~=":
            lowers.append(_Bound(ver, True, entry.source, spec_text))
            compat_upper = _compatible_upper_bound(ver)
            if compat_upper is not None:
                uppers.append(_Bound(compat_upper, False, entry.source, spec_text))
        elif op == "!=":
            exclusions.append((ver, entry.source, spec_text))
    return _ExtractedBounds(
        lowers=lowers,
        uppers=uppers,
        exacts=exacts,
        exclusions=exclusions,
        arbitraries=arbitraries,
    )


def _detect_group_conflict(package: str, entries: Sequence[_ActiveRequirement]) -> DependencyConflict | None:
    urls: list[_ActiveRequirement] = [item for item in entries if item.url is not None]
    if len({item.url for item in urls}) > 1:
        left, right = urls[0], next(item for item in urls[1:] if item.url != urls[0].url)
        msg = f"依赖冲突（{package}）：{left.source} 与 {right.source} 指定了不同的直连地址"
        return DependencyConflict(package, left.source, left.spec_text, right.source, right.spec_text, msg)

    lowers: list[_Bound] = []
    uppers: list[_Bound] = []
    exacts: list[tuple[Version, str, str]] = []
    exclusions: list[tuple[Version, str, str]] = []
    arbitraries: list[tuple[str, str, str]] = []
    for entry in entries:
        extracted = _extract_bounds(entry)
        lowers.extend(extracted.lowers)
        uppers.extend(extracted.uppers)
        exacts.extend(extracted.exacts)
        exclusions.extend(extracted.exclusions)
        arbitraries.extend(extracted.arbitraries)

    if len(arbitraries) > 1:
        first_raw, first_src, first_spec = arbitraries[0]
        for other_raw, other_src, other_spec in arbitraries[1:]:
            if other_raw != first_raw:
                msg = _conflict_message(package, first_src, first_spec, other_src, other_spec)
                return DependencyConflict(package, first_src, first_spec, other_src, other_spec, msg)

    for arb_raw, arb_src, arb_spec in arbitraries:
        try:
            arb_ver = Version(arb_raw)
        except InvalidVersion:
            arb_ver = None
        for entry in entries:
            other_spec = entry.spec_text or str(entry.specifier)
            if arb_ver is None:
                if any(clause.operator != "===" for clause in entry.specifier):
                    msg = _conflict_message(package, arb_src, arb_spec, entry.source, other_spec)
                    return DependencyConflict(package, arb_src, arb_spec, entry.source, other_spec, msg)
                continue
            if not entry.specifier.contains(arb_ver, prereleases=True):
                msg = _conflict_message(package, arb_src, arb_spec, entry.source, other_spec)
                return DependencyConflict(package, arb_src, arb_spec, entry.source, other_spec, msg)

    if len(exacts) > 1:
        first_ver, first_src, first_spec = exacts[0]
        for other_ver, other_src, other_spec in exacts[1:]:
            if other_ver != first_ver:
                msg = _conflict_message(package, first_src, first_spec, other_src, other_spec)
                return DependencyConflict(package, first_src, first_spec, other_src, other_spec, msg)

    for exact_ver, exact_src, exact_spec in exacts:
        for excl_ver, excl_src, excl_spec in exclusions:
            if exact_ver == excl_ver:
                msg = _conflict_message(package, exact_src, exact_spec, excl_src, excl_spec)
                return DependencyConflict(package, exact_src, exact_spec, excl_src, excl_spec, msg)

    tightest_lower: _Bound | None = None
    for bound in lowers:
        if (
            tightest_lower is None
            or bound.version > tightest_lower.version
            or (bound.version == tightest_lower.version and not bound.inclusive and tightest_lower.inclusive)
        ):
            tightest_lower = bound

    tightest_upper: _Bound | None = None
    for bound in uppers:
        if (
            tightest_upper is None
            or bound.version < tightest_upper.version
            or (bound.version == tightest_upper.version and not bound.inclusive and tightest_upper.inclusive)
        ):
            tightest_upper = bound

    if (
        tightest_lower is not None
        and tightest_upper is not None
        and (
            tightest_lower.version > tightest_upper.version
            or (
                tightest_lower.version == tightest_upper.version
                and not (tightest_lower.inclusive and tightest_upper.inclusive)
            )
        )
    ):
        left_src, left_spec = tightest_lower.source, tightest_lower.spec_text
        right_src, right_spec = tightest_upper.source, tightest_upper.spec_text
        msg = _conflict_message(package, left_src, left_spec, right_src, right_spec)
        return DependencyConflict(package, left_src, left_spec, right_src, right_spec, msg)

    return None


def _is_module_loaded(dist_name: str, top_modules: frozenset[str], loaded: frozenset[str]) -> bool:
    candidates = set(top_modules)
    if not candidates:
        candidates.add(dist_name.replace("-", "_"))
    return any(mod in loaded or any(name.startswith(mod + ".") for name in loaded) for mod in candidates)


def _raw_specifier_text(raw: str, req: Requirement) -> str:
    without_marker = raw.split(";", 1)[0].strip()
    if req.url is not None:
        return ""
    idx = len(req.name)
    rest = without_marker[idx:].lstrip()
    if rest.startswith("["):
        end_idx = rest.find("]")
        if end_idx >= 0:
            rest = rest[end_idx + 1 :].lstrip()
    if rest.startswith("(") and rest.endswith(")"):
        rest = rest[1:-1].strip()
    return rest or str(req.specifier)


def _merge_install_spec(package: str, entries: Sequence[_ActiveRequirement]) -> str:
    extras: list[str] = []
    seen_extras: set[str] = set()
    urls: list[str] = []
    clauses: list[str] = []
    seen_clauses: set[str] = set()
    for entry in entries:
        for extra in sorted(entry.extras):
            if extra not in seen_extras:
                seen_extras.add(extra)
                extras.append(extra)
        if entry.url is not None:
            urls.append(entry.url)
        raw_spec = entry.spec_text or str(entry.specifier)
        for clause in raw_spec.split(","):
            part = clause.strip()
            if part and part not in seen_clauses:
                seen_clauses.add(part)
                clauses.append(part)
    suffix = f"[{','.join(extras)}]" if extras else ""
    if urls:
        return f"{package}{suffix} @ {urls[0]}"
    return f"{package}{suffix}{','.join(clauses)}"


def _package_name_from_spec(spec: str) -> str:
    try:
        return canonicalize_name(Requirement(spec).name)
    except InvalidRequirement:
        return canonicalize_name(spec.split("@", 1)[0].split("[", 1)[0].split(">=", 1)[0].split("==", 1)[0].strip())


class DependencyManager:
    """
    负责联合解析宿主与插件的 PEP 508 依赖约束、补齐缺失依赖、延后已加载库升级并在失败时恢复原环境。
    """

    def __init__(
        self,
        *,
        inspector: EnvironmentInspector | None = None,
        installer: PackageInstaller | None = None,
        host_pyproject: Path | None = None,
    ) -> None:
        self._inspector: EnvironmentInspector = inspector if inspector is not None else _SystemEnvironmentInspector()
        self._installer: PackageInstaller = installer if installer is not None else _PipInstaller()
        self._host_pyproject = host_pyproject if host_pyproject is not None else _DEFAULT_PYPROJECT

    def host_requirements(self) -> tuple[str, ...]:
        """
        读取宿主核心声明的依赖列表；优先解析工作台 `pyproject.toml`，回退至已安装发行版元数据。
        """
        if self._host_pyproject.is_file():
            try:
                data = tomllib.loads(self._host_pyproject.read_text(encoding="utf-8"))
                deps = data.get("project", {}).get("dependencies", ())
                if isinstance(deps, list):
                    return tuple(str(item) for item in deps if isinstance(item, str))
            except OSError, UnicodeDecodeError, tomllib.TOMLDecodeError:
                pass
        try:
            reqs = importlib.metadata.requires("tradedag") or ()
        except importlib.metadata.PackageNotFoundError:
            return ()
        return tuple(item for item in reqs if "; extra ==" not in item and ";extra ==" not in item)

    def plan(self, plugin_requirements: Mapping[str, Sequence[str]]) -> DependencyPlan:
        """
        联合检查宿主与指定插件集合的全部适用依赖约束，输出满足、待安装、待升级、待重启与冲突清单。

        :param plugin_requirements: 插件标识到 PEP 508 依赖列表的映射（含全部已安装及本次候选插件）。
        """
        env = self._inspector.environment()
        installed = {canonicalize_name(name): ver for name, ver in self._inspector.installed_distributions().items()}
        loaded = self._inspector.loaded_modules()
        grouped: dict[str, list[_ActiveRequirement]] = {}

        all_sources: list[tuple[str, Sequence[str]]] = [(_HOST_LABEL, self.host_requirements())]
        all_sources.extend(
            (f"插件 {plugin_id}", plugin_requirements[plugin_id]) for plugin_id in sorted(plugin_requirements)
        )

        conflicts: list[DependencyConflict] = []
        for source_label, req_list in all_sources:
            for raw in req_list:
                try:
                    req = Requirement(raw)
                except InvalidRequirement:
                    conflicts.append(
                        DependencyConflict(
                            package=raw,
                            left_source=source_label,
                            left_spec="",
                            right_source=source_label,
                            right_spec="",
                            message=f"依赖声明无效（{source_label}）：{raw}",
                        )
                    )
                    continue
                if req.marker is not None and not req.marker.evaluate(env):
                    continue
                canonical = canonicalize_name(req.name)
                grouped.setdefault(canonical, []).append(
                    _ActiveRequirement(
                        source=source_label,
                        raw_name=req.name,
                        canonical=canonical,
                        spec_text=_raw_specifier_text(raw, req),
                        specifier=req.specifier,
                        extras=frozenset(req.extras),
                        url=req.url,
                    )
                )

        satisfied: list[str] = []
        to_install: list[str] = []
        to_upgrade: list[str] = []
        restart_required: list[str] = []
        previous_versions: dict[str, str] = {}

        for package, entries in sorted(grouped.items()):
            conflict = _detect_group_conflict(package, entries)
            if conflict is not None:
                conflicts.append(conflict)
                continue
            merged_spec = _merge_install_spec(package, entries)
            installed_ver = installed.get(package)
            if installed_ver is None:
                to_install.append(merged_spec)
                continue
            try:
                parsed_installed = Version(installed_ver)
                all_match = all(entry.specifier.contains(parsed_installed, prereleases=True) for entry in entries)
            except InvalidVersion:
                all_match = False
            if all_match and all(entry.url is None for entry in entries):
                satisfied.append(package)
                continue
            previous_versions[package] = installed_ver
            top_modules = self._inspector.distribution_top_modules(package)
            if _is_module_loaded(package, top_modules, loaded):
                restart_required.append(merged_spec)
            else:
                to_upgrade.append(merged_spec)

        return DependencyPlan(
            satisfied=tuple(satisfied),
            to_install=tuple(to_install),
            to_upgrade=tuple(to_upgrade),
            restart_required=tuple(restart_required),
            conflicts=tuple(conflicts),
            previous_versions=previous_versions,
        )

    def apply_plan(self, plan: DependencyPlan) -> tuple[str, ...]:
        """
        执行无冲突且不涉及已加载库替换的依赖变更；失败时尽力回滚已安装或已升级的包。

        :raises Rejected: 存在约束冲突返回 `reference_conflict`；需重启替换已加载库返回 `blocked`。
        """
        if plan.conflicts:
            raise Rejected(Problem("reference_conflict", "；".join(item.message for item in plan.conflicts)))
        if plan.restart_required:
            joined = "、".join(plan.restart_required)
            raise Rejected(Problem("blocked", f"需要替换已加载的共享依赖（{joined}），请由用户发起重启以完成更新"))
        try:
            if plan.to_install:
                self._installer.install(plan.to_install, upgrade=False)
            if plan.to_upgrade:
                self._installer.install(plan.to_upgrade, upgrade=True)
        except BaseException:
            self.rollback_plan(plan)
            raise
        return (*plan.to_install, *plan.to_upgrade)

    def restore_packages(
        self,
        previous_packages: Mapping[str, str],
        *,
        remove_packages: Sequence[str] = (),
    ) -> None:
        """
        尽力将已替换的共享依赖恢复至先前版本，并卸载本次新增安装的依赖包。
        """
        restore_specs = [f"{name}=={ver}" for name, ver in sorted(previous_packages.items()) if ver]
        if restore_specs:
            with contextlib.suppress(Rejected):
                self._installer.install(restore_specs, upgrade=True)
        remove_packages = [*remove_packages, *(name for name, version in previous_packages.items() if not version)]
        if remove_packages:
            with contextlib.suppress(Rejected):
                self._installer.uninstall(list(remove_packages))

    def rollback_plan(self, plan: DependencyPlan) -> None:
        """
        尽力回滚已按计划执行完成的共享依赖变更：将升级包恢复至先前版本，并卸载新增包。
        """
        self.restore_packages(plan.rollback_versions)

    def apply_restart_packages(self, packages: Sequence[str], previous_packages: Mapping[str, str]) -> None:
        """
        在重启引导阶段（导入任何插件代码前）应用延后的共享依赖替换；失败时恢复先前版本。
        """
        if not packages:
            return
        try:
            self._installer.install(packages, upgrade=True)
        except BaseException:
            self.restore_packages(previous_packages)
            raise


__all__ = [
    "DependencyConflict",
    "DependencyManager",
    "DependencyPlan",
    "EnvironmentInspector",
    "PackageInstaller",
]
