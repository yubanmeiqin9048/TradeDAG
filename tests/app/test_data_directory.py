"""
通过目录锁公共生命周期验证进程间独占和异常退出后的释放。
"""

import subprocess
import sys
from pathlib import Path

import pytest

from app.data_directory import DataDirectory
from contracts.errors import StorageUnavailable


def test_directory_lock_is_exclusive_and_released_after_context(tmp_path: Path) -> None:
    with DataDirectory(tmp_path) as directory:
        directory.acquire()
        with pytest.raises(StorageUnavailable, match="占用"):
            DataDirectory(tmp_path).acquire()
        directory.close()
        directory.close()
        with DataDirectory(tmp_path):
            pass


def test_process_exit_releases_directory_lock_without_deleting_file(tmp_path: Path) -> None:
    script = (
        "import os,sys; from pathlib import Path; from app.data_directory import DataDirectory; "
        "lock=DataDirectory(Path(sys.argv[1])); lock.acquire(); print('locked', flush=True); "
        "sys.stdin.readline(); os._exit(0)"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "locked"
        with pytest.raises(StorageUnavailable, match="占用"):
            DataDirectory(tmp_path).acquire()
        assert process.stdin is not None
        process.stdin.write("exit\n")
        process.stdin.flush()
        assert process.wait(timeout=5) == 0
        with DataDirectory(tmp_path):
            pass
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate(timeout=5)
