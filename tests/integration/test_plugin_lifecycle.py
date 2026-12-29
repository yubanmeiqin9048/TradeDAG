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
from pathlib import Path
from time import monotonic, sleep
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import FRAMEWORK_VERSION, PLUGIN_MANIFEST_NAME
from tradedag_sdk.sources import SOURCES_API_VERSION

import tradedag.cli as cli_mod
from tests.support.scenes import Clock as FakeClock
from tradedag.platform import DataDirectory
from tradedag.plugin_host import DependencyManager, GitRunner, IsolatedPackageBackend
from tradedag.runtime import open_workbench

BASE = "http://127.0.0.1:9001"
ROOT = Path(__file__).resolve().parents[2]


def _client(app: Any) -> TestClient:
    return TestClient(
        app,
        base_url=BASE + "/api/workbench/",
        client=("127.0.0.1", 3214),
        headers={"Origin": BASE},
    )


def _source_plugin_code(*, tag_value: str, fail_on_start: bool = False, resource_file: str = "data.txt") -> str:
    start_body = (
        '        raise RuntimeError("boom on start")' if fail_on_start else "        self._cap = _Sources(self.config)"
    )
    return f"""from pathlib import Path
from tradedag_sdk import ConfigField, ConfigValue, Plugin as BasePlugin, Security
from tradedag_sdk.sources import ObservedMember, SourceObservation, SourceStrategy, SourcesCapability

TAG = {tag_value!r}
RES_FILE = Path(__file__).resolve().parent / {resource_file!r}


class _Sources(SourcesCapability):
    def __init__(self, config: dict[str, ConfigValue]) -> None:
        self._config = config

    def strategies(self) -> tuple[SourceStrategy, ...]:
        suffix = RES_FILE.read_text(encoding="utf-8").strip() if RES_FILE.is_file() else ""
        return (SourceStrategy("s1", f"{{TAG}}{{suffix}}"),)

    def read(self, strategy_id, trading_date, as_of, deadline, *, observed=(), mode="live", stop=None):
        del mode, stop
        return SourceObservation(
            status="complete",
            members=(Security("SZ", "000001"),),
            received_at=as_of,
            available_at=as_of,
        )


class Plugin(BasePlugin):
    @classmethod
    def config_fields(cls) -> tuple[ConfigField, ...]:
        return (
            ConfigField("endpoint", "地址", "text", "服务地址", default="https://example.invalid"),
            ConfigField("token", "令牌", "secret", "访问令牌", required=False),
        )

    @classmethod
    def validate_config(cls, config: dict[str, ConfigValue]) -> dict[str, ConfigValue]:
        return dict(config)

    def start(self) -> None:
{start_body}

    def capability(self, capability_id: str) -> object | None:
        return self._cap if capability_id == "sources" else None

    def close(self) -> None:
        self._cap = None
"""


def _write_source_pkg(
    root: Path,
    *,
    plugin_id: str,
    version: str,
    tag_value: str,
    dependencies: tuple[str, ...] = (),
    repository_url: str | None = None,
    fail_on_start: bool = False,
    resource_text: str = "",
) -> Path:
    pkg_name = f"tradedag-{plugin_id}"
    mod_name = pkg_name.replace("-", "_")
    src = root / f"{pkg_name}-{version}"
    pkg = src / mod_name
    pkg.mkdir(parents=True, exist_ok=True)
    dep_items = ", ".join(f'"{d}"' for d in dependencies)
    url_block = f'\n[project.urls]\nRepository = "{repository_url}"\n' if repository_url else ""
    (src / PLUGIN_MANIFEST_NAME).write_text(
        "[project]\n"
        f'name = "{pkg_name}"\n'
        f'version = "{version}"\n'
        'requires-python = ">=3.14"\n'
        f"dependencies = [{dep_items}]\n"
        f"{url_block}\n"
        '[project.entry-points."tradedag.plugins"]\n'
        f'{plugin_id} = "{mod_name}:Plugin"\n\n'
        "[tool.tradedag]\n"
        f'plugin_id = "{plugin_id}"\n'
        f'name = "插件 {plugin_id}"\n'
        f"framework_version = {FRAMEWORK_VERSION}\n\n"
        "[tool.tradedag.capabilities]\n"
        f"sources = {SOURCES_API_VERSION}\n",
        encoding="utf-8",
    )
    (pkg / "__init__.py").write_text(
        _source_plugin_code(tag_value=tag_value, fail_on_start=fail_on_start),
        encoding="utf-8",
    )
    if resource_text:
        (pkg / "data.txt").write_text(resource_text, encoding="utf-8")
    return src


def _zip_dir_b64(directory: Path) -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(directory.rglob("*")):
            if file_path.is_file():
                zf.write(file_path, arcname=file_path.relative_to(directory).as_posix())
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _make_deps(
    tmp_path: Path,
    *,
    host_deps: Sequence[str] = (),
    installed: Mapping[str, str] | None = None,
    top_modules: Mapping[str, frozenset[str]] | None = None,
    loaded: frozenset[str] = frozenset(),
) -> tuple[DependencyManager, dict[str, str], list[tuple[str, tuple[str, ...]]]]:
    current = dict(installed or {})
    ops: list[tuple[str, tuple[str, ...]]] = []

    class _Inspector:
        def installed_distributions(self) -> Mapping[str, str]:
            return dict(current)

        def distribution_top_modules(self, dist_name: str) -> frozenset[str]:
            return (top_modules or {}).get(dist_name, frozenset())

        def loaded_modules(self) -> frozenset[str]:
            return loaded

        def environment(self) -> Mapping[str, str]:
            return {"sys_platform": "win32", "python_version": "3.14", "os_name": "nt"}

    class _Installer:
        def install(self, specs: Sequence[str], *, upgrade: bool = False) -> None:
            ops.append(("upgrade" if upgrade else "install", tuple(specs)))
            for spec in specs:
                name = spec.split(">=")[0].split("==")[0].split("<")[0].strip().lower()
                current[name] = "2.0.0" if upgrade else "1.0.0"

        def uninstall(self, packages: Sequence[str]) -> None:
            ops.append(("uninstall", tuple(packages)))
            for pkg in packages:
                current.pop(pkg.lower(), None)

    py = tmp_path / f"host_{len(host_deps)}.toml"
    dep_items = ", ".join(f'"{d}"' for d in host_deps)
    py.write_text(f"[project]\ndependencies = [{dep_items}]\n", encoding="utf-8")
    return DependencyManager(inspector=_Inspector(), installer=_Installer(), host_pyproject=py), current, ops


class _FakeGitRunner(GitRunner):
    def __init__(self, repos: dict[tuple[str, str], tuple[Path, str]], tags: dict[str, tuple[tuple[str, str], ...]]):
        self._repos = repos
        self._tags = tags

    def clone(self, repo_url: str, ref: str, destination: Path) -> str:
        src, commit = self._repos[(repo_url, ref)]
        shutil.copytree(src, destination)
        return commit

    def ls_remote_tags(self, repo_url: str) -> tuple[tuple[str, str], ...]:
        return self._tags.get(repo_url, ())


def test_unified_zip_and_git_install_repository_binding_and_manual_upgrade(tmp_path: Path) -> None:
    state_root = tmp_path / "state"
    backend = IsolatedPackageBackend(tmp_path / "site")
    deps, _, _ = _make_deps(tmp_path)

    zip_src = _write_source_pkg(
        tmp_path / "zip_src",
        plugin_id="zip_plug",
        version="1.0.0",
        tag_value="ZIP1",
        repository_url="https://github.com/org/tradedag-zip-plug.git",
    )
    git_v1 = _write_source_pkg(tmp_path / "git_v1", plugin_id="git_plug", version="1.0.0", tag_value="GIT1")
    git_v2 = _write_source_pkg(tmp_path / "git_v2", plugin_id="git_plug", version="1.2.0", tag_value="GIT2")

    git_runner = _FakeGitRunner(
        repos={
            ("https://github.com/org/tradedag-git.git", "v1.0.0"): (git_v1, "aaa111"),
            ("https://github.com/org/tradedag-git.git", "v1.2.0"): (git_v2, "bbb222"),
        },
        tags={
            "https://github.com/org/tradedag-git.git": (("v1.0.0", "aaa111"), ("v1.2.0", "bbb222")),
            "https://github.com/org/tradedag-zip-plug.git": (("v1.0.0", "ccc111"), ("v1.5.0", "ddd555")),
        },
    )

    with (
        open_workbench(
            tmp_path / "data",
            port=9001,
            clock=FakeClock(),
            plugin_state_root=state_root,
            package_backend=backend,
            dependency_manager=deps,
            git_runner=git_runner,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        z_res = http.post(
            "plugins/install",
            json={"source_kind": "zip", "filename": "zip_plug.zip", "content_base64": _zip_dir_b64(zip_src)},
        )
        assert z_res.status_code == 200
        assert z_res.json()["plugin"]["repository_url"] == "https://github.com/org/tradedag-zip-plug.git"

        g_res = http.post(
            "plugins/install",
            json={"source_kind": "git", "repo_url": "https://github.com/org/tradedag-git.git", "ref": "v1.0.0"},
        )
        assert g_res.status_code == 200
        assert g_res.json()["plugin"]["installed_commit"] == "aaa111"

        checked = http.post("plugins/updates/check")
        assert checked.status_code == 200
        by_id = {p["plugin_id"]: p for p in checked.json()["plugins"]}
        assert by_id["git_plug"]["latest_tag"] == "v1.2.0"
        assert by_id["zip_plug"]["latest_tag"] == "v1.5.0"

        assert http.put("plugins/capabilities/sources", json={"plugin_ids": ["git_plug"]}).status_code == 200
        upgraded = http.post(
            "plugins/git_plug/upgrade",
            json={"source_kind": "git", "repo_url": "https://github.com/org/tradedag-git.git", "ref": "v1.2.0"},
        )
        assert upgraded.status_code == 200
        assert upgraded.json()["plugin"]["version"] == "1.2.0"
        assert upgraded.json()["plugin"]["can_rollback"] is True


def test_upgrade_failure_auto_rolls_back_and_manual_rollback_protects_cleared_secret(tmp_path: Path) -> None:
    state_root = tmp_path / "state"
    backend = IsolatedPackageBackend(tmp_path / "site")
    deps, _, _ = _make_deps(tmp_path)

    src_v1 = _write_source_pkg(tmp_path / "v1", plugin_id="rb_plug", version="1.0.0", tag_value="V1")
    src_bad = _write_source_pkg(
        tmp_path / "bad", plugin_id="rb_plug", version="1.1.0", tag_value="BAD", fail_on_start=True
    )
    src_v2 = _write_source_pkg(tmp_path / "v2", plugin_id="rb_plug", version="2.0.0", tag_value="V2")

    with (
        open_workbench(
            tmp_path / "data",
            port=9001,
            clock=FakeClock(),
            plugin_state_root=state_root,
            package_backend=backend,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert (
            http.post(
                "plugins/install",
                json={"source_kind": "zip", "filename": "rb_v1.zip", "content_base64": _zip_dir_b64(src_v1)},
            ).status_code
            == 200
        )
        assert (
            http.put(
                "plugins/rb_plug/config", json={"values": {"endpoint": "https://ok.invalid", "token": "TOP"}}
            ).status_code
            == 200
        )
        assert http.put("plugins/capabilities/sources", json={"plugin_ids": ["rb_plug"]}).status_code == 200

        bad_up = http.post(
            "plugins/rb_plug/upgrade",
            json={"source_kind": "zip", "filename": "rb_bad.zip", "content_base64": _zip_dir_b64(src_bad)},
        )
        assert bad_up.status_code >= 400
        after_fail = next(p for p in http.get("plugins").json()["plugins"] if p["plugin_id"] == "rb_plug")
        assert after_fail["version"] == "1.0.0"
        assert after_fail["state"] == "available"

        assert (
            http.post(
                "plugins/rb_plug/upgrade",
                json={"source_kind": "zip", "filename": "rb_v2.zip", "content_base64": _zip_dir_b64(src_v2)},
            ).status_code
            == 200
        )
        assert http.delete("plugins/rb_plug/secrets/token").status_code == 200
        assert http.get("plugins/rb_plug/config").json()["secrets"]["token"] is False

        rolled = http.post("plugins/rb_plug/rollback")
        assert rolled.status_code == 200
        assert rolled.json()["plugin"]["version"] == "1.0.0"
        assert http.get("plugins/rb_plug/config").json()["secrets"]["token"] is False


def test_dependency_conflict_missing_install_and_loaded_restart_queue(tmp_path: Path) -> None:
    state_root = tmp_path / "state"
    backend = IsolatedPackageBackend(tmp_path / "site")
    deps, current, _ = _make_deps(
        tmp_path,
        host_deps=("core-lib>=1.0,<2",),
        installed={"core-lib": "1.5.0", "live-lib": "1.0.0"},
        top_modules={"live-lib": frozenset({"live_lib"})},
        loaded=frozenset({"live_lib"}),
    )

    conflict_src = _write_source_pkg(
        tmp_path / "conflict", plugin_id="bad_dep", version="1.0.0", tag_value="X", dependencies=("core-lib>=3.0",)
    )
    missing_src = _write_source_pkg(
        tmp_path / "missing", plugin_id="ok_dep", version="1.0.0", tag_value="OK", dependencies=("fresh-lib>=1.0",)
    )
    restart_src = _write_source_pkg(
        tmp_path / "restart", plugin_id="live_dep", version="1.0.0", tag_value="LIVE", dependencies=("live-lib>=2.0",)
    )
    restart_triggered: list[bool] = []

    with (
        open_workbench(
            tmp_path / "data",
            port=9001,
            clock=FakeClock(),
            plugin_state_root=state_root,
            package_backend=backend,
            dependency_manager=deps,
            on_restart_requested=lambda: restart_triggered.append(True),
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        c_res = http.post(
            "plugins/install",
            json={"source_kind": "zip", "filename": "conflict.zip", "content_base64": _zip_dir_b64(conflict_src)},
        )
        assert c_res.status_code == 409

        ok_res = http.post(
            "plugins/install",
            json={"source_kind": "zip", "filename": "missing.zip", "content_base64": _zip_dir_b64(missing_src)},
        )
        assert ok_res.status_code == 200
        assert "fresh-lib" in current

        rt_res = http.post(
            "plugins/install",
            json={"source_kind": "zip", "filename": "restart.zip", "content_base64": _zip_dir_b64(restart_src)},
        )
        assert rt_res.status_code == 200
        assert rt_res.json()["status"] == "restart_required"
        assert len(http.get("plugins").json()["pending_upgrades"]) == 1

        req_restart = http.post("plugins/restart")
        assert req_restart.status_code == 200
        assert restart_triggered == [True]


def test_developer_editable_link_same_version_reload_and_clean_uninstall(tmp_path: Path) -> None:
    state_root = tmp_path / "state"
    backend = IsolatedPackageBackend(tmp_path / "site")
    deps, _, _ = _make_deps(tmp_path)

    dev_dir = _write_source_pkg(
        tmp_path / "dev_repo",
        plugin_id="dev_plug",
        version="1.0.0",
        tag_value="BEFORE",
        resource_text="-A",
    )

    with (
        open_workbench(
            tmp_path / "data",
            port=9001,
            clock=FakeClock(),
            plugin_state_root=state_root,
            package_backend=backend,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert http.post("plugins/developer/preview", json={"directory": str(dev_dir)}).status_code == 422
        assert http.post("plugins/developer/load", json={"directory": str(dev_dir)}).status_code == 422

        assert http.put("plugins/developer-mode", json={"enabled": True}).status_code == 200
        dev_preview = http.post("plugins/developer/preview", json={"directory": str(dev_dir)})
        assert dev_preview.status_code == 200
        assert dev_preview.json()["source_kind"] == "editable"
        assert dev_preview.json()["can_install"] is True

        loaded = http.post("plugins/developer/load", json={"directory": str(dev_dir)})
        assert loaded.status_code == 200
        assert loaded.json()["editable"] is True
        assert loaded.json()["source_kind"] == "editable"

        repreview = http.post("plugins/developer/preview", json={"directory": str(dev_dir)})
        assert repreview.status_code == 200
        assert repreview.json()["already_installed"] is True
        assert repreview.json()["can_install"] is True

        assert http.put("plugins/capabilities/sources", json={"plugin_ids": ["dev_plug"]}).status_code == 200

        pkg_dir = dev_dir / "tradedag_dev_plug"
        (pkg_dir / "__init__.py").write_text(_source_plugin_code(tag_value="AFTER"), encoding="utf-8")
        (pkg_dir / "data.txt").write_text("-B", encoding="utf-8")

        reloaded = http.post("plugins/dev_plug/reload")
        assert reloaded.status_code == 200
        assert reloaded.json()["reload_epoch"] >= 1

        uninstalled = http.delete("plugins/dev_plug?delete_config=false")
        assert uninstalled.status_code == 200
        assert uninstalled.json()["files_deleted"] is False
        assert (dev_dir / PLUGIN_MANIFEST_NAME).is_file()

    with (
        open_workbench(
            tmp_path / "data",
            port=9001,
            clock=FakeClock(),
            plugin_state_root=state_root,
            package_backend=backend,
            dependency_manager=deps,
            synchronous="OFF",
        ) as app,
        _client(app) as http,
    ):
        assert http.get("plugins").json()["plugins"] == []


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
        from venv import EnvBuilder

        EnvBuilder(with_pip=False).create(source / ".venv")
        stub_pkg = source / ".venv" / "Lib" / "site-packages" / "tradedag"
        stub_pkg.mkdir(parents=True, exist_ok=True)
        (stub_pkg / "__init__.py").write_text("", encoding="utf-8")
        (stub_pkg / "__main__.py").write_text(stub, encoding="utf-8")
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
from threading import Thread
import uvicorn
import tradedag.cli
import tradedag.runtime.workbench

orig_open = tradedag.runtime.workbench.open_workbench
orig_run = uvicorn.Server.run
restart_cb = []

def run_and_wait(server, *args, **kwargs):
    def trigger():
        deadline = time.monotonic() + 25
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        if not server.started:
            print("server failed to start within 25s", file=sys.stderr)
            server.should_exit = True
        elif restart_cb:
            restart_cb[0]()
        else:
            print("on_restart_requested callback was not registered", file=sys.stderr)
            server.should_exit = True
    Thread(target=trigger, daemon=True).start()
    return orig_run(server, *args, **kwargs)

def wrapped_open(*args, **kwargs):
    cb = kwargs.get("on_restart_requested")
    if cb is not None:
        restart_cb.append(cb)
    return orig_open(
        *args,
        plugins=(),
        synchronous="OFF",
        auto_check_updates=False,
        **{k: v for k, v in kwargs.items() if k not in ("plugins", "synchronous", "auto_check_updates")},
    )

uvicorn.Server.run = run_and_wait
tradedag.runtime.workbench.open_workbench = wrapped_open
raise SystemExit(tradedag.cli.main())
"""
    proc = subprocess.run(
        [sys.executable, "-c", harness, "--data-dir", str(data_dir), "--port", str(port)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=45,
        check=False,
    )
    assert proc.returncode == 75, proc.stderr
    with socket.socket() as check_sock:
        check_sock.bind(("127.0.0.1", port))
    deadline = monotonic() + 2
    while True:
        try:
            with DataDirectory(data_dir):
                break
        except Exception:
            if monotonic() >= deadline:
                raise
            sleep(0.05)


def test_main_hands_off_after_replacing_dependencies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_mod, "apply_pending_plugin_upgrades", lambda *_args, **_kwargs: ("alpha",))
    monkeypatch.setenv("TRADEDAG_LAUNCHER", "1")
    assert cli_mod.main(["--port", "9101"]) == cli_mod.RESTART_EXIT_CODE
