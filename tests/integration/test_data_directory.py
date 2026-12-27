from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tradedag.kernel.errors import StorageUnavailable
from tradedag.platform import data_dir
from tradedag.platform.data_dir import DataDirectory

ROOT = Path(__file__).resolve().parents[2]


def test_data_directory_locks_exclusively_within_process_and_releases_on_close(tmp_path: Path) -> None:
    target = tmp_path / "workbench"
    first = DataDirectory(target)
    first.acquire()
    first.acquire()
    try:
        assert target.is_dir()
        assert (tmp_path / ".workbench.workbench.lock").is_file()
        with pytest.raises(StorageUnavailable, match="占用"):
            DataDirectory(target).acquire()
    finally:
        first.close()
        first.close()

    with DataDirectory(target):
        assert target.is_dir()


def test_data_directory_locks_exclusively_across_processes(tmp_path: Path) -> None:
    target = tmp_path / "shared"
    holder_script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from tradedag.platform.data_dir import DataDirectory\n"
        "with DataDirectory(Path(sys.argv[1])):\n"
        "    print('locked', flush=True)\n"
        "    sys.stdin.readline()\n"
    )
    with subprocess.Popen(
        [sys.executable, "-c", holder_script, str(target)],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as holder:
        try:
            assert holder.stdout is not None
            assert holder.stdout.readline().strip() == "locked"
            with pytest.raises(StorageUnavailable, match="占用"):
                DataDirectory(target).acquire()
            holder.communicate("release\n", timeout=10)
            assert holder.returncode == 0
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.communicate()

    with DataDirectory(target):
        assert target.is_dir()


def test_data_directory_rejects_arbitrary_program_subdirectory() -> None:
    with pytest.raises(StorageUnavailable, match="程序根目录下的 config"):
        DataDirectory(ROOT / "src" / "not-allowed").acquire()


def test_linux_mount_table_detection_rejects_network_filesystems_and_respects_nested_mounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mounts = (
        "rootfs / rootfs rw 0 0\n"
        "/dev/nvme0n1p2 / btrfs rw 0 0\n"
        "server:/export /mnt/nfs\\040share nfs4 rw 0 0\n"
        "/dev/nvme0n1p3 /mnt/nfs\\040share/local ext4 rw 0 0\n"
        "//nas/data /mnt/smb cifs rw 0 0\n"
        "user@host:/srv /mnt/ssh fuse.sshfs rw 0 0\n"
    )
    mounts_file = tmp_path / "mounts"
    mounts_file.write_text(mounts, encoding="utf-8")
    monkeypatch.setattr(data_dir, "_PROC_MOUNTS", mounts_file)

    assert data_dir._is_linux_network_path(Path("/mnt/nfs share/tradedag")) is True
    assert data_dir._is_linux_network_path(Path("/mnt/smb/tradedag")) is True
    assert data_dir._is_linux_network_path(Path("/mnt/ssh/tradedag")) is True
    assert data_dir._is_linux_network_path(Path("/mnt/nfs share/local/tradedag")) is False
    assert data_dir._is_linux_network_path(Path("/mnt/smb2/tradedag")) is False
    assert data_dir._is_linux_network_path(Path("/home/user/.config/tradedag")) is False


@pytest.mark.skipif(sys.platform != "linux", reason="Linux 挂载表校验")
def test_data_directory_rejects_path_on_linux_network_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "netdata"
    mounts_file = tmp_path / "mounts"
    escaped = str(tmp_path.resolve()).replace("\\", "\\134").replace(" ", "\\040")
    mounts_file.write_text(f"server:/export {escaped} nfs4 rw 0 0\n", encoding="utf-8")
    monkeypatch.setattr(data_dir, "_PROC_MOUNTS", mounts_file)

    with pytest.raises(StorageUnavailable, match="本机磁盘"):
        DataDirectory(target).acquire()
    assert not target.exists()
