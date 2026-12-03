"""
共享账户证据的时间、并发与资源失效合同。
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
from pathlib import Path
from threading import Event

import pytest

from app.terminal_api.context import CommandContext
from app.terminal_api.plugin import AccountEvidence
from app.terminal_api.session import ManagedSession
from contracts.common import Rejected
from contracts.execution import Fill
from execution_rules import initialize_schema as execution_schema
from execution_rules.terminal import WorkbenchTerminal
from portfolio import WorkbenchLedger
from storage.account_state import resource_revision
from storage.workbench import WorkbenchDatabase
from tests.terminal_fake import OfflinePlugin
from tests.test_workbench_execution import Scene
from tests.test_workbench_ledger import (
    CONFIG,
    Evidence,
    allocate,
    lot,
    plan,
)
from tests.test_workbench_ledger import desk as ledger_desk

desk = ledger_desk


def test_sell_uses_holdings_when_cash_unavailable(desk) -> None:
    ledger, db, facts = desk
    uid = ledger.create_unit(CONFIG, "unit").unit_id
    allocate(ledger, uid, lots=(lot(100, date(2026, 11, 20), 1000, 5),))
    evidence = replace(facts.snapshot, account_snapshot_id="partial", available_cash=None, frozen_cash=None)
    with db.write() as tx:
        reservation = ledger.reserve(tx, "sale", plan(uid, "sell", shares=100, fee="6"), evidence)
        assert reservation.shares == 100


class CountingPlugin(OfflinePlugin):
    reads = 0

    def account(self, context: CommandContext) -> AccountEvidence:
        self.reads += 1
        return super().account(context)


def test_snapshot_keeps_timestamp_and_reuses_through_five_seconds(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    plugin = CountingPlugin({"account_id": "test"}, scene.clock)
    terminal = WorkbenchTerminal(scene.db, scene.clock, ManagedSession(plugin, scene.clock))
    first = terminal.account(scene.clock.now() + timedelta(seconds=10))
    scene.clock.at += timedelta(seconds=5)
    assert terminal.account(scene.clock.now() + timedelta(seconds=10)) == first
    assert plugin.reads == 1
    scene.clock.at += timedelta(microseconds=1)
    assert terminal.account(scene.clock.now() + timedelta(seconds=10)).received_at > first.received_at
    assert plugin.reads == 2


def test_concurrent_readers_share_acquisition(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    entered, release = Event(), Event()

    class BlockingPlugin(CountingPlugin):
        def account(self, context: CommandContext) -> AccountEvidence:
            entered.set()
            assert release.wait(2)
            return super().account(context)

    plugin = BlockingPlugin({"account_id": "test"}, scene.clock)
    terminal = WorkbenchTerminal(scene.db, scene.clock, ManagedSession(plugin, scene.clock))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(terminal.account, scene.clock.now() + timedelta(seconds=5))
        assert entered.wait(1)
        second = pool.submit(terminal.account, scene.clock.now() + timedelta(seconds=5))
        release.set()
        assert first.result() == second.result()
    assert plugin.reads == 1


def test_consumed_reservation_cannot_reuse_pre_fill_snapshot(desk) -> None:
    ledger, db, facts = desk
    uid = ledger.create_unit(CONFIG, "unit").unit_id
    allocate(ledger, uid, cash=5000)
    from storage.account_state import resource_revision

    with db.write() as tx:
        old = replace(facts.snapshot, account_snapshot_id="versioned", resource_revision=resource_revision(tx))
        p = plan(uid)
        ledger.reserve(tx, "buy", p, old)
        ledger.apply_fill(tx, p, Fill("f", "buy", "007", facts.now().date(), 300, D(3000)), D(0))
    with pytest.raises(Rejected, match="资源变化"), db.write() as tx:
        ledger.reserve(tx, "next", replace(p, plan_id="next"), old)


def test_page_reads_saved_account_without_collecting(desk) -> None:
    ledger, _, facts = desk
    snapshot = ledger.account_snapshot()
    facts.account = lambda deadline: (_ for _ in ()).throw(AssertionError("页面不得读取终端"))
    assert ledger.latest_account() == snapshot
    assert ledger.latest_unassigned().account_snapshot_id == snapshot.account_snapshot_id


def test_invalidated_inflight_account_is_not_published(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")
    from portfolio.storage import initialize_schema

    with scene.db.write() as tx:
        initialize_schema(tx)
    entered, release = Event(), Event()

    class BlockingPlugin(CountingPlugin):
        def account(self, context: CommandContext) -> AccountEvidence:
            entered.set()
            assert release.wait(2)
            return super().account(context)

    plugin = BlockingPlugin({"account_id": "test"}, scene.clock)
    terminal = WorkbenchTerminal(scene.db, scene.clock, ManagedSession(plugin, scene.clock))
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(terminal.account, scene.clock.now() + timedelta(seconds=5))
        assert entered.wait(1)
        terminal.invalidate_account()
        release.set()
        with pytest.raises(Rejected, match="资源变化"):
            result.result()
    with scene.db.read() as tx:
        assert tx.execute("SELECT COUNT(*) FROM wb_account").fetchone() == (0,)


def test_account_identity_failure_is_not_retryable(tmp_path: Path) -> None:
    scene = Scene(tmp_path / "db")

    class WrongAccount(CountingPlugin):
        def account(self, context: CommandContext) -> AccountEvidence:
            return replace(super().account(context), account_id="another")

    terminal = WorkbenchTerminal(
        scene.db, scene.clock, ManagedSession(WrongAccount({"account_id": "test"}, scene.clock), scene.clock)
    )
    with pytest.raises(Rejected) as raised:
        terminal.account(scene.clock.now() + timedelta(seconds=5))
    assert raised.value.problem.code == "blocked"


@pytest.mark.parametrize("during_collection", [True, False], ids=["inflight", "cached"])
def test_fill_revision_invalidates_terminal_evidence_without_explicit_invalidation(
    desk: tuple[WorkbenchLedger, WorkbenchDatabase, Evidence], during_collection: bool
) -> None:
    """
    仅由真实成交事务推进版本：在途快照不得发布，五秒内缓存也必须重新采集。
    """
    ledger, db, facts = desk
    with db.write() as tx:
        execution_schema(tx)
    facts.snapshot = replace(facts.snapshot, holdings=())
    uid = ledger.create_unit(CONFIG, "unit").unit_id
    allocate(ledger, uid, cash=5000)
    pending = plan(uid)
    with db.write() as tx:
        ledger.reserve(tx, "buy", pending, facts.snapshot)
        before = resource_revision(tx)
        saved = tx.execute("SELECT COUNT(*) FROM wb_account").fetchone()[0]
    entered, release = Event(), Event()

    class BlockingPlugin(CountingPlugin):
        blocked = during_collection

        def account(self, context: CommandContext) -> AccountEvidence:
            if self.blocked:
                entered.set()
                assert release.wait(3)
            return super().account(context)

    plugin = BlockingPlugin({"account_id": "test"}, facts)
    plugin.control.available_cash = D(10000)
    terminal = WorkbenchTerminal(db, facts, ManagedSession(plugin, facts))
    try:
        deadline = facts.now() + timedelta(seconds=5)
        if not during_collection:
            previous = terminal.account(deadline)
            assert previous.resource_revision == before
        with ThreadPoolExecutor(max_workers=1) as pool:
            inflight = pool.submit(terminal.account, deadline) if during_collection else None
            try:
                if inflight:
                    assert entered.wait(2)
                with db.write() as tx:
                    ledger.apply_fill(tx, pending, Fill("f", "buy", "007", facts.now().date(), 300, D(3000)), D(0))
                    after = resource_revision(tx)
                assert after > before
                plugin.control.available_cash = D(6994)
            finally:
                release.set()
            if inflight:
                with pytest.raises(Rejected, match="资源变化"):
                    inflight.result()
                with db.read() as tx:
                    assert tx.execute("SELECT COUNT(*) FROM wb_account").fetchone()[0] == saved
        plugin.blocked = False
        fresh = terminal.account(deadline)
        assert fresh.resource_revision == after and fresh.available_cash == D(6994)
        assert plugin.reads == 2
        if not during_collection:
            assert fresh.account_snapshot_id != previous.account_snapshot_id
            assert fresh.received_at == previous.received_at
    finally:
        terminal.close()
