"""
初始化和重新打开工作台时都读取存储登记表。不执行旧版迁移，也不修复未知格式。
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from contracts.runtime import ReadTx, WriteTx

from .change_tracking import ChangeTopic
from .tx import run_read_tx, run_write_tx

CONFIG_FORMAT = "trading.workbench.config/3"
BACKUP_FORMAT = "trading.workbench.backup/1"
DATABASE_NAME = "workbench.sqlite3"
CONFIG_NAME = "workbench.json"
APPLICATION_ID = 0x54574231
SCHEMA_VERSION = 23


class FormatError(ValueError):
    """
    目录未初始化、身份不配对或格式不受支持；调用方不得自动重建。
    """


def _verify_identity(connection: sqlite3.Connection, store_id: UUID) -> None:
    from .registry import verify_schema

    (version,) = connection.execute("PRAGMA user_version").fetchone()
    if version != SCHEMA_VERSION:
        raise FormatError(f"数据库版本 {version} 与工作台要求的版本 {SCHEMA_VERSION} 不兼容，拒绝打开")
    if connection.execute("PRAGMA application_id").fetchone() != (APPLICATION_ID,) or connection.execute(
        "SELECT store_id FROM workbench_identity"
    ).fetchall() != [(str(store_id),)]:
        raise FormatError("数据库格式或配对身份不符")
    verify_schema(connection)
    if connection.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
        raise FormatError("数据库完整性校验失败")


@dataclass(frozen=True)
class WorkbenchDatabase:
    """
    同一隔离目录的本机配置和数据库以 store_id 配对。不持有常驻连接，仅向外暴露受限短事务句柄。
    """

    directory: Path
    store_id: UUID
    on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = field(default=None, compare=False, repr=False)
    synchronous: Literal["FULL", "NORMAL", "OFF"] = field(default="FULL", compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.synchronous not in ("FULL", "NORMAL", "OFF"):
            raise ValueError(f"不支持的 SQLite 同步级别：{self.synchronous}")

    @classmethod
    def initialize(cls, directory: Path) -> WorkbenchDatabase:
        """
        仅初始化不存在或为空的目录；按显式存储登记建库后写配置文件并通过 open 校验返回。

        :param directory: 目标隔离数据目录，必须不存在或为空。
        :return: 已通过身份与结构校验的数据库句柄。
        :raises FormatError: 目录非空或初始化失败时抛出。
        """
        directory.mkdir(parents=True, exist_ok=True)
        if any(directory.iterdir()):
            raise FormatError("只能在空目录初始化新工作台")
        from .registry import install_all

        store_id = uuid4()
        path = directory / DATABASE_NAME
        path.touch(exist_ok=False)
        with closing(sqlite3.connect(path, isolation_level=None)) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
                connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                install_all(connection)
                connection.execute("INSERT INTO workbench_identity VALUES (?)", (str(store_id),))
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        with (directory / CONFIG_NAME).open("x", encoding="utf-8") as config:
            json.dump(
                {
                    "format": CONFIG_FORMAT,
                    "store_id": str(store_id),
                    "plugins": {},
                    "capabilities": {},
                },
                config,
            )
        return cls.open(directory)

    @classmethod
    def open(cls, directory: Path) -> WorkbenchDatabase:
        """
        验证双端身份、显式存储登记结构与数据库页完整性；不创建缺失文件，不根据文件名推断格式。
        以可写连接打开，使崩溃残留的 hot journal 在校验前被回滚；只读连接无法回滚而会误报格式无效。

        :param directory: 已初始化的隔离数据目录。
        :return: 通过校验的数据库句柄。
        :raises FormatError: 配置、库身份、存储结构不符或数据库损坏时抛出。
        """
        try:
            config = json.loads((directory / CONFIG_NAME).read_text(encoding="utf-8"))
            if config["format"] != CONFIG_FORMAT:
                raise ValueError
            store_id = UUID(config["store_id"])
            uri = (directory / DATABASE_NAME).resolve().as_uri()
            with closing(sqlite3.connect(f"{uri}?mode=rw", uri=True)) as connection:
                _verify_identity(connection, store_id)
        except FormatError:
            raise
        except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.DatabaseError) as exc:
            raise FormatError("配置或数据库的新格式身份无效，拒绝打开") from exc
        return cls(directory.resolve(), store_id)

    @contextmanager
    def write(self) -> Generator[WriteTx]:
        """
        取得写入权并返回受限写事务句柄；正常退出提交，异常回滚，禁止同调用链隐式嵌套。
        """
        uri = (self.directory / DATABASE_NAME).as_uri()

        def open_conn() -> sqlite3.Connection:
            conn = sqlite3.connect(f"{uri}?mode=rw", uri=True, isolation_level=None)
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute(f"PRAGMA synchronous={self.synchronous}")
            return conn

        with run_write_tx(open_conn, lambda conn: conn.close(), on_change=self.on_change) as tx:
            yield tx

    @contextmanager
    def read(self) -> Generator[ReadTx]:
        """
        在同一只读快照内提供受限只读事务句柄；退出即关闭，禁止同调用链隐式嵌套。
        """
        uri = (self.directory / DATABASE_NAME).as_uri()

        def open_conn() -> sqlite3.Connection:
            return sqlite3.connect(f"{uri}?mode=ro", uri=True, isolation_level=None)

        with run_read_tx(open_conn, lambda conn: conn.close()) as tx:
            yield tx
