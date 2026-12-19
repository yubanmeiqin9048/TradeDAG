"""
程序运行期间持有数据目录的操作系统锁，进程退出后锁自动释放。
"""

import ctypes
import msvcrt
import os
from pathlib import Path
from typing import BinaryIO, Self

from contracts.errors import StorageUnavailable

_PROGRAM_DIRECTORY = Path(__file__).resolve().parents[1]
_PROGRAM_DATA_DIRECTORY = _PROGRAM_DIRECTORY / "config"
_LOCK_FILE_SUFFIX = ".workbench.lock"


def _sibling_lock_path(path: Path) -> Path:
    return path.with_name(f".{path.name}{_LOCK_FILE_SUFFIX}")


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
        if str(self.path).startswith(("\\\\", "//")):
            raise StorageUnavailable("数据目录必须位于本机磁盘，不能使用网络共享。")
        if ctypes.windll.kernel32.GetDriveTypeW(self.path.anchor) == 4:
            raise StorageUnavailable("数据目录必须位于本机磁盘。")
        self.path.mkdir(parents=True, exist_ok=True)
        file = _sibling_lock_path(self.path).open("a+b")
        try:
            if file.seek(0, os.SEEK_END) == 0:
                file.write(b"\0")
                file.flush()
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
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
