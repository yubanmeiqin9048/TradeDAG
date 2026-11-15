"""
停机一致备份与恢复；所有调用者必须持有同一个数据目录锁。
"""

import hashlib
import json
import os
import shutil
import sqlite3
import tomllib
from contextlib import closing
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from trading.config import Settings, StartupError
from trading.models import BusinessSettings, RecoveryRecord, TradingPause
from trading.permissions import restrict_to_current_user

GUARD_NAME = "maintenance.json"


class BackupManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format_version: int = Field(default=1, ge=1, le=1)
    program_version: str
    database_revision: str
    config_version: int = Field(ge=1, le=1)
    created_at: str
    config_path: str
    config_present: bool
    files: dict[str, dict[str, str | int]]


def guard_path(data_dir: Path) -> Path:
    return data_dir / GUARD_NAME


def check_guard(data_dir: Path) -> None:
    if guard_path(data_dir).exists():
        raise StartupError("上次迁移或恢复未完成，请保留现场并使用停机恢复入口处理。")


def write_guard(data_dir: Path, operation: str, backup: Path | None = None) -> None:
    path = guard_path(data_dir)
    with path.open("w", encoding="utf-8") as stream:
        restrict_to_current_user(path)
        json.dump(
            {
                "operation": operation,
                "created_at": datetime.now(UTC).isoformat(),
                "backup": str(backup) if backup else None,
                "message": "维护未完成，禁止普通启动；请保留现场及备份。",
            },
            stream,
            ensure_ascii=False,
        )
        stream.flush()
        os.fsync(stream.fileno())


def file_digest(path: Path) -> dict[str, str | int]:
    return {
        "size": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def database_revision(path: Path) -> str:
    with closing(
        sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    ) as connection:
        if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise StartupError("数据库完整性校验失败，请保留现场。")
        rows = connection.execute("SELECT version_num FROM alembic_version").fetchall()
        if len(rows) != 1:
            raise StartupError("数据库版本不受支持。")
        return str(rows[0][0])


def configuration_path(settings: Settings) -> Path:
    return settings.config_file or settings.data_dir / "config.toml"


def configuration_version(path: Path) -> int:
    if not path.exists():
        return 1
    values = tomllib.loads(path.read_text(encoding="utf-8"))
    if (
        values.get("config_version", 1) != 1
        or "data_dir" in values
        or "config_file" in values
    ):
        raise StartupError("本机配置版本不受支持或试图重定向目录。")
    Settings.model_validate({**values, "data_dir": path.parent})
    return 1


def create_backup(
    settings: Settings, data_dir: Path, *, prefix: str = "backup"
) -> Path:
    database = data_dir / "trading.sqlite3"
    if not database.is_file():
        raise StartupError("数据库不存在，不能创建一致备份。")
    revision = database_revision(database)
    config = configuration_path(settings)
    config_version = configuration_version(config)
    backup = (
        data_dir
        / "backups"
        / f"{prefix}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}-{uuid4().hex[:8]}"
    )
    backup.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    restrict_to_current_user(backup.parent)
    backup.mkdir(mode=0o700)
    restrict_to_current_user(backup)
    with closing(
        sqlite3.connect(f"file:{database.as_posix()}?mode=ro", uri=True)
    ) as source:
        with closing(sqlite3.connect(backup / "trading.sqlite3")) as destination:
            source.backup(destination)
    if database_revision(backup / "trading.sqlite3") != revision:
        raise StartupError("备份数据库版本校验失败。")
    names = ["trading.sqlite3"]
    if config.is_file():
        shutil.copyfile(config, backup / "config.toml")
        names.append("config.toml")
    for name in names:
        restrict_to_current_user(backup / name)
    manifest = BackupManifest(
        program_version=version("local-trading"),
        database_revision=revision,
        config_version=config_version,
        created_at=datetime.now(UTC).isoformat(),
        config_path=str(config.resolve()),
        config_present=config.is_file(),
        files={name: file_digest(backup / name) for name in names},
    )
    path = backup / "manifest.json"
    path.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    restrict_to_current_user(path)
    return backup


def validate_backup(backup: Path, expected: str) -> BackupManifest:
    manifest = BackupManifest.model_validate_json(
        (backup / "manifest.json").read_text(encoding="utf-8")
    )
    if manifest.database_revision != expected or manifest.program_version != version(
        "local-trading"
    ):
        raise StartupError("备份版本不兼容，禁止隐式升级或反向迁移。")
    names = (
        {"trading.sqlite3", "config.toml"}
        if manifest.config_present
        else {"trading.sqlite3"}
    )
    if set(manifest.files) != names:
        raise StartupError("备份清单不完整。")
    for name in names:
        if file_digest(backup / name) != manifest.files[name]:
            raise StartupError("备份文件哈希或大小校验失败。")
    if database_revision(backup / "trading.sqlite3") != expected:
        raise StartupError("备份数据库版本不兼容。")
    if manifest.config_present:
        configuration_version(backup / "config.toml")
    datetime.fromisoformat(manifest.created_at)
    return manifest


def recovery_differences(restored: Path, preserved: Path) -> list[dict[str, object]]:
    differences: list[dict[str, object]] = []
    with (
        closing(sqlite3.connect(restored)) as old,
        closing(sqlite3.connect(preserved)) as current,
    ):
        old.row_factory = current.row_factory = sqlite3.Row
        for table, keys in (
            ("trade_orders", ("order_id",)),
            ("trade_fills", ("trading_date", "contract_no", "trade_id")),
            ("pool_position_ledger", ("pool_id", "stock_code")),
            ("external_account_fills", ("trading_date", "contract_no", "trade_id")),
        ):
            before = {
                tuple(row[key] for key in keys): dict(row)
                for row in old.execute(f"SELECT * FROM {table}")
            }
            for row in current.execute(f"SELECT * FROM {table}"):
                value = dict(row)
                key = tuple(row[name] for name in keys)
                if before.get(key) != value:
                    differences.append(
                        {"table": table, "identity": list(key), "evidence": value}
                    )
    return differences


def preserve_forensic(settings: Settings, data_dir: Path) -> Path:
    preserved = data_dir / "backups" / f"before-restore-forensic-{uuid4().hex}"
    preserved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    restrict_to_current_user(preserved.parent)
    preserved.mkdir(mode=0o700)
    restrict_to_current_user(preserved)
    files = {}
    for name in (
        "trading.sqlite3",
        "trading.sqlite3-wal",
        "trading.sqlite3-shm",
        GUARD_NAME,
    ):
        path = data_dir / name
        if path.is_file():
            shutil.copyfile(path, preserved / name)
            restrict_to_current_user(preserved / name)
            files[name] = file_digest(preserved / name)
    config = configuration_path(settings)
    if config.is_file():
        shutil.copyfile(config, preserved / "config.toml")
        restrict_to_current_user(preserved / "config.toml")
        files["config.toml"] = file_digest(preserved / "config.toml")
    (preserved / "forensic.json").write_text(
        json.dumps(
            {
                "files": files,
                "config_present": config.is_file(),
                "config_path": str(config.resolve()),
                "message": (
                    "当前数据无法生成一致快照，仅保留停机原始现场，不作为可恢复备份。"
                ),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    restrict_to_current_user(preserved / "forensic.json")
    return preserved


def install_backup(
    settings: Settings, data_dir: Path, backup: Path, expected: str
) -> Path:
    manifest = validate_backup(backup, expected)
    if Path(manifest.config_path).resolve() != configuration_path(settings).resolve():
        raise StartupError(
            "备份使用的本机配置路径与当前选择不符，请显式选择原配置路径。"
        )
    try:
        preserved = create_backup(settings, data_dir, prefix="before-restore")
        differences = recovery_differences(
            backup / "trading.sqlite3", preserved / "trading.sqlite3"
        )
    except Exception:
        preserved = preserve_forensic(settings, data_dir)
        differences = [
            {
                "table": "unreadable_current",
                "identity": ["current-evidence"],
                "evidence": {
                    "message": "恢复前现场无法可靠读取，须人工补齐历史交易及股池归属。"
                },
            }
        ]
    staging = data_dir / f"restore-{uuid4().hex}.sqlite3"
    staging.touch(mode=0o600, exist_ok=False)
    restrict_to_current_user(staging)
    shutil.copyfile(backup / "trading.sqlite3", staging)
    from sqlalchemy import create_engine

    restored_engine = create_engine(f"sqlite:///{staging}")
    try:
        with Session(restored_engine) as session:
            business = session.get_one(BusinessSettings, 1)
            business.auto_buy = business.auto_sell = False
            session.add(
                RecoveryRecord(
                    recovery_id=str(uuid4()),
                    backup_path=str(backup.resolve()),
                    backup_hash=str(file_digest(backup / "manifest.json")["sha256"]),
                    backup_created_at=manifest.created_at,
                    preserved_backup=str(preserved),
                    differences=json.dumps(differences, ensure_ascii=False),
                    status="pending",
                    created_at=datetime.now(UTC).isoformat(),
                )
            )
            session.merge(
                TradingPause(
                    scope="account",
                    message="已恢复旧备份；须补核备份后交易及股池归属，账户总持仓一致不足以恢复。",
                    updated_at=datetime.now(UTC).isoformat(),
                )
            )
            session.commit()
    finally:
        restored_engine.dispose()
    database_revision(staging)
    database = data_dir / "trading.sqlite3"
    for suffix in ("-wal", "-shm"):
        database.with_name(database.name + suffix).unlink(missing_ok=True)
    os.replace(staging, database)
    config = configuration_path(settings)
    if manifest.config_present:
        config.parent.mkdir(parents=True, exist_ok=True)
        temp_config = config.with_name(f"{config.name}.{uuid4().hex}.tmp")
        temp_config.touch(mode=0o600, exist_ok=False)
        restrict_to_current_user(temp_config)
        shutil.copyfile(backup / "config.toml", temp_config)
        os.replace(temp_config, config)
    else:
        config.unlink(missing_ok=True)
    return preserved
