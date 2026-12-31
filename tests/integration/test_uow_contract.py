from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from typing import cast

import pytest
from fastapi.testclient import TestClient
from tradedag_sdk import Security
from tradedag_sdk.types import PositionKey

from tests.support.memory_uow import MemoryUnitOfWork
from tradedag.formula._sql import FormulaStore
from tradedag.formula.builtins import BUILTIN_FORMULAS
from tradedag.formula.models import Definition
from tradedag.formula.service import FormulaService
from tradedag.kernel.errors import FormatError
from tradedag.kernel.tx import ReadTx, TransactionError, UnitOfWork, WriteTx
from tradedag.kernel.types import ChangeTopic
from tradedag.platform.db import (
    DATABASE_NAME,
    TOPICS,
    WorkbenchDatabase,
    bump_resource_revision,
    expected_indexes,
    expected_tables,
    expected_triggers,
    read_conn,
    resource_revision,
    write_conn,
)
from tradedag.runtime import open_workbench
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading.account._sql import AccountStore
from tradedag.trading.execution._sql import ExecutionStore
from tradedag.trading.ledger._sql import PortfolioStore
from tradedag.trading.models import Batch, FeeRule, Order, Plan, UnitConfig
from tradedag.watchlist._sql import WatchlistRecord, WatchlistStore
from tradedag.workflow import WorkflowReferences
from tradedag.workflow._sql import WorkflowStore
from tradedag.workflow.models import Pricing, TradeRule, Workflow

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)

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


def _sample_plan(plan_id: str) -> Plan:
    return Plan(
        plan_id=plan_id,
        batch_id="b1",
        intent_ids=("i1",),
        main_node_id="n1",
        position=PositionKey("u1", Security("SH", "600001")),
        side="buy",
        limit_price=Decimal("10.00"),
        shares=100,
        estimated_fee=Decimal("5.00"),
        fee_rule=FeeRule(Decimal("0.001"), Decimal(5), Decimal(0), Decimal(0), Decimal("0.00025"), Decimal(5)),
        rule=TradeRule(1, Pricing("counterparty", 1)),
        input_ids=("q1",),
        generated_at=NOW,
        deadline=NOW + timedelta(minutes=3),
        status="pending",
        reason="pending",
    )


def _sample_order(order_id: str, plan_id: str) -> Order:
    return Order(
        order_id=order_id,
        plan_id=plan_id,
        external_order_id=None,
        send_state="possibly_sent",
        acceptance="unknown",
        termination="open",
        cancel_state="none",
        filled_shares=0,
        filled_amount=Decimal(0),
        calculated_fee=Decimal(0),
        reconciliation="needs_evidence",
    )


def _sample_formula(formula_id: str) -> Definition:
    return Definition(
        formula_id=formula_id,
        name="契约公式",
        text="close > 0",
        parameters=(),
        outputs=(),
        archived=False,
    )


def _make_uow(
    kind: str, tmp_path: Path, *, on_change: Callable[[tuple[ChangeTopic, ...]], None] | None = None
) -> tuple[UnitOfWork, Callable[[], None]]:
    if kind == "disk":
        db = replace(
            WorkbenchDatabase.initialize(tmp_path / "workbench", components=ALL_SCHEMA_COMPONENTS),
            synchronous="OFF",
            on_change=on_change,
        )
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
    portfolio = PortfolioStore()

    with uow.read() as rtx:
        assert rtx.read_only is True
        assert not hasattr(rtx, "savepoint")
        for attr in FORBIDDEN_TX_ATTRS:
            assert not hasattr(rtx, attr), f"ReadTx 不应暴露 {attr}"
        assert len(store.list_definitions(rtx)) == len(BUILTIN_FORMULAS)
        with pytest.raises(TransactionError):
            bump_resource_revision(cast(WriteTx, rtx))
        with pytest.raises(TransactionError):
            portfolio.create_unit(cast(WriteTx, rtx), "u1", UnitConfig("甲", 2))
        with pytest.raises(TransactionError):
            write_conn(cast(WriteTx, rtx))
        with pytest.raises(sqlite3.OperationalError):
            read_conn(rtx).execute("INSERT INTO wb_unit VALUES ('u1','{}',0,'0')")

    with uow.write() as wtx:
        assert wtx.read_only is False
        assert hasattr(wtx, "savepoint")
        for attr in FORBIDDEN_TX_ATTRS:
            assert not hasattr(wtx, attr), f"WriteTx 不应暴露 {attr}"
        assert len(store.list_definitions(wtx)) == len(BUILTIN_FORMULAS)


def test_participant_cannot_commit_or_rollback_outer_transaction(uow_pair: tuple[str, UnitOfWork]) -> None:
    _, uow = uow_pair
    portfolio = PortfolioStore()
    with uow.write() as tx:
        portfolio.create_unit(tx, "u1", UnitConfig("甲", 2))
        conn = write_conn(tx)
        for attempt in (
            conn.commit,
            conn.rollback,
            lambda: conn.execute("COMMIT"),
            lambda: conn.execute("ROLLBACK"),
            lambda: conn.execute("BEGIN"),
        ):
            with pytest.raises(sqlite3.DatabaseError):
                attempt()
        portfolio.create_unit(tx, "u2", UnitConfig("乙", 2))

    with uow.read() as tx:
        ids = sorted(unit.unit_id for unit in portfolio.list_units(tx))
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
        read_conn(captured_read)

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
        assert resource_revision(tx) == 0


def test_concurrent_threads_and_asyncio_tasks_do_not_trigger_false_nesting(uow_pair: tuple[str, UnitOfWork]) -> None:
    _, uow = uow_pair
    store = FormulaStore()
    portfolio = PortfolioStore()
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
            portfolio.create_unit(tx, unit_id, UnitConfig(unit_id, 2))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(write_worker, f"t-{i}") for i in range(2)]
        for f in futures:
            f.result(timeout=5)

    with uow.read() as tx:
        rows = sorted(unit.unit_id for unit in portfolio.list_units(tx))
    assert rows == ["t-0", "t-1"]

    async def async_task(idx: int) -> int:
        with uow.read() as tx:
            await asyncio.sleep(0)
            return len(store.list_definitions(tx)) + idx

    async def run_async() -> list[int]:
        return list(await asyncio.gather(async_task(0), async_task(1)))

    assert asyncio.run(run_async()) == [len(BUILTIN_FORMULAS), len(BUILTIN_FORMULAS) + 1]


@pytest.mark.parametrize("parent_active", [True, False], ids=["overlapping-read", "write-after-parent-exit"])
def test_independent_asyncio_task_can_open_transaction_after_creation_inside_read(
    uow_pair: tuple[str, UnitOfWork], parent_active: bool
) -> None:
    _, uow = uow_pair

    async def run() -> int:
        released = asyncio.Event()

        async def child() -> int:
            if parent_active:
                with uow.read() as tx:
                    with pytest.raises(TransactionError), uow.read():
                        pass
                    return resource_revision(tx)
            await released.wait()
            with uow.write() as tx:
                bump_resource_revision(tx)
                return resource_revision(tx)

        with uow.read():
            pending = asyncio.create_task(child())
            if parent_active:
                return await pending
        released.set()
        return await pending

    assert asyncio.run(run()) == (0 if parent_active else 1)


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_exception_rolls_back_data_resource_revision_and_notifications(kind: str, tmp_path: Path) -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow, close = _make_uow(kind, tmp_path, on_change=published.append)
    portfolio = PortfolioStore()
    try:
        with pytest.raises(RuntimeError), uow.write() as tx:
            portfolio.create_unit(tx, "u1", UnitConfig("甲", 2))
            bump_resource_revision(tx)
            raise RuntimeError("boom")
        assert published == []
        with uow.read() as tx:
            assert resource_revision(tx) == 0
            assert portfolio.list_units(tx) == ()
    finally:
        close()


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_savepoint_partial_rollback_reverts_data_revision_and_notifications(kind: str, tmp_path: Path) -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow, close = _make_uow(kind, tmp_path, on_change=published.append)
    exec_store = ExecutionStore()
    portfolio = PortfolioStore()
    formulas = FormulaStore()
    account = AccountStore()
    workflows = WorkflowStore()
    try:
        with uow.write() as tx:
            with pytest.raises(TransactionError), tx.savepoint("bad name; DROP TABLE wb_unit"):
                pass
            exec_store.save_plan(tx, _sample_plan("p1"))
            with pytest.raises(ValueError), tx.savepoint("revert_account_and_formula"):
                portfolio.create_unit(tx, "u-reverted", UnitConfig("撤回单元", 2))
                formulas.save_definition(tx, _sample_formula("f-reverted"))
                account.record_collection_reason(tx, "reverted")
                bump_resource_revision(tx)
                assert resource_revision(tx) == 1
                raise ValueError("partial rollback")
            assert resource_revision(tx) == 0
            with tx.savepoint("keep_workflow"):
                workflows.insert_workflow(
                    tx,
                    Workflow(
                        "w1",
                        "保留工作流",
                        "r1",
                        paused=False,
                        live_authorized=False,
                        simulated_authorized=False,
                        archived=False,
                    ),
                )

        assert published == [("plans", "workflows")]
        with uow.read() as tx:
            assert resource_revision(tx) == 0
            assert exec_store.find_plan(tx, "p1") is not None
            assert workflows.get_workflow(tx, "w1") is not None
            assert portfolio.list_units(tx) == ()
            assert formulas.get_definition(tx, "f-reverted") is None
            assert account.get_coverage(tx).reason is None
    finally:
        close()


@pytest.mark.parametrize("kind", ["memory", "disk"])
def test_all_seven_topics_suppress_noops_and_publish_readable_state_after_commit(kind: str, tmp_path: Path) -> None:
    observed: list[tuple[tuple[ChangeTopic, ...], int]] = []
    uow_ref: list[UnitOfWork] = []
    portfolio = PortfolioStore()
    exec_store = ExecutionStore()
    workflows = WorkflowStore()
    formulas = FormulaStore()
    watchlists = WatchlistStore()
    account = AccountStore()

    def on_change(topics: tuple[ChangeTopic, ...]) -> None:
        with uow_ref[0].read() as tx:
            unit_count = len(portfolio.list_units(tx))
        observed.append((topics, unit_count))

    uow, close = _make_uow(kind, tmp_path, on_change=on_change)
    uow_ref.append(uow)
    unit_cfg = UnitConfig("甲", 2)
    plan = _sample_plan("p1")
    order = _sample_order("o1", "p1")
    batch = Batch("b1", "w1", "r1", ())
    wf = Workflow(
        "w1", "工作流", "rev1", paused=False, live_authorized=False, simulated_authorized=False, archived=False
    )
    formula = _sample_formula("f1")
    wl = WatchlistRecord("wl1", "观察池", "permanent", NOW, NOW)
    try:
        with uow.write() as tx:
            portfolio.create_unit(tx, "u1", unit_cfg)
            exec_store.save_plan(tx, plan)
            exec_store.save_order(tx, order)
            exec_store.save_batch(tx, batch)
            workflows.insert_workflow(tx, wf)
            formulas.save_definition(tx, formula)
            watchlists.insert_watchlist(tx, wl)
            account.record_collection_reason(tx, "init")

        main_db_topics = tuple(topic for topic in TOPICS if topic != "backtests")
        assert len(observed) == 1
        assert observed[0] == (main_db_topics, 1)

        with uow.write() as tx:
            portfolio.update_unit_config(tx, "u1", unit_cfg)
            exec_store.save_plan(tx, plan)
            exec_store.save_order(tx, order)
            exec_store.save_batch(tx, batch)
            workflows.update_workflow(tx, wf)
            formulas.save_definition(tx, formula)
            watchlists.update_watchlist(tx, wl)
            account.record_collection_reason(tx, "init")
            portfolio.update_unit_config(tx, "missing", unit_cfg)

        assert len(observed) == 1
    finally:
        close()


def test_registry_drives_initialization_and_open_format_verification(tmp_path: Path) -> None:
    assert ALL_SCHEMA_COMPONENTS
    db = WorkbenchDatabase.initialize(tmp_path / "live", components=ALL_SCHEMA_COMPONENTS)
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
    assert tables == expected_tables(ALL_SCHEMA_COMPONENTS)
    assert indexes == expected_indexes(ALL_SCHEMA_COMPONENTS)
    assert triggers == expected_triggers(ALL_SCHEMA_COMPONENTS)
    assert WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS).store_id == db.store_id

    for name, sql in (
        ("missing_trigger", "DROP TRIGGER formula_definition_change_insert"),
        ("missing_index", "DROP INDEX ex_one_order"),
        ("missing_table", "DROP TABLE formula_definition"),
        ("unexpected_table", "CREATE TABLE stray_table(id TEXT PRIMARY KEY)"),
    ):
        case_dir = tmp_path / name
        WorkbenchDatabase.initialize(case_dir, components=ALL_SCHEMA_COMPONENTS)
        with sqlite3.connect(case_dir / DATABASE_NAME) as conn:
            conn.execute(sql)
        before = {p.name: p.read_bytes() for p in case_dir.iterdir()}
        with pytest.raises(FormatError):
            WorkbenchDatabase.open(case_dir, components=ALL_SCHEMA_COMPONENTS)
        assert {p.name: p.read_bytes() for p in case_dir.iterdir()} == before


def test_formula_catalog_vertical_slice_through_store_service_and_workbench(tmp_path: Path) -> None:
    expected_ids = tuple(sorted(d.formula_id for d in BUILTIN_FORMULAS))

    mem = MemoryUnitOfWork()
    try:
        service = FormulaService(mem, WorkflowReferences())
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
