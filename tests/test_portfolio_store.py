"""
资产归属、账本记账与预占的类型化存储与服务行为测试。
"""

from __future__ import annotations

import ast
import sqlite3
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import cast

import pytest

from account import AccountService
from app.plugin_api.terminal import Exchange, ExternalOrderReference, FillEvidence
from app.plugin_api.terminal import Security as TerminalSecurity
from app.plugin_api.terminal import Side as TerminalSide
from contracts.common import Problem, Rejected, Security
from contracts.data import MarketData
from contracts.execution import Fill
from contracts.ledger import AccountHolding, FeeRule, UnitConfig
from contracts.runtime import TransactionError, WriteTx
from management.forms import AllocateLot, Allocation, AllocationView
from portfolio import WorkbenchLedger
from storage.account_state import resource_revision
from storage.change_tracking import ChangeTopic
from storage.database import WorkbenchDatabase
from storage.portfolio import PORTFOLIO_SCHEMA, PortfolioStore
from storage.registry import SCHEMA_COMPONENTS
from tests.memory_uow import MemoryUnitOfWork
from tests.test_ledger import (
    Evidence,
    allocate,
    confirm_allocation_fixture,
    plan,
    reconcile_fixture,
    wire_fixture_reconciliation,
)

NOW = datetime(2026, 11, 23, 10, tzinfo=timezone(timedelta(hours=8)))
STOCK = Security("SH", "600000")
CONFIG = UnitConfig("测试单元", 2, "equal_batch")
RULE = FeeRule(D("0.002"), D(5), D(0), D("0.001"))
EXPECTED_PORTFOLIO_TABLES = (
    "wb_unit",
    "wb_lot",
    "wb_reservation",
    "wb_posting",
    "wb_fee_rule",
    "wb_difference",
    "wb_allocation",
    "wb_external_cash",
    "wb_external_lot",
    "wb_external_fill",
    "wb_external_order",
    "wb_cash_sync",
)


def _make_ledger(
    *,
    store: PortfolioStore | None = None,
    on_change: list[tuple[ChangeTopic, ...]] | None = None,
) -> tuple[WorkbenchLedger, AccountService, MemoryUnitOfWork, Evidence]:
    uow = MemoryUnitOfWork(on_change=on_change.append if on_change is not None else None)
    facts = Evidence(uow)
    ledger = WorkbenchLedger(uow, cast(MarketData, facts), facts, store=store)
    account = AccountService(uow, ledger, facts)
    wire_fixture_reconciliation(account, ledger, lambda deadline: facts.account(deadline))
    return ledger, account, uow, facts


def _manual_fill(
    contract: str,
    fill_id: str,
    side: TerminalSide,
    shares: int,
    amount: D,
    *,
    day: date | None = None,
) -> FillEvidence:
    d = day or NOW.date()
    return FillEvidence(
        ExternalOrderReference("test", d, contract),
        d,
        fill_id,
        TerminalSecurity(Exchange.SH, STOCK.code),
        side,
        shares,
        amount,
        None,
        NOW,
    )


def test_portfolio_schema_is_registered_and_owns_all_twelve_tables() -> None:
    assert PORTFOLIO_SCHEMA in SCHEMA_COMPONENTS
    assert PORTFOLIO_SCHEMA.tables == EXPECTED_PORTFOLIO_TABLES
    assert PORTFOLIO_SCHEMA.resource_triggers == ("wb_posting", "wb_reservation", "wb_allocation")
    assert {rule.table for rule in PORTFOLIO_SCHEMA.change_rules} == set(EXPECTED_PORTFOLIO_TABLES)
    assert all(rule.topics == ("account",) for rule in PORTFOLIO_SCHEMA.change_rules)
    assert all(component.name != "legacy_portfolio" for component in SCHEMA_COMPONENTS)
    assert not (Path(__file__).resolve().parent.parent / "portfolio" / "storage.py").exists()


def test_portfolio_package_contains_no_raw_sql_or_legacy_connections() -> None:
    root = Path(__file__).resolve().parent.parent / "portfolio"
    sql_prefixes = ("SELECT ", "INSERT ", "UPDATE ", "DELETE ", "CREATE TABLE", "CREATE TRIGGER")
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "sqlite3", f"{path.name} 不应导入 sqlite3"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module != "sqlite3", f"{path.name} 不应导入 sqlite3"
                assert node.module != "storage._legacy_bridge", f"{path.name} 不应依赖 storage._legacy_bridge"
                assert node.module != "account" and not node.module.startswith("account."), (
                    f"{path.name} 不应反向依赖 account 模块"
                )
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                upper = node.value.lstrip().upper()
                assert not any(upper.startswith(prefix) for prefix in sql_prefixes), (
                    f"{path.name} 不应包含原始 SQL：{node.value!r}"
                )


def test_portfolio_store_enforces_tx_contract_and_stores_allocation_without_account_join() -> None:
    uow = MemoryUnitOfWork()
    store = PortfolioStore()
    try:
        with uow.read() as rtx, pytest.raises(TransactionError):
            store.create_unit(cast(WriteTx, rtx), "u1", CONFIG)
        with pytest.raises(TransactionError):
            store.list_units(rtx)

        preview = AllocationView(
            allocation_id="alloc-1",
            allocation=Allocation(
                unit_id="u1", account_snapshot_id="snap-not-in-wb-account", cash=D("500.00"), lots=()
            ),
            snapshot_received_at=NOW,
            status="preview",
        )
        with uow.write() as tx:
            store.create_unit(tx, "u1", CONFIG)
            store.create_allocation_preview(tx, preview)
            assert store.get_allocation(tx, "alloc-1") == preview
        with pytest.raises(TransactionError):
            store.create_unit(tx, "u2", CONFIG)
    finally:
        uow.close()


def test_ledger_exposes_same_tx_account_and_execution_facts() -> None:
    ledger, account, uow, facts = _make_ledger()
    try:
        uid = ledger.create_unit(CONFIG).unit_id
        allocate(
            account,
            uid,
            cash=4000,
            lots=(AllocateLot(security=STOCK, shares=200, bought=date(2026, 11, 20), amount=D(2000), fee=D(5)),),
        )
        p = plan(uid, "sell", shares=100, fee="6")
        with uow.write() as tx:
            ledger.reserve(tx, "ord-sell", p, account.account_resources(tx))

        with uow.read() as tx:
            total_cash, holdings = ledger.account_book(tx, NOW.date())
            assert total_cash == D(10000)
            assert holdings[STOCK] == AccountHolding(STOCK, 300, 300)
            active = ledger.active_reservations(tx)
            assert len(active) == 1 and active[0].order_id == "ord-sell"
            assert ledger.active_reservations(tx, exclude_order_id="ord-sell") == ()
            assert ledger.latest_cash_sync(tx) is None

            # 发送前复查显式传入由账户模块推算并排除本原单占用的资源，不触发嵌套事务也不反向依赖账户模块。
            explicit_account = account.account_resources(tx, exclude_order_id="ord-sell")
            assert ledger.check_reserved_submission(tx, "ord-sell", p, explicit_account) == explicit_account

        # 通过 replace_unit_differences 在同一写事务内独立更新单元差异。
        shortfall_snap = replace(
            facts.snapshot, account_snapshot_id="s-short", holdings=(AccountHolding(STOCK, 150, 150),)
        )
        with uow.write() as tx:
            ledger.replace_unit_differences(tx, shortfall_snap)
            assert any(b.code == "holding_shortfall" for b in ledger.get_unit(tx, uid).blockers)
    finally:
        uow.close()


def test_fault_injection_rolls_back_fill_settlement_and_allocation_without_notifications() -> None:
    published: list[tuple[ChangeTopic, ...]] = []

    class FaultyStore(PortfolioStore):
        fail_fill = False
        fail_confirm = False

        def record_fill_settlement(self, tx: WriteTx, **kwargs) -> None:
            super().record_fill_settlement(tx, **kwargs)
            if self.fail_fill:
                raise RuntimeError("成交落盘后接口级故障")

        def apply_allocation_confirmation(self, tx: WriteTx, **kwargs) -> None:
            super().apply_allocation_confirmation(tx, **kwargs)
            if self.fail_confirm:
                raise RuntimeError("归属确认后接口级故障")

    store = FaultyStore()
    ledger, account, uow, _facts = _make_ledger(store=store, on_change=published)
    try:
        uid = ledger.create_unit(CONFIG).unit_id
        snap_id = reconcile_fixture(account).account_snapshot_id
        preview = account.preview_allocation(
            Allocation(unit_id=uid, account_snapshot_id=snap_id, cash=D(4000), lots=())
        )
        with uow.read() as tx:
            rev_before_confirm = resource_revision(tx)
        published.clear()

        store.fail_confirm = True
        with pytest.raises(RuntimeError, match="归属确认后接口级故障"):
            confirm_allocation_fixture(account, preview.allocation_id)
        store.fail_confirm = False

        # confirm_allocation 内 reconcile_fixture 可能提交过账户快照，但归属本身的写入必须全部回滚。
        with uow.read() as tx:
            assert ledger.get_unit(tx, uid).cash == D(0)
            saved = store.get_allocation(tx, preview.allocation_id)
            assert saved is not None and saved.status == "preview"
            assert resource_revision(tx) == rev_before_confirm

        confirmed = confirm_allocation_fixture(account, preview.allocation_id)
        assert confirmed.status == "confirmed"
        with uow.read() as tx:
            assert resource_revision(tx) == rev_before_confirm + 1

        p = plan(uid, "buy", shares=300, fee="6")
        with uow.write() as tx:
            ledger.reserve(tx, "ord-buy", p, account.account_resources(tx))
            rev_before_fill = resource_revision(tx)
        published.clear()

        store.fail_fill = True
        fill = Fill("f-buy-1", "ord-buy", "ext-1", NOW.date(), 300, D(3000))
        with pytest.raises(RuntimeError, match="成交落盘后接口级故障"), uow.write() as tx:
            ledger.apply_fill(tx, p, fill, 0, D(0))
        store.fail_fill = False

        assert published == []
        with uow.read() as tx:
            unit = ledger.get_unit(tx, uid)
            assert (unit.cash, unit.reserved_cash) == (D(4000), D(3006))
            assert ledger.lots(tx, (uid,)) == ()
            assert ledger.reservations(tx, (uid,))[0].status == "active"
            assert resource_revision(tx) == rev_before_fill

        with uow.write() as tx:
            ledger.apply_fill(tx, p, fill, 0, D(0))
            assert resource_revision(tx) > rev_before_fill
        assert published == [("account",)]
    finally:
        uow.close()


def test_external_fill_duplicate_and_cash_shortfall_rollback_revert_cash_lots_revision_and_notifications() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    store = PortfolioStore()
    ledger, account, uow, facts = _make_ledger(store=store, on_change=published)
    try:
        uid = ledger.create_unit(CONFIG).unit_id
        allocate(account, uid, cash=6000)
        ledger.set_fee_rule(RULE)
        with uow.read() as tx:
            rev_before = resource_revision(tx)
            ext_cash_before = store.get_external_cash(tx)
            assert ext_cash_before == D(4000)
        published.clear()

        manual_buy = _manual_fill("m-001", "ef-1", TerminalSide.BUY, 100, D(1000))
        # 模拟核对后段：先预同步未分配现金（4000 归零）并入账外部人工成交（单元扣至 4995），
        # 随后实测总现金 4500 仍低于已归属单元现金 4995 触发现金亏空，回滚整笔事务。
        shortfall_snapshot = replace(
            facts.snapshot,
            account_snapshot_id="s-shortfall",
            available_cash=D(4500),
            frozen_cash=D(0),
        )
        with pytest.raises(Rejected, match="现金亏空"), uow.write() as tx:
            ledger.stage_external_cash_for_fills(tx, (manual_buy,), D(4500))
            ledger.apply_external_fill(tx, manual_buy)
            assert resource_revision(tx) > rev_before
            shortfall = ledger.cash_shortfall(tx, shortfall_snapshot)
            assert shortfall == (D(4500), D(4995))
            raise Rejected(Problem("blocked", "现金亏空"))

        assert published == []
        with uow.read() as tx:
            assert resource_revision(tx) == rev_before
            assert store.get_external_cash(tx) == ext_cash_before
            assert ledger.get_unit(tx, uid).cash == D(6000)
            assert ledger.external_trades(tx) == ()
            total_cash, holdings = ledger.account_book(tx, NOW.date())
            assert total_cash == D(10000)
            assert holdings[STOCK].shares == 300

        # 正常入账后，重复同一外部成交身份必须被去重拒绝并回滚，不能重复扣款或加股。
        with uow.write() as tx:
            ledger.apply_external_fill(tx, manual_buy)
            rev_after_first = resource_revision(tx)
        assert published == [("account",)]
        published.clear()

        with pytest.raises(sqlite3.IntegrityError), uow.write() as tx:
            ledger.apply_external_fill(tx, manual_buy)

        assert published == []
        with uow.read() as tx:
            assert resource_revision(tx) == rev_after_first
            assert len(ledger.external_trades(tx)) == 1
            assert store.get_external_cash(tx) == D(2995)

        # SAVEPOINT 回滚同样完整撤销外部成交、现金变化、资源版本与通知，同时保留保存点外合法提交。
        manual_sell = _manual_fill("m-002", "ef-2", TerminalSide.SELL, 100, D(1000))
        with uow.write() as tx:
            with pytest.raises(ValueError), tx.savepoint("revert_external_sell"):
                ledger.apply_external_fill(tx, manual_sell)
                assert resource_revision(tx) > rev_after_first
                raise ValueError("回滚人工卖出")
            assert resource_revision(tx) == rev_after_first
        assert published == []
        with uow.read() as tx:
            assert resource_revision(tx) == rev_after_first
            assert len(ledger.external_trades(tx)) == 1
            assert store.get_external_cash(tx) == D(2995)
    finally:
        uow.close()


def test_noop_writes_do_not_bump_revision_or_emit_spurious_notifications() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    ledger, account, uow, facts = _make_ledger(on_change=published)
    try:
        uid = ledger.create_unit(CONFIG).unit_id
        ledger.set_fee_rule(RULE)
        allocate(account, uid, cash=4000)
        p = plan(uid, "buy", shares=100, fee="5")
        with uow.write() as tx:
            ledger.reserve(tx, "ord-1", p, account.account_resources(tx))
            ledger.release_remainder(tx, "ord-1")
            rev = resource_revision(tx)
        published.clear()

        # 同值编辑单元、同值保存费用规则、重复释放预占、零差额 sync(record_zero=False) 均不应发通知或推进版本。
        zero_snap = replace(facts.snapshot, account_snapshot_id="s-zero", available_cash=D(10000), frozen_cash=D(0))
        ledger.edit_unit(uid, CONFIG)
        ledger.set_fee_rule(RULE)
        with uow.write() as tx:
            ledger.release_remainder(tx, "ord-1")
            sync = ledger.sync_unassigned_cash(tx, zero_snap, NOW, record_zero=False)
            assert sync is not None and sync.delta == D(0)
            assert resource_revision(tx) == rev
        assert published == []
    finally:
        uow.close()


def test_allocation_snapshot_received_at_persists_across_disk_reopen(tmp_path: Path) -> None:
    db = replace(WorkbenchDatabase.initialize(tmp_path / "portfolio_reopen"), synchronous="OFF")
    facts = Evidence(db)
    store = PortfolioStore()
    ledger = WorkbenchLedger(db, cast(MarketData, facts), facts, store=store)
    account = AccountService(db, ledger, facts)
    wire_fixture_reconciliation(account, ledger, lambda deadline: facts.account(deadline))

    uid = ledger.create_unit(CONFIG).unit_id
    snap = reconcile_fixture(account)
    preview = account.preview_allocation(
        Allocation(unit_id=uid, account_snapshot_id=snap.account_snapshot_id, cash=D(500), lots=())
    )
    assert preview.snapshot_received_at == snap.received_at

    reopened_db = replace(WorkbenchDatabase.open(db.directory), synchronous="OFF")
    reopened_ledger = WorkbenchLedger(reopened_db, cast(MarketData, facts), facts, store=store)
    reopened_account = AccountService(reopened_db, reopened_ledger, facts)
    wire_fixture_reconciliation(reopened_account, reopened_ledger, lambda deadline: facts.account(deadline))
    confirmed = confirm_allocation_fixture(reopened_account, preview.allocation_id)
    assert confirmed.status == "confirmed"
    assert confirmed.snapshot_received_at == snap.received_at
    with reopened_db.read() as tx:
        assert reopened_ledger.get_unit(tx, uid).cash == D(500)
        assert store.get_allocation(tx, preview.allocation_id) == confirmed
