from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import BinaryIO, Self

from tradedag.kernel.errors import StorageUnavailable

if sys.platform == "win32":
    import ctypes
    import msvcrt
else:
    import fcntl


def _resolve_program_directory() -> Path:
    current = Path(__file__).resolve()
    for parent in current.parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return current.parents[1]


_PROGRAM_DIRECTORY = _resolve_program_directory()
_PROGRAM_DATA_DIRECTORY = _PROGRAM_DIRECTORY / "config"
_LOCK_FILE_SUFFIX = ".workbench.lock"
_PROC_MOUNTS = Path("/proc/self/mounts")
_MOUNT_ESCAPE = re.compile(r"\\([0-7]{3})")
_LINUX_NETWORK_FILESYSTEMS = frozenset(
    {
        "afs",
        "ceph",
        "cifs",
        "davfs",
        "fuse.cifs",
        "fuse.davfs",
        "fuse.glusterfs",
        "fuse.gvfsd-fuse",
        "fuse.rclone",
        "fuse.s3fs",
        "fuse.smbnetfs",
        "fuse.sshfs",
        "glusterfs",
        "lustre",
        "ncpfs",
        "nfs",
        "nfs4",
        "smb3",
        "smbfs",
    }
)


def _sibling_lock_path(path: Path) -> Path:
    return path.with_name(f".{path.name}{_LOCK_FILE_SUFFIX}")


def _unescape_mount_path(raw: str) -> str:
    return _MOUNT_ESCAPE.sub(lambda match: chr(int(match.group(1), 8)), raw)


def _filesystem_type_from_mounts(path: Path, mounts_text: str) -> str | None:
    matched_type: str | None = None
    matched_depth = -1
    for line in mounts_text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        mount_point = Path(_unescape_mount_path(parts[1]))
        if path.is_relative_to(mount_point):
            depth = len(mount_point.parts)
            if depth >= matched_depth:
                matched_depth = depth
                matched_type = parts[2].lower()
    return matched_type


def _is_linux_network_path(path: Path) -> bool:
    try:
        mounts_text = _PROC_MOUNTS.read_text(encoding="utf-8")
    except OSError:
        return False
    filesystem_type = _filesystem_type_from_mounts(path, mounts_text)
    return filesystem_type in _LINUX_NETWORK_FILESYSTEMS


def _ensure_local_disk(path: Path) -> None:
    if str(path).startswith(("\\\\", "//")):
        raise StorageUnavailable("数据目录必须位于本机磁盘，不能使用网络共享。")
    if sys.platform == "win32":
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == 4:
            raise StorageUnavailable("数据目录必须位于本机磁盘。")
    elif sys.platform == "linux" and _is_linux_network_path(path):
        raise StorageUnavailable("数据目录必须位于本机磁盘，不能使用网络共享。")


def _lock_nonblocking(file: BinaryIO) -> None:
    if sys.platform == "win32":
        if file.seek(0, os.SEEK_END) == 0:
            file.write(b"\0")
            file.flush()
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


class DataDirectory:
    """
    构造不访问磁盘；装配在检查数据库前 acquire，关闭所有使用者后 close。
    锁文件保留在同级目录中，避免删除锁文件导致不同进程锁住不同文件。
    """

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        self._file: BinaryIO | None = None

    def acquire(self) -> None:
        """
        非阻塞取得目录独占；同一对象可重复取得，其他持有者导致中文错误。
        """
        if self._file is not None:
            return
        if self.path != _PROGRAM_DATA_DIRECTORY and self.path.is_relative_to(_PROGRAM_DIRECTORY):
            raise StorageUnavailable("请选择程序根目录下的 config 或本机独立目录作为数据目录。")
        _ensure_local_disk(self.path)
        self.path.mkdir(parents=True, exist_ok=True)
        file = _sibling_lock_path(self.path).open("a+b")
        try:
            _lock_nonblocking(file)
        except OSError:
            file.close()
            raise StorageUnavailable("数据目录已被其他程序占用或无法锁定，请关闭占用程序后重试。") from None
        self._file = file

    def close(self) -> None:
        """
        在存储和在途工作全部关闭后释放独占，可重复调用。
        """
        if self._file is not None:
            self._file.close()
            self._file = None

    def __enter__(self) -> Self:
        self.acquire()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


__all__ = ["DataDirectory"]
