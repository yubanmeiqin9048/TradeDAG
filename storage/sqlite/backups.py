"""
新格式一致备份、严格清单校验与恢复差异；文件权限及停机独占由 app 保证。
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from contracts.errors import StorageUnavailable
from contracts.recovery import RecoveryDifference, RecoverySource
from storage.config import CONFIGURATION_FILE, DATABASE_FILE, DATABASE_VERSION
from storage.sqlite.database import open_database
from storage.sqlite.migrations.upgrade import read_identity, upgrade_database
from storage.sqlite.models import RecoveryRecord, TaskRecord
from storage.sqlite.records import load_task
from storage.sqlite.recovery_records import load_recovery

BACKUP_FORMAT = "local-trading-backup-v2"
BACKUP_ID_PATTERN = r"backup-[0-9a-f]{32}"
FILES = {CONFIGURATION_FILE, DATABASE_FILE}


@dataclass(frozen=True)
class BackupManifest:
    """
    受保护文件的精确实例及版本；哈希不替代秘密文件权限。
    """

    instance_id: str
    database_version: int
    created_at: datetime
    files: dict[str, dict[str, int | str]]


def file_identity(path: Path) -> dict[str, int | str]:
    """
    返回原字节大小与 SHA256，不读取或输出配置字段。
    """
    return {"size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def sync_files(directory: Path) -> None:
    """
    通过可写句柄同步维护副本后才允许替换当前现场。
    """
    for name in FILES:
        with (directory / name).open("r+b") as file:
            file.flush()
            os.fsync(file.fileno())


def validate_records(directory: Path) -> None:
    """
    检查最新格式全部记录；旧新框架副本须先在隔离 staging 显式转换再检查。
    """
    engine = open_database(directory, maintenance=True)
    engine.dispose()


def copy_database(source: Path, destination: Path) -> None:
    """
    SQLite backup 包括已提交 WAL，来源以只读连接打开，绝不创建缺失源库。
    """
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as current,
        closing(sqlite3.connect(destination)) as target,
    ):
        current.backup(target)


def create_backup(source: Path, destination: Path) -> BackupManifest:
    """
    destination 必须是预先保护的空目录；成功清单最后落盘，不接受旧格式。
    """
    version, instance = read_identity(source)
    copy_database(source / DATABASE_FILE, destination / DATABASE_FILE)
    shutil.copyfile(source / CONFIGURATION_FILE, destination / CONFIGURATION_FILE)
    sync_files(destination)
    if read_identity(destination) != (version, instance):
        raise StorageUnavailable("备份副本与原始实例及版本不匹配。")
    if version == DATABASE_VERSION:
        validate_records(destination)
    manifest = BackupManifest(
        instance, version, datetime.now(UTC), {name: file_identity(destination / name) for name in sorted(FILES)}
    )
    with (destination / "manifest.json").open("x", encoding="utf-8") as file:
        json.dump(
            {
                "format": BACKUP_FORMAT,
                "instance_id": instance,
                "database_version": version,
                "configuration_version": 1,
                "created_at": manifest.created_at.isoformat(),
                "files": manifest.files,
            },
            file,
            ensure_ascii=False,
        )
        file.flush()
        os.fsync(file.fileno())
    return manifest


def validate_backup(directory: Path) -> BackupManifest:
    """
    校验精确文件集合、版本、大小、哈希与配置/数据库配对；错误不回显秘密。
    """
    try:
        if {item.name for item in directory.iterdir()} != FILES | {"manifest.json"} or any(
            item.is_symlink() for item in directory.iterdir()
        ):
            raise ValueError
        value = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        if (
            set(value) != {"format", "instance_id", "database_version", "configuration_version", "created_at", "files"}
            or value["format"] != BACKUP_FORMAT
            or value["configuration_version"] != 1
            or set(value["files"]) != FILES
            or type(value["database_version"]) is not int
            or type(value["configuration_version"]) is not int
        ):
            raise ValueError
        for name in FILES:
            entry = value["files"][name]
            if (
                not isinstance(entry, dict)
                or set(entry) != {"size", "sha256"}
                or type(entry["size"]) is not int
                or entry["size"] < 0
                or not isinstance(entry["sha256"], str)
                or re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) is None
                or not (directory / name).is_file()
            ):
                raise ValueError
        version, instance = read_identity(directory)
        created = datetime.fromisoformat(value["created_at"])
        if (
            created.utcoffset() is None
            or version != value["database_version"]
            or instance != value["instance_id"]
            or any(value["files"][name] != file_identity(directory / name) for name in FILES)
        ):
            raise ValueError
        if version == DATABASE_VERSION:
            validate_records(directory)
        return BackupManifest(instance, version, created, value["files"])
    except (OSError, ValueError, TypeError, KeyError, StorageUnavailable):
        raise StorageUnavailable("备份格式、清单、完整性、版本或配置实例校验失败，当前现场未覆盖。") from None


def stage_backup(backup: Path, stage: Path) -> None:
    """
    验证副本复制到受保护 staging 并完成显式新格式转换，不修改原备份。
    """
    for name in FILES:
        shutil.copyfile(backup / name, stage / name)
    if read_identity(stage)[0] != DATABASE_VERSION:
        upgrade_database(stage)
    validate_records(stage)


def recovery_source(stage: Path, preserved: Path, manifest: BackupManifest, *, unreadable: bool) -> RecoverySource:
    """
    记录备份落后现场的精确可靠差异，损坏现场明确保留未知差异而不能猜测成交。
    """
    engine = open_database(stage, maintenance=True)
    try:
        with Session(engine) as session:
            record = session.get(RecoveryRecord, 1)
            assert record is not None
            state = load_recovery(record.payload)
            tasks = tuple(load_task(item.payload) for item in session.scalars(select(TaskRecord)))
        days = [order.plan.context.trading_date for task in tasks for order in task.orders]
        if state.boundary:
            days.append(state.boundary.history_start)
        differences: list[RecoveryDifference] = []
        account_id = state.account_id
        if unreadable:
            differences.append(RecoveryDifference("unreadable_current", ("unreadable_current",), None))
        else:
            current_engine = open_database(preserved, maintenance=True)
            try:
                with Session(current_engine) as session:
                    original = tuple(load_task(item.payload) for item in session.scalars(select(TaskRecord)))
                    current_record = session.get(RecoveryRecord, 1)
                    assert current_record is not None
                    current_state = load_recovery(current_record.payload)
                account_id = account_id or current_state.account_id
                old_orders = {order.order_id: order for task in tasks for order in task.orders}
                for task in original:
                    for order in task.orders:
                        days.append(order.plan.context.trading_date)
                        if old_orders.get(order.order_id) != order:
                            reference = order.reconciled_reference or (
                                order.send_evidence.reference if order.send_evidence else None
                            )
                            differences.append(
                                RecoveryDifference(
                                    "orders",
                                    ("orders", order.order_id),
                                    order.plan.security,
                                    tuple(item for item in current_state.system_fills if item.reference == reference),
                                    order.order_id,
                                    reference,
                                    task,
                                )
                            )
                differences.extend(
                    RecoveryDifference("tasks", ("tasks", task.request.request_id), None, original_task=task)
                    for task in original
                    if not task.orders and task not in tasks
                )
                differences.extend(
                    RecoveryDifference("audits", ("audits", audit.request.request_id), None)
                    for audit in current_state.audits
                    if audit not in state.audits
                )
                for observation_index, observation in enumerate(current_state.observations):
                    if observation not in state.observations:
                        differences.append(
                            RecoveryDifference(
                                "observations",
                                ("observations", str(observation_index), observation.request.request_id),
                                None,
                            )
                        )
                differences.extend(
                    RecoveryDifference(
                        "external_fills",
                        ("external_fills", fill.reference.account_id, fill.fill_date.isoformat(), fill.fill_id),
                        fill.security,
                        (fill,),
                    )
                    for fill in current_state.external_fills
                    if fill not in state.external_fills
                )
                for fill in current_state.system_fills:
                    if fill not in state.system_fills and not any(fill in diff.original_fills for diff in differences):
                        differences.append(
                            RecoveryDifference(
                                "system_fills",
                                ("system_fills", fill.reference.account_id, fill.fill_date.isoformat(), fill.fill_id),
                                fill.security,
                                (fill,),
                            )
                        )
                differences.extend(
                    RecoveryDifference(
                        "unresolved_stocks", ("unresolved_stocks", security.exchange.value, security.code), security
                    )
                    for security in current_state.unresolved_stocks
                )
                if current_state.account_id and state.account_id and current_state.account_id != state.account_id:
                    raise StorageUnavailable("恢复备份与当前账户身份不一致，当前现场未覆盖。")
            finally:
                current_engine.dispose()
        return RecoverySource(
            str(uuid4()),
            manifest.instance_id,
            manifest.database_version,
            manifest.created_at,
            min(days) if days else manifest.created_at.date(),
            tuple(differences),
            True,
            account_id=account_id,
            preserved_id=preserved.name,
        )
    finally:
        engine.dispose()
