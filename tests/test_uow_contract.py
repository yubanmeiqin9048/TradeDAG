"""
受限短事务、显式存储登记与公式目录读取的共享契约测试；生产库与内存工作单元共用同一套语义断言。
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from typing import cast

import pytest
from fastapi.testclient import TestClient

from app.host import open_workbench
from contracts.runtime import ReadTx, TransactionError, UnitOfWork, WriteTx
from factors.builtin_formulas import BUILTIN_FORMULAS
from factors.service import FormulaService
from scheduler.store import WorkflowReferences
from storage._legacy_bridge import legacy_read_conn, legacy_write_conn
from storage.account_state import bump_resource_revision, resource_revision
from storage.change_tracking import TOPICS, ChangeTopic
from storage.database import DATABASE_NAME, FormatError, WorkbenchDatabase
from storage.formulas import FormulaStore
from storage.registry import SCHEMA_COMPONENTS, expected_indexes, expected_tables, expected_triggers
from tests.memory_uow import MemoryUnitOfWork

FORBIDDEN_TX_ATTRS = (
    "commit",
    "rollback",
    "close",
    "execute",
    "executemany",
    "executescript",
    "cursor",
    "conn",
    "connection",
)


def _make_uow(
    kind: str, tmp_path: Path, *, on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = None
) -> tuple[UnitOfWork, Callable[[], None]]:
    if kind == "disk":
        db = replace(WorkbenchDatabase.initialize(tmp_path / "workbench"), synchronous="OFF", on_change=on_change)
        return db, lambda: None
    uow = MemoryUnitOfWork(on_change=on_change)
    return uow, uow.close


@pytest.fixture(params=["memory", "disk"])
def uow_pair(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[tuple[str, UnitOfWork]]:
    uow, close = _make_uow(request.param, tmp_path)
    try:
        yield request.param, uow
    finally:
        close()


def test_tx_hides_raw_connection_and_rejects_readonly_write(uow_pair: tuple[str, UnitOfWork]) -> None:
    _, uow = uow_pair
    store = FormulaStore()

    with uow.read() as rtx:
        assert rtx.read_only is True
        assert not hasattr(rtx, "savepoint")
        for attr in FORBIDDEN_TX_ATTRS:
            assert not hasattr(rtx, attr), f"ReadTx 不应暴露 {attr}"
        assert len(store.list_definitions(rtx)) == len(BUILTIN_FORMULAS)
        with pytest.raises(TransactionError):
            bump_resource_revision(cast(WriteTx, rtx))
        with pytest.raises(TransactionError):
            legacy_write_conn(cast(WriteTx, rtx))
        with pytest.raises(sqlite3.OperationalError):
            legacy_read_conn(rtx).execute("INSERT INTO wb_unit VALUES ('u1','{}',0,'0')")

    with uow.write() as wtx:
        assert wtx.read_only is False
        assert hasattr(wtx, "savepoint")
        for attr in FORBIDDEN_TX_ATTRS:
            assert not hasattr(wtx, attr), f"WriteTx 不应暴露 {attr}"
        assert len(store.list_definitions(wtx)) == len(BUILTIN_FORMULAS)


def test_participant_cannot_commit_or_rollback_outer_transaction(uow_pair: tuple[str, UnitOfWork]) -> None:
    _, uow = uow_pair
    with uow.write() as tx:
        conn = legacy_write_conn(tx)
        conn.execute("INSERT INTO wb_unit VALUES ('u1','{}',0,'100')")
        for attempt in (
            conn.commit,
            conn.rollback,
            lambda: conn.execute("COMMIT"),
            lambda: conn.execute("ROLLBACK"),
            lambda: conn.execute("BEGIN"),
        ):
            with pytest.raises(sqlite3.DatabaseError):
                attempt()
        # 外层事务仍保持活动并能继续写入与正常提交。
        conn.execute("INSERT INTO wb_unit VALUES ('u2','{}',0,'200')")

    with uow.read() as tx:
        ids = [row[0] for row in legacy_read_conn(tx).execute("SELECT id FROM wb_unit ORDER BY id")]
    assert ids == ["u1", "u2"]


def test_closed_tx_cannot_be_reused_after_context_exit(uow_pair: tuple[str, UnitOfWork]) -> None:
    _, uow = uow_pair
    store = FormulaStore()
    captured_read: ReadTx | None = None
    captured_write: WriteTx | None = None

    with uow.read() as rtx:
        captured_read = rtx
    assert captured_read is not None
    with pytest.raises(TransactionError):
        store.list_definitions(captured_read)
    with pytest.raises(TransactionError):
        resource_revision(captured_read)
    with pytest.raises(TransactionError):
        legacy_read_conn(captured_read)

    with uow.write() as wtx:
        captured_write = wtx
    assert captured_write is not None
    with pytest.raises(TransactionError):
        store.list_definitions(captured_write)
    with pytest.raises(TransactionError):
        bump_resource_revision(captured_write)
    with pytest.raises(TransactionError), captured_write.savepoint("after_close"):
        pass


@pytest.mark.parametrize(
    ("outer_mode", "inner_mode"),
    [("read", "read"), ("read", "write"), ("write", "read"), ("write", "write")],
)
def test_same_call_chain_implicit_nesting_is_rejected(
    uow_pair: tuple[str, UnitOfWork], outer_mode: str, inner_mode: str
) -> None:
    _, uow = uow_pair
    outer_cm = uow.read if outer_mode == "read" else uow.write
    inner_cm = uow.read if inner_mode == "read" else uow.write

    with outer_cm() as tx:
        with pytest.raises(TransactionError), inner_cm():
            pass
        # 拒绝隐式嵌套后，外层事务仍保持有效。
        assert resource_revision(tx) == 0


def test_concurrent_threads_and_asyncio_tasks_do_not_trigger_false_nesting(uow_pair: tuple[str, UnitOfWork]) -> None:
    _, uow = uow_pair
    store = FormulaStore()
    barrier = Barrier(2)

    def read_worker(idx: int) -> int:
        barrier.wait(timeout=5)
        with uow.read() as tx:
            return len(store.list_definitions(tx)) + idx

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(read_worker, i) for i in range(2)]
        assert [f.result(timeout=5) for f in futures] == [len(BUILTIN_FORMULAS), len(BUILTIN_FORMULAS) + 1]

    def write_worker(unit_id: str) -> None:
        barrier.wait(timeout=5)
        with uow.write() as tx:
            legacy_write_conn(tx).execute("INSERT INTO wb_unit VALUES (?,'{}',0,'0')", (unit_id,))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write_worker, f"t-{i}") for i in range(2)]
        for f in futures:
            f.result(timeout=5)

    with uow.read() as tx:
        rows = [row[0] for row in legacy_read_conn(tx).execute("SELECT id FROM wb_unit ORDER BY id")]
    assert rows == ["t-0", "t-1"]

    async def async_task(idx: int) -> int:
        with uow.read() as tx:
            await asyncio.sleep(0)
            return len(store.list_definitions(tx)) + idx

    async def run_async() -> list[int]:
        return list(await asyncio.gather(async_task(0), async_task(1)))

    assert asyncio.run(run_async()) == [len(BUILTIN_FORMULAS), len(BUILTIN_FORMULAS) + 1]


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_exception_rolls_back_data_resource_revision_and_notifications(kind: str, tmp_path: Path) -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow, close = _make_uow(kind, tmp_path, on_change=published.append)
    try:
        with pytest.raises(RuntimeError), uow.write() as tx:
            legacy_write_conn(tx).execute("INSERT INTO wb_unit VALUES ('u1','{}',0,'10')")
            bump_resource_revision(tx)
            raise RuntimeError("boom")
        assert published == []
        with uow.read() as tx:
            assert resource_revision(tx) == 0
            assert legacy_read_conn(tx).execute("SELECT count(*) FROM wb_unit").fetchone() == (0,)
    finally:
        close()


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_savepoint_partial_rollback_reverts_data_revision_and_notifications(kind: str, tmp_path: Path) -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow, close = _make_uow(kind, tmp_path, on_change=published.append)
    try:
        with uow.write() as tx:
            with pytest.raises(TransactionError), tx.savepoint("bad name; DROP TABLE wb_unit"):
                pass
            legacy_write_conn(tx).execute("INSERT INTO ex_plan VALUES ('p1','plan-body')")
            with pytest.raises(ValueError), tx.savepoint("revert_account_and_formula"):
                conn = legacy_write_conn(tx)
                conn.execute("INSERT INTO wb_unit VALUES ('u-reverted','{}',0,'50')")
                conn.execute("INSERT INTO formula_definition VALUES ('f-reverted', X'7B7D')")
                conn.execute("INSERT INTO wb_collection VALUES (1, NULL, NULL, NULL, 'reverted')")
                bump_resource_revision(tx)
                assert resource_revision(tx) == 1
                raise ValueError("partial rollback")
            assert resource_revision(tx) == 0
            with tx.savepoint("keep_workflow"):
                legacy_write_conn(tx).execute("INSERT INTO wf_workflows VALUES ('w1','r1','{}')")

        assert published == [("plans", "workflows")]
        with uow.read() as tx:
            conn = legacy_read_conn(tx)
            assert resource_revision(tx) == 0
            assert conn.execute("SELECT id FROM ex_plan").fetchall() == [("p1",)]
            assert conn.execute("SELECT id FROM wf_workflows").fetchall() == [("w1",)]
            assert conn.execute("SELECT id FROM wb_unit").fetchall() == []
            assert conn.execute("SELECT id FROM formula_definition WHERE id='f-reverted'").fetchall() == []
            assert conn.execute("SELECT count(*) FROM wb_collection").fetchone() == (0,)
    finally:
        close()


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_all_seven_topics_suppress_noops_and_publish_readable_state_after_commit(kind: str, tmp_path: Path) -> None:
    observed: list[tuple[tuple[ChangeTopic, ...], int]] = []
    uow_ref: list[UnitOfWork] = []

    def on_change(topics: tuple[ChangeTopic, ...]) -> None:
        with uow_ref[0].read() as tx:
            unit_count = legacy_read_conn(tx).execute("SELECT count(*) FROM wb_unit").fetchone()[0]
        observed.append((topics, unit_count))

    uow, close = _make_uow(kind, tmp_path, on_change=on_change)
    uow_ref.append(uow)
    try:
        with uow.write() as tx:
            conn = legacy_write_conn(tx)
            conn.execute("INSERT INTO wb_unit VALUES ('u1','{}',0,'10')")
            conn.execute("INSERT INTO ex_plan VALUES ('p1','v1')")
            conn.execute("""INSERT INTO ex_order VALUES ('o1','{"plan_id":"p1"}')""")
            conn.execute("""INSERT INTO ex_batch VALUES ('b1','{"run_id":"r1"}')""")
            conn.execute("INSERT INTO wf_workflows VALUES ('w1','rev1','{}')")
            conn.execute("INSERT INTO formula_definition VALUES ('f1', X'7B7D')")
            conn.execute("INSERT INTO wb_collection VALUES (1, NULL, NULL, NULL, 'init')")

        assert len(observed) == 1
        assert observed[0] == (TOPICS, 1)

        # 原值覆盖（无实质变更）不应发出任何主题通知。
        with uow.write() as tx:
            conn = legacy_write_conn(tx)
            conn.execute("UPDATE wb_unit SET config=config, archived=archived, cash=cash")
            conn.execute("UPDATE ex_plan SET body=body")
            conn.execute("UPDATE ex_order SET body=body")
            conn.execute("UPDATE ex_batch SET body=body")
            conn.execute("UPDATE wf_workflows SET revision=revision, data=data")
            conn.execute("UPDATE formula_definition SET body=body")
            conn.execute("UPDATE wb_collection SET reason=reason")
            conn.execute("UPDATE wb_unit SET cash='99' WHERE id='missing'")

        assert len(observed) == 1
    finally:
        close()


def test_registry_drives_initialization_and_open_format_verification(tmp_path: Path) -> None:
    assert SCHEMA_COMPONENTS
    db = WorkbenchDatabase.initialize(tmp_path / "live")
    with sqlite3.connect(db.directory / DATABASE_NAME) as conn:
        tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        }
        indexes = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_autoindex_%'"
            )
        }
        triggers = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    assert tables == expected_tables()
    assert indexes == expected_indexes()
    assert triggers == expected_triggers()
    assert WorkbenchDatabase.open(db.directory).store_id == db.store_id

    for name, sql in (
        ("missing_trigger", "DROP TRIGGER formula_definition_change_insert"),
        ("missing_index", "DROP INDEX ex_one_order"),
        ("missing_table", "DROP TABLE formula_preset"),
        ("unexpected_table", "CREATE TABLE stray_table(id TEXT PRIMARY KEY)"),
    ):
        case_dir = tmp_path / name
        WorkbenchDatabase.initialize(case_dir)
        with sqlite3.connect(case_dir / DATABASE_NAME) as conn:
            conn.execute(sql)
        before = {p.name: p.read_bytes() for p in case_dir.iterdir()}
        with pytest.raises(FormatError):
            WorkbenchDatabase.open(case_dir)
        assert {p.name: p.read_bytes() for p in case_dir.iterdir()} == before


def test_formula_catalog_vertical_slice_through_store_service_and_workbench(tmp_path: Path) -> None:
    expected_ids = tuple(sorted(d.formula_id for d in BUILTIN_FORMULAS))

    mem = MemoryUnitOfWork()
    try:
        service = FormulaService(mem, WorkflowReferences(), FormulaStore())
        listed = service.list_formulas()
        assert tuple(d.formula_id for d in listed) == expected_ids
    finally:
        mem.close()

    with (
        open_workbench(tmp_path / "wb", port=9001, plugins=(), synchronous="OFF") as app,
        TestClient(app, base_url="http://127.0.0.1:9001", client=("127.0.0.1", 3214)) as http,
    ):
        reply = http.get("/api/workbench/formulas", params={"offset": 0, "limit": 50})
        assert reply.status_code == 200
        payload = reply.json()
        assert payload["total"] == len(BUILTIN_FORMULAS)
        assert tuple(item["formula_id"] for item in payload["items"]) == expected_ids
