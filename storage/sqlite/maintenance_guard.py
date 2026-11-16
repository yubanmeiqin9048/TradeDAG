"""
跨文件维护的持久阻断标记；普通打开与初始化绝不自动清障。
"""

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from contracts.errors import StorageUnavailable

GUARD_FILE = "maintenance.json"


def check_guard(directory: Path) -> None:
    """
    标记即使损坏仍阻断；只有停机维护完成精确校验后才能移除。
    """
    if (directory / GUARD_FILE).exists():
        raise StorageUnavailable("数据目录存在未完成维护标记，请先用停机恢复或迁移核查现场。")


def sync_directory(directory: Path) -> None:
    """
    POSIX 同步目录项；Windows 文件内容通过可写文件句柄同步。
    """
    if os.name != "nt":
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def write_guard(directory: Path, operation: str, **metadata: object) -> None:
    """
    在变更前写入并同步标记；调用方须已取得目录独占并保护目录权限。
    """
    with (directory / GUARD_FILE).open("w", encoding="utf-8") as file:
        json.dump({"operation": operation, "created_at": datetime.now(UTC).isoformat(), **metadata}, file)
        file.flush()
        os.fsync(file.fileno())
    sync_directory(directory)


def clear_guard(directory: Path) -> None:
    """
    仅维护调用方完成最终数据库、配置及清单配对校验后使用。
    """
    (directory / GUARD_FILE).unlink()
    sync_directory(directory)
