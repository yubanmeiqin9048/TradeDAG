"""
数据目录锁内的首次初始化、受支持升级与本机配置读取。
"""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from app.config import IMPLEMENTATIONS, LocalConfiguration, load_configuration
from app.data_directory import DataDirectory
from app.maintenance import MaintenanceService
from app.permissions import restrict_to_current_user
from contracts.configuration import ConfigurationSnapshot, PoolConfiguration
from contracts.portfolio import Ledger
from storage.config import CONFIGURATION_FILE, DATABASE_FILE, DATABASE_VERSION
from storage.sqlite.maintenance_guard import check_guard
from storage.sqlite.migrations.upgrade import read_identity
from storage.sqlite.repositories import SQLiteStorage


def prepare_directory(locked: DataDirectory) -> LocalConfiguration:
    """
    在调用方持有的目录锁内初始化全新现场或安全升级已识别的旧现场。
    """
    directory = locked.path
    check_guard(directory)
    if not any(item.name != DataDirectory.LOCK_FILE for item in directory.iterdir()):
        _initialize(directory)
        return load_configuration(directory)
    config = load_configuration(directory)
    version, _ = read_identity(directory)
    if version != DATABASE_VERSION:
        MaintenanceService().upgrade_locked(locked, config.terminal.account_id)
    return config


def _initialize(directory: Path) -> None:
    configuration = PoolConfiguration("初始股池", "auction_long", 1, False, "09:30", "15:00", 30, "source")
    snapshot = ConfigurationSnapshot(
        str(uuid4()), 1, "pool-1", configuration.source, Decimal(0), (), 0, False, configuration, datetime.now(UTC)
    )
    text = '\n[program]\nmode = "production"\noperation_timeout_seconds = 5\nhost = "127.0.0.1"\nport = 8765\n'
    for section, implementation in IMPLEMENTATIONS.items():
        text += f'\n[{section}]\nimplementation = "{implementation}"\n'
        if section == "pools":
            text += 'token = ""\ntimeout_seconds = 5\n'
        elif section == "terminal":
            text += "configured = false\ntimeout_seconds = 5\n"
    restrict_to_current_user(directory)
    storage = SQLiteStorage.initialize(directory, snapshot, Ledger(Decimal(0)), local_configuration=text)
    storage.close()
    restrict_to_current_user(directory / CONFIGURATION_FILE)
    restrict_to_current_user(directory / DATABASE_FILE)
