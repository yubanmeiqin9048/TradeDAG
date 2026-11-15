"""
外部核对公开入口的隔离业务样例，股池 900 股本金 8910，外部初始 500 股。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from contracts.common import RunContext, Side
from contracts.core import OperationRequest, OrderProgress, OrderState, TaskProgress, TaskStatus
from contracts.execution_rules import BuyPlan
from contracts.market_rules import Board
from contracts.portfolio import TradingPause
from contracts.recovery import (
    AccountQueryScope,
    AutomaticAuthorization,
    ExternalFill,
    ExternalReconciliation,
    RecoveryDifference,
    RecoverySource,
    ResumeRequest,
    SideAuthorization,
)
from contracts.storage import CommitOutcome
from contracts.terminal import (
    AccountPosition,
    ExternalOrderReference,
    FillEvidence,
    HistoryCoverage,
    OrderEvidence,
    OrderStatus,
    SendEvidence,
    SendStatus,
)
from core.application import Application
from storage.sqlite.repositories import SQLiteStorage
from tests.core.test_buying import BuyingScenario, buying_scenario
from tests.fakes.sqlite import CommitFaults


def external_scenario(tmp_path: Path) -> tuple[BuyingScenario, SQLiteStorage, Application]:
    """
    首次可靠查询固定 500 外部股，再通过原单查询核算 900 股买入。
    """
    scenario, storage = buying_scenario(tmp_path)
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    day = scenario.clock.now().date()
    scenario.terminal.result = replace(
        scenario.terminal.result,
        positions=(AccountPosition(scenario.security, 500, 500),),
        history=HistoryCoverage(day, day, day, day, True),
    )
    app = scenario.application()
    app.query_account(AccountQueryScope(scenario.security, Board.MAIN))
    context = RunContext("system-buy", "buy-operation", "pool-1", day, 1, scenario.snapshot.snapshot_id)
    plan = BuyPlan("buy-plan", context, scenario.security, 900, Decimal(10), Decimal(10000), Decimal(9000), Decimal(5))
    reference = ExternalOrderReference(scenario.terminal.account_id, day, "00001")
    order = OrderProgress(
        "buy-order",
        plan,
        TaskStatus.AWAITING_FILLS,
        scenario.clock.now(),
        SendEvidence(SendStatus.ACCEPTED, reference, "隔离已受理"),
        state=OrderState.ACCEPTED,
        board=Board.MAIN,
    )
    task = TaskProgress(
        OperationRequest("system-buy", "pool-1"),
        context,
        scenario.snapshot,
        TaskStatus.AWAITING_FILLS,
        plan=plan,
        order_id=order.order_id,
        send_evidence=order.send_evidence,
        orders=(order,),
    )
    with storage.transaction() as transaction:
        transaction.put_task(task)
        transaction.put_ledger(
            scenario.portfolio.reserve(transaction.get_ledger(), scenario.snapshot, plan, order.order_id)
        )
        assert transaction.commit() == CommitOutcome.COMMITTED
    fill = FillEvidence(reference, day, "system-1", scenario.security, Side.BUY, 900, Decimal(8910), Decimal(5))
    evidence = OrderEvidence(
        reference, scenario.security, Side.BUY, 900, Decimal(10), 900, Decimal(8910), True, OrderStatus.FILLED
    )
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(evidence,),
        fills=(fill,),
        positions=(AccountPosition(scenario.security, 1400, 500),),
        history=HistoryCoverage(day, day, day, day, True),
    )
    app.query("system-buy")
    return scenario, storage, app


def external_fill(
    scenario: BuyingScenario, fill_id: str, quantity: int, side: Side = Side.BUY, days: int = 0
) -> FillEvidence:
    """
    独立终端逐笔证据，日期可以晚于原委托日。
    """
    day = scenario.clock.now().date()
    return FillEvidence(
        ExternalOrderReference(scenario.terminal.account_id, day, "external-" + fill_id),
        day + timedelta(days=days),
        fill_id,
        scenario.security,
        side,
        quantity,
        Decimal(quantity * 10),
        Decimal(5),
    )


def request_for(scenario: BuyingScenario, request_id: str, fills: tuple[FillEvidence, ...]) -> ExternalReconciliation:
    """
    保留原 HTTP 字段的类型化归属声明。
    """
    declared = []
    for item in fills:
        assert item.side is not None
        assert item.fee is not None
        declared.append(
            ExternalFill(
                item.security.code,
                item.reference.order_date,
                item.fill_date,
                item.reference.contract_number,
                item.fill_id,
                item.side,
                item.quantity,
                item.amount,
                item.fee,
            )
        )
    return ExternalReconciliation(
        request_id,
        scenario.security.code,
        scenario.clock.now().date(),
        scenario.clock.now().date(),
        "隔离终端逐笔复核",
        tuple(declared),
    )


def test_external_buy_is_idempotent_preserves_pool_principal_and_requires_separate_resume(tmp_path: Path) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    fill = external_fill(scenario, "external-buy", 100)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(*scenario.terminal.result.fills, fill),
        positions=(AccountPosition(scenario.security, 1500, 600),),
    )
    request = request_for(scenario, "external-1", (fill,))
    audit = app.reconcile_external(request)
    assert audit.status == "passed"
    assert app.reconcile_external(request) == audit
    assert app.reconcile_external(replace(request, request_id="external-2")).status == "passed"
    quantity = app.get_recovery().quantities[0]
    assert (quantity.observed_quantity, quantity.expected_quantity, quantity.external_quantity) == (1500, 1500, 600)
    holding = app.get_ledger().holdings[0]
    assert (holding.quantity, holding.principal) == (900, Decimal(8910))
    assert app.get_ledger().pauses
    assert app.resume(ResumeRequest("resume", "stock:000001")).status == "passed"
    assert not app.get_recovery().authorization.buy.enabled and not app.get_recovery().authorization.sell.enabled
    storage.close()


def test_missing_terminal_fill_side_keeps_failed_audit_and_risk_after_sqlite_reopen(tmp_path: Path) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    fill = external_fill(scenario, "missing-side", 100)
    request = request_for(scenario, "missing-side", (fill,))
    # 人工声明有 BUY；终端缺失方向时只能保存坏证据，不能补值核算。
    missing_side = replace(fill, side=None)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(*scenario.terminal.result.fills, missing_side),
        positions=(AccountPosition(scenario.security, 1500, 600),),
    )
    before = app.get_ledger()
    known = app.get_recovery()
    audit = app.reconcile_external(request)
    assert audit.status == "failed" and app.reconcile_external(request) == audit
    assert audit.observation is not None and audit.observation.result is not None
    assert audit.observation.result.fills[-1] == missing_side
    ledger = app.get_ledger()
    assert replace(ledger, pauses=before.pauses) == before
    assert any(item.security == scenario.security for item in ledger.pauses)
    recovery = app.get_recovery()
    assert recovery.boundary == known.boundary and recovery.system_fills == known.system_fills
    assert recovery.external_fills == () and recovery.unresolved_stocks == (scenario.security,)
    quantity = recovery.quantities[0]
    assert (quantity.observed_quantity, quantity.expected_quantity, quantity.external_quantity) == (1500, 1400, 500)
    storage.close()

    scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
    rebuilt = scenario.application()
    assert rebuilt.get_ledger() == ledger and rebuilt.get_recovery() == recovery
    saved = rebuilt.get_recovery().audits[-1]
    assert saved == audit and saved.observation is not None and saved.observation.result is not None
    assert saved.observation.result.fills[-1].side is None
    assert saved.request == request and request.external_fills[0].side == Side.BUY
    # 即使终端后来补齐证据，同 ID 仍返回原失败审计。
    scenario.terminal.result = replace(scenario.terminal.result, fills=(*scenario.terminal.result.fills[:-1], fill))
    assert rebuilt.reconcile_external(request) == saved
    # 重新核对读回的坏证据仍失败，不能因反序列化升级为已核验成交或解除暂停。
    scenario.terminal.result = saved.observation.result
    repeated = rebuilt.reconcile_external(replace(request, request_id="missing-side-recheck"))
    assert repeated.status == "failed"
    assert repeated.observation is not None and repeated.observation.result is not None
    assert repeated.observation.result.fills[-1].side is None
    assert rebuilt.resume(ResumeRequest("missing-side-resume", "stock:000001")).status == "failed"
    assert rebuilt.get_ledger() == ledger
    assert rebuilt.get_recovery().system_fills == known.system_fills
    assert rebuilt.get_recovery().external_fills == ()
    assert len(scenario.terminal.sent) == 0
    reopened.close()


@pytest.mark.parametrize("future_days", [0, 3])
def test_earlier_external_oversell_cannot_use_same_day_or_future_buys(tmp_path: Path, future_days: int) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    sell = external_fill(scenario, "oversell", 600, Side.SELL)
    buy = external_fill(scenario, "later-buy", 700, days=future_days)
    boundary = app.get_recovery().boundary
    assert boundary is not None
    scenario.clock.current += timedelta(days=future_days)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(*scenario.terminal.result.fills, sell, buy),
        positions=(AccountPosition(scenario.security, 1500, 600),),
        history=HistoryCoverage(
            boundary.history_start,
            scenario.clock.now().date(),
            boundary.history_start,
            scenario.clock.now().date(),
            True,
        ),
    )
    request = replace(request_for(scenario, "oversell", (buy, sell)), history_start=boundary.history_start)
    before = app.get_ledger()
    assert app.reconcile_external(request).status == "failed"
    quantity = app.get_recovery().quantities[0]
    assert (quantity.expected_quantity, quantity.external_quantity) == (1400, 500)
    assert app.get_ledger().holdings == before.holdings and app.get_ledger().lots == before.lots
    assert app.get_recovery().unresolved_stocks == (scenario.security,)
    assert app.resume(ResumeRequest("resume-oversell", "stock:000001")).status == "failed"
    storage.close()


def test_equal_quantity_does_not_erase_earlier_difference_and_complete_roundtrip_requires_resume(
    tmp_path: Path,
) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    sell = external_fill(scenario, "external-sell", 100, Side.SELL)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(*scenario.terminal.result.fills, sell),
        positions=(AccountPosition(scenario.security, 1300, 400),),
    )
    app.query_account(AccountQueryScope(scenario.security, Board.MAIN))
    buy = external_fill(scenario, "roundtrip-buy", 100)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(*scenario.terminal.result.fills, buy),
        positions=(AccountPosition(scenario.security, 1400, 500),),
    )
    assert app.resume(ResumeRequest("premature", "stock:000001")).status == "failed"
    assert app.get_recovery().unresolved_stocks == (scenario.security,)
    assert app.reconcile_external(request_for(scenario, "roundtrip", (sell, buy))).status == "passed"
    assert app.get_ledger().pauses
    assert app.resume(ResumeRequest("resume-roundtrip", "stock:000001")).status == "passed"
    storage.close()


@pytest.mark.parametrize(
    "fault",
    ["fee", "side", "quantity", "amount", "reference", "identity", "security", "duplicate", "missing", "residual"],
)
def test_conflicting_external_evidence_rolls_back_and_latches_risk(tmp_path: Path, fault: str) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    fill = external_fill(scenario, "external-buy", 100)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(*scenario.terminal.result.fills, fill),
        positions=(AccountPosition(scenario.security, 1500, 600),),
    )
    request = request_for(scenario, "conflict", (fill,))
    declared = request.external_fills[0]
    if fault == "fee":
        declared = replace(declared, fee_yuan=Decimal(6))
    elif fault == "side":
        declared = replace(declared, side=Side.SELL)
    elif fault == "quantity":
        declared = replace(declared, quantity=101)
    elif fault == "amount":
        declared = replace(declared, amount_yuan=Decimal(1001))
    elif fault == "reference":
        declared = replace(declared, contract_no="different")
    elif fault == "identity":
        declared = replace(declared, trade_id="different")
    elif fault == "security":
        declared = replace(declared, stock_code="000002")
    elif fault == "residual":
        scenario.terminal.result = replace(
            scenario.terminal.result, positions=(AccountPosition(scenario.security, 1501, 600),)
        )
    elif fault == "missing":
        scenario.terminal.result = replace(scenario.terminal.result, history=None)
    request = replace(request, external_fills=(declared, declared) if fault == "duplicate" else (declared,))
    before = app.get_ledger()
    audit = app.reconcile_external(request)
    assert audit.status == "failed" and app.reconcile_external(request) == audit
    assert app.get_recovery().external_fills == () and app.get_recovery().quantities[0].external_quantity == 500
    assert app.get_ledger().holdings == before.holdings
    assert app.get_recovery().unresolved_stocks == (scenario.security,)
    assert app.reconcile_external(request_for(scenario, "correct", (fill,))).status == (
        "failed" if fault in ("missing", "residual") else "passed"
    )
    storage.close()


def test_first_incomplete_history_cannot_be_upgraded_by_later_complete_snapshot(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 500, 500),)
    )
    app = scenario.application()
    first = app.query_account(AccountQueryScope(scenario.security, Board.MAIN)).boundary
    assert first is not None and not first.trusted
    fill = external_fill(scenario, "new-buy", 100)
    day = scenario.clock.now().date()
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(fill,),
        positions=(AccountPosition(scenario.security, 600, 600),),
        history=HistoryCoverage(day, day, day, day, True),
    )
    app.query_account(AccountQueryScope(scenario.security, Board.MAIN))
    assert app.get_recovery().boundary == first
    assert app.reconcile_external(request_for(scenario, "untrusted", (fill,))).status == "failed"
    assert app.get_recovery().quantities[0].external_quantity == 500
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_recovery().boundary == first
    reopened.close()


def test_reflected_old_fill_is_not_readded_and_cannot_be_changed(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    old = external_fill(scenario, "reflected", 200)
    day = scenario.clock.now().date()
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(old,),
        positions=(AccountPosition(scenario.security, 500, 500),),
        history=HistoryCoverage(day, day, day, day, True),
    )
    app = scenario.application()
    app.query_account(AccountQueryScope(scenario.security, Board.MAIN))
    fill = external_fill(scenario, "new-buy", 100)
    scenario.terminal.result = replace(
        scenario.terminal.result, fills=(old, fill), positions=(AccountPosition(scenario.security, 600, 600),)
    )
    assert app.reconcile_external(request_for(scenario, "new-only", (fill,))).status == "passed"
    assert app.get_recovery().quantities[0].external_quantity == 600
    boundary = app.get_recovery().boundary
    assert boundary is not None and boundary.reflected_fills == (old,)
    scenario.terminal.result = replace(scenario.terminal.result, fills=(replace(old, fee=Decimal(6)), fill))
    assert app.reconcile_external(request_for(scenario, "changed-old", (fill,))).status == "failed"
    assert app.get_recovery().quantities[0].external_quantity == 600
    storage.close()


def test_new_security_after_boundary_starts_at_zero_until_evidence_and_remains_external(tmp_path: Path) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    security = replace(scenario.security, code="000002")
    fill = replace(external_fill(scenario, "new-stock", 100), security=security)
    scenario.terminal.result = replace(
        scenario.terminal.result,
        fills=(*scenario.terminal.result.fills, fill),
        positions=(*scenario.terminal.result.positions, AccountPosition(security, 100, 100)),
    )
    app.query_account(AccountQueryScope(security, Board.MAIN))
    quantity = next(item for item in app.get_recovery().quantities if item.security == security)
    assert (quantity.expected_quantity, quantity.external_quantity) == (0, 0)
    request = replace(request_for(scenario, "new-stock", (fill,)), stock_code=security.code)
    assert app.reconcile_external(request).status == "passed"
    quantity = next(item for item in app.get_recovery().quantities if item.security == security)
    assert (quantity.observed_quantity, quantity.expected_quantity, quantity.external_quantity) == (100, 100, 100)
    assert len(app.get_ledger().holdings) == len(app.get_ledger().lots) == 1
    assert app.resume(ResumeRequest("new-resume", "stock:000002")).status == "passed"
    storage.close()


@pytest.mark.parametrize(
    "outcome,persist", [(CommitOutcome.FAILED, False), (CommitOutcome.UNKNOWN, False), (CommitOutcome.UNKNOWN, True)]
)
def test_external_commit_failure_rolls_back_accounting_but_keeps_observed_risk(
    tmp_path: Path, outcome: CommitOutcome, persist: bool
) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage, app = external_scenario(tmp_path)
        fill = external_fill(scenario, "external-buy", 100)
        scenario.terminal.result = replace(
            scenario.terminal.result,
            fills=(*scenario.terminal.result.fills, fill),
            positions=(AccountPosition(scenario.security, 1500, 600),),
        )
        request = request_for(scenario, "commit-gap", (fill,))
        faults.fail_next_commit(outcome, persist=persist)
        audit = app.reconcile_external(request)
        assert audit.status == ("passed" if persist else "failed")
        quantity = app.get_recovery().quantities[0]
        assert quantity.observed_quantity == 1500
        assert quantity.expected_quantity == (1500 if persist else 1400)
        assert quantity.external_quantity == (600 if persist else 500)
        assert app.get_ledger().holdings[0].principal == Decimal(8910)
        assert app.get_ledger().pauses
        storage.close()
        reopened = SQLiteStorage.open(tmp_path / "data")
        assert reopened.get_recovery().audits[-1] == audit
        reopened.close()


def test_unknown_commit_is_confirmed_only_by_readable_matching_audit(tmp_path: Path) -> None:
    from contracts.errors import StorageUnavailable

    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage, app = external_scenario(tmp_path)
        fill = external_fill(scenario, "external-buy", 100)
        scenario.terminal.result = replace(
            scenario.terminal.result,
            fills=(*scenario.terminal.result.fills, fill),
            positions=(AccountPosition(scenario.security, 1500, 600),),
        )
        request = request_for(scenario, "unknown-read", (fill,))
        original_read = storage.get_recovery
        calls = 0

        def read():
            nonlocal calls
            calls += 1
            if calls >= 3:
                raise StorageUnavailable("隔离测试：可靠重新读取不可用。")
            return original_read()

        storage.get_recovery = read
        faults.fail_next_commit(CommitOutcome.UNKNOWN, persist=True)
        with pytest.raises(StorageUnavailable):
            app.reconcile_external(request)
        storage.get_recovery = original_read
        audit = app.reconcile_external(request)
        assert audit.status == "passed" and original_read().audits[-1] == audit
        assert original_read().quantities[0].external_quantity == 600
        assert len(scenario.terminal.sent) == 0
        storage.close()


def test_scope_resume_cannot_bypass_account_pause_or_unfinished_typed_recovery(tmp_path: Path) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    state = app.get_recovery()
    source = RecoverySource(
        "restore-new-format",
        "isolated-instance",
        7,
        scenario.clock.now(),
        scenario.clock.now().date(),
        (RecoveryDifference("external_fills", ("missing-external",), scenario.security),),
        True,
    )
    authorization = AutomaticAuthorization(
        SideAuthorization(True, 4, (("pool-1", 1),)), SideAuthorization(True, 9, (("pool-1", 1),))
    )
    with storage.transaction() as transaction:
        transaction.put_recovery(replace(state, sources=(source,), authorization=authorization))
        transaction.put_ledger(
            replace(
                transaction.get_ledger(),
                pauses=(
                    TradingPause(None, None, "隔离恢复待核对", scenario.clock.now()),
                    TradingPause(scenario.security, None, "隔离证券暂停", scenario.clock.now()),
                ),
            )
        )
        assert transaction.commit() == CommitOutcome.COMMITTED
    assert app.resume(ResumeRequest("local", "stock:000001")).status == "failed"
    assert app.resume(ResumeRequest("global", "account")).status == "failed"
    assert any(item.security is None for item in app.get_ledger().pauses)
    restored = app.prepare_recovery()
    assert not restored.authorization.buy.enabled and not restored.authorization.sell.enabled
    assert (restored.authorization.buy.generation, restored.authorization.sell.generation) == (5, 10)
    assert restored.authorization.buy.confirmed_pools == (("pool-1", 1),)
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_recovery().sources == (source,)
    assert reopened.get_recovery().authorization == restored.authorization
    reopened.close()


def test_resume_observation_survives_failed_transaction_and_later_matching_quantity(tmp_path: Path) -> None:
    scenario, storage, app = external_scenario(tmp_path)
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 1300, 400),)
    )
    assert app.resume(ResumeRequest("observe-failed", "stock:000001")).status == "failed"
    assert app.get_recovery().unresolved_stocks == (scenario.security,)
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 1400, 500),)
    )
    assert app.resume(ResumeRequest("later-equal", "stock:000001")).status == "failed"
    assert app.get_recovery().unresolved_stocks == (scenario.security,)
    storage.close()
