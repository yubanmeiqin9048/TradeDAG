"""
账户核对存储、核对基准与账户资源查询的契约与行为测试。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path
from typing import cast

import pytest

from app.plugin_api.terminal import Exchange, ExternalOrderReference, FillEvidence
from app.plugin_api.terminal import Security as TerminalSecurity
from app.plugin_api.terminal import Side as TerminalSide
from contracts.common import Security
from contracts.ledger import (
    AccountBaseline,
    AccountHolding,
    AccountReconciliation,
    AccountResourceIssue,
    AccountSnapshot,
    ReconciliationCheck,
    ReconciliationChecks,
)
from contracts.runtime import TransactionError, WriteTx
from storage.account import ACCOUNT_SCHEMA, AccountStore, CollectionCoverage
from storage.change_tracking import ChangeTopic
from storage.database import WorkbenchDatabase
from storage.registry import SCHEMA_COMPONENTS
from tests.memory_uow import MemoryUnitOfWork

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


def test_account_schema_registered_and_legacy_account_bridge_removed() -> None:
    assert ACCOUNT_SCHEMA in SCHEMA_COMPONENTS
    assert ACCOUNT_SCHEMA.tables == EXPECTED_ACCOUNT_TABLES
    assert all(component.name != "legacy_account_state" for component in SCHEMA_COMPONENTS)

    change_map = {rule.table: rule.topics for rule in ACCOUNT_SCHEMA.change_rules}
    assert change_map == {
        "wb_account": ("account",),
        "wb_account_baseline": ("account",),
        "wb_collection": ("account", "status"),
        "wb_reconciliation": ("account", "status"),
        "wb_collection_blocker": ("account", "status"),
    }

    from storage import _legacy_bridge as legacy_bridge
    from storage import account_state

    assert not hasattr(legacy_bridge, "LegacyAccountBridge")
    assert not hasattr(legacy_bridge, "LegacyAccountBaselineRecord")
    assert not hasattr(account_state, "initialize_legacy_account_tables")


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

        # 初始状态：活动覆盖起点与滚动推算基准分别建模且均为空。
        with uow.read() as tx:
            assert store.latest_account(tx) is None
            assert store.get_baseline(tx) is None
            assert store.latest_reconciliation(tx) is None
            assert store.list_blockers(tx) == ()
            assert store.get_coverage(tx) == CollectionCoverage(None, None, None, None)

        # 写入快照与滚动推算基准仅触发 account 主题；不改写活动覆盖表 wb_collection。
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

        # 写入活动覆盖进度、核对结果与阻断触发 account + status 主题；原值覆写不重复发通知。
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

        # 重复写相同值不发误报通知；SAVEPOINT 回滚同时撤销数据与通知。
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

        # 已见活动证据独立记录且不触发 account/status 主题。
        fill = FillEvidence(
            ExternalOrderReference("acct-1", NOW.date(), "0001"),
            NOW.date(),
            "f1",
            TerminalSecurity(Exchange.SH, STOCK.code),
            TerminalSide.BUY,
            100,
            D("1000.00"),
            None,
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


def test_account_store_persists_baseline_and_coverage_across_disk_reopen(tmp_path: Path) -> None:
    db = replace(WorkbenchDatabase.initialize(tmp_path / "account_reopen"), synchronous="OFF")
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

    reopened = replace(WorkbenchDatabase.open(db.directory), synchronous="OFF")
    with reopened.read() as tx:
        record = store.get_baseline(tx)
        assert record is not None and record.baseline == baseline and record.snapshot == snap
        coverage = store.get_coverage(tx)
        assert coverage.baseline_at == datetime(2026, 11, 20, 9, 30, tzinfo=BEIJING)
        assert coverage.covered_through == NOW.date()
        assert store.latest_reconciliation(tx) == _reconciliation(snap)


def test_portfolio_has_zero_account_or_bridge_dependencies_and_account_has_no_raw_sql() -> None:
    import ast

    root = Path(__file__).resolve().parent.parent
    sql_prefixes = ("SELECT ", "INSERT ", "UPDATE ", "DELETE ", "CREATE TABLE", "CREATE TRIGGER")

    for pkg, forbidden_modules in (
        ("portfolio", ("sqlite3", "storage._legacy_bridge", "account")),
        ("account", ("sqlite3", "storage._legacy_bridge")),
    ):
        pkg_dir = root / pkg
        assert pkg_dir.is_dir(), f"缺少包目录 {pkg}"
        for path in sorted(pkg_dir.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        for prefix in forbidden_modules:
                            assert alias.name != prefix and not alias.name.startswith(prefix + "."), (
                                f"{path.relative_to(root)} 不应导入 {alias.name}"
                            )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    for prefix in forbidden_modules:
                        assert node.module != prefix and not node.module.startswith(prefix + "."), (
                            f"{path.relative_to(root)} 不应导入 {node.module}"
                        )
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    upper = node.value.lstrip().upper()
                    assert not any(upper.startswith(prefix) for prefix in sql_prefixes), (
                        f"{path.relative_to(root)} 不应包含原始 SQL：{node.value!r}"
                    )


def test_account_service_saved_only_reads_projection_blockers_and_own_reservation_exclusion(tmp_path: Path) -> None:
    from account import AccountService
    from contracts.common import PositionKey, Rejected
    from contracts.data import MarketData
    from contracts.execution import Plan
    from contracts.ledger import AccountFreeze, FeeRule, UnitConfig
    from contracts.workflows import Pricing, TradeRule
    from management.forms import AllocateLot, Allocation
    from portfolio import WorkbenchLedger

    stock_b = Security("SZ", "000001")
    rule = FeeRule(D("0.002"), D(5), D(0), D("0.001"))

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
    db = replace(WorkbenchDatabase.initialize(tmp_path / "svc"), synchronous="OFF")
    ledger = WorkbenchLedger(db, cast(MarketData, clock), clock)
    account = AccountService(db, ledger, clock)

    reconcile_calls: list[datetime] = []

    def fail_if_called() -> AccountReconciliation:
        reconcile_calls.append(clock.now())
        raise AssertionError("普通账户读取不应触发外部核对")

    account.reconcile_account = fail_if_called

    # 尚未保存快照或基准时的保存读取：明确报告缺失或无基准，且不触发外部核对。
    with pytest.raises(Rejected, match="尚无账户快照"):
        account.latest_account()
    assert account.latest_reconciliation() is None
    with db.read() as tx:
        empty = account.account_resources(tx)
        assert empty.baseline is None and empty.available_cash is None and empty.holdings == ()
        assert empty.issues == (AccountResourceIssue("all", None, "尚无账户核对基准"),)
    assert reconcile_calls == []

    # 写入实测快照、建立外部基准与滚动推算基准，并核验快照时间与核对时间区分保留。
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

    uid = ledger.create_unit(UnitConfig("甲", 2, "equal_batch")).unit_id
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

    # 预占一笔买单与一笔卖单，验证本原单排除与他单扣减。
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
        TradeRule(1, Pricing("fixed", price=D(10))),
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
        TradeRule(1, Pricing("fixed", price=D(10))),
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

        # 排除买单自身占用：可用现金还原为 10000，卖单占用仍被扣除。
        res_excl_buy = account.account_resources(tx, exclude_order_id="ord-buy")
        assert res_excl_buy.available_cash == D("10000.00")
        assert {h.security: h for h in res_excl_buy.holdings}[STOCK].sellable_shares == 100

        # 排除卖单自身占用：STOCK 可卖量还原为 300，买单资金占用仍被扣除。
        res_excl_sell = account.account_resources(tx, exclude_order_id="ord-sell")
        assert res_excl_sell.available_cash == D("6994.00")
        assert {h.security: h for h in res_excl_sell.holdings}[STOCK].sellable_shares == 300

        # ledger.check_reserved_submission 接收账户推算结果，不反向依赖账户模块。
        assert ledger.check_reserved_submission(tx, "ord-buy", buy_plan, res_excl_buy) == res_excl_buy
        assert ledger.check_reserved_submission(tx, "ord-sell", sell_plan, res_excl_sell) == res_excl_sell

        # 计划资源展示在同一事务内组合单元账本与账户推算资源。
        pr = account.plan_resources(tx, buy_plan)
        assert pr.account_baseline == baseline
        assert pr.account_available_cash == D("6994.00")
        assert pr.unit_available_cash == D("994.00")

    # 局部阻断：现金阻断仅清空 available_cash；局部证券阻断仅清空该证券份额；saved_basis 仍展示保存数值与问题。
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

    # 快照已含逐单冻结且被保存为新基准时，exclude_order_id 同样还原该原单冻结而不重复扣减。
    with db.write() as tx:
        account.replace_blockers(tx, ())
        from storage.account_state import resource_revision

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

    # 资源版本失配、快照时间倒退与同身份不同内容均被拒绝；重开后基准与阻断完整保留。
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

    # 次日未核对：保留保存基准并报告“等待当日账户核对”，重开后依然保留。
    clock.at = NOW + timedelta(days=1)
    reopened_db = replace(WorkbenchDatabase.open(db.directory), synchronous="OFF")
    reopened_ledger = WorkbenchLedger(reopened_db, cast(MarketData, clock), clock)
    reopened_account = AccountService(reopened_db, reopened_ledger, clock)
    assert reopened_account.latest_account() == frozen_snap
    with reopened_db.read() as tx:
        next_day = reopened_account.account_resources(tx)
        assert next_day.baseline == frozen_baseline
        assert next_day.available_cash is None
        assert any(issue.scope == "all" and issue.reason == "等待当日账户核对" for issue in next_day.issues)
    assert reconcile_calls == []


def test_permit_send_excludes_own_reservation_through_account_service_and_rejects_blocker(tmp_path: Path) -> None:
    from account import AccountService
    from app.plugin_api.terminal import BeforeSendError, ManagedSession
    from contracts.execution import Batch
    from contracts.ledger import FeeRule, UnitConfig
    from execution_rules import WorkbenchExecution
    from execution_rules.collection import AccountCollection
    from execution_rules.terminal import WorkbenchTerminal
    from management.forms import AllocateLot, Allocation
    from portfolio import WorkbenchLedger
    from tests.terminal_fake import Control, OfflineTerminal, position_fact
    from tests.test_execution import Scene

    scene = Scene(tmp_path / "permit")
    control = Control(scene.clock)
    control.available_cash = D("2005.00")
    control.holdings = (position_fact("600001", "SH", 200, 200),)
    orig_send = control.send
    seq = 0

    def send_with_unique_contract(request, context):
        nonlocal seq
        seq += 1
        result = orig_send(request, context)
        ref = ExternalOrderReference("test", request.order_date, f"{seq:04d}")
        return replace(result, reference=ref)

    control.send = send_with_unique_contract  # type: ignore[method-assign]
    terminal = WorkbenchTerminal(
        scene.db,
        scene.clock,
        ManagedSession(OfflineTerminal({"account_id": "test"}, scene.clock, control=control), scene.clock),
    )
    ledger = WorkbenchLedger(scene.db, scene.market, scene.clock)
    account = AccountService(scene.db, ledger, scene.clock)
    execution = WorkbenchExecution(
        scene.db,
        scene.gate,
        ledger,
        scene.market,
        terminal,
        scene.clock,
        submission_resources=account.account_resources,
        account_submission_check=lambda tx, plan: collection.require_submission(tx, plan),
    )
    collection = AccountCollection(execution, ledger, terminal, account)
    account.reconcile_account = collection.reconcile
    account.require_account_allocation = collection.require_allocation
    terminal.submission_permit = execution.permit_send
    terminal.on_dispatch = execution.mark_dispatched

    unit = ledger.create_unit(UnitConfig("满仓边界", 2, "equal_batch"))
    ledger.set_fee_rule(FeeRule(D("0.001"), D(5), D(0), D("0.001")))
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
                    bought=scene.clock.now().date() - timedelta(days=1),
                    amount=D(2000),
                    fee=D(5),
                ),
            ),
        )
    )
    account.confirm_allocation(preview.allocation_id)

    # 买单恰好耗尽全部 2005 元可用资金；permit_send 必须排除本原单预占才能放行。
    buy_intent = replace(
        scene.intent("600002", "buy_node", 0, side="buy"),
        position=replace(scene.intent("600002", "buy_node", 0, side="buy").position, unit_id=unit.unit_id),
    )
    (buy_plan,) = execution.plan_batch(Batch("b-buy", "w", "r1", (buy_intent,)))
    assert buy_plan.shares == 200 and buy_plan.limit_price * buy_plan.shares + buy_plan.estimated_fee == D("2005.00")
    buy_order = execution.confirm_plan(buy_plan.plan_id)
    assert buy_order.external_order_id is not None
    assert len(control.commands) == 1

    # 卖单恰好耗尽全部 200 股可卖量；permit_send 同样排除本原单卖量预占并放行。
    sell_intent = replace(
        scene.intent("600001", "sell_node", 0, side="sell"),
        position=replace(scene.intent("600001", "sell_node", 0, side="sell").position, unit_id=unit.unit_id),
    )
    (sell_plan,) = execution.plan_batch(Batch("b-sell", "w", "r2", (sell_intent,)))
    assert sell_plan.shares == 200
    sell_order = execution.confirm_plan(sell_plan.plan_id)
    assert sell_order.external_order_id is not None
    assert len(control.commands) == 2

    # 注入局部证券阻断后，对受影响原单复查 permit_send 必须严格拒绝，不受影响的买单复查仍通过。
    with scene.db.write() as tx:
        account.upsert_blocker(tx, AccountResourceIssue("security", Security("SH", "600001"), "持仓核对异常"))
    with pytest.raises(BeforeSendError):
        execution.permit_send(sell_order.order_id, sell_plan)
    execution.permit_send(buy_order.order_id, buy_plan)


def test_account_http_endpoints_saved_reads_blockers_plan_resources_and_reopen_baseline(tmp_path: Path) -> None:
    from app.plugin_api import ConfigValue, PluginContext
    from app.plugin_api.terminal import AccountEvidence, CommandContext
    from tests.terminal_fake import OfflinePlugin, position_fact
    from tests.test_trading_journeys import Scene as HttpScene
    from tests.test_trading_journeys import source, trade

    scene = HttpScene(tmp_path / "http_account")
    scene.auction_codes = ["000001"]
    scene.window.holdings = (position_fact("000002", "SZ", 200, 200),)
    terminal_reads: list[datetime] = []

    class CountingPlugin(OfflinePlugin):
        def __init__(self, config: dict[str, ConfigValue], context: PluginContext) -> None:
            super().__init__(config, context, control=scene.window)

        def account(self, context: CommandContext) -> AccountEvidence:
            terminal_reads.append(self.clock.now())
            return super().account(context)

    scene.plugin = CountingPlugin
    with scene.open():
        unit = scene.setup_unit("HTTP账户测试", 4000)
        refreshed = scene.call("POST", "account/refresh")
        assert refreshed["complete"]
        reads_after_refresh = len(terminal_reads)

        # 生成一笔买单计划但不确认；所有账户与计划资源 GET 均仅使用保存结果，零终端读取。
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

        # 确认计划产生买单预占后，推算资源立刻与账本预占组合扣减，但实测快照保持原采集结果不变。
        order = scene.call("POST", f"plans/{plan['plan_id']}/confirm")
        assert order["external_order_id"] is not None
        after_order = scene.call("GET", "account/resources")
        assert after_order["baseline"] == res["baseline"]
        assert D(after_order["available_cash"]) < D(60000)
        assert scene.call("GET", "account") == snap
        assert len(terminal_reads) == reads_after_refresh

        # 触发局部持仓不一致阻断：现金与另一证券仍可用，仅受影响证券在推算资源中置空；未分配仍保留保存基准及问题。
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

    # 重开隔离库后保存基准与核对记录完整保留，普通读取仍不触发采集。
    with scene.open(plugin_available=False):
        reopened_snap = scene.call("GET", "account")
        reopened_res = scene.call("GET", "account/resources")
        assert reopened_snap == snap
        assert reopened_res["baseline"] == res["baseline"]
        assert reopened_res["issues"]
