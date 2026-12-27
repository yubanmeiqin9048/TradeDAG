from __future__ import annotations

import sqlite3
from collections.abc import Callable, Generator
from contextlib import contextmanager
from threading import Condition
from uuid import uuid4

from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.kernel.types import ChangeTopic
from tradedag.platform.db.schema import SchemaComponent, install_components
from tradedag.platform.db.tx_runtime import run_read_tx, run_write_tx
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS


class MemoryUnitOfWork:
    def __init__(
        self,
        *,
        on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = None,
        components: tuple[SchemaComponent, ...] = ALL_SCHEMA_COMPONENTS,
    ) -> None:
        self._uri = f"file:trading_mem_{uuid4().hex}?mode=memory&cache=shared"
        self._cond = Condition()
        self._readers = 0
        self._writer = False
        self._keeper = sqlite3.connect(self._uri, uri=True, isolation_level=None, check_same_thread=False)
        self._keeper.execute("PRAGMA foreign_keys=ON")
        self.on_change = on_change
        self.components = components
        self._acquire_write()
        try:
            self._keeper.execute("BEGIN IMMEDIATE")
            try:
                install_components(self._keeper, components)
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
        self._acquire_write()
        try:
            self._keeper.close()
        finally:
            self._release_write()
