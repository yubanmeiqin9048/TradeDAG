"""
新工作台单库基线。初始化与重开分离，绝不调用旧迁移或修复未知格式。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID, uuid4

from .account_state import initialize_account_state, install_resource_triggers
from .workbench_revisions import ChangeTopic, change_revisions, install_change_tracking

CONFIG_FORMAT = "trading.workbench.config/1"
BACKUP_FORMAT = "trading.workbench.backup/1"
DATABASE_NAME = "workbench.sqlite3"
CONFIG_NAME = "workbench.json"
APPLICATION_ID = 0x54574231
SCHEMA_VERSION = 3


class FormatError(ValueError):
    """
    目录未初始化、身份不配对或格式不受支持；调用方不得自动重建。
    """


def _verify_identity(connection: sqlite3.Connection, store_id: UUID, version: int = SCHEMA_VERSION) -> None:
    if (
        connection.execute("PRAGMA application_id").fetchone() != (APPLICATION_ID,)
        or connection.execute("PRAGMA user_version").fetchone() != (version,)
        or connection.execute("SELECT store_id FROM workbench_identity").fetchall() != [(str(store_id),)]
    ):
        raise FormatError("数据库格式或配对身份不符")


@dataclass(frozen=True)
class WorkbenchDatabase:
    """
    同一隔离目录的本机配置和数据库以 store_id 配对。不持有常驻连接。
    """

    directory: Path
    store_id: UUID
    on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = field(default=None, compare=False, repr=False)

    @classmethod
    def initialize(
        cls, directory: Path, schema: Callable[[sqlite3.Connection], None] | None = None
    ) -> WorkbenchDatabase:
        """
        仅初始化不存在或为空的目录；初始化中断留下的部分文件亦不覆盖。
        """
        directory.mkdir(parents=True, exist_ok=True)
        if any(directory.iterdir()):
            raise FormatError("只能在空目录初始化新工作台")
        store_id = uuid4()
        path = directory / DATABASE_NAME
        path.touch(exist_ok=False)
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
            connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            connection.execute("CREATE TABLE workbench_identity (store_id TEXT PRIMARY KEY NOT NULL)")
            connection.execute("INSERT INTO workbench_identity VALUES (?)", (str(store_id),))
            initialize_account_state(connection)
            if schema is not None:
                schema(connection)
            install_change_tracking(connection)
        with (directory / CONFIG_NAME).open("x", encoding="utf-8") as config:
            json.dump({"format": CONFIG_FORMAT, "store_id": str(store_id)}, config)
        return cls.open(directory)

    @classmethod
    def open(cls, directory: Path, *, upgrade: bool = True) -> WorkbenchDatabase:
        """
        验证双端身份；不创建缺失文件，不根据文件名推断格式。
        以可写连接打开，使崩溃残留的 hot journal 在校验前被回滚；只读连接无法回滚而会误报格式无效。
        """
        try:
            config = json.loads((directory / CONFIG_NAME).read_text(encoding="utf-8"))
            if config["format"] != CONFIG_FORMAT:
                raise ValueError
            store_id = UUID(config["store_id"])
            uri = (directory / DATABASE_NAME).resolve().as_uri()
            with closing(sqlite3.connect(f"{uri}?mode=rw", uri=True)) as connection:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version in (1, 2) and upgrade:
                    with connection:
                        connection.execute("BEGIN IMMEDIATE")
                        _verify_identity(connection, store_id, version)
                        if version == 1:
                            initialize_account_state(connection)
                            install_resource_triggers(connection)
                        install_change_tracking(connection)
                        connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                    version = SCHEMA_VERSION
                if version not in (1, 2, SCHEMA_VERSION):
                    raise FormatError("未知数据库版本")
                _verify_identity(connection, store_id, version)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.DatabaseError) as exc:
            raise FormatError("配置或数据库的新格式身份无效，拒绝打开") from exc
        return cls(directory.resolve(), store_id)

    @contextmanager
    def write(self) -> Generator[sqlite3.Connection]:
        """
        在校验前取得写入权，正常退出提交；异常回滚。参与方只执行 SQL，不自行提交。
        """
        uri = (self.directory / DATABASE_NAME).as_uri()
        change = self.on_change
        with closing(sqlite3.connect(f"{uri}?mode=rw", uri=True)) as tx, tx:
            tx.execute("PRAGMA foreign_keys=ON")
            tx.execute("PRAGMA synchronous=FULL")
            tx.execute("BEGIN IMMEDIATE")
            _verify_identity(tx, self.store_id)
            before = change_revisions(tx) if change is not None else {}
            yield tx
            after = change_revisions(tx) if change is not None else {}
        if change is not None and (
            topics := tuple(topic for topic, revision in after.items() if revision != before[topic])
        ):
            change(topics)

    @contextmanager
    def read(self) -> Generator[sqlite3.Connection]:
        """
        在同一只读快照内读取多个职责的数据；退出即关闭，不跨外部等待。
        """
        uri = (self.directory / DATABASE_NAME).as_uri()
        with closing(sqlite3.connect(f"{uri}?mode=ro", uri=True)) as tx:
            tx.execute("BEGIN")
            version = tx.execute("PRAGMA user_version").fetchone()[0]
            if version not in (1, 2, SCHEMA_VERSION):
                raise FormatError("未知数据库版本")
            _verify_identity(tx, self.store_id, version)
            yield tx
