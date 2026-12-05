"""
纯内存 SQLite 工作单元替身；供单元测试在 I/O 边界跳过磁盘建库与落盘同步。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from threading import RLock

from storage.account_state import initialize_account_state
from storage.workbench_revisions import ChangeTopic, change_revisions


class MemoryUnitOfWork:
    """
    基于单连接内存 SQLite 的 UnitOfWork 实现；以可重入锁串行化读写并保持事务原子性。
    """

    def __init__(
        self,
        schema: Callable[[sqlite3.Connection], None] | None = None,
        *,
        on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = None,
        include_account_state: bool = True,
    ) -> None:
        self._lock = RLock()
        self._conn = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys=ON")
        self.on_change = on_change
        with self.write() as tx:
            if include_account_state:
                initialize_account_state(tx)
            if schema is not None:
                schema(tx)

    @contextmanager
    def write(self) -> Generator[sqlite3.Connection]:
        """
        取得写锁并开启 IMMEDIATE 事务；正常退出提交，异常回滚。
        """
        change = self.on_change
        topics: tuple[ChangeTopic, ...] = ()
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                before = change_revisions(self._conn) if change is not None else {}
                yield self._conn
                after = change_revisions(self._conn) if change is not None else {}
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            if change is not None:
                topics = tuple(topic for topic, revision in after.items() if revision != before[topic])
        if change is not None and topics:
            change(topics)

    @contextmanager
    def read(self) -> Generator[sqlite3.Connection]:
        """
        取得读锁并提供只读快照；退出后结束只读事务。
        """
        with self._lock:
            nested = self._conn.in_transaction
            if not nested:
                self._conn.execute("PRAGMA query_only=ON")
                self._conn.execute("BEGIN")
            try:
                yield self._conn
            finally:
                if not nested:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                    self._conn.execute("PRAGMA query_only=OFF")

    def close(self) -> None:
        """
        关闭底层内存数据库连接。
        """
        with self._lock:
            self._conn.close()
