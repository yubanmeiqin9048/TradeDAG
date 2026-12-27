from __future__ import annotations

import re
import sqlite3
from asyncio import Task, current_task
from collections.abc import Callable, Generator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from sqlite3 import Connection
from threading import local
from time import monotonic_ns

from tradedag_sdk import logger

from tradedag.kernel.tx import ReadTx, TransactionError, WriteTx
from tradedag.kernel.types import CHANGE_TOPICS as TOPICS
from tradedag.kernel.types import ChangeTopic

_SAVEPOINT_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class ChangeRule:
    """
    单张持久化表对应的变更主题触发规则。
    """

    table: str
    columns: tuple[str, ...]
    topics: tuple[ChangeTopic, ...]


def trigger_names_for(rules: tuple[ChangeRule, ...]) -> tuple[str, ...]:
    """
    返回给定规则集应安装的全部变更跟踪触发器名称。

    :param rules: 业务存储登记的变更规则。
    :return: 按 INSERT、UPDATE、DELETE 顺序排列的触发器名称元组。
    """
    return tuple(f"{rule.table}_change_{event}" for rule in rules for event in ("insert", "update", "delete"))


def install_change_table(conn: Connection) -> None:
    """
    在新库初始化事务内创建主题版本表并写入全部 9 类主题的初始版本 0。

    :param conn: 初始化事务内的底层 SQLite 连接。
    """
    conn.execute("CREATE TABLE wb_change_revision(topic TEXT PRIMARY KEY, value INTEGER NOT NULL)")
    conn.executemany("INSERT INTO wb_change_revision VALUES (?,0)", ((topic,) for topic in TOPICS))


def install_change_triggers(conn: Connection, rules: tuple[ChangeRule, ...]) -> None:
    """
    在全部业务表建好后，按规则集安装变更主题触发器；原值覆盖不推进版本。

    :param conn: 初始化事务内的底层 SQLite 连接。
    :param rules: 业务存储登记的变更规则集合。
    """
    for rule in rules:
        if len(rule.topics) == 1:
            where = f"topic='{rule.topics[0]}'"
        else:
            joined = ",".join(f"'{topic}'" for topic in rule.topics)
            where = f"topic IN ({joined})"
        update_condition = " OR ".join(f"NEW.{column} IS NOT OLD.{column}" for column in rule.columns)
        for event, condition in (("INSERT", "1"), ("UPDATE", update_condition), ("DELETE", "1")):
            conn.execute(
                f"CREATE TRIGGER {rule.table}_change_{event.lower()} AFTER {event} ON {rule.table} WHEN {condition} "
                f"BEGIN UPDATE wb_change_revision SET value=value+1 WHERE {where}; END"
            )


def change_revisions(conn: Connection) -> dict[ChangeTopic, int]:
    """
    返回当前事务可见的各查询主题版本。

    :param conn: 当前事务内的底层 SQLite 连接。
    :return: 主题到整数版本号的映射。
    """
    return dict(conn.execute("SELECT topic, value FROM wb_change_revision"))


@contextmanager
def track_changes(conn: Connection) -> Generator[list[ChangeTopic]]:
    """
    在单次写事务内对比事务前后的主题版本；回滚与 SAVEPOINT 局部回滚由 SQLite 原生撤销版本变化。

    :param conn: 已开启写事务的底层 SQLite 连接。
    :return: 正常退出时填充好的有序变化主题列表，供调用方在事务提交后发布。
    """
    before = change_revisions(conn)
    changed: list[ChangeTopic] = []
    yield changed
    after = change_revisions(conn)
    changed.extend(topic for topic in TOPICS if after[topic] != before[topic])


def _transaction_owner() -> Task[object] | None:
    try:
        return current_task()
    except RuntimeError:
        return None


class _ThreadTaskTransactions(local):
    def __init__(self) -> None:
        self.owners: set[Task[object] | None] = set()

    def claim(self) -> Task[object] | None:
        owner = _transaction_owner()
        if owner in self.owners:
            raise TransactionError("同一调用链已持有活动事务，禁止隐式嵌套")
        self.owners.add(owner)
        return owner

    def release(self, owner: Task[object] | None) -> None:
        self.owners.remove(owner)


_active_transactions = _ThreadTaskTransactions()


@contextmanager
def _claim_transaction() -> Generator[None]:
    owner = _active_transactions.claim()
    try:
        yield
    finally:
        _active_transactions.release(owner)


def _deny_transaction_control(
    action: int, arg1: str | None, arg2: str | None, dbname: str | None, source: str | None
) -> int:
    if action == sqlite3.SQLITE_TRANSACTION:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class _ReadTx:
    __slots__ = ("_active", "_conn")

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._active = True

    @property
    def read_only(self) -> bool:
        return True

    def _close(self) -> None:
        self._active = False


class _WriteTx(_ReadTx):
    __slots__ = ("_sp_seq",)

    def __init__(self, conn: sqlite3.Connection) -> None:
        super().__init__(conn)
        self._sp_seq = 0

    @property
    def read_only(self) -> bool:
        return False

    @contextmanager
    def savepoint(self, name: str) -> Generator[None]:
        if not self._active:
            raise TransactionError("事务已结束，不能创建保存点")
        if not _SAVEPOINT_NAME_RE.fullmatch(name):
            raise TransactionError(f"非法保存点名称：{name}")
        self._sp_seq += 1
        sp = f"sp_{self._sp_seq}_{name}"
        self._conn.execute(f"SAVEPOINT {sp}")
        try:
            yield
        except BaseException:
            if self._active:
                self._conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                self._conn.execute(f"RELEASE SAVEPOINT {sp}")
            raise
        else:
            if not self._active:
                raise TransactionError("事务已结束，不能释放保存点")
            self._conn.execute(f"RELEASE SAVEPOINT {sp}")


def read_conn(tx: ReadTx) -> sqlite3.Connection:
    """
    仅限各域私有 `_sql.py` 与存储基础设施提取活动只读或可写事务对应的 SQLite 连接。

    :param tx: 调用方传入的受限事务句柄。
    :return: 当前活动事务持有的底层 SQLite 连接。
    :raises TransactionError: 事务句柄无效或事务已结束时抛出。
    """
    if not isinstance(tx, _ReadTx):
        raise TransactionError("无效的事务句柄")
    if not tx._active:
        raise TransactionError("事务已结束，不能继续读取")
    return tx._conn


def write_conn(tx: WriteTx) -> sqlite3.Connection:
    """
    仅限各域私有 `_sql.py` 与存储基础设施提取活动写事务对应的 SQLite 连接；拒绝只读事务与失效事务。

    :param tx: 调用方传入的受限写事务句柄。
    :return: 当前活动写事务持有的底层 SQLite 连接。
    :raises TransactionError: 传入只读事务、无效句柄或已结束事务时抛出。
    """
    if not isinstance(tx, _WriteTx):
        if isinstance(tx, _ReadTx):
            raise TransactionError("只读事务禁止执行写入操作")
        raise TransactionError("无效的写事务句柄")
    if not tx._active:
        raise TransactionError("事务已结束，不能继续写入")
    return tx._conn


@contextmanager
def _guarded_tx[TxT: _ReadTx](conn: sqlite3.Connection, tx: TxT) -> Generator[TxT]:
    conn.set_authorizer(_deny_transaction_control)
    try:
        yield tx
    finally:
        tx._close()
        conn.set_authorizer(None)


@contextmanager
def run_read_tx(
    open_conn: Callable[[], sqlite3.Connection],
    close_conn: Callable[[sqlite3.Connection], None],
    *,
    query_only: bool = False,
) -> Generator[ReadTx]:
    """
    以统一契约执行只读短事务：拒绝同调用链隐式嵌套、阻断参与方事务控制并在退出后使句柄失效。

    :param open_conn: 获取只读连接的回调，在嵌套校验通过后才调用。
    :param close_conn: 释放或关闭连接的回调。
    :param query_only: 是否对连接显式切换 PRAGMA query_only（用于单连接内存替身）。
    :return: 活动只读事务句柄。
    :raises TransactionError: 当前调用链已持有活动事务时抛出。
    """
    with _claim_transaction():
        conn = open_conn()
        try:
            if query_only:
                conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            tx = _ReadTx(conn)
            try:
                with _guarded_tx(conn, tx) as guarded:
                    yield guarded
            finally:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                if query_only:
                    conn.execute("PRAGMA query_only=OFF")
        finally:
            close_conn(conn)


@contextmanager
def run_write_tx(
    open_conn: Callable[[], sqlite3.Connection],
    close_conn: Callable[[sqlite3.Connection], None],
    *,
    on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = None,
) -> Generator[WriteTx]:
    """
    以统一契约执行可写短事务：拒绝同调用链隐式嵌套、由外层统一提交/回滚并在提交释放后发布变化主题。

    :param open_conn: 获取可写连接的回调，在嵌套校验通过后才调用。
    :param close_conn: 释放或关闭连接的回调。
    :param on_change: 提交成功后接收受影响主题元组的回调；调用时外层事务已完全结束。
    :return: 活动可写事务句柄。
    :raises TransactionError: 当前调用链已持有活动事务时抛出。
    """
    topics: list[ChangeTopic] = []
    committed = False
    with _claim_transaction():
        started = monotonic_ns()
        phase = "begin"
        conn = open_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            phase = "write"
            tx = _WriteTx(conn)
            try:
                tracker = track_changes(conn) if on_change is not None else nullcontext(topics)
                with tracker as topics, _guarded_tx(conn, tx) as guarded:
                    yield guarded
                phase = "commit"
                conn.execute("COMMIT")
                committed = True
            except BaseException:
                tx._close()
                conn.set_authorizer(None)
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        except sqlite3.DatabaseError:
            logger.exception("transaction.failed", phase=phase, duration_ms=(monotonic_ns() - started) // 1_000_000)
            raise
        finally:
            close_conn(conn)
        elapsed = (monotonic_ns() - started) // 1_000_000
        if elapsed >= 500:
            logger.warning("transaction.slow", duration_ms=elapsed)
    if committed and on_change is not None and topics:
        on_change(tuple(topics))


__all__ = [
    "TOPICS",
    "ChangeRule",
    "_ReadTx",
    "_WriteTx",
    "change_revisions",
    "install_change_table",
    "install_change_triggers",
    "read_conn",
    "run_read_tx",
    "run_write_tx",
    "track_changes",
    "trigger_names_for",
    "write_conn",
]
