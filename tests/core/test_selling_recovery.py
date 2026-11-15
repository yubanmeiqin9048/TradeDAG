"""
合入 #49 后通过共享卖出夹具验证人工核对、份额分配及跨日重开。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from contracts.core import CancelAction, OrderState
from contracts.errors import ContractViolation, StorageUnavailable
from contracts.recovery import AccountQuantity, ExternalBoundary, ManualReconciliation, ReconciledFill, ResumeRequest
from contracts.storage import CommitOutcome
from contracts.terminal import CancelRequest, HistoryCoverage, SendStatus
from storage.sqlite.repositories import SQLiteStorage
from tests.core.test_selling import SellingScenario, publish_sell, run_sell, selling_scenario
from tests.fakes.sqlite import CommitFaults


def trusted_selling_boundary(scenario: SellingScenario, storage: SQLiteStorage) -> None:
    """
    夹具仅补种新格式可信边界，保留已有两池 lot 与真实核算路径。
    """
    day = scenario.clock.now().date()
    scenario.terminal.result = replace(scenario.terminal.result, history=HistoryCoverage(day, day, day, day, True))
    with storage.transaction() as transaction:
        state = transaction.get_recovery()
        transaction.put_recovery(
            replace(
                state,
                account_id=scenario.terminal.account_id,
                boundary=ExternalBoundary(day, scenario.clock.now(), True, ()),
                quantities=(AccountQuantity(scenario.security, 2300, 2300, 500, 2300, scenario.clock.now(), 500),),
            )
        )
        assert transaction.commit() == CommitOutcome.COMMITTED


def test_manual_sell_partial_cancel_consumes_existing_allocation_once_and_preserves_other_pool(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    capabilities = scenario.terminal.capabilities
    scenario.terminal.capabilities = lambda: replace(
        capabilities(),
        features=tuple(replace(item, supported=True, available=True) for item in capabilities().features),
    )
    scenario.terminal.receipt_status = SendStatus.UNKNOWN
    trusted_selling_boundary(scenario, storage)
    app = scenario.application()
    task = run_sell(app)
    assert task is not None
    order = task.orders[0]
    assert order.send_evidence is not None and order.send_evidence.reference is not None
    reference = order.send_evidence.reference
    publish_sell(scenario, 200, Decimal(2100), Decimal(2), cancelled=True)
    request = ManualReconciliation(
        "manual-sell",
        order.order_id,
        reference.contract_number,
        reference.order_date,
        "cancelled",
        200,
        Decimal(2100),
        Decimal(2),
        "pool-1",
        700,
        "隔离真实卖出核对",
        (ReconciledFill("sell-fill", reference.order_date, 200, Decimal(2100), Decimal(2)),),
    )
    audit = app.reconcile_manual(request)
    assert audit.status == "passed"
    assert app.reconcile_manual(request) == audit
    ledger = app.get_ledger()
    own = next(item for item in ledger.holdings if item.pool_id == "pool-1")
    other = next(item for item in ledger.holdings if item.pool_id == "pool-2")
    assert (own.quantity, own.principal, own.cost) == (700, Decimal(6930), Decimal("6933.89"))
    assert (other.quantity, other.principal) == (900, Decimal(8910))
    assert ledger.sell_reservations == () and ledger.cash == Decimal(12098)
    assert len(ledger.fills) == 1 and len(ledger.lots) == 2
    assert any(item.sell_only and item.pool_id == "pool-1" for item in ledger.pauses)
    assert app.resume(ResumeRequest("resume-scope", "stock:000001")).status == "passed"
    scenario.market.bid = Decimal("9.80")
    app.sell_resume("resume-sell", order.order_id)
    resumed = app.run_next()
    assert resumed is not None
    assert scenario.terminal.sent[-1].quantity == 700 and scenario.terminal.sent[-1].limit_price == Decimal("9.80")
    # 新卖单尚未结束，继续保留新的 lot 分配；原成交不会被查询重算。
    current_reservations = app.get_ledger().sell_reservations
    bad = replace(
        request,
        request_id="sell-fee-conflict",
        filled_fee_yuan=Decimal(3),
        fills=(replace(request.fills[0], fee_yuan=Decimal(3)),),
    )
    assert app.reconcile_manual(bad).status == "failed"
    assert app.get_ledger().lots == ledger.lots and app.get_ledger().fills == ledger.fills
    app.query("sell")
    assert app.get_ledger().lots == ledger.lots and len(app.get_ledger().fills) == 1
    storage.close()
    reopened = SQLiteStorage.open(tmp_path / "data")
    assert reopened.get_ledger().sell_reservations == current_reservations
    assert reopened.get_ledger().lots == ledger.lots
    assert reopened.get_recovery().audits[0] == audit
    reopened.close()


def test_confirmed_not_sent_sell_preparation_releases_only_its_fixed_allocation(tmp_path: Path) -> None:
    faults = CommitFaults()
    with faults.connection_patch():
        scenario, storage = selling_scenario(tmp_path)
        app = scenario.application()
        from contracts.core import OperationAction, OperationRequest

        app.submit(OperationRequest("prepared-sell", "pool-1", OperationAction.SELL))
        faults.fail_commit_after(2, CommitOutcome.FAILED)
        with pytest.raises(StorageUnavailable):
            app.run_next()
        before = app.get_ledger()
        assert before.sell_reservations and not scenario.terminal.sent
        storage.close()
        scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
        rebuilt = scenario.application()
        rebuilt.prepare_recovery()
        assert rebuilt.get_ledger().sell_reservations == ()
        assert rebuilt.get_ledger().lots == before.lots
        assert not scenario.terminal.sent and rebuilt.run_next() is None
        reopened.close()


def test_sell_resume_new_query_difference_is_latched_and_cannot_be_hidden_by_matching_quantity(tmp_path: Path) -> None:
    scenario, storage = selling_scenario(tmp_path)
    trusted_selling_boundary(scenario, storage)
    app = scenario.application()
    task = run_sell(app)
    publish_sell(scenario, 100, Decimal(1050), Decimal(1), cancelled=True)
    app.query("sell")
    # 账户2200比系统1700+外部500一致；随后外卖100只剩2100，仍不少于系统量。
    from contracts.terminal import AccountPosition

    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 2100, 2100),)
    )
    app.sell_resume("attempt", task.orders[0].order_id)
    blocked = app.run_next()
    assert blocked is not None and blocked.status == "blocked"
    assert app.get_recovery().unresolved_stocks == (scenario.security,)
    assert len(scenario.terminal.sent) == 1
    scenario.terminal.result = replace(
        scenario.terminal.result, positions=(AccountPosition(scenario.security, 2200, 2200),)
    )
    with pytest.raises(ContractViolation):
        app.sell_resume("hidden", task.orders[0].order_id)
    assert len(scenario.terminal.sent) == 1
    storage.close()


@pytest.mark.parametrize("state", [OrderState.UNKNOWN, OrderState.ACCEPTED, OrderState.PARTIAL])
@pytest.mark.parametrize("cancel_pending", [False, True])
def test_restart_sell_preserves_allocation_original_state_and_fees_after_empty_history(
    tmp_path: Path,
    state: OrderState,
    cancel_pending: bool,
) -> None:
    scenario, storage = selling_scenario(tmp_path)
    if state == OrderState.UNKNOWN:
        scenario.terminal.receipt_status = SendStatus.UNKNOWN
    app = scenario.application()
    task = run_sell(app)
    assert task is not None
    if state == OrderState.PARTIAL:
        publish_sell(scenario, 200, Decimal(2100), Decimal(2))
        task = app.query("sell")
    if cancel_pending:
        order = task.orders[0]
        assert order.send_evidence is not None and order.send_evidence.reference is not None
        action = CancelAction(
            CancelRequest(
                "pending-sell-cancel",
                order.send_evidence.reference,
                scenario.security,
                order.side,
                order.plan.quantity,
                order.plan.limit_price,
            ),
            scenario.clock.now(),
        )
        task = replace(task, orders=(replace(order, cancel_actions=(action,)),))
        with storage.transaction() as transaction:
            transaction.put_task(task)
            assert transaction.commit() == CommitOutcome.COMMITTED
    before = app.get_ledger()
    storage.close()
    scenario.storage = reopened = SQLiteStorage.open(tmp_path / "data")
    rebuilt = scenario.application()
    rebuilt.prepare_recovery()
    scenario.clock.current += timedelta(days=1)
    today = scenario.clock.now().date()
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(),
        fills=(),
        history=HistoryCoverage(task.context.trading_date, today, task.context.trading_date, today, True),
    )
    current = rebuilt.query("sell")
    assert current.orders[0].state == state
    assert current.orders[0].send_evidence == task.orders[0].send_evidence
    assert current.orders[0].order_evidence == task.orders[0].order_evidence
    assert current.orders[0].cancel_actions == task.orders[0].cancel_actions
    assert rebuilt.get_ledger().sell_reservations == before.sell_reservations
    assert rebuilt.get_ledger().lots == before.lots and rebuilt.get_ledger().fills == before.fills
    assert len(scenario.terminal.sent) == 1 and rebuilt.run_next() is None
    reopened.close()
