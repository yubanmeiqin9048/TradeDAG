from __future__ import annotations

import io
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest

from app.plugin_api import PLUGIN_MANIFEST_NAME
from app.plugin_sources import (
    GitRunner,
    SubprocessGitRunner,
    compare_semver,
    find_latest_git_update,
    materialize_git,
    materialize_local,
    materialize_zip,
)
from contracts.common import Rejected


def _manifest_text(plugin_id: str = "demo_pkg", version: str = "1.0.0") -> str:
    pkg_mod = f"pkg_{plugin_id.replace('-', '_')}"
    return (
        "[project]\n"
        f'name = "tradedag-{plugin_id}"\n'
        f'version = "{version}"\n'
        'requires-python = ">=3.14"\n'
        "dependencies = []\n\n"
        '[project.entry-points."tradedag.plugins"]\n'
        f'{plugin_id} = "{pkg_mod}:Plugin"\n\n'
        "[tool.tradedag]\n"
        f'plugin_id = "{plugin_id}"\n'
        f'name = "示例 {plugin_id}"\n'
        "framework_version = 2\n\n"
        "[tool.tradedag.capabilities]\n"
        "sources = 1\n"
    )


def _build_zip(entries: dict[str, bytes | tuple[bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, payload in entries.items():
            if isinstance(payload, tuple):
                data, mode = payload
                info = zipfile.ZipInfo(name)
                info.external_attr = mode << 16
                zf.writestr(info, data)
            else:
                zf.writestr(name, payload)
    return buf.getvalue()


def test_materialize_zip_supports_flat_and_single_wrapper_directory(tmp_path: Path) -> None:
    flat_zip = _build_zip(
        {
            PLUGIN_MANIFEST_NAME: _manifest_text("flat_pkg", "1.0.0").encode("utf-8"),
            "pkg_flat_pkg/__init__.py": b"x = 1\n",
            "assets/info.txt": b"flat-asset",
        }
    )
    flat_dir = materialize_zip(flat_zip, tmp_path / "stage_flat")
    assert flat_dir.name == "flat_pkg"
    assert (flat_dir / PLUGIN_MANIFEST_NAME).is_file()
    assert (flat_dir / "assets" / "info.txt").read_text(encoding="utf-8") == "flat-asset"

    wrapped_zip = _build_zip(
        {
            f"tradedag-wrap_pkg-1.1.0/{PLUGIN_MANIFEST_NAME}": _manifest_text("wrap_pkg", "1.1.0").encode("utf-8"),
            "tradedag-wrap_pkg-1.1.0/pkg_wrap_pkg/__init__.py": b"x = 2\n",
            "__MACOSX/._junk": b"junk",
        }
    )
    wrapped_dir = materialize_zip(wrapped_zip, tmp_path / "stage_wrap")
    assert wrapped_dir.name == "wrap_pkg"
    assert (wrapped_dir / PLUGIN_MANIFEST_NAME).is_file()
    assert not (wrapped_dir.parent / "__MACOSX").exists()


def test_materialize_zip_rejects_traversal_symlink_missing_manifest_and_oversize(tmp_path: Path) -> None:
    traversal = _build_zip({"../escape.txt": b"boom", PLUGIN_MANIFEST_NAME: _manifest_text().encode("utf-8")})
    abs_path = _build_zip({"/etc/passwd": b"boom", PLUGIN_MANIFEST_NAME: _manifest_text().encode("utf-8")})
    win_drive = _build_zip({"C:/evil.txt": b"boom", PLUGIN_MANIFEST_NAME: _manifest_text().encode("utf-8")})
    symlink_zip = _build_zip(
        {
            PLUGIN_MANIFEST_NAME: _manifest_text().encode("utf-8"),
            "link.txt": (b"../outside", stat.S_IFLNK | 0o777),
        }
    )
    missing_manifest = _build_zip({"pkg_demo/__init__.py": b"x = 1\n"})
    valid_zip = _build_zip(
        {
            PLUGIN_MANIFEST_NAME: _manifest_text().encode("utf-8"),
            "big.txt": b"a" * 2048,
        }
    )

    for index, payload in enumerate((traversal, abs_path, win_drive, symlink_zip, missing_manifest)):
        with pytest.raises(Rejected) as exc:
            materialize_zip(payload, tmp_path / f"bad_{index}")
        assert exc.value.problem.code == "invalid"

    with pytest.raises(Rejected) as exc:
        materialize_zip(b"not-a-zip", tmp_path / "corrupt")
    assert exc.value.problem.code == "invalid"

    with pytest.raises(Rejected) as exc:
        materialize_zip(valid_zip, tmp_path / "oversize_archive", max_bytes=32)
    assert exc.value.problem.code == "invalid"

    with pytest.raises(Rejected) as exc:
        materialize_zip(valid_zip, tmp_path / "oversize_uncompressed", max_uncompressed_bytes=512)
    assert exc.value.problem.code == "invalid"


def test_materialize_local_copies_cleanly_and_rejects_symlinks(tmp_path: Path) -> None:
    src = tmp_path / "src" / "tradedag-local_pkg"
    (src / "pkg_local_pkg").mkdir(parents=True)
    (src / PLUGIN_MANIFEST_NAME).write_text(_manifest_text("local_pkg"), encoding="utf-8")
    (src / "pkg_local_pkg" / "__init__.py").write_text("x = 1\n", encoding="utf-8")
    (src / "__pycache__").mkdir()
    (src / "__pycache__" / "a.pyc").write_bytes(b"pyc")

    staged = materialize_local(src, tmp_path / "staging")
    assert staged.name == "local_pkg"
    assert (staged / PLUGIN_MANIFEST_NAME).is_file()
    assert not (staged / "__pycache__").exists()

    target = tmp_path / "outside.txt"
    target.write_text("secret", encoding="utf-8")
    link = src / "escape"
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("当前环境无创建符号链接权限")
    with pytest.raises(Rejected) as exc:
        materialize_local(src, tmp_path / "staging_link")
    assert exc.value.problem.code == "invalid"


def test_compare_semver_and_find_latest_git_update_respects_prerelease_rules() -> None:
    assert compare_semver("1.0.0", "1.0.1") < 0
    assert compare_semver("1.0.0-alpha.1", "1.0.0") < 0
    assert compare_semver("1.0.0-alpha.2", "1.0.0-alpha.10") < 0
    assert compare_semver("1.0.0+build.1", "1.0.0+build.2") == 0

    class _FakeGit(GitRunner):
        def clone(self, repo_url: str, ref: str, destination: Path) -> str:
            raise AssertionError("not called")

        def ls_remote_tags(self, repo_url: str) -> tuple[tuple[str, str], ...]:
            return (
                ("not-a-version", "000"),
                ("v1.0.0", "111"),
                ("v1.2.0", "222"),
                ("v1.3.0-rc.1", "333"),
                ("v1.1.5", "444"),
            )

    update_stable = find_latest_git_update(_FakeGit(), "https://example.invalid/repo.git", "1.0.0")
    assert update_stable is not None
    assert update_stable.latest_tag == "v1.2.0"
    assert update_stable.latest_version == "1.2.0"
    assert update_stable.latest_commit == "222"

    assert find_latest_git_update(_FakeGit(), "https://example.invalid/repo.git", "1.2.0") is None

    update_pre = find_latest_git_update(_FakeGit(), "https://example.invalid/repo.git", "1.2.0-alpha.1")
    assert update_pre is not None
    assert update_pre.latest_tag == "v1.3.0-rc.1"


def test_subprocess_git_runner_installs_branch_and_tag_and_checks_updates(tmp_path: Path) -> None:
    work = tmp_path / "upstream_work"
    bare = tmp_path / "upstream.git"
    (work / "pkg_git_pkg").mkdir(parents=True)

    def git(*args: str, cwd: Path = work) -> str:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            encoding="utf-8",
            check=True,
        )
        return result.stdout.strip()

    git("init", "--bare", str(bare), cwd=tmp_path)
    git("init", "-b", "main")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test Author")
    (work / PLUGIN_MANIFEST_NAME).write_text(_manifest_text("git_pkg", "1.0.0"), encoding="utf-8")
    (work / "pkg_git_pkg" / "__init__.py").write_text("VER = '1.0.0'\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "v1.0.0")
    git("tag", "-a", "v1.0.0", "-m", "release 1.0.0")
    v1_commit = git("rev-parse", "HEAD")

    (work / PLUGIN_MANIFEST_NAME).write_text(_manifest_text("git_pkg", "1.1.0"), encoding="utf-8")
    (work / "pkg_git_pkg" / "__init__.py").write_text("VER = '1.1.0'\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "v1.1.0")
    git("tag", "-a", "v1.1.0", "-m", "release 1.1.0")
    v2_commit = git("rev-parse", "HEAD")

    git("remote", "add", "origin", str(bare))
    git("push", "origin", "main", "--tags")

    runner = SubprocessGitRunner()
    staged_tag, commit_v1 = materialize_git(runner, bare.as_uri(), "v1.0.0", tmp_path / "stage_tag")
    assert staged_tag.name == "git_pkg"
    assert commit_v1 == v1_commit
    assert "1.0.0" in (staged_tag / "pkg_git_pkg" / "__init__.py").read_text(encoding="utf-8")

    update = find_latest_git_update(runner, bare.as_uri(), "1.0.0")
    assert update is not None
    assert update.latest_tag == "v1.1.0"
    assert update.latest_version == "1.1.0"
    assert update.latest_commit == v2_commit

    staged_branch, commit_main = materialize_git(runner, bare.as_uri(), "main", tmp_path / "stage_branch")
    assert staged_branch.name == "git_pkg"
    assert commit_main == v2_commit
    assert "1.1.0" in (staged_branch / "pkg_git_pkg" / "__init__.py").read_text(encoding="utf-8")

    with pytest.raises(Rejected) as bad_url:
        materialize_git(runner, "--upload-pack=evil", "main", tmp_path / "stage_bad")
    assert bad_url.value.problem.code == "invalid"
