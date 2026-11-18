"""
运行备份、恢复与启动升级：秘密权限、跨文件标记及最终配对核验。
"""

import json
import os
import re
import shutil
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy.exc import SQLAlchemyError

from app.config import load_configuration
from app.data_directory import DataDirectory
from app.permissions import restrict_to_current_user
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.portfolio import TradingPause
from contracts.recovery import AutomaticAuthorization
from contracts.scheduler import ScheduledTrigger, SchedulerAudit, SchedulerState
from contracts.storage import CommitOutcome
from storage.config import DATABASE_FILE, DATABASE_VERSION
from storage.sqlite.backups import (
    BACKUP_ID_PATTERN,
    FILES,
    BackupManifest,
    create_backup,
    file_identity,
    recovery_source,
    stage_backup,
    sync_files,
    validate_backup,
    validate_records,
)
from storage.sqlite.maintenance_guard import check_guard, clear_guard, write_guard
from storage.sqlite.migrations.upgrade import read_identity
from storage.sqlite.repositories import SQLiteStorage


def backup_directory(directory: Path, backup_id: str) -> Path:
    """
    Web 仅按本机数据目录内的备份编号选择，不接受路径、链接或重解析点。
    """
    if re.fullmatch(BACKUP_ID_PATTERN, backup_id) is None:
        raise ContractViolation("请选择列表中的备份。", fields=("backup_id",))
    path = directory / backup_id
    if path.resolve() != path or not path.is_dir():
        raise ContractViolation("所选备份不在本机数据目录中。", fields=("backup_id",))
    return path


def private_directory(path: Path) -> None:
    """
    在任何秘密复制前创建并保护空目录，已有路径不复用。
    """
    path.mkdir(parents=True, exist_ok=False)
    restrict_to_current_user(path)


def protect_files(directory: Path) -> None:
    """
    保护已有秘密和数据库，失败时禁止后续数据库或配置变更。
    """
    restrict_to_current_user(directory)
    for name in (*sorted(FILES), "maintenance.json", "manifest.json"):
        path = directory / name
        if path.exists():
            if path.is_symlink():
                raise StorageUnavailable("维护路径不能为符号链接，请核查本机现场。")
            restrict_to_current_user(path)


def _append_scheduler_facts[T: (ScheduledTrigger, SchedulerAudit)](
    backup: tuple[T, ...], current: tuple[T, ...]
) -> tuple[T, ...]:
    originals = list(backup)
    for item in current:
        previous = next((old for old in originals if old.request.request_id == item.request.request_id), None)
        if previous is not None and previous != item:
            raise StorageUnavailable("恢复副本与现场的调度身份冲突，继续阻断交易。")
        if previous is None:
            originals.append(item)
    return tuple(originals)


def _scheduler_facts(backup: SchedulerState, current: SchedulerState) -> SchedulerState:
    # 恢复不得撤销任何已保存时间暂停或抹去旧轮次；相同身份冲突不能猜测取舍。
    pauses = backup.pauses + tuple(
        item for item in current.pauses if item.scope not in {old.scope for old in backup.pauses}
    )
    return replace(
        backup,
        pauses=pauses,
        epoch=max(backup.epoch, current.epoch),
        admissions=_append_scheduler_facts(backup.admissions, current.admissions),
        audits=_append_scheduler_facts(backup.audits, current.audits),
    )


class MaintenanceService:
    """
    目录锁内的维护实现；不装配运行对象、SDK、调度或真实交易终端。
    """

    def upgrade_locked(self, locked: DataDirectory, account_id: str) -> None:
        """
        在调用方持有的目录锁内升级已核验的旧库，失败保留维护现场。
        """
        try:
            check_guard(locked.path)
            version, _ = read_identity(locked.path, expected_account=account_id)
            if version == DATABASE_VERSION:
                return
            protect_files(locked.path)
            self._migrate(locked.path, version)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, SQLAlchemyError):
            raise StorageUnavailable("本机升级未完成，请保留原现场、备份和维护标记供核查。") from None

    def backup_running(self, directory: Path) -> tuple[str, BackupManifest]:
        """
        在调用方持有的运行目录锁内创建并重新校验备份；SQLite 安全复制已提交 WAL。
        """
        try:
            check_guard(directory)
            protect_files(directory)
            destination = directory / f"backup-{uuid4().hex}"
            private_directory(destination)
            create_backup(directory, destination)
            self._validate_configuration(destination)
            return destination.name, validate_backup(destination)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, SQLAlchemyError):
            raise StorageUnavailable("本机备份创建或校验失败。") from None

    def restore_running(self, directory: Path, backup_id: str) -> str:
        """
        在调用方已关闭存储且仍持有目录锁时替换现场。
        """
        try:
            backup = backup_directory(directory, backup_id)
            return self._restore(directory, backup)
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, SQLAlchemyError):
            raise StorageUnavailable("本机备份恢复失败，当前现场及维护标记已保留。") from None

    def list_backups(self, directory: Path) -> list[tuple[str, BackupManifest]]:
        """
        仅返回完整且通过校验的副本；忽略未完成或损坏的备份。
        """
        backups: list[tuple[str, BackupManifest]] = []
        for path in directory.glob("backup-*"):
            try:
                backup = backup_directory(directory, path.name)
                manifest = validate_backup(backup)
                self._validate_configuration(backup)
            except (ContractViolation, StorageUnavailable, OSError, RuntimeError):
                continue
            backups.append((path.name, manifest))
        return sorted(backups, key=lambda item: item[1].created_at, reverse=True)

    @staticmethod
    def _validate_configuration(directory: Path) -> None:
        load_configuration(directory, environment={})

    def _preserve(self, directory: Path, destination: Path) -> bool:
        private_directory(destination)
        try:
            version, _ = read_identity(directory)
            if version == DATABASE_VERSION:
                validate_records(directory)
        except StorageUnavailable:
            # 损坏现场按原字节保存，明确不能当作可恢复副本。
            for name in (
                DATABASE_FILE,
                DATABASE_FILE + "-wal",
                DATABASE_FILE + "-shm",
                "config.toml",
                "maintenance.json",
            ):
                path = directory / name
                if path.is_file():
                    shutil.copyfile(path, destination / name)
            with (destination / "forensic.json").open("x", encoding="utf-8") as file:
                json.dump(
                    {
                        "format": "local-trading-forensic-v1",
                        "restorable": False,
                        "files": {
                            item.name: file_identity(item)
                            for item in destination.iterdir()
                            if item.is_file() and item.name != "forensic.json"
                        },
                    },
                    file,
                )
                file.flush()
                os.fsync(file.fileno())
            for path in destination.iterdir():
                restrict_to_current_user(path)
                with path.open("r+b") as file:
                    os.fsync(file.fileno())
            return True
        create_backup(directory, destination)
        return False

    def _restore(self, directory: Path, backup: Path) -> str:
        protect_files(backup)
        manifest = validate_backup(backup)
        self._validate_configuration(backup)
        root = directory / f"maintenance-{uuid4().hex}"
        private_directory(root)
        previous_guard = directory / "maintenance.json"
        if previous_guard.exists():
            shutil.copyfile(previous_guard, root / "original-maintenance.json")
            restrict_to_current_user(root / "original-maintenance.json")
            with (root / "original-maintenance.json").open("r+b") as file:
                os.fsync(file.fileno())
        write_guard(directory, "restore")
        preserved, stage = root / "before-restore", root / "staging"
        unreadable = self._preserve(directory, preserved)
        private_directory(stage)
        stage_backup(backup, stage)
        if not unreadable and read_identity(preserved)[0] != DATABASE_VERSION:
            # 原始副本不修改；另转一份供差异核对。
            converted = root / "comparison"
            private_directory(converted)
            stage_backup(preserved, converted)
            comparison = converted
        else:
            comparison = preserved
        source = recovery_source(stage, comparison, manifest, unreadable=unreadable)
        source = replace(source, preserved_id=str(preserved.relative_to(directory)))
        current_recovery = None
        current_scheduler = None
        current_generations: dict[str, int] = {}
        if not unreadable:
            current = SQLiteStorage.open(comparison)
            try:
                with current.transaction() as transaction:
                    current_recovery = transaction.get_recovery()
                    current_scheduler = transaction.get_scheduler()
                    current_generations = {
                        item.pool_id: item.authorization_generation for item in transaction.configurations()
                    }
            finally:
                current.close()
        storage = SQLiteStorage.open(stage)
        try:
            with storage.transaction() as transaction:
                state = transaction.get_recovery()
                authorization = AutomaticAuthorization(
                    replace(
                        state.authorization.buy,
                        enabled=False,
                        generation=max(
                            state.authorization.buy.generation,
                            current_recovery.authorization.buy.generation if current_recovery else 0,
                        ),
                    ),
                    replace(
                        state.authorization.sell,
                        enabled=False,
                        generation=max(
                            state.authorization.sell.generation,
                            current_recovery.authorization.sell.generation if current_recovery else 0,
                        ),
                    ),
                )
                transaction.put_recovery(replace(state, authorization=authorization, sources=(*state.sources, source)))
                if current_scheduler is not None:
                    transaction.put_scheduler(_scheduler_facts(transaction.get_scheduler(), current_scheduler))
                for snapshot in transaction.configurations():
                    transaction.put_configuration(
                        replace(
                            snapshot,
                            trading_enabled=False,
                            authorization_generation=max(
                                snapshot.authorization_generation, current_generations.get(snapshot.pool_id, 0)
                            ),
                        )
                    )
                ledger = transaction.get_ledger()
                transaction.put_ledger(
                    replace(
                        ledger,
                        pauses=(
                            *ledger.pauses,
                            TradingPause(None, None, "备份恢复待完整逐笔补核，核对后仍须单独恢复。", datetime.now(UTC)),
                        ),
                    )
                )
                if transaction.commit() != CommitOutcome.COMMITTED:
                    raise StorageUnavailable("恢复阻断记录未可靠保存，不能替换当前现场。")
        finally:
            storage.close()
        self._install(directory, stage, "restore", source.recovery_id)
        return "新格式恢复完成；自动买卖均关闭，请完整补核后单独恢复范围。"

    def _migrate(self, directory: Path, version: int) -> None:
        root = directory / f"maintenance-{uuid4().hex}"
        private_directory(root)
        preserved, stage = root / "before-migrate", root / "staging"
        private_directory(preserved)
        create_backup(directory, preserved)
        validate_backup(preserved)
        self._validate_configuration(preserved)
        private_directory(stage)
        write_guard(directory, "migrate", original_version=version, preserved_id=str(preserved.relative_to(directory)))
        stage_backup(preserved, stage)
        self._install(directory, stage, "migrate", root.name)

    def _install(self, directory: Path, stage: Path, operation: str, identity: str) -> None:
        protect_files(stage)
        self._validate_configuration(stage)
        validate_records(stage)
        sync_files(stage)
        pair = {name: file_identity(stage / name) for name in sorted(FILES)}
        write_guard(directory, operation, identity=identity, database_version=DATABASE_VERSION, pair=pair)
        for name in (DATABASE_FILE, "config.toml"):
            os.replace(stage / name, directory / name)
        for suffix in ("-wal", "-shm"):
            (directory / (DATABASE_FILE + suffix)).unlink(missing_ok=True)
        if any(file_identity(directory / name) != pair[name] for name in FILES):
            raise StorageUnavailable("维护替换后的文件清单不匹配，继续阻断交易。")
        validate_records(directory)
        self._validate_configuration(directory)
        clear_guard(directory)
