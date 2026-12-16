import sqlite3
import subprocess
import sys
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from contracts.common import PositionKey, Security
from contracts.execution import Batch, OrderEvidence, Plan
from contracts.formulas import Definition
from contracts.ledger import FeeRule, UnitConfig
from contracts.workflows import Pricing, TradeRule, Workflow
from storage.account import AccountStore
from storage.change_tracking import ChangeTopic
from storage.database import DATABASE_NAME, FormatError, WorkbenchDatabase
from storage.execution import ExecutionStore
from storage.formulas import FormulaStore
from storage.portfolio import PortfolioStore
from storage.workflows import WorkflowStore

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)


def _sample_plan(plan_id: str, *, reason: str = "before") -> Plan:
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
        fee_rule=FeeRule(Decimal("0.001"), Decimal(5), Decimal(0), Decimal(0)),
        rule=TradeRule(1, Pricing("ask", 1)),
        input_ids=("q1",),
        generated_at=NOW,
        deadline=NOW + timedelta(minutes=3),
        status="pending",
        reason=reason,
    )


def _sample_batch(batch_id: str, *, workflow_id: str = "w1") -> Batch:
    return Batch(batch_id=batch_id, workflow_id=workflow_id, run_id="r1", intents=())


def _sample_evidence(evidence_id: str) -> OrderEvidence:
    return OrderEvidence(
        evidence_id=evidence_id,
        order_id="o1",
        external_order_id="ext-1",
        observed_at=NOW,
        trading_date=NOW.date(),
        source_reference="回执",
        fact="accepted",
        cumulative_shares=0,
        cancelled_shares=None,
        fills=(),
    )


def _sample_formula(formula_id: str) -> Definition:
    return Definition(
        formula_id=formula_id,
        name="测试公式",
        text="close > 0",
        parameters=(),
        outputs=(),
        archived=False,
    )


def test_only_new_empty_directory_can_be_initialized(tmp_path: Path) -> None:
    original = tmp_path / "config.json"
    original.write_bytes(b"old")
    with pytest.raises(FormatError):
        WorkbenchDatabase.initialize(tmp_path)
    assert list(tmp_path.iterdir()) == [original]
    assert original.read_bytes() == b"old"

    directory = tmp_path / "new"
    database = WorkbenchDatabase.initialize(directory)
    assert WorkbenchDatabase.open(directory).store_id == database.store_id
    with pytest.raises(FormatError):
        WorkbenchDatabase.initialize(directory)


def test_crash_inside_write_leaves_journal_that_reopen_rolls_back(tmp_path: Path) -> None:
    WorkbenchDatabase.initialize(tmp_path)
    # 写入超过默认 SQLite 页缓存的快照体积，使事务中途把脏页刷入主库并留下必须回滚的 hot journal。
    crash = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "from contracts.data import InputSpec\n"
        "from contracts.formulas import Definition, FormulaSnapshot, FormulaUse\n"
        "from storage.database import WorkbenchDatabase\n"
        "from storage.formulas import FormulaStore\n"
        "store = FormulaStore()\n"
        "definition = Definition('f1', '大公式', 'close > 0  # ' + 'x' * 8000, (), (), False)\n"
        "use = FormulaUse('f1', (), {}, InputSpec('day', 'forward', False, 1))\n"
        "with WorkbenchDatabase.open(Path(sys.argv[1])).write() as tx:\n"
        "    for n in range(600):\n"
        "        store.save_snapshot(tx, FormulaSnapshot(f'snap-{n}', 'run-crash', definition, use))\n"
        "    os._exit(0)\n"
    )
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-c", crash, str(tmp_path)], cwd=root, check=True)
    assert (tmp_path / f"{DATABASE_NAME}-journal").exists()
    with WorkbenchDatabase.open(tmp_path).read() as view:
        assert FormulaStore().get_snapshot(view, "snap-0") is None


@pytest.mark.parametrize("version", [13, 14, 15, 99])
def test_open_rejects_unsupported_database_without_modifying_files(tmp_path: Path, version: int) -> None:
    WorkbenchDatabase.initialize(tmp_path)
    with sqlite3.connect(tmp_path / DATABASE_NAME) as tx:
        tx.execute("CREATE TABLE original(id TEXT PRIMARY KEY, value TEXT)")
        tx.execute("INSERT INTO original VALUES('order','preserved')")
        tx.execute(f"PRAGMA user_version={version}")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    with pytest.raises(FormatError, match=f"数据库版本 {version} .*不兼容"):
        WorkbenchDatabase.open(tmp_path)
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_change_topics_only_publish_committed_changes(tmp_path: Path) -> None:
    db = replace(WorkbenchDatabase.initialize(tmp_path), synchronous="OFF")
    exec_store = ExecutionStore()
    plan_before = _sample_plan("p1", reason="before")
    batch_before = _sample_batch("b1", workflow_id="w1")
    with db.write() as tx:
        exec_store.save_plan(tx, plan_before)
        exec_store.save_batch(tx, batch_before)
    observed: list[tuple[tuple[str, ...], str | None]] = []

    def changed(topics: tuple[ChangeTopic, ...]) -> None:
        with db.read() as tx:
            observed.append((topics, exec_store.get_plan(tx, "p1").reason))

    db = replace(db, on_change=changed)
    with pytest.raises(RuntimeError), db.write() as tx:
        exec_store.save_plan(tx, replace(plan_before, reason="rolled back"))
        exec_store.save_batch(tx, replace(batch_before, workflow_id="w-rolled-back"))
        raise RuntimeError
    with db.write() as tx:
        exec_store.save_plan(tx, plan_before)
        exec_store.save_batch(tx, batch_before)
        with pytest.raises(ValueError), tx.savepoint("test_observation"):
            exec_store.save_evidence(tx, _sample_evidence("discarded"))
            raise ValueError
    assert observed == []

    with db.write() as tx:
        assert exec_store.get_plan(tx, "p1").reason == "before"
        exec_store.save_plan(tx, replace(plan_before, reason="after"))
        exec_store.save_evidence(tx, _sample_evidence("e1"))
    assert len(observed) == 1
    topics, reason = observed[0]
    assert set(topics) == {"plans", "orders"} and reason == "after"
    with db.write() as tx:
        exec_store.save_batch(tx, replace(batch_before, workflow_id="w-done"))
    assert observed[1:] == [(("runs",), "after")]


def test_extended_change_topics_cover_account_workflows_formulas_and_status(tmp_path: Path) -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    db = replace(WorkbenchDatabase.initialize(tmp_path), on_change=published.append, synchronous="OFF")
    portfolio = PortfolioStore()
    workflows = WorkflowStore()
    formulas = FormulaStore()
    account = AccountStore()

    with pytest.raises(RuntimeError), db.write() as tx:
        portfolio.create_unit(tx, "u1", UnitConfig("甲", 2, "equal_batch"))
        raise RuntimeError
    with db.write() as tx:
        portfolio.update_unit_config(tx, "missing", UnitConfig("不存在", 2, "equal_batch"))
    assert published == []

    with db.write() as tx:
        portfolio.create_unit(tx, "u1", UnitConfig("甲", 2, "equal_batch"))
    with db.write() as tx:
        workflows.insert_workflow(
            tx,
            Workflow(
                "w1", "工作流", "r1", paused=False, live_authorized=False, simulated_authorized=False, archived=False
            ),
        )
    with db.write() as tx:
        formulas.save_definition(tx, _sample_formula("custom_f1"))
    with db.write() as tx:
        account.record_collection_reason(tx, "blocked")

    assert published == [("account",), ("workflows",), ("formulas",), ("account", "status")]
