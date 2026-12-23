from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from app.plugin_deps import DependencyManager, DependencyPlan
from contracts.common import Problem, Rejected


class _FakeInspector:
    def __init__(
        self,
        *,
        installed: dict[str, str] | None = None,
        top_modules: dict[str, frozenset[str]] | None = None,
        loaded: frozenset[str] = frozenset(),
        env: dict[str, str] | None = None,
    ) -> None:
        self.installed = dict(installed or {})
        self.top_modules = dict(top_modules or {})
        self.loaded = loaded
        self.env = dict(env or {"sys_platform": "linux", "python_version": "3.14", "os_name": "posix"})

    def installed_distributions(self) -> Mapping[str, str]:
        return dict(self.installed)

    def distribution_top_modules(self, dist_name: str) -> frozenset[str]:
        return self.top_modules.get(dist_name, frozenset())

    def loaded_modules(self) -> frozenset[str]:
        return self.loaded

    def environment(self) -> Mapping[str, str]:
        return dict(self.env)


class _FakeInstaller:
    def __init__(self, inspector: _FakeInspector, *, fail_on: str | None = None) -> None:
        self.inspector = inspector
        self.fail_on = fail_on
        self.calls: list[tuple[str, tuple[str, ...], bool]] = []

    def install(self, specs: Sequence[str], *, upgrade: bool = False) -> None:
        self.calls.append(("install", tuple(specs), upgrade))
        if self.fail_on and any(self.fail_on in spec for spec in specs):
            raise Rejected(Problem("read_failed", "模拟依赖安装失败"))
        for spec in specs:
            name = spec.split(">=")[0].split("<")[0].split("==")[0].split("~=")[0].split("[")[0].strip().lower()
            if "==" in spec:
                self.inspector.installed[name] = spec.split("==", 1)[1].split(",")[0].strip()
            elif ">=" in spec:
                self.inspector.installed[name] = spec.split(">=", 1)[1].split(",")[0].strip()
            else:
                self.inspector.installed[name] = "1.0.0"

    def uninstall(self, packages: Sequence[str]) -> None:
        self.calls.append(("uninstall", tuple(packages), False))
        for pkg in packages:
            self.inspector.installed.pop(pkg.lower(), None)


def _write_pyproject(tmp_path: Path, deps: Sequence[str]) -> Path:
    path = tmp_path / "pyproject.toml"
    items = ", ".join(f'"{dep}"' for dep in deps)
    path.write_text(f"[project]\ndependencies = [{items}]\n", encoding="utf-8")
    return path


def test_dependency_plan_detects_conflicts_naming_both_sides_and_specifiers(tmp_path: Path) -> None:
    pyproject = _write_pyproject(tmp_path, ["httpx2>=2.17,<3", "pydantic>=2.12,<3"])
    inspector = _FakeInspector(installed={"httpx2": "2.17.1", "pydantic": "2.12.0"})
    installer = _FakeInstaller(inspector)
    deps = DependencyManager(inspector=inspector, installer=installer, host_pyproject=pyproject)

    host_conflict = deps.plan({"alpha": ["httpx2>=1.0,<2"]})
    assert len(host_conflict.conflicts) == 1
    msg = host_conflict.conflicts[0].message
    assert "宿主" in msg and "alpha" in msg
    assert "httpx2" in msg
    assert ">=2.17,<3" in msg and ">=1.0,<2" in msg

    plugin_conflict = deps.plan({"alpha": ["shared-sdk>=1.0,<2"], "beta": ["shared-sdk~=2.1"]})
    assert len(plugin_conflict.conflicts) == 1
    msg2 = plugin_conflict.conflicts[0].message
    assert "alpha" in msg2 and "beta" in msg2
    assert ">=1.0,<2" in msg2 and "~=2.1" in msg2

    exact_conflict = deps.plan({"alpha": ["shared-sdk==1.5.0"], "beta": ["shared-sdk!=1.5.0"]})
    assert len(exact_conflict.conflicts) == 1

    with pytest.raises(Rejected) as rejected:
        deps.apply_plan(host_conflict)
    assert rejected.value.problem.code == "reference_conflict"
    assert installer.calls == []


def test_dependency_plan_respects_environment_markers_and_reuses_satisfied(tmp_path: Path) -> None:
    pyproject = _write_pyproject(tmp_path, ["fastapi>=0.115,<1"])
    inspector = _FakeInspector(
        installed={"fastapi": "0.115.2", "numpy": "2.2.0"},
        env={"sys_platform": "linux", "python_version": "3.14", "os_name": "posix"},
    )
    installer = _FakeInstaller(inspector)
    deps = DependencyManager(inspector=inspector, installer=installer, host_pyproject=pyproject)

    plan = deps.plan(
        {
            "win_plugin": [
                "pywinauto>=0.6.9,<0.7; sys_platform == 'win32'",
                "numpy>=2,<3",
            ]
        }
    )
    assert plan.conflicts == ()
    assert plan.to_install == ()
    assert plan.to_upgrade == ()
    assert plan.restart_required == ()
    assert "numpy" in plan.satisfied
    assert deps.apply_plan(plan) == ()
    assert installer.calls == []


def test_dependency_auto_installs_missing_and_rolls_back_on_failure(tmp_path: Path) -> None:
    pyproject = _write_pyproject(tmp_path, [])
    inspector = _FakeInspector(installed={"old-pkg": "1.0.0"})
    installer = _FakeInstaller(inspector)
    deps = DependencyManager(inspector=inspector, installer=installer, host_pyproject=pyproject)

    plan = deps.plan({"alpha": ["fresh-pkg>=1.2,<2", "old-pkg>=1.5,<2"]})
    assert plan.conflicts == ()
    assert plan.to_install == ("fresh-pkg>=1.2,<2",)
    assert plan.to_upgrade == ("old-pkg>=1.5,<2",)
    assert plan.previous_versions == {"old-pkg": "1.0.0"}

    applied = deps.apply_plan(plan)
    assert set(applied) == {"fresh-pkg>=1.2,<2", "old-pkg>=1.5,<2"}
    assert inspector.installed["fresh-pkg"] == "1.2"
    assert inspector.installed["old-pkg"] == "1.5"

    fail_inspector = _FakeInspector(installed={"old-pkg": "1.0.0"})
    fail_installer = _FakeInstaller(fail_inspector, fail_on="old-pkg")
    fail_deps = DependencyManager(inspector=fail_inspector, installer=fail_installer, host_pyproject=pyproject)
    fail_plan: DependencyPlan = fail_deps.plan({"alpha": ["fresh-pkg>=1.2,<2", "old-pkg>=1.5,<2"]})
    with pytest.raises(Rejected) as exc:
        fail_deps.apply_plan(fail_plan)
    assert exc.value.problem.code == "read_failed"
    assert "fresh-pkg" not in fail_inspector.installed
    assert fail_inspector.installed["old-pkg"] == "1.0.0"


def test_loaded_distribution_replacement_requires_restart_instead_of_mutating_live_env(tmp_path: Path) -> None:
    pyproject = _write_pyproject(tmp_path, [])
    inspector = _FakeInspector(
        installed={"live-lib": "1.0.0"},
        top_modules={"live-lib": frozenset({"live_lib"})},
        loaded=frozenset({"live_lib", "live_lib.client"}),
    )
    installer = _FakeInstaller(inspector)
    deps = DependencyManager(inspector=inspector, installer=installer, host_pyproject=pyproject)

    plan = deps.plan({"alpha": ["live-lib>=2.0,<3"]})
    assert plan.conflicts == ()
    assert plan.to_install == ()
    assert plan.to_upgrade == ()
    assert plan.restart_required == ("live-lib>=2.0,<3",)
    assert plan.previous_versions == {"live-lib": "1.0.0"}

    with pytest.raises(Rejected) as exc:
        deps.apply_plan(plan)
    assert exc.value.problem.code == "restart_required" or exc.value.problem.code == "blocked"
    assert inspector.installed["live-lib"] == "1.0.0"
    assert installer.calls == []

    deps.apply_restart_packages(plan.restart_required, plan.previous_versions)
    assert inspector.installed["live-lib"] == "2.0"
