"""
新格式配置与 SQLite 基线；工作单元只承载短事务，不跨外部等待。
"""

import hashlib
import json
import shutil
import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from pathlib import Path
from threading import RLock
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.permissions import restrict_to_current_user
from contracts.errors import StorageUnavailable
from contracts.workbench import Workflow

FORMAT = "trading-workbench"
SCHEMA_VERSION = 1
CONFIG_FILE = "workbench.json"
DATABASE_FILE = "workbench.sqlite3"


class WorkbenchConfiguration(BaseModel):
    """
    本机新格式身份与监听配置；业务参数不写入此文件。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal["trading-workbench"] = Field(description="配置与数据库的新格式身份")
    schema_version: Literal[1] = Field(description="新基线版本，不使用旧数据库迁移链")
    instance_id: UUID = Field(description="配置、数据库和备份共同的实例身份")
    host: Literal["127.0.0.1"] = Field(default="127.0.0.1", description="只允许本机监听")
    port: int = Field(default=8765, ge=1024, le=65535, description="本机管理端口")


class WorkflowRepository:
    """
    工作单元内读取和保存工作流；业务校验由工作流服务负责。
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def get(self, workflow_id: UUID) -> Workflow | None:
        """
        按稳定身份读取当前保存状态；不存在返回 None。
        """
        row = self.connection.execute(
            "SELECT payload FROM workflows WHERE workflow_id = ?", (str(workflow_id),)
        ).fetchone()
        return Workflow.model_validate_json(row[0]) if row else None

    def revision(self, workflow_id: UUID, revision: int) -> Workflow | None:
        """
        按身份读取不可变的历史修订；不存在返回 None。
        """
        row = self.connection.execute(
            "SELECT payload FROM workflow_revisions WHERE workflow_id = ? AND revision = ?",
            (str(workflow_id), revision),
        ).fetchone()
        return Workflow.model_validate_json(row[0]) if row else None

    def list(self, offset: int, limit: int) -> tuple[list[Workflow], int]:
        """
        按稳定身份分页，返回展示成员与全量数量。
        """
        rows = self.connection.execute(
            "SELECT payload FROM workflows ORDER BY workflow_id LIMIT ? OFFSET ?", (limit, offset)
        )
        total = self.connection.execute("SELECT count(*) FROM workflows").fetchone()[0]
        return [Workflow.model_validate_json(row[0]) for row in rows], total

    def insert(self, workflow: Workflow, request_id: UUID) -> None:
        """
        同一事务保存首次工作流和修订；请求身份在库中唯一。
        """
        payload = workflow.model_dump_json()
        self.connection.execute(
            "INSERT INTO workflows VALUES (?, ?, ?)", (str(workflow.workflow_id), str(request_id), payload)
        )
        self.connection.execute(
            "INSERT INTO workflow_revisions VALUES (?, ?, ?)", (str(workflow.workflow_id), workflow.revision, payload)
        )

    def created_by(self, request_id: UUID) -> Workflow | None:
        """
        返回该新建请求的首次修订，后续重命名不改变原请求依据。
        """
        row = self.connection.execute(
            "SELECT r.payload FROM workflows w JOIN workflow_revisions r USING(workflow_id) WHERE w.request_id = ? AND r.revision = 1",
            (str(request_id),),
        ).fetchone()
        return Workflow.model_validate_json(row[0]) if row else None

    def save(self, workflow: Workflow) -> None:
        """
        保存完整新修订并更新当前视图，调用方在同一事务完成冲突检查。
        """
        payload = workflow.model_dump_json()
        self.connection.execute(
            "UPDATE workflows SET payload = ? WHERE workflow_id = ?", (payload, str(workflow.workflow_id))
        )
        self.connection.execute(
            "INSERT INTO workflow_revisions VALUES (?, ?, ?)", (str(workflow.workflow_id), workflow.revision, payload)
        )


class WorkbenchUnitOfWork:
    """
    四块职责共用的短事务；未显式 commit 则回滚。禁止事务中进行外部 I/O。
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.workflows = WorkflowRepository(connection)

    def commit(self) -> None:
        """
        显式可靠提交；失败时调用方须用稳定身份重查，不能假定未提交。
        """
        self.connection.commit()


class WorkbenchStore:
    """
    一个实例持有单库；调用方必须持有数据目录锁，关闭前排空所有使用者。
    """

    def __init__(self, directory: Path, configuration: WorkbenchConfiguration) -> None:
        self.directory = directory
        self.configuration = configuration
        self.connection = sqlite3.connect(directory / DATABASE_FILE, check_same_thread=False, isolation_level=None)
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA synchronous=FULL")
        self._lock = RLock()

    @classmethod
    def open(cls, directory: Path) -> "WorkbenchStore":
        """
        只初始化空目录；读取已有的新库身份，不迁移旧格式。
        """
        files = {path.name for path in directory.iterdir()} - {".trading.lock"}
        if not files:
            config = WorkbenchConfiguration(format=FORMAT, schema_version=SCHEMA_VERSION, instance_id=uuid4())
            with closing(sqlite3.connect(directory / DATABASE_FILE)) as connection:
                connection.executescript(
                    "CREATE TABLE identity (format TEXT NOT NULL, schema_version INTEGER NOT NULL, instance_id TEXT NOT NULL);"
                    "CREATE TABLE workflows (workflow_id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, payload TEXT NOT NULL);"
                    "CREATE TABLE workflow_revisions (workflow_id TEXT NOT NULL REFERENCES workflows(workflow_id), revision INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY (workflow_id, revision));"
                )
                connection.execute(
                    "INSERT INTO identity VALUES (?, ?, ?)", (FORMAT, SCHEMA_VERSION, str(config.instance_id))
                )
                connection.commit()
            (directory / CONFIG_FILE).write_text(config.model_dump_json(indent=2), encoding="utf-8")
        else:
            try:
                if files - {
                    CONFIG_FILE,
                    DATABASE_FILE,
                    f"{DATABASE_FILE}-journal",
                    f"{DATABASE_FILE}-wal",
                    f"{DATABASE_FILE}-shm",
                }:
                    raise ValueError
                config = WorkbenchConfiguration.model_validate_json(
                    (directory / CONFIG_FILE).read_text(encoding="utf-8")
                )
                with closing(
                    sqlite3.connect(f"{(directory / DATABASE_FILE).as_uri()}?mode=ro", uri=True)
                ) as connection:
                    identity = connection.execute("SELECT format, schema_version, instance_id FROM identity").fetchall()
                    if connection.execute("PRAGMA quick_check").fetchone() != ("ok",):
                        raise ValueError
                    for row in connection.execute(
                        "SELECT payload FROM workflow_revisions UNION ALL SELECT payload FROM workflows"
                    ):
                        Workflow.model_validate_json(row[0])
                if identity != [(FORMAT, SCHEMA_VERSION, str(config.instance_id))]:
                    raise ValueError
            except (OSError, ValueError, sqlite3.Error):
                raise StorageUnavailable(
                    "拒绝旧格式、身份不匹配或不完整的新目录；请保留原件并选择独立空目录。"
                ) from None
        return cls(directory, config)

    def backup_to(self, destination: Path) -> None:
        """
        向全新备份目录写一致 SQLite 副本和显式身份清单；不覆盖现有文件。
        """
        if destination.exists():
            raise StorageUnavailable("备份目标必须是尚不存在的新目录。")
        destination.mkdir(parents=True)
        restrict_to_current_user(destination)
        with self._lock:
            with closing(sqlite3.connect(destination / DATABASE_FILE)) as target:
                self.connection.backup(target)
            shutil.copyfile(self.directory / CONFIG_FILE, destination / CONFIG_FILE)
        manifest = {
            "format": "trading-workbench-backup",
            "schema_version": SCHEMA_VERSION,
            "instance_id": str(self.configuration.instance_id),
            "sha256": {
                name: hashlib.sha256((destination / name).read_bytes()).hexdigest()
                for name in (CONFIG_FILE, DATABASE_FILE)
            },
        }
        (destination / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def restore_to(cls, backup: Path, destination: Path) -> None:
        """
        校验新格式备份后只恢复到新目录，不改写现有现场；运行恢复须重新装配。
        """
        try:
            manifest = json.loads((backup / "manifest.json").read_text(encoding="utf-8"))
            config = WorkbenchConfiguration.model_validate_json((backup / CONFIG_FILE).read_text(encoding="utf-8"))
            if (
                manifest["format"] != "trading-workbench-backup"
                or manifest["schema_version"] != SCHEMA_VERSION
                or manifest["instance_id"] != str(config.instance_id)
            ):
                raise ValueError
            for name in (CONFIG_FILE, DATABASE_FILE):
                if hashlib.sha256((backup / name).read_bytes()).hexdigest() != manifest["sha256"][name]:
                    raise ValueError
            with closing(sqlite3.connect(f"{(backup / DATABASE_FILE).as_uri()}?mode=ro", uri=True)) as connection:
                if connection.execute("SELECT * FROM identity").fetchall() != [
                    (FORMAT, SCHEMA_VERSION, str(config.instance_id))
                ] or connection.execute("PRAGMA quick_check").fetchone() != ("ok",):
                    raise ValueError
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
            raise StorageUnavailable("拒绝旧格式、损坏或身份不匹配的备份；原件保持不变。") from None
        if destination.exists():
            raise StorageUnavailable("恢复目标必须是尚不存在的新目录，不能覆盖现有现场。")
        destination.mkdir(parents=True)
        restrict_to_current_user(destination)
        for name in (CONFIG_FILE, DATABASE_FILE):
            shutil.copyfile(backup / name, destination / name)

    @contextmanager
    def transaction(self) -> Generator[WorkbenchUnitOfWork]:
        """
        串行短事务工作单元，提交/回滚后释放；网络或终端等待必须放在其外。
        """
        with self._lock:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                yield WorkbenchUnitOfWork(self.connection)
            except sqlite3.Error:
                raise StorageUnavailable("新库操作失败，请按原请求身份核对结果后重试。") from None
            finally:
                self.connection.rollback()

    def close(self) -> None:
        """
        关闭实际数据库连接；只由生命周期在所有使用者退出后调用。
        """
        self.connection.close()
