"""
纯内存 SQLite 工作单元替身；与 WorkbenchDatabase 共用同一显式存储登记及受限短事务运行时。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from threading import Condition
from uuid import uuid4

from contracts.runtime import ReadTx, WriteTx
from storage.change_tracking import ChangeTopic
from storage.registry import install_all
from storage.tx import run_read_tx, run_write_tx


class MemoryUnitOfWork:
    """
    基于共享缓存内存 SQLite 的 UnitOfWork 实现；支持多读并发与独占写串行，与生产库保持一致的受限短事务语义。
    """

    def __init__(
        self,
        extra_schema: Callable[[sqlite3.Connection], None] | None = None,
        *,
        on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = None,
    ) -> None:
        self._uri = f"file:trading_mem_{uuid4().hex}?mode=memory&cache=shared"
        self._cond = Condition()
        self._readers = 0
        self._writer = False
        self._keeper = sqlite3.connect(self._uri, uri=True, isolation_level=None, check_same_thread=False)
        self._keeper.execute("PRAGMA foreign_keys=ON")
        self.on_change = on_change
        self._acquire_write()
        try:
            self._keeper.execute("BEGIN IMMEDIATE")
            try:
                install_all(self._keeper)
                if extra_schema is not None:
                    extra_schema(self._keeper)
                self._keeper.execute("COMMIT")
            except BaseException:
                if self._keeper.in_transaction:
                    self._keeper.execute("ROLLBACK")
                raise
        finally:
            self._release_write()

    def _acquire_read(self) -> None:
        with self._cond:
            while self._writer:
                self._cond.wait()
            self._readers += 1

    def _release_read(self) -> None:
        with self._cond:
            self._readers -= 1
            if self._readers == 0:
                self._cond.notify_all()

    def _acquire_write(self) -> None:
        with self._cond:
            while self._writer or self._readers > 0:
                self._cond.wait()
            self._writer = True

    def _release_write(self) -> None:
        with self._cond:
            self._writer = False
            self._cond.notify_all()

    @contextmanager
    def write(self) -> Generator[WriteTx]:
        """
        取得独占写权并开启受限写事务；正常退出提交并释放锁后发布变化主题，异常回滚，禁止同调用链隐式嵌套。
        """

        def open_conn() -> sqlite3.Connection:
            self._acquire_write()
            try:
                conn = sqlite3.connect(self._uri, uri=True, isolation_level=None)
                conn.execute("PRAGMA foreign_keys=ON")
                return conn
            except BaseException:
                self._release_write()
                raise

        def close_conn(conn: sqlite3.Connection) -> None:
            try:
                conn.close()
            finally:
                self._release_write()

        with run_write_tx(open_conn, close_conn, on_change=self.on_change) as tx:
            yield tx

    @contextmanager
    def read(self) -> Generator[ReadTx]:
        """
        取得共享读权并提供受限只读快照；支持并发线程与协程同时读取，退出后使句柄失效，禁止同调用链隐式嵌套。
        """

        def open_conn() -> sqlite3.Connection:
            self._acquire_read()
            try:
                return sqlite3.connect(self._uri, uri=True, isolation_level=None)
            except BaseException:
                self._release_read()
                raise

        def close_conn(conn: sqlite3.Connection) -> None:
            try:
                conn.close()
            finally:
                self._release_read()

        with run_read_tx(open_conn, close_conn, query_only=True) as tx:
            yield tx

    def close(self) -> None:
        """
        关闭底层内存数据库保活连接以释放内存库资源。
        """
        self._acquire_write()
        try:
            self._keeper.close()
        finally:
            self._release_write()
