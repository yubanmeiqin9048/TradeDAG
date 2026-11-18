"""
在隔离夹具中按实际目录锁边界调用启动准备及运行维护服务。
"""

from pathlib import Path

from app.data_directory import DataDirectory
from app.maintenance import MaintenanceService
from app.startup import prepare_directory


def prepare_data(directory: Path) -> None:
    """
    执行真实启动的锁内初始化或升级阶段，不装配外部服务。
    """
    with DataDirectory(directory) as locked:
        prepare_directory(locked)


def create_backup(directory: Path) -> Path:
    """
    在没有运行者的测试目录内创建已校验的备份，返回实际备份目录。
    """
    with DataDirectory(directory) as locked:
        backup_id, _ = MaintenanceService().backup_running(locked.path)
        return locked.path / backup_id


def restore_backup(directory: Path, backup: Path) -> None:
    """
    测试调用方关闭存储后，用生产维护服务恢复同一目录内的备份。
    """
    with DataDirectory(directory) as locked:
        MaintenanceService().restore_running(locked.path, backup.name)
