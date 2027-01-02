from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import Literal, cast

import pytest
from tradedag_sdk import (
    BookLevel,
    ConfigValue,
    History,
    InputSpec,
    PluginContext,
    Quote,
    Security,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.terminal import AccountEvidence, ExternalOrderRef, OrderRequest, SendEvidence, SendGate, StopSignal
from tradedag_sdk.types import PositionKey, Problem, Rejected, Side

from tests.support.memory_uow import MemoryUnitOfWork
from tests.support.scenes import Scene as HttpScene
from tests.support.scenes import source, trade
from tests.support.terminal_fake import Control, OfflinePlugin, OfflineTerminal, position_fact
from tradedag.formula.models import ConstantValue
from tradedag.kernel.tx import ReadTx, TransactionError, UnitOfWork, WriteTx
from tradedag.kernel.types import ChangeTopic
from tradedag.market.models import DragonBoard, LimitEvents, MarketData
from tradedag.platform.db import WorkbenchDatabase, resource_revision
from tradedag.runtime.schemas import ALL_SCHEMA_COMPONENTS
from tradedag.trading import (
    AccountCollection,
    AccountReadiness,
    AccountService,
    TradingCoordinator,
    WorkbenchExecution,
    WorkbenchLedger,
    WorkbenchTerminal,
)
from tradedag.trading.account._sql import ACCOUNT_SCHEMA, AccountStore, CollectionCoverage
from tradedag.trading.execution._sql import ExecutionStore
from tradedag.trading.models import (
    AccountBaseline,
    AccountFreeze,
    AccountHolding,
    AccountReconciliation,
    AccountResourceIssue,
    AccountSnapshot,
    AllocateLot,
    Allocation,
    Batch,
    ExternalFill,
    FeeRule,
    Intent,
    Plan,
    ReconciliationCheck,
    ReconciliationChecks,
    TradingEnvironment,
    UnitConfig,
)
from tradedag.trading.venues.terminal import TerminalSession
from tradedag.workflow.models import Pricing, SubmissionPermissions, TradeRule, TradeSizing

BEIJING = timezone(timedelta(hours=8))
NOW = datetime(2026, 11, 23, 10, 0, tzinfo=BEIJING)
STOCK = Security("SH", "600000")
EXPECTED_ACCOUNT_TABLES = (
    "wb_account",
    "wb_account_baseline",
    "wb_collection",
    "wb_reconciliation",
    "wb_activity_seen",
    "wb_collection_blocker",
)


class _PermitClock:
    def __init__(self) -> None:
        self.at = datetime(2026, 11, 20, 10, 0, tzinfo=BEIJING)

    def now(self) -> datetime:
        return self.at

    def monotonic(self) -> float:
        return self.at.timestamp()


class _PermitMarket(MarketData):
    def __init__(self, clock: _PermitClock) -> None:
        self.clock = clock

    def history(
        self, security: Security, spec: InputSpec, as_of: datetime, deadline: datetime, *, refresh: bool = False
    ) -> History:
        del security, spec, as_of, deadline, refresh
        raise AssertionError("规划不应读取历史行情")

    def history_many(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
    ) -> dict[Security, History | Problem]:
        del securities, spec, as_of, deadline, refresh
        raise AssertionError("规划不应读取历史行情")

    def held_days(self, bought: date, as_of: date) -> int:
        raise AssertionError("持有日数由账本负责")

    def stamp(self, kind: str) -> Stamp:
        return Stamp(kind, self.clock.at, None, self.clock.at.date(), "行情替身")

    def trading_day(self, day: date) -> Literal["open"]:
        del day
        return "open"

    def previous_trading_days(self, as_of: date, count: int) -> tuple[date, ...]:
        return tuple(as_of - timedelta(days=offset) for offset in reversed(range(count)))

    def dragon_boards(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> tuple[DragonBoard, ...]:
        del as_of, deadline
        return tuple(DragonBoard(self.stamp("龙虎榜"), day, None) for day in days)

    def limit_events(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> LimitEvents:
        del as_of, deadline
        return LimitEvents(self.stamp("事件"), frozenset(days), (), days)

    def supplement_limit_events(
        self, security: Security, events: LimitEvents, as_of: datetime, deadline: datetime
    ) -> LimitEvents:
        del security, as_of, deadline
        return events

    def cached_name(self, security: Security) -> str | None:
        del security
        return None

    def quote(self, security: Security, deadline: datetime) -> Quote:
        del deadline
        levels = tuple(BookLevel(i, D(9 + i), D(200)) for i in range(1, 6))
        return Quote(
            security,
            self.stamp("报价"),
            D(10),
            None,
            D(10),
            None,
            levels,
            levels,
            self.stamp("盘口"),
            None,
            None,
            None,
            None,
            (),
        )

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        del deadline, financial
        return SecurityFacts(
            replace(security, name="股票"),
            self.stamp("状态"),
            True,
            False,
            False,
            upper_limit=D(15),
            lower_limit=D(8),
        )

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        del fields
        return {security: self.quote(security, deadline) for security in securities}

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        del fields
        return {security: self.facts(security, deadline) for security in securities}


class _AllowGate:
    def require_planning(self, tx: ReadTx, workflow_id: str, run_id: str, now: datetime) -> SubmissionPermissions:
        del tx, workflow_id, run_id, now
        return SubmissionPermissions(live=True, simulated=True)

    def require_submission(
        self,
        tx: ReadTx,
        workflow_id: str,
        run_id: str,
        now: datetime,
        *,
        environment: TradingEnvironment = "live",
    ) -> None:
        del tx, workflow_id, run_id, now, environment


def _permit_intent(
    clock: _PermitClock,
    unit_id: str,
    code: str,
    node: str,
    priority: int,
    *,
    side: Side = "buy",
    shares: int = 5900,
) -> Intent:
    sizing = (
        TradeSizing("fixed_shares", ConstantValue(float(shares), "shares")) if side == "buy" else TradeSizing("all")
    )
    return Intent(
        node + code,
        "r" + node,
        node,
        0,
        PositionKey(unit_id, Security("SH", code)),
        side,
        sizing,
        TradeRule(priority, Pricing("counterparty", 1)),
        clock.at + timedelta(minutes=3),
    )


def _snapshot(
    snapshot_id: str = "snap-1",
    *,
    received_at: datetime = NOW,
    available_cash: D | None = D("10000.00"),
    frozen_cash: D | None = D("0.00"),
    holdings: tuple[AccountHolding, ...] = (AccountHolding(STOCK, 300, 300),),
    revision: int = 0,
) -> AccountSnapshot:
    return AccountSnapshot(
        account_snapshot_id=snapshot_id,
        received_at=received_at,
        available_cash=available_cash,
        holdings=holdings,
        frozen_cash=frozen_cash,
        resource_revision=revision,
    )


def _reconciliation(snapshot: AccountSnapshot, *, complete: bool = True) -> AccountReconciliation:
    ok = ReconciliationCheck("verified", None)
    checks = ReconciliationChecks(ok, ok, ok, ok, ok)
    return AccountReconciliation(complete, NOW, NOW.date(), checks, snapshot)


def test_account_schema_registered_with_expected_tables_and_change_rules() -> None:
    assert ACCOUNT_SCHEMA in ALL_SCHEMA_COMPONENTS
    assert ACCOUNT_SCHEMA.tables == EXPECTED_ACCOUNT_TABLES

    change_map = {rule.table: rule.topics for rule in ACCOUNT_SCHEMA.change_rules}
    assert change_map == {
        "wb_account": ("account",),
        "wb_account_baseline": ("account",),
        "wb_collection": ("account", "status"),
        "wb_reconciliation": ("account", "status"),
        "wb_collection_blocker": ("account", "status"),
    }


def test_account_store_tx_contract_separate_coverage_and_baseline_and_change_topics() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=published.append)
    store = AccountStore()
    snap = _snapshot()
    baseline = AccountBaseline(
        account_snapshot_id=snap.account_snapshot_id,
        snapshot_received_at=snap.received_at,
        checked_at=NOW + timedelta(seconds=1),
        activity_observed_at=NOW,
        covered_from=NOW.date(),
        covered_through=NOW.date(),
        resource_revision=0,
    )
    try:
        with uow.read() as rtx, pytest.raises(TransactionError):
            store.insert_account(cast(WriteTx, rtx), snap)
        with pytest.raises(TransactionError):
            store.latest_account(rtx)

        with uow.read() as tx:
            assert store.latest_account(tx) is None
            assert store.get_baseline(tx) is None
            assert store.latest_reconciliation(tx) is None
            assert store.list_blockers(tx) == ()
            assert store.get_coverage(tx) == CollectionCoverage(None, None, None, None)

        with uow.write() as tx:
            store.insert_account(tx, snap)
            store.save_baseline(tx, baseline, D("10000.00"), snap.holdings, ())
        assert published == [("account",)]
        published.clear()

        with uow.read() as tx:
            assert store.latest_account(tx) == snap
            assert store.baseline_snapshot_id(tx) == snap.account_snapshot_id
            record = store.get_baseline(tx)
            assert record is not None
            assert record.baseline == baseline
            assert record.snapshot == snap
            assert record.cash_at_read == D("10000.00")
            assert store.get_coverage(tx) == CollectionCoverage(None, None, None, None)

        rec = _reconciliation(snap)
        blocker = AccountResourceIssue("cash", None, "现金证据暂不可用")
        with uow.write() as tx:
            store.save_coverage(
                tx,
                baseline_at=NOW - timedelta(days=1),
                covered_through=NOW.date(),
                checked_at=NOW + timedelta(seconds=2),
            )
            store.save_reconciliation(tx, rec)
            assert store.insert_blocker_if_absent(tx, blocker) is True
            assert store.insert_blocker_if_absent(tx, blocker) is False
        assert published == [("account", "status")]
        published.clear()

        with uow.write() as tx:
            store.save_reconciliation(tx, rec)
            with pytest.raises(ValueError), tx.savepoint("revert_blocker"):
                store.upsert_blocker(tx, AccountResourceIssue("security", STOCK, "局部异常"))
                raise ValueError("回滚阻断")
        assert published == []
        with uow.read() as tx:
            assert store.list_blockers(tx) == (blocker,)
            cov = store.get_coverage(tx)
            assert cov.baseline_at == NOW - timedelta(days=1)
            assert cov.covered_through == NOW.date()
            assert cov.checked_at == NOW + timedelta(seconds=2)
            assert cov.reason is None

        fill = ExternalFill(
            ExternalOrderRef("acct-1", NOW.date(), "0001"),
            NOW.date(),
            "f1",
            STOCK,
            "buy",
            100,
            D("1000.00"),
            NOW,
        )
        with uow.write() as tx:
            store.record_seen_activities(tx, [("seen-1", fill)])
        assert published == []
        with uow.read() as tx:
            assert store.has_seen_activity(tx, "seen-1") is True
            assert store.get_seen_activity(tx, "seen-1") == fill
            assert store.has_seen_activity(tx, "missing") is False
    finally:
        uow.close()


def test_replace_blockers_with_identical_set_emits_zero_notifications() -> None:
    published: list[tuple[ChangeTopic, ...]] = []
    uow = MemoryUnitOfWork(on_change=published.append)
    store = AccountStore()
    try:
        cash_issue = AccountResourceIssue("cash", None, "现金亏空待恢复")
        sec_issue = AccountResourceIssue("security", STOCK, "持仓差额")

        with uow.write() as tx:
            store.replace_blockers(tx, (cash_issue, sec_issue))
        assert published == [("account", "status")]
        published.clear()

        with uow.write() as tx:
            store.replace_blockers(tx, (sec_issue, cash_issue))
        assert published == []

        updated = AccountResourceIssue("cash", None, "新的现金阻断原因")
        with uow.write() as tx:
            store.replace_blockers(tx, (updated, sec_issue))
        assert published == [("account", "status")]
        published.clear()

        with uow.write() as tx:
            store.replace_blockers(tx, ())
        assert published == [("account", "status")]
        published.clear()

        with uow.write() as tx:
            store.replace_blockers(tx, ())
        assert published == []
    finally:
        uow.close()


def test_account_store_persists_baseline_and_coverage_across_disk_reopen(tmp_path: Path) -> None:
    db = replace(
        WorkbenchDatabase.initialize(tmp_path / "account_reopen", components=ALL_SCHEMA_COMPONENTS),
        synchronous="OFF",
    )
    store = AccountStore()
    snap = _snapshot("snap-disk")
    baseline = AccountBaseline(
        account_snapshot_id="snap-disk",
        snapshot_received_at=NOW,
        checked_at=NOW + timedelta(seconds=5),
        activity_observed_at=NOW,
        covered_from=date(2026, 11, 20),
        covered_through=NOW.date(),
        resource_revision=0,
    )
    with db.write() as tx:
        store.insert_account(tx, snap)
        store.save_baseline(tx, baseline, D("10000.00"), snap.holdings, ())
        store.save_coverage(
            tx,
            baseline_at=datetime(2026, 11, 20, 9, 30, tzinfo=BEIJING),
            covered_through=NOW.date(),
            checked_at=NOW + timedelta(seconds=5),
        )
        store.save_reconciliation(tx, _reconciliation(snap))

    reopened = replace(WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    with reopened.read() as tx:
        record = store.get_baseline(tx)
        assert record is not None and record.baseline == baseline and record.snapshot == snap
        coverage = store.get_coverage(tx)
        assert coverage.baseline_at == datetime(2026, 11, 20, 9, 30, tzinfo=BEIJING)
        assert coverage.covered_through == NOW.date()
        assert store.latest_reconciliation(tx) == _reconciliation(snap)


def test_account_service_saved_only_reads_projection_blockers_and_own_reservation_exclusion(tmp_path: Path) -> None:
    stock_b = Security("SZ", "000001")
    rule = FeeRule(D("0.002"), D(5), D(0), D("0.001"), D("0.00025"), D(5))

    class MutableClock:
        def __init__(self, at: datetime) -> None:
            self.at = at

        def now(self) -> datetime:
            return self.at

        def monotonic(self) -> float:
            return 0.0

        def trading_day(self, day: date) -> str:
            return "open" if day.weekday() < 5 else "closed"

        def held_days(self, bought: date, as_of: date) -> int:
            return sum((bought + timedelta(days=i)).weekday() < 5 for i in range(1, (as_of - bought).days + 1))

    clock = MutableClock(NOW)
    db = replace(
        WorkbenchDatabase.initialize(tmp_path / "svc", components=ALL_SCHEMA_COMPONENTS),
        synchronous="OFF",
    )
    ledger = WorkbenchLedger(db, cast(MarketData, clock), clock)
    account = AccountService(db, ledger, clock)

    assert not hasattr(account, "reconcile_account")
    assert not hasattr(account, "require_account_allocation")

    assert account.latest_account() is None
    assert account.latest_unassigned() is None
    assert account.latest_reconciliation() is None
    with db.read() as tx:
        empty = account.account_resources(tx)
        assert empty.baseline is None and empty.available_cash is None and empty.holdings == ()
        assert empty.issues == (AccountResourceIssue("all", None, "尚无账户核对基准"),)

    snap_time = NOW - timedelta(seconds=10)
    check_time = NOW
    snap = _snapshot(
        "snap-base",
        received_at=snap_time,
        available_cash=D("10000.00"),
        frozen_cash=D("0.00"),
        holdings=(AccountHolding(STOCK, 300, 300), AccountHolding(stock_b, 200, 200)),
        revision=0,
    )
    baseline = AccountBaseline(
        account_snapshot_id=snap.account_snapshot_id,
        snapshot_received_at=snap_time,
        checked_at=check_time,
        activity_observed_at=NOW - timedelta(seconds=2),
        covered_from=NOW.date(),
        covered_through=NOW.date(),
        resource_revision=0,
    )
    with db.write() as tx:
        account.save_reconciled_account(tx, snap)
        ledger.establish_external_baseline(tx, snap)
        account.save_account_baseline(tx, baseline)
        account.save_reconciliation(tx, _reconciliation(snap))
        assert account.basis_matches(tx, "snap-base") is True

    uid = ledger.create_unit(UnitConfig("甲", 2)).unit_id
    with db.write() as tx:
        assets = account.unassigned_in_tx(tx)
        preview = ledger.preview_allocation_in_tx(
            tx,
            assets,
            Allocation(
                unit_id=uid,
                account_snapshot_id="snap-base",
                cash=D("4000.00"),
                lots=(AllocateLot(security=STOCK, shares=200, bought=date(2026, 11, 20), amount=D(2000), fee=D(5)),),
            ),
            day=NOW.date(),
        )
        ledger.commit_allocation(tx, preview.allocation_id, assets, "snap-base", day=NOW.date())

    buy_plan = Plan(
        "p-buy",
        "b1",
        ("i1",),
        "n1",
        PositionKey(uid, stock_b),
        "buy",
        D(10),
        300,
        D(6),
        rule,
        TradeRule(1, Pricing("value", value=ConstantValue(10.0, "yuan"))),
        (),
        NOW,
        NOW + timedelta(minutes=5),
        "authorized",
        None,
    )
    sell_plan = Plan(
        "p-sell",
        "b2",
        ("i2",),
        "n2",
        PositionKey(uid, STOCK),
        "sell",
        D(10),
        200,
        D(6),
        rule,
        TradeRule(1, Pricing("value", value=ConstantValue(10.0, "yuan"))),
        (),
        NOW,
        NOW + timedelta(minutes=5),
        "authorized",
        None,
    )
    with db.write() as tx:
        ledger.reserve(tx, "ord-buy", buy_plan, account.account_resources(tx))
        ledger.reserve(tx, "ord-sell", sell_plan, account.account_resources(tx))

    with db.read() as tx:
        res_all = account.account_resources(tx)
        assert res_all.baseline == baseline
        assert res_all.available_cash == D("6994.00")
        holdings_by_sec = {h.security: h for h in res_all.holdings}
        assert holdings_by_sec[STOCK].sellable_shares == 100
        assert holdings_by_sec[stock_b].sellable_shares == 200

        res_excl_buy = account.account_resources(tx, exclude_order_id="ord-buy")
        assert res_excl_buy.available_cash == D("10000.00")
        assert {h.security: h for h in res_excl_buy.holdings}[STOCK].sellable_shares == 100

        res_excl_sell = account.account_resources(tx, exclude_order_id="ord-sell")
        assert res_excl_sell.available_cash == D("6994.00")
        assert {h.security: h for h in res_excl_sell.holdings}[STOCK].sellable_shares == 300

        assert ledger.check_reserved_submission(tx, "ord-buy", buy_plan, res_excl_buy) == res_excl_buy
        assert ledger.check_reserved_submission(tx, "ord-sell", sell_plan, res_excl_sell) == res_excl_sell

        pr = account.plan_resources(tx, buy_plan)
        assert pr.account_baseline == baseline
        assert pr.account_available_cash == D("6994.00")
        assert pr.unit_available_cash == D("994.00")

    with db.write() as tx:
        account.replace_blockers(
            tx,
            (
                AccountResourceIssue("cash", None, "现金亏空待恢复"),
                AccountResourceIssue("security", STOCK, "持仓差额"),
            ),
        )
    with db.read() as tx:
        strict = account.account_resources(tx)
        assert strict.baseline == baseline
        assert strict.available_cash is None
        strict_holdings = {h.security: h for h in strict.holdings}
        assert strict_holdings[STOCK].shares is None and strict_holdings[STOCK].sellable_shares is None
        assert strict_holdings[stock_b].shares == 200 and strict_holdings[stock_b].sellable_shares == 200

        saved = account.saved_resources(tx)
        assert saved.available_cash == D("6994.00")
        assert {h.security: h for h in saved.holdings}[STOCK].sellable_shares == 100
        assert len(saved.issues) == 2

    unassigned = account.latest_unassigned()
    assert unassigned.cash == D("6000.00")
    assert "现金亏空待恢复" in unassigned.differences
    assert "持仓差额" in unassigned.differences

    with db.write() as tx:
        account.replace_blockers(tx, ())
        rev = resource_revision(tx)
        frozen_snap = AccountSnapshot(
            account_snapshot_id="snap-frozen",
            received_at=NOW + timedelta(seconds=1),
            available_cash=D("6994.00"),
            holdings=(AccountHolding(STOCK, 300, 100), AccountHolding(stock_b, 200, 200)),
            frozen_cash=D("3006.00"),
            resource_revision=rev,
            order_freezes=(AccountFreeze("ord-buy", D("3006.00"), 0), AccountFreeze("ord-sell", D(0), 200)),
        )
        frozen_baseline = replace(
            baseline,
            account_snapshot_id="snap-frozen",
            snapshot_received_at=frozen_snap.received_at,
            resource_revision=rev,
        )
        account.save_reconciled_account(tx, frozen_snap)
        account.save_account_baseline(tx, frozen_baseline)

    with db.read() as tx:
        assert account.account_resources(tx).available_cash == D("6994.00")
        assert account.account_resources(tx, exclude_order_id="ord-buy").available_cash == D("10000.00")
        assert {h.security: h for h in account.account_resources(tx, exclude_order_id="ord-sell").holdings}[
            STOCK
        ].sellable_shares == 300

    with pytest.raises(Rejected, match="资源变化"), db.write() as tx:
        account.save_reconciled_account(
            tx, replace(frozen_snap, account_snapshot_id="stale-rev", resource_revision=999)
        )
    with pytest.raises(Rejected, match="早于"), db.write() as tx:
        account.save_reconciled_account(
            tx, replace(frozen_snap, account_snapshot_id="older-snap", received_at=snap_time)
        )
    with pytest.raises(Rejected, match="不同事实"), db.write() as tx:
        account.save_reconciled_account(tx, replace(frozen_snap, available_cash=D("1.00")))

    clock.at = NOW + timedelta(days=1)
    reopened_db = replace(WorkbenchDatabase.open(db.directory, components=ALL_SCHEMA_COMPONENTS), synchronous="OFF")
    reopened_ledger = WorkbenchLedger(reopened_db, cast(MarketData, clock), clock)
    reopened_account = AccountService(reopened_db, reopened_ledger, clock)
    assert reopened_account.latest_account() == frozen_snap
    with reopened_db.read() as tx:
        next_day = reopened_account.account_resources(tx)
        assert next_day.baseline == frozen_baseline
        assert next_day.available_cash is None
        assert any(issue.scope == "all" and issue.reason == "等待当日账户核对" for issue in next_day.issues)


def test_permit_send_excludes_own_reservation_through_account_service_and_rejects_blocker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uow: UnitOfWork = MemoryUnitOfWork()
    try:
        clock = _PermitClock()
        market = _PermitMarket(clock)
        gate = _AllowGate()
        exec_store = ExecutionStore()
        control = Control(clock)
        control.available_cash = D("2005.00")
        control.holdings = (position_fact("600001", "SH", 200, 200),)
        orig_send = control.send
        seq = 0

        def send_with_unique_contract(request: OrderRequest, send_gate: SendGate) -> SendEvidence:
            nonlocal seq
            seq += 1
            result = orig_send(request, send_gate)
            ref = ExternalOrderRef("test", request.order_date, f"{seq:04d}")
            return replace(result, reference=ref)

        monkeypatch.setattr(control, "send", send_with_unique_contract)
        terminal = WorkbenchTerminal(
            uow,
            clock,
            TerminalSession(OfflineTerminal({"account_id": "test"}, clock, control=control), clock),
            origin_store=exec_store,
        )
        ledger = WorkbenchLedger(uow, market, clock)
        account = AccountService(uow, ledger, clock)
        readiness = AccountReadiness(account, clock)
        execution = WorkbenchExecution(
            uow,
            gate,
            ledger,
            market,
            terminal,
            clock,
            store=exec_store,
            submission_resources=account.account_resources,
            account_submission_check=readiness.require_submission,
        )
        collection = AccountCollection(execution, ledger, terminal, account, readiness=readiness)
        coordinator = TradingCoordinator(uow, clock, ledger, account, execution, collection)

        unit = ledger.create_unit(UnitConfig("满仓边界", 2))
        ledger.set_fee_rule(FeeRule(D("0.001"), D(5), D(0), D("0.001"), D("0.00025"), D(5)))
        snap = collection.reconcile().snapshot
        assert snap is not None
        preview = account.preview_allocation(
            Allocation(
                unit_id=unit.unit_id,
                account_snapshot_id=snap.account_snapshot_id,
                cash=D("2005.00"),
                lots=(
                    AllocateLot(
                        security=Security("SH", "600001"),
                        shares=200,
                        bought=clock.now().date() - timedelta(days=1),
                        amount=D(2000),
                        fee=D(5),
                    ),
                ),
            )
        )
        coordinator.confirm_allocation(preview.allocation_id)

        buy_intent = _permit_intent(clock, unit.unit_id, "600002", "buy_node", 0, side="buy")
        (buy_plan,) = execution.plan_batch(Batch("b-buy", "w", "r1", (buy_intent,)))
        assert buy_plan.shares == 200 and buy_plan.limit_price * buy_plan.shares + buy_plan.estimated_fee == D(
            "2005.00"
        )
        buy_order = coordinator.confirm_plan(buy_plan.plan_id)
        assert buy_order.external_order_id is not None
        assert len(control.commands) == 1

        sell_intent = _permit_intent(clock, unit.unit_id, "600001", "sell_node", 0, side="sell")
        (sell_plan,) = execution.plan_batch(Batch("b-sell", "w", "r2", (sell_intent,)))
        assert sell_plan.shares == 200
        sell_order = coordinator.confirm_plan(sell_plan.plan_id)
        assert sell_order.external_order_id is not None
        assert len(control.commands) == 2

        with uow.write() as tx:
            account.upsert_blocker(tx, AccountResourceIssue("security", Security("SH", "600001"), "持仓核对异常"))
        with pytest.raises(Rejected):
            execution.permit_send(sell_order.order_id, sell_plan)
        execution.permit_send(buy_order.order_id, buy_plan)
    finally:
        assert isinstance(uow, MemoryUnitOfWork)
        uow.close()


def test_account_http_endpoints_saved_reads_blockers_plan_resources_and_reopen_baseline(tmp_path: Path) -> None:
    scene = HttpScene(tmp_path / "http_account")
    scene.auction_codes = ["000001"]
    scene.window.holdings = (position_fact("000002", "SZ", 200, 200),)
    terminal_reads: list[datetime] = []

    class CountingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def account(self, deadline: datetime, *, stop: StopSignal | None = None) -> AccountEvidence:
            terminal_reads.append(self.clock.now())
            return super().account(deadline, stop=stop)

    scene.plugin = CountingPlugin
    with scene.open():
        unit = scene.setup_unit("HTTP账户测试", 4000)
        refreshed = scene.call("POST", "account/refresh")
        assert refreshed["complete"]
        reads_after_refresh = len(terminal_reads)

        scene.run(*scene.graph({"s": source("auction_long"), "b": trade(unit)}, [("s", "b")]))
        (plan,) = scene.call("GET", "plans")["items"]
        scene.clock.at += timedelta(seconds=15)
        scene.window.available_cash = D(1)

        snap = scene.call("GET", "account")
        rec = scene.call("GET", "account/reconciliation")
        res = scene.call("GET", "account/resources")
        unassigned = scene.call("GET", "account/unassigned")
        plan_res = scene.call("GET", f"plans/{plan['plan_id']}/resources")

        assert len(terminal_reads) == reads_after_refresh
        assert snap == refreshed["snapshot"]
        assert rec == refreshed
        assert res["baseline"]["account_snapshot_id"] == snap["account_snapshot_id"]
        assert res["baseline"]["snapshot_received_at"] == snap["received_at"]
        assert res["baseline"]["checked_at"] == rec["checked_at"]
        assert D(res["available_cash"]) == D(60000)
        assert D(unassigned["cash"]) == D(56000)
        assert plan_res["account_baseline"] == res["baseline"]
        assert D(plan_res["account_available_cash"]) == D(60000)
        assert D(plan_res["unit_available_cash"]) == D(4000)

        order = scene.call("POST", f"plans/{plan['plan_id']}/confirm")
        assert order["external_order_id"] is not None
        after_order = scene.call("GET", "account/resources")
        assert after_order["baseline"] == res["baseline"]
        assert D(after_order["available_cash"]) < D(60000)
        assert scene.call("GET", "account") == snap
        assert len(terminal_reads) == reads_after_refresh

        scene.window.available_cash = D(60000)
        scene.window.holdings = (position_fact("000002", "SZ", 100, 100),)
        failed = scene.call("POST", "account/refresh")
        assert not failed["complete"]
        blocked_res = scene.call("GET", "account/resources")
        assert D(blocked_res["available_cash"]) == D(60000) - (
            D(plan["limit_price"]) * plan["shares"] + D(plan["estimated_fee"])
        )
        blocked_holding = next(h for h in blocked_res["holdings"] if h["security"]["code"] == "000002")
        assert blocked_holding["shares"] is None and blocked_holding["sellable_shares"] is None
        assert [(i["scope"], i["security"]["code"]) for i in blocked_res["issues"]] == [("security", "000002")]
        blocked_unassigned = scene.call("GET", "account/unassigned")
        assert blocked_unassigned["differences"]
        assert blocked_unassigned["holdings"][0]["shares"] == 200

    with scene.open(plugin_available=False):
        reopened_snap = scene.call("GET", "account")
        reopened_res = scene.call("GET", "account/resources")
        assert reopened_snap == snap
        assert reopened_res["baseline"] == res["baseline"]
        assert reopened_res["issues"]
