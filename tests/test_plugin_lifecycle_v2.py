from __future__ import annotations

import base64
import io
import os
import shutil
import socket
import subprocess
import sys
import zipfile
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient

from app.host import open_workbench
from app.plugin_api import (
    PLUGIN_MANIFEST_NAME,
    ConfigField,
    ConfigValue,
    Plugin,
    PluginDescriptor,
    PluginManifest,
    Problem,
    Quote,
    Rejected,
    Security,
    Stamp,
    SystemClock,
)
from app.plugin_api.market import MARKET_API_VERSION, MARKET_CAPABILITY_ID, MarketCapability
from app.plugin_api.sources import (
    SOURCES_API_VERSION,
    SOURCES_CAPABILITY_ID,
    SourceObservation,
    SourcesCapability,
    SourceStrategy,
)
from app.plugin_api.terminal import (
    TERMINAL_API_VERSION,
    TERMINAL_CAPABILITY_ID,
    ExternalOrderRef,
    OrderRequest,
    SendEvidence,
    SendGate,
    TerminalSecurity,
)
from app.plugin_deps import DependencyManager
from app.plugin_store import PLUGIN_REGISTRY_NAME, PluginStore
from contracts.common import BEIJING
from contracts.data import History, InputSpec, SecurityFacts
from tests.terminal_fake import OfflineTerminal
from tests.test_execution import Clock as FakeClock

BASE = "http://127.0.0.1:9001"
ROOT = Path(__file__).resolve().parents[1]


def _client(app) -> TestClient:
    return TestClient(
        app,
        base_url=BASE + "/api/workbench/",
        client=("127.0.0.1", 3214),
        headers={"Origin": BASE},
    )


class _FakeInspector:
    def __init__(
        self,
        *,
        installed: dict[str, str] | None = None,
        top_modules: dict[str, frozenset[str]] | None = None,
        loaded: frozenset[str] = frozenset(),
    ) -> None:
        self.installed = dict(installed or {})
        self.top_modules = dict(top_modules or {})
        self.loaded = loaded

    def installed_distributions(self) -> Mapping[str, str]:
        return dict(self.installed)

    def distribution_top_modules(self, dist_name: str) -> frozenset[str]:
        return self.top_modules.get(dist_name, frozenset())

    def loaded_modules(self) -> frozenset[str]:
        return self.loaded

    def environment(self) -> Mapping[str, str]:
        return {"sys_platform": sys.platform, "python_version": "3.14", "os_name": os.name}


class _FakeInstaller:
    def __init__(self, inspector: _FakeInspector) -> None:
        self.inspector = inspector
        self.installed_calls: list[tuple[str, ...]] = []
        self.uninstalled_calls: list[tuple[str, ...]] = []

    def install(self, specs: Sequence[str], *, upgrade: bool = False) -> None:
        self.installed_calls.append(tuple(specs))
        for spec in specs:
            name = spec.split(">=")[0].split("<")[0].split("==")[0].split("~=")[0].strip().lower()
            if "==" in spec:
                self.inspector.installed[name] = spec.split("==", 1)[1].split(",")[0].strip()
            elif ">=" in spec:
                self.inspector.installed[name] = spec.split(">=", 1)[1].split(",")[0].strip()
            else:
                self.inspector.installed[name] = "1.0.0"

    def uninstall(self, packages: Sequence[str]) -> None:
        self.uninstalled_calls.append(tuple(packages))
        for pkg in packages:
            self.inspector.installed.pop(pkg.lower(), None)


def _make_deps(
    tmp_path: Path,
    *,
    host_deps: Sequence[str] = ("httpx2>=2.17,<3",),
    installed: dict[str, str] | None = None,
    top_modules: dict[str, frozenset[str]] | None = None,
    loaded: frozenset[str] = frozenset(),
) -> tuple[DependencyManager, _FakeInspector, _FakeInstaller]:
    pyproject = tmp_path / f"pyproject_{abs(hash(tuple(host_deps)))}.toml"
    deps_toml = ", ".join(f'"{item}"' for item in host_deps)
    pyproject.write_text(f"[project]\ndependencies = [{deps_toml}]\n", encoding="utf-8")
    inspector = _FakeInspector(installed=installed, top_modules=top_modules, loaded=loaded)
    installer = _FakeInstaller(inspector)
    return DependencyManager(inspector=inspector, installer=installer, host_pyproject=pyproject), inspector, installer


def _zip_b64(entries: Mapping[str, str | bytes]) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content.encode("utf-8") if isinstance(content, str) else content)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _source_plugin_files(
    plugin_id: str,
    version: str,
    *,
    deps: Sequence[str] = (),
    marker_text: str = "v1",
    fail_start: bool = False,
    require_v2_field: bool = False,
    required_secret: bool = False,
    capabilities: Mapping[str, int] | None = None,
    asset_text: str = "asset-v1",
    empty_members: bool = False,
) -> dict[str, str]:
    caps = capabilities if capabilities is not None else {"sources": 1}
    cap_lines = "\n".join(f"{k} = {v}" for k, v in caps.items())
    deps_toml = ", ".join(f'"{d}"' for d in deps)
    manifest = (
        f'plugin_id = "{plugin_id}"\n'
        f'name = "插件 {plugin_id}"\n'
        f'version = "{version}"\n'
        "framework_version = 2\n"
        'requires_python = ">=3.14"\n'
        f"dependencies = [{deps_toml}]\n\n"
        "[capabilities]\n"
        f"{cap_lines}\n"
    )
    extra_field = (
        '            ConfigField("new_req", "新增必填", "text", "新必填项", required=True),\n'
        if require_v2_field
        else ""
    )
    secret_req = "True" if required_secret else "False"
    start_body = '        raise RuntimeError("boom_start")\n' if fail_start else "        self._src = _Src()\n"
    member_body = (
        "        return SourceObservation(status='complete', members=(), received_at=deadline - timedelta(seconds=1))\n"
        if empty_members
        else (
            "        from app.plugin_api import Security\n"
            "        code = '600001' if RESOURCE_VALUE == 'asset-v1' else '600002'\n"
            "        return SourceObservation(\n"
            "            status='complete',\n"
            "            members=(Security('SH', code),),\n"
            "            received_at=deadline - timedelta(seconds=1),\n"
            "        )\n"
        )
    )
    code = f"""from datetime import timedelta
from pathlib import Path
from app.plugin_api import ConfigField, ConfigValue, Plugin as BasePlugin
from app.plugin_api.sources import SourceObservation, SourceStrategy, SourcesCapability

RESOURCE_VALUE = (Path(__file__).resolve().parent / "assets" / "msg.txt").read_text(encoding="utf-8").strip()
MARKER = {marker_text!r}


class _Src(SourcesCapability):
    def strategies(self) -> tuple[SourceStrategy, ...]:
        return (SourceStrategy("s1", f"{{MARKER}}:{{RESOURCE_VALUE}}"),)

    def read(self, strategy_id, trading_date, deadline, *, observed=(), stop=None):
{member_body}


class Plugin(BasePlugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (
            ConfigField("endpoint", "地址", "text", "服务地址", default="https://example.invalid"),
            ConfigField("token", "令牌", "secret", "访问令牌", required={secret_req}),
{extra_field}        )

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
{start_body}
    def capability(self, capability_id: str) -> object | None:
        return self._src if capability_id == "sources" else None

    def close(self) -> None:
        return None
"""
    return {
        PLUGIN_MANIFEST_NAME: manifest,
        "__init__.py": code,
        "assets/msg.txt": asset_text,
    }


def _write_dir_plugin(root: Path, plugin_id: str, files: Mapping[str, str], *, with_git: bool = False) -> Path:
    plugin_dir = root / plugin_id
    if plugin_dir.exists():
        shutil.rmtree(plugin_dir)
    for rel, content in files.items():
        target = plugin_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    if with_git:
        git_dir = plugin_dir / ".git"
        git_dir.mkdir(exist_ok=True)
        (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    return plugin_dir


def test_unified_sources_zip_git_and_local_install_update_check_and_manual_upgrade(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    data_dir = tmp_path / "data"
    deps, _, _ = _make_deps(tmp_path)

    bare = tmp_path / "git_upstream.git"
    work = tmp_path / "git_work"
    work.mkdir()

    def git(*args: str, cwd: Path = work) -> str:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, encoding="utf-8", check=True).stdout.strip()

    git("init", "--bare", str(bare), cwd=tmp_path)
    git("init", "-b", "main")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test")
    for rel, content in _source_plugin_files("git_src", "1.0.0", marker_text="git-v1").items():
        p = work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "v1")
    git("tag", "-a", "v1.0.0", "-m", "v1.0.0")
    v1_sha = git("rev-parse", "HEAD")

    for rel, content in _source_plugin_files("git_src", "1.2.0", marker_text="git-v2").items():
        p = work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "v2")
    git("tag", "-a", "v1.2.0", "-m", "v1.2.0")
    git("remote", "add", "origin", str(bare))
    git("push", "origin", "main", "--tags")

    zip_v1 = _zip_b64(_source_plugin_files("zip_src", "1.0.0", marker_text="zip-v1"))
    zip_v2 = _zip_b64(_source_plugin_files("zip_src", "2.0.0", marker_text="zip-v2"))
    zip_wrong_id = _zip_b64(_source_plugin_files("other_id", "2.0.0"))
    local_v1 = _write_dir_plugin(tmp_path / "local_1", "local_src", _source_plugin_files("local_src", "1.0.0"))

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_store_root=store_root,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        res_zip = http.post(
            "plugins/install", json={"source_kind": "zip", "filename": "zip_src.zip", "content_base64": zip_v1}
        )
        assert res_zip.status_code == 200
        assert res_zip.json()["status"] == "installed"
        assert res_zip.json()["plugin"]["source_kind"] == "zip"
        assert res_zip.json()["plugin"]["state"] == "unselected"

        dup = http.post(
            "plugins/install", json={"source_kind": "zip", "filename": "zip_src.zip", "content_base64": zip_v2}
        )
        assert dup.status_code == 409

        wrong = http.post(
            "plugins/zip_src/upgrade",
            json={"source_kind": "zip", "filename": "wrong.zip", "content_base64": zip_wrong_id},
        )
        assert wrong.status_code == 422

        up_zip = http.post(
            "plugins/zip_src/upgrade",
            json={"source_kind": "zip", "filename": "zip_src_v2.zip", "content_base64": zip_v2},
        )
        assert up_zip.status_code == 200
        assert up_zip.json()["status"] == "upgraded"
        assert up_zip.json()["plugin"]["version"] == "2.0.0"
        assert up_zip.json()["plugin"]["previous_version"] == "1.0.0"
        assert up_zip.json()["plugin"]["can_rollback"] is True

        res_git = http.post("plugins/install", json={"source_kind": "git", "repo_url": bare.as_uri(), "ref": "v1.0.0"})
        assert res_git.status_code == 200, res_git.text
        git_plugin = res_git.json()["plugin"]
        assert git_plugin["source_kind"] == "git"
        assert git_plugin["source_ref"] == "v1.0.0"
        assert git_plugin["installed_commit"] == v1_sha

        checked = http.post("plugins/updates/check")
        assert checked.status_code == 200
        git_after_check = next(p for p in checked.json()["plugins"] if p["plugin_id"] == "git_src")
        assert git_after_check["version"] == "1.0.0"
        assert git_after_check["latest_version"] == "1.2.0"
        assert git_after_check["latest_tag"] == "v1.2.0"

        up_git = http.post(
            "plugins/git_src/upgrade",
            json={"source_kind": "git", "repo_url": bare.as_uri(), "ref": "v1.2.0"},
        )
        assert up_git.status_code == 200
        assert up_git.json()["plugin"]["version"] == "1.2.0"
        assert up_git.json()["plugin"]["latest_version"] is None

        res_local = http.post("plugins/install", json={"source_kind": "local", "directory": str(local_v1)})
        assert res_local.status_code == 200
        assert res_local.json()["plugin"]["source_kind"] == "local"


def test_upgrade_failure_auto_rolls_back_and_manual_rollback_protects_cleared_secret(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    data_dir = tmp_path / "data"
    deps, _, _ = _make_deps(tmp_path)

    v1 = _zip_b64(_source_plugin_files("rb_src", "1.0.0", marker_text="m-v1", required_secret=True))
    v2_bad_cfg = _zip_b64(
        _source_plugin_files("rb_src", "2.0.0", marker_text="m-v2-badcfg", required_secret=True, require_v2_field=True)
    )
    v2_bad_start = _zip_b64(
        _source_plugin_files("rb_src", "2.0.0", marker_text="m-v2-badstart", required_secret=True, fail_start=True)
    )
    v2_good = _zip_b64(_source_plugin_files("rb_src", "2.0.0", marker_text="m-v2-ok", required_secret=True))

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_store_root=store_root,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert http.post("plugins/install", json={"source_kind": "zip", "content_base64": v1}).status_code == 200
        assert (
            http.put(
                "plugins/rb_src/config", json={"values": {"endpoint": "https://a.invalid", "token": "TOP_SECRET"}}
            ).status_code
            == 200
        )
        assert http.put("plugins/capabilities/sources", json={"plugin_ids": ["rb_src"]}).status_code == 200

        bad_cfg = http.post("plugins/rb_src/upgrade", json={"source_kind": "zip", "content_base64": v2_bad_cfg})
        assert bad_cfg.status_code == 422
        assert (
            next(p for p in http.get("plugins").json()["plugins"] if p["plugin_id"] == "rb_src")["version"] == "1.0.0"
        )

        bad_start = http.post("plugins/rb_src/upgrade", json={"source_kind": "zip", "content_base64": v2_bad_start})
        assert bad_start.status_code == 503
        after_fail = next(p for p in http.get("plugins").json()["plugins"] if p["plugin_id"] == "rb_src")
        assert after_fail["version"] == "1.0.0"
        assert after_fail["state"] == "available"
        assert "m-v1" in http.get("strategies").json()[0]["strategies"][0]["name"]

        good = http.post("plugins/rb_src/upgrade", json={"source_kind": "zip", "content_base64": v2_good})
        assert good.status_code == 200
        assert good.json()["plugin"]["version"] == "2.0.0"
        assert good.json()["plugin"]["can_rollback"] is True
        assert "m-v2-ok" in http.get("strategies").json()[0]["strategies"][0]["name"]

        cleared = http.delete("plugins/rb_src/secrets/token")
        assert cleared.status_code == 200
        assert cleared.json()["secrets"]["token"] is False

        rolled = http.post("plugins/rb_src/rollback")
        assert rolled.status_code == 200
        rb_plugin = rolled.json()["plugin"]
        assert rb_plugin["version"] == "1.0.0"
        assert rb_plugin["can_rollback"] is False
        assert rb_plugin["state"] == "pending_config"
        assert http.get("plugins/rb_src/config").json()["secrets"]["token"] is False


def test_dependency_conflict_missing_install_loaded_restart_and_bootstrap_auto_rollback(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    data_dir = tmp_path / "data"
    deps, inspector, installer = _make_deps(
        tmp_path,
        host_deps=("httpx2>=2.17,<3",),
        installed={"httpx2": "2.17.1", "live-lib": "1.0.0"},
        top_modules={"live-lib": frozenset({"live_lib"})},
        loaded=frozenset({"live_lib"}),
    )

    conflict_zip = _zip_b64(_source_plugin_files("conf_pkg", "1.0.0", deps=("httpx2>=1.0,<2",)))
    missing_dep_zip = _zip_b64(_source_plugin_files("dep_pkg", "1.0.0", deps=("extra-lib>=1.3,<2",)))
    restart_v2_zip = _zip_b64(_source_plugin_files("dep_pkg", "2.0.0", deps=("live-lib>=2.0,<3",)))
    restart_triggered: list[bool] = []

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_store_root=store_root,
            dependency_manager=deps,
            on_restart_requested=lambda: restart_triggered.append(True),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        conflict = http.post("plugins/install", json={"source_kind": "zip", "content_base64": conflict_zip})
        assert conflict.status_code == 409
        msg = conflict.json()["message"]
        assert "宿主" in msg and "conf_pkg" in msg and ">=2.17,<3" in msg and ">=1.0,<2" in msg
        assert installer.installed_calls == []

        installed = http.post("plugins/install", json={"source_kind": "zip", "content_base64": missing_dep_zip})
        assert installed.status_code == 200
        assert installed.json()["installed_dependencies"] == ["extra-lib>=1.3,<2"]
        assert inspector.installed["extra-lib"] == "1.3"

        deferred = http.post("plugins/dep_pkg/upgrade", json={"source_kind": "zip", "content_base64": restart_v2_zip})
        assert deferred.status_code == 200
        assert deferred.json()["status"] == "restart_required"
        overview = http.get("plugins").json()
        assert len(overview["pending_upgrades"]) == 1
        assert overview["pending_upgrades"][0]["plugin_id"] == "dep_pkg"
        assert next(p for p in overview["plugins"] if p["plugin_id"] == "dep_pkg")["version"] == "1.0.0"
        assert inspector.installed["live-lib"] == "1.0.0"

        restarted = http.post("plugins/restart")
        assert restarted.status_code == 200
        assert restarted.json()["scheduled"] is True
        assert restart_triggered == [True]

    store = PluginStore(store_root, clock=SystemClock())
    applied = store.apply_pending_upgrades(deps)
    assert applied == ("dep_pkg",)
    assert inspector.installed["live-lib"] == "2.0"

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_store_root=store_root,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        overview = http.get("plugins").json()
        assert overview["pending_upgrades"] == []
        dep_pkg = next(p for p in overview["plugins"] if p["plugin_id"] == "dep_pkg")
        assert dep_pkg["version"] == "2.0.0"
        assert dep_pkg["can_rollback"] is True

    bad_restart_zip = _zip_b64(_source_plugin_files("dep_pkg", "3.0.0", deps=("live-lib>=3.0,<4",), fail_start=True))
    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_store_root=store_root,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert http.put("plugins/capabilities/sources", json={"plugin_ids": ["dep_pkg"]}).status_code == 200
        deferred2 = http.post("plugins/dep_pkg/upgrade", json={"source_kind": "zip", "content_base64": bad_restart_zip})
        assert deferred2.status_code == 200
        assert deferred2.json()["status"] == "restart_required"

    store.apply_pending_upgrades(deps)
    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_store_root=store_root,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        overview = http.get("plugins").json()
        dep_pkg = next(p for p in overview["plugins"] if p["plugin_id"] == "dep_pkg")
        assert dep_pkg["version"] == "2.0.0"
        assert dep_pkg["state"] == "available"
        assert inspector.installed["live-lib"] == "2.0"
        assert any("自动回退" in n["message"] for n in overview["upgrade_notices"])
        cleared = http.delete("plugins/notices")
        assert cleared.status_code == 200
        assert cleared.json()["upgrade_notices"] == []


def test_uninstall_keeps_or_deletes_config_preserves_references_and_distinguishes_empty_list(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    data_dir = tmp_path / "data"
    deps, _, _ = _make_deps(tmp_path)

    src_a_zip = _zip_b64(_source_plugin_files("src_a", "1.0.0", marker_text="A", required_secret=False))
    src_empty_zip = _zip_b64(_source_plugin_files("src_empty", "1.0.0", marker_text="E", empty_members=True))

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_store_root=store_root,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert http.post("plugins/install", json={"source_kind": "zip", "content_base64": src_a_zip}).status_code == 200
        assert (
            http.post("plugins/install", json={"source_kind": "zip", "content_base64": src_empty_zip}).status_code
            == 200
        )
        assert (
            http.put(
                "plugins/src_a/config", json={"values": {"endpoint": "https://keep.invalid", "token": "SECRET_1"}}
            ).status_code
            == 200
        )
        assert http.delete("plugins/src_a/secrets/token").status_code == 200
        assert http.put("plugins/capabilities/sources", json={"plugin_ids": ["src_a", "src_empty"]}).status_code == 200

        today = app.state.clock.now().astimezone(BEIJING).date()
        empty_res = app.state.sources.candidates("src_empty", "s1", today, app.state.clock.now() + timedelta(seconds=5))
        assert empty_res.status == "ready"
        assert empty_res.members == ()

        removed = http.delete("plugins/src_a")
        assert removed.status_code == 200
        assert removed.json()["config_deleted"] is False
        assert removed.json()["deactivated_capabilities"] == ["sources"]

        with pytest.raises(Rejected) as missing_exc:
            app.state.sources.candidates("src_a", "s1", today, app.state.clock.now() + timedelta(seconds=5))
        assert missing_exc.value.problem.code == "read_failed"

        assert http.post("plugins/install", json={"source_kind": "zip", "content_base64": src_a_zip}).status_code == 200
        cfg_reinstall = http.get("plugins/src_a/config").json()
        assert cfg_reinstall["values"]["endpoint"] == "https://keep.invalid"
        assert cfg_reinstall["secrets"]["token"] is False

        removed_del = http.delete("plugins/src_a?delete_config=true")
        assert removed_del.status_code == 200
        assert removed_del.json()["config_deleted"] is True

        assert http.post("plugins/install", json={"source_kind": "zip", "content_base64": src_a_zip}).status_code == 200
        cfg_fresh = http.get("plugins/src_a/config").json()
        assert cfg_fresh["values"]["endpoint"] == "https://example.invalid"
        assert cfg_fresh["secrets"]["token"] is False


def test_developer_mode_same_version_source_and_resource_reload_and_worktree_protection(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    data_dir = tmp_path / "data"
    deps, _, _ = _make_deps(tmp_path)
    dev_dir = _write_dir_plugin(
        tmp_path / "dev_repo",
        "dev_mod",
        _source_plugin_files("dev_mod", "1.0.0", marker_text="code-v1", asset_text="asset-v1"),
        with_git=True,
    )

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_store_root=store_root,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert http.post("plugins/developer/load", json={"directory": str(dev_dir)}).status_code == 422

        assert http.put("plugins/developer-mode", json={"enabled": True}).status_code == 200
        loaded = http.post("plugins/developer/load", json={"directory": str(dev_dir)})
        assert loaded.status_code == 200
        assert loaded.json()["source_kind"] == "dev_source"
        assert Path(loaded.json()["source_location"]) == dev_dir.resolve()
        assert not (store_root / "dev_mod").exists()

        assert http.put("plugins/capabilities/sources", json={"plugin_ids": ["dev_mod"]}).status_code == 200
        first_strategy = http.get("strategies").json()[0]["strategies"][0]["name"]
        assert first_strategy == "code-v1:asset-v1"
        first_epoch = next(p for p in http.get("plugins").json()["plugins"] if p["plugin_id"] == "dev_mod")[
            "reload_epoch"
        ]

        for rel, content in _source_plugin_files(
            "dev_mod", "1.0.0", marker_text="code-v2", asset_text="asset-v2"
        ).items():
            target = dev_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")

        reloaded = http.post("plugins/dev_mod/reload")
        assert reloaded.status_code == 200
        assert reloaded.json()["version"] == "1.0.0"
        assert reloaded.json()["reload_epoch"] == first_epoch + 1
        second_strategy = http.get("strategies").json()[0]["strategies"][0]["name"]
        assert second_strategy == "code-v2:asset-v2"

        obs = app.state.sources.candidates(
            "dev_mod",
            "s1",
            app.state.clock.now().astimezone(BEIJING).date(),
            app.state.clock.now() + timedelta(seconds=5),
        )
        assert obs.status == "ready"
        assert obs.members[0].code == "600002"

        uninstalled = http.delete("plugins/dev_mod")
        assert uninstalled.status_code == 200
        assert uninstalled.json()["files_deleted"] is False
        assert (dev_dir / PLUGIN_MANIFEST_NAME).is_file()
        assert (dev_dir / ".git" / "HEAD").is_file()


def test_terminal_in_flight_trade_vetoes_uninstall_and_multi_capability_memory_doubles(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    deps, _, _ = _make_deps(tmp_path)
    clock = FakeClock()

    entered = Event()
    release = Event()

    class _BlockingTerminal(OfflineTerminal):
        def send(self, request: OrderRequest, gate: SendGate) -> SendEvidence:
            gate.dispatch(lambda: None)
            entered.set()
            assert release.wait(5)
            return SendEvidence("echo", ExternalOrderRef(self.account_id, request.order_date, "0001"), "ok")

    class _ComboMarket(MarketCapability):
        def _stamp(self, deadline: datetime) -> Stamp:
            now = clock.now()
            return Stamp(
                input_id="q1",
                received_at=now,
                source_time=now,
                trading_date=now.astimezone(BEIJING).date(),
                source="combo_all",
            )

        def quote(self, security, deadline, *, stop=None):
            stamp = self._stamp(deadline)
            return Quote(
                security=security,
                stamp=stamp,
                last=Decimal("10.00"),
                open=Decimal("10.00"),
                previous_close=Decimal("10.00"),
                change_pct=Decimal(0),
                upper_limit=Decimal("11.00"),
                lower_limit=Decimal("9.00"),
                bids=(),
                asks=(),
                book_stamp=stamp,
                high=Decimal("10.50"),
                volume_shares=Decimal(1000),
                amount=Decimal(10000),
                low=Decimal("9.80"),
                problems=(),
            )

        def quote_many(self, securities, deadline, *, fields, stop=None):
            return {sec: self.quote(sec, deadline) for sec in securities}

        def facts(self, security, deadline, *, financial=False, stop=None):
            return SecurityFacts(
                security=security,
                stamp=self._stamp(deadline),
                ordinary_a_share=True,
                st=False,
                suspended=False,
            )

        def facts_many(self, securities, deadline, *, fields, stop=None):
            return {sec: self.facts(sec, deadline) for sec in securities}

        def history(self, security, spec: InputSpec, as_of: datetime, deadline: datetime, *, stop=None):
            return History(security=security, spec=spec, bars=(), stamp=self._stamp(deadline))

    class _ComboSources(SourcesCapability):
        def strategies(self):
            return (SourceStrategy("s1", "组合策略"),)

        def read(self, strategy_id, trading_date, deadline, *, observed=(), stop=None):
            return SourceObservation(status="complete", members=(), received_at=deadline)

    class _ComboPlugin(Plugin):
        @classmethod
        def config_fields(cls) -> tuple[ConfigField, ...]:
            return (
                ConfigField("account_id", "账户", "text", "账户", default="acc-1"),
                ConfigField("token", "凭据", "secret", "访问凭据", required=False),
            )

        @classmethod
        def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
            return dict(config)

        def start(self) -> None:
            self._term = _BlockingTerminal({"account_id": str(self.config["account_id"])}, self.context.clock)
            self._mkt = _ComboMarket()
            self._src = _ComboSources()

        def capability(self, capability_id: str) -> object | None:
            if capability_id == TERMINAL_CAPABILITY_ID:
                return self._term
            if capability_id == MARKET_CAPABILITY_ID:
                return self._mkt
            if capability_id == SOURCES_CAPABILITY_ID:
                return self._src
            return None

        def close(self) -> None:
            return None

    combo_desc = PluginDescriptor(
        manifest=PluginManifest(
            plugin_id="combo_all",
            name="全能内存插件",
            version="1.0.0",
            framework_version=2,
            requires_python=">=3.14",
            capabilities={
                TERMINAL_CAPABILITY_ID: TERMINAL_API_VERSION,
                MARKET_CAPABILITY_ID: MARKET_API_VERSION,
                SOURCES_CAPABILITY_ID: SOURCES_API_VERSION,
            },
        ),
        plugin_class=_ComboPlugin,
    )

    from concurrent.futures import ThreadPoolExecutor

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=clock,
            plugins=(combo_desc,),
            capabilities=None,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        config_path = "plugins/combo_all/config"
        assert http.put(config_path, json={"values": {"token": "old"}}).status_code == 200
        assert http.put("plugins/capabilities/terminal", json={"plugin_id": "combo_all"}).status_code == 200
        assert http.put("plugins/capabilities/market", json={"plugin_id": "combo_all"}).status_code == 200
        assert http.put("plugins/capabilities/sources", json={"plugin_ids": ["combo_all"]}).status_code == 200
        assert len(http.get("strategies").json()) == 1
        quote = app.state.market.quote(Security("SH", "600001"), clock.now() + timedelta(seconds=5))
        assert quote.last == Decimal("10.00")

        from execution_rules.session import TerminalCall

        session = app.state.execution.terminal.session
        assert session is not None
        with ThreadPoolExecutor(max_workers=1) as pool:
            req = OrderRequest(
                "acc-1",
                clock.now().astimezone(BEIJING).date(),
                TerminalSecurity("SH", "600001"),
                "buy",
                Decimal("10.00"),
                100,
            )
            call = TerminalCall(deadline=clock.now() + timedelta(seconds=10), budget_seconds=10.0, request_id="r1")
            fut = pool.submit(session.send, req, call)
            assert entered.wait(2)
            try:
                assert http.put("plugins/capabilities/terminal", json={"plugin_id": None}).status_code == 409
                assert http.delete("plugins/combo_all/secrets/token").status_code == 409
                assert http.get(config_path).json()["secrets"]["token"] is False
                assert app.state.execution.terminal.session is None
                assert http.put(config_path, json={"values": {"token": "new"}}).status_code == 409
            finally:
                release.set()
            assert fut.result(timeout=5).reference is not None
            assert http.put(config_path, json={"values": {"token": "new"}}).status_code == 200

    store_dir = tmp_path / "term_store"
    term_zip = _zip_b64(
        {
            PLUGIN_MANIFEST_NAME: (
                'plugin_id = "term_file"\n'
                'name = "文件终端"\n'
                'version = "1.0.0"\n'
                "framework_version = 2\n"
                'requires_python = ">=3.14"\n'
                "dependencies = []\n\n"
                "[capabilities]\n"
                "terminal = 2\n"
            ),
            "__init__.py": (
                "from app.plugin_api import ConfigField, ConfigValue, Plugin as BasePlugin\n"
                "from app.plugin_api.terminal import TerminalCapability, AccountEvidence, ActivityEvidence, QueryEvidence, SendEvidence\n"
                "from contracts.common import Problem, Rejected\n"
                "class _T(TerminalCapability):\n"
                "    @property\n"
                "    def account_id(self): return 'a1'\n"
                "    def account(self, deadline, *, stop=None): raise Rejected(Problem('unsupported', 'off'))\n"
                "    def activity(self, s, e, deadline, *, stop=None): raise Rejected(Problem('unsupported', 'off'))\n"
                "    def send(self, req, gate): raise Rejected(Problem('unsupported', 'off'))\n"
                "    def query(self, ref, deadline, *, stop=None): raise Rejected(Problem('unsupported', 'off'))\n"
                "    def cancel(self, req, ref, gate): raise Rejected(Problem('unsupported', 'off'))\n"
                "class Plugin(BasePlugin):\n"
                "    @classmethod\n"
                "    def config_fields(cls): return (ConfigField('account_id', '账户', 'text', '账户', default='a1'),)\n"
                "    @classmethod\n"
                "    def validate_config(cls, config): return dict(config)\n"
                "    def start(self): self._t = _T()\n"
                "    def capability(self, cap_id): return self._t if cap_id == 'terminal' else None\n"
                "    def close(self): return None\n"
            ),
        }
    )
    with (
        open_workbench(
            tmp_path / "term_data",
            port=9001,
            clock=clock,
            plugin_store_root=store_dir,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert http.post("plugins/install", json={"source_kind": "zip", "content_base64": term_zip}).status_code == 200
        assert http.put("plugins/capabilities/terminal", json={"plugin_id": "term_file"}).status_code == 200
        uninstalled = http.delete("plugins/term_file")
        assert uninstalled.status_code == 200
        assert uninstalled.json()["deactivated_capabilities"] == ["terminal"]
        assert (store_dir / PLUGIN_REGISTRY_NAME).is_file()


def test_launcher_restart_exit_code_75_loops_and_preserves_args_on_windows_and_linux_script(tmp_path: Path) -> None:
    if sys.platform == "win32":
        source = tmp_path / "checkout"
        source.mkdir()
        launcher = source / "start-tradedag.cmd"
        shutil.copy2(ROOT / "start-tradedag.cmd", launcher)
        counter = tmp_path / "runs.txt"
        stub = (
            "import sys\n"
            "from pathlib import Path\n"
            f"log = Path({str(counter)!r})\n"
            "count = len(log.read_text(encoding='utf-8').splitlines()) if log.exists() else 0\n"
            "with log.open('a', encoding='utf-8') as f:\n"
            "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "raise SystemExit(75 if count == 0 else 0)\n"
        )
        (source / "main.py").write_text(stub, encoding="utf-8")
        from venv import EnvBuilder

        EnvBuilder(with_pip=False).create(source / ".venv")
        data_dir = tmp_path / "my_data"
        env = {
            **os.environ,
            "PYTHONUTF8": "1",
            "HOME": str(tmp_path / "prof"),
            "USERPROFILE": str(tmp_path / "prof"),
            "LOCALAPPDATA": str(tmp_path / "prof" / "local"),
        }
        completed = subprocess.run(
            ["cmd.exe", "/d", "/c", "call", str(launcher), "--data-dir", str(data_dir), "--port", "9123"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
        assert "按任意键退出" not in completed.stdout
        lines = counter.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        assert lines[0] == lines[1] == f"--data-dir {data_dir} --port 9123"

    sh_text = (ROOT / "start-tradedag.sh").read_text(encoding="utf-8")
    assert "\r\n" not in sh_text
    assert "TRADEDAG_LAUNCHER=1" in sh_text
    assert "75" in sh_text
    assert '"$@"' in sh_text
    if sys.platform != "win32":
        source = tmp_path / "sh_checkout"
        source.mkdir()
        launcher = source / "start-tradedag.sh"
        shutil.copy2(ROOT / "start-tradedag.sh", launcher)
        counter = tmp_path / "sh_runs.txt"
        stub = (
            "import sys\n"
            "from pathlib import Path\n"
            f"log = Path({str(counter)!r})\n"
            "count = len(log.read_text(encoding='utf-8').splitlines()) if log.exists() else 0\n"
            "with log.open('a', encoding='utf-8') as f:\n"
            "    f.write(' '.join(sys.argv[1:]) + '\\n')\n"
            "raise SystemExit(75 if count == 0 else 0)\n"
        )
        (source / "main.py").write_text(stub, encoding="utf-8")
        from venv import EnvBuilder

        EnvBuilder(with_pip=False).create(source / ".venv")
        data_dir = tmp_path / "sh_data"
        env = {
            **os.environ,
            "HOME": str(tmp_path / "sh_prof"),
        }
        completed = subprocess.run(
            ["sh", str(launcher), "--data-dir", str(data_dir), "--port", "9124"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=15,
            check=False,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr
        lines = counter.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        assert lines[0] == lines[1] == f"--data-dir {data_dir} --port 9124"


def test_main_releases_port_and_lock_and_returns_75_when_launcher_requests_restart(tmp_path: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    data_dir = tmp_path / "restart_data"
    home = tmp_path / "home"
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "TRADEDAG_LAUNCHER": "1",
        "HOME": str(home),
        "USERPROFILE": str(home),
        "LOCALAPPDATA": str(home / "AppData/Local"),
    }
    harness = """
import sys
import time
from threading import Event, Thread
import uvicorn
import app.host
import main
from pathlib import Path
main.__file__ = str(Path.home() / "main.py")

orig_open = app.host.open_workbench
orig_run = uvicorn.Server.run
ready = Event()
restart_cb = []

def run_and_wait(server, *args, **kwargs):
    def trigger():
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        if restart_cb:
            restart_cb[0]()
        else:
            server.should_exit = True
    Thread(target=trigger, daemon=True).start()
    return orig_run(server, *args, **kwargs)

def wrapped_open(*args, **kwargs):
    cb = kwargs.get("on_restart_requested")
    if cb is not None:
        restart_cb.append(cb)
    return orig_open(*args, plugins=(), synchronous="OFF", auto_check_updates=False, **{k: v for k, v in kwargs.items() if k not in ("plugins", "synchronous", "auto_check_updates")})

uvicorn.Server.run = run_and_wait
app.host.open_workbench = wrapped_open
raise SystemExit(main.main())
"""
    proc = subprocess.run(
        [sys.executable, "-c", harness, "--data-dir", str(data_dir), "--port", str(port)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 75, proc.stderr
    with socket.socket() as check_sock:
        check_sock.bind(("127.0.0.1", port))
    deadline = monotonic() + 2
    from app.data_directory import DataDirectory

    while True:
        try:
            with DataDirectory(data_dir):
                break
        except Exception:
            if monotonic() >= deadline:
                raise
            sleep(0.05)


def test_restart_staged_first_install_failure_cleans_up_and_restores_previous_packages(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    data_dir = tmp_path / "data"
    deps, inspector, _ = _make_deps(
        tmp_path,
        host_deps=(),
        installed={"live-lib": "1.0.0", "cold-lib": "1.0.0"},
        top_modules={"live-lib": frozenset({"live_lib"})},
        loaded=frozenset({"live_lib"}),
    )
    broken_install_zip = _zip_b64(
        _source_plugin_files(
            "new_bad", "1.0.0", deps=("live-lib>=2.0,<3", "cold-lib>=2.0", "new-lib>=1.0"), fail_start=True
        )
    )

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_store_root=store_root,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        deferred = http.post("plugins/install", json={"source_kind": "zip", "content_base64": broken_install_zip})
        assert deferred.status_code == 200
        assert deferred.json()["status"] == "restart_required"

    store = PluginStore(store_root, clock=SystemClock())
    store.apply_pending_upgrades(deps)
    assert inspector.installed == {"live-lib": "2.0", "cold-lib": "2.0", "new-lib": "1.0"}
    assert store.list_entries()["new_bad"].verify_after_restart is True

    broken_init = store_root / "new_bad" / "__init__.py"
    broken_init.write_text("raise RuntimeError('boot_crash')\n", encoding="utf-8")

    with (
        open_workbench(
            data_dir,
            port=9001,
            clock=FakeClock(),
            plugin_store_root=store_root,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        overview = http.get("plugins").json()
        assert all(p["plugin_id"] != "new_bad" for p in overview["plugins"])
        assert not (store_root / "new_bad").exists()
        assert "new_bad" not in store.list_entries()
        assert inspector.installed == {"live-lib": "1.0.0", "cold-lib": "1.0.0"}
        assert any("已自动清理" in n["message"] for n in overview["upgrade_notices"])


def test_boot_swap_oserror_restores_deps_records_notice_and_keeps_remaining_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.plugin_store as plugin_store_mod

    store_root = tmp_path / "store"
    deps, inspector, _ = _make_deps(
        tmp_path,
        host_deps=(),
        installed={"live-lib": "1.0.0"},
        top_modules={"live-lib": frozenset({"live_lib"})},
        loaded=frozenset({"live_lib"}),
    )
    store = PluginStore(store_root, clock=SystemClock())
    src1 = _write_dir_plugin(tmp_path / "s1", "pkg_one", _source_plugin_files("pkg_one", "1.0.0"))
    src2 = _write_dir_plugin(tmp_path / "s2", "pkg_two", _source_plugin_files("pkg_two", "1.0.0"))
    m1 = plugin_store_mod.load_plugin_manifest(src1)
    m2 = plugin_store_mod.load_plugin_manifest(src2)
    store.stage_pending_upgrade(
        src1,
        m1,
        operation="install",
        source_kind="local",
        source_location=None,
        source_ref=None,
        installed_commit=None,
        packages=("live-lib>=2.0,<3",),
        previous_packages={"live-lib": "1.0.0"},
    )
    store.stage_pending_upgrade(
        src2,
        m2,
        operation="install",
        source_kind="local",
        source_location=None,
        source_ref=None,
        installed_commit=None,
        packages=("live-lib>=2.0,<3",),
        previous_packages={"live-lib": "1.0.0"},
    )

    real_move = plugin_store_mod._move_dir

    def boom_move(src: Path, dst: Path) -> None:
        if dst.name == "pkg_one":
            raise OSError("simulated disk error")
        real_move(src, dst)

    monkeypatch.setattr(plugin_store_mod, "_move_dir", boom_move)
    applied = store.apply_pending_upgrades(deps)
    assert applied == ()
    assert inspector.installed["live-lib"] == "1.0.0"
    assert [p.plugin_id for p in store.pending_upgrades()] == ["pkg_two"]
    assert any("失败" in n.message for n in store.upgrade_notices())


def test_save_config_and_upgrade_veto_before_mutating_deps_files_or_starting_candidate(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    deps, inspector, installer = _make_deps(tmp_path, host_deps=())
    start_marker = tmp_path / "started.txt"
    files_v1 = _source_plugin_files("guard_src", "1.0.0", marker_text="v1")
    files_v2 = _source_plugin_files("guard_src", "2.0.0", deps=("fresh-guard>=1.0",), marker_text="v2")
    files_v2["__init__.py"] = files_v2["__init__.py"].replace(
        "        self._src = _Src()",
        f"        from pathlib import Path\n        Path({str(start_marker)!r}).write_text('started', encoding='utf-8')\n        self._src = _Src()",
    )
    src_v1 = _write_dir_plugin(tmp_path / "v1", "guard_src", files_v1)
    src_v2 = _write_dir_plugin(tmp_path / "v2", "guard_src", files_v2)

    from app.plugins import PluginManager
    from tests.test_plugin_store import _MemorySettings

    settings = _MemorySettings()
    manager = PluginManager(settings, SystemClock(), install_root=store_root, dependency_manager=deps)
    try:
        manager.install_from_source("local", directory=str(src_v1))
        manager.set_capability_selection("sources", ["guard_src"])

        def veto(_plan: object) -> None:
            raise Rejected(Problem("blocked", "终端忙"))

        aborts: list[str] = []
        manager.set_switch_hooks(before_switch=veto, on_switch_abort=lambda _plan: aborts.append("abort"))

        with pytest.raises(Rejected) as cfg_exc:
            manager.save_plugin_config("guard_src", {"endpoint": "https://changed.invalid"})
        assert cfg_exc.value.problem.code == "blocked"
        assert not start_marker.exists()

        with pytest.raises(Rejected) as up_exc:
            manager.upgrade_plugin("guard_src", "local", directory=str(src_v2))
        assert up_exc.value.problem.code == "blocked"
        assert installer.installed_calls == []
        assert "fresh-guard" not in inspector.installed
        guard_rec = manager.record("guard_src")
        assert guard_rec is not None and guard_rec.version == "1.0.0"
        assert not start_marker.exists()
    finally:
        manager.close()


def test_install_and_upgrade_roll_back_applied_deps_when_commit_or_restart_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store_root = tmp_path / "store"
    deps, inspector, _ = _make_deps(tmp_path, host_deps=(), installed={"shared-lib": "1.0.0"})
    src_inst = _write_dir_plugin(
        tmp_path / "inst",
        "rb_inst",
        _source_plugin_files("rb_inst", "1.0.0", deps=("new-inst-dep>=1.2",)),
    )
    src_v1 = _write_dir_plugin(
        tmp_path / "v1",
        "rb_up",
        _source_plugin_files("rb_up", "1.0.0", deps=("shared-lib>=1.0",)),
    )
    src_v2_bad = _write_dir_plugin(
        tmp_path / "v2",
        "rb_up",
        _source_plugin_files("rb_up", "2.0.0", deps=("shared-lib>=2.0", "new-up-dep>=1.5"), fail_start=True),
    )

    from app.plugins import PluginManager
    from tests.test_plugin_store import _MemorySettings

    settings = _MemorySettings()
    manager = PluginManager(settings, SystemClock(), install_root=store_root, dependency_manager=deps)
    try:
        assert manager.store is not None
        real_commit = manager.store.commit_install

        def boom_commit(*args: object, **kwargs: object) -> object:
            raise Rejected(Problem("read_failed", "disk full"))

        monkeypatch.setattr(manager.store, "commit_install", boom_commit)
        with pytest.raises(Rejected):
            manager.install_from_source("local", directory=str(src_inst))
        assert "new-inst-dep" not in inspector.installed

        monkeypatch.setattr(manager.store, "commit_install", real_commit)
        manager.install_from_source("local", directory=str(src_v1))
        manager.set_capability_selection("sources", ["rb_up"])

        with pytest.raises(Rejected):
            manager.upgrade_plugin("rb_up", "local", directory=str(src_v2_bad))
        assert "new-up-dep" not in inspector.installed
        assert inspector.installed["shared-lib"] == "1.0.0"
        rb_rec = manager.record("rb_up")
        assert rb_rec is not None and rb_rec.version == "1.0.0"
    finally:
        manager.close()


def test_same_version_upgrade_increments_reload_epoch_and_changes_digest(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    deps, _, _ = _make_deps(tmp_path, host_deps=())
    src_a = _write_dir_plugin(tmp_path / "a", "same_ver", _source_plugin_files("same_ver", "1.0.0", marker_text="m1"))
    src_b = _write_dir_plugin(tmp_path / "b", "same_ver", _source_plugin_files("same_ver", "1.0.0", marker_text="m2"))

    from app.plugins import PluginManager
    from tests.test_plugin_store import _MemorySettings

    settings = _MemorySettings()
    manager = PluginManager(settings, SystemClock(), install_root=store_root, dependency_manager=deps)
    try:
        manager.install_from_source("local", directory=str(src_a))
        manager.set_capability_selection("sources", ["same_ver"])
        epoch_before = manager.reload_epoch("same_ver")
        digest_before = manager.config_digest("same_ver")

        manager.upgrade_plugin("same_ver", "local", directory=str(src_b))
        assert manager.reload_epoch("same_ver") == epoch_before + 1
        after = manager.config_digest("same_ver")
        assert after != digest_before
        required = _zip_b64(_source_plugin_files("same_ver", "2.0.0", required_secret=True))
        with pytest.raises(Rejected):
            manager.upgrade_plugin("same_ver", "zip", content_base64=required)
        assert manager.config_digest("same_ver") == after
    finally:
        manager.close()
    manager = PluginManager(settings, SystemClock(), install_root=store_root, dependency_manager=deps)
    try:
        assert manager.config_digest("same_ver") == after
        assert manager.reload_epoch("same_ver") == epoch_before + 1
    finally:
        manager.close()


def test_developer_mode_and_local_preview_allow_mismatched_folder_name(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    deps, _, _ = _make_deps(tmp_path, host_deps=())
    checkout = _write_dir_plugin(
        tmp_path / "dev",
        "tradedag-custom_src",
        _source_plugin_files("custom_src", "1.0.0", asset_text="asset-v1"),
    )
    wrong_installed = _write_dir_plugin(
        store_root,
        "wrong_folder_name",
        _source_plugin_files("other_installed", "1.0.0"),
    )
    assert wrong_installed.is_dir()

    from app.plugins import PluginManager
    from tests.test_plugin_store import _MemorySettings

    settings = _MemorySettings()
    manager = PluginManager(settings, SystemClock(), install_root=store_root, dependency_manager=deps)
    try:
        wrong_rec = manager.record("wrong_folder_name")
        assert wrong_rec is not None and wrong_rec.state == "load_failed"

        preview = manager.preview_install_source("local", directory=str(checkout))
        assert preview.plugin_id == "custom_src"
        assert preview.can_install is True

        manager.set_developer_mode(True)
        loaded = manager.load_developer_source(checkout)
        assert loaded.plugin_id == "custom_src"
        assert loaded.state == "unselected"

        (checkout / "assets" / "msg.txt").write_text("asset-v2", encoding="utf-8")
        reloaded = manager.reload_plugin_sources("custom_src")
        assert reloaded.plugin_id == "custom_src"
    finally:
        manager.close()


def test_discover_directory_skips_import_when_zero_compatible_capabilities(tmp_path: Path) -> None:
    store_root = tmp_path / "store"
    canary = tmp_path / "imported_canary.txt"
    files = _source_plugin_files("future_cap", "1.0.0", capabilities={"unknown_cap": 9})
    files["__init__.py"] = (
        f"from pathlib import Path\nPath({str(canary)!r}).write_text('ran', encoding='utf-8')\n" + files["__init__.py"]
    )
    _write_dir_plugin(store_root, "future_cap", files)

    from app.plugins import PluginManager
    from tests.test_plugin_store import _MemorySettings

    settings = _MemorySettings()
    manager = PluginManager(settings, SystemClock(), install_root=store_root)
    try:
        record = manager.record("future_cap")
        assert record is not None
        assert record.state == "incompatible"
        assert not canary.exists()
    finally:
        manager.close()


def test_uninstall_git_checkout_survives_reopen(tmp_path: Path) -> None:
    from app.plugins import PluginManager
    from tests.test_plugin_store import _MemorySettings

    checkout = _write_dir_plugin(tmp_path, "checkout", _source_plugin_files("checkout", "1.0.0"), with_git=True)
    settings = _MemorySettings()
    manager = PluginManager(settings, SystemClock(), install_root=tmp_path)
    try:
        manager.uninstall_plugin("checkout", delete_config=False)
    finally:
        manager.close()
    manager = PluginManager(settings, SystemClock(), install_root=tmp_path)
    try:
        assert manager.record("checkout") is None
        assert (checkout / ".git").exists()
    finally:
        manager.close()


def test_main_hands_off_after_replacing_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    import main

    monkeypatch.setenv("TRADEDAG_LAUNCHER", "1")
    monkeypatch.setattr(main, "apply_pending_plugin_upgrades", lambda _: ("demo",))
    assert main.main([]) == main.RESTART_EXIT_CODE
