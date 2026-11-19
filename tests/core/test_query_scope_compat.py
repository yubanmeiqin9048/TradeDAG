"""
只读账户查询与证券身份兼容回归：查询不再依赖旧板块范围，旧记录字段不参与身份匹配。
"""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from contracts.common import Exchange, RunContext, Security, Side
from contracts.core import OperationRequest, OrderProgress, OrderState, QueryObservation, TaskProgress, TaskStatus
from contracts.execution_rules import BuyPlan
from contracts.portfolio import TradingPause
from contracts.recovery import (
    AccountQuantity,
    ExternalFill,
    ExternalReconciliation,
    ManualReconciliation,
    ReconciledFill,
    RecoveryCatchUp,
    RecoverySource,
    RecoveryState,
    ResumeRequest,
    validate_recovery_facts,
)
from contracts.storage import CommitOutcome
from contracts.terminal import (
    AccountPosition,
    AccountSnapshot,
    EvidenceKind,
    ExternalOrderReference,
    FillEvidence,
    HistoryCoverage,
    OrderEvidence,
    OrderStatus,
    QueryCoverage,
    QueryRequest,
    QueryResult,
    SendEvidence,
    SendStatus,
)
from core.recovery import RecoveryService
from storage.sqlite.repositories import SQLiteStorage
from tests.core.test_buying import BuyingScenario, buying_scenario
from tests.fakes.scenario import ControlledClock, SimulatedTerminal

BEIJING = timezone(timedelta(hours=8))


class QueryRefreshedTerminal(SimulatedTerminal):
    """
    模拟仅在一次完整查询后才具备当前四类能力的终端；冷启动和前次五秒快照过期都不可用。
    """

    def __init__(self, clock: ControlledClock, *, available: bool) -> None:
        super().__init__(clock)
        self.available = available
        self.query_calls = 0

    def query(self, order_date, *, call=None):
        self.query_calls += 1
        result = super().query(order_date, call=call)
        self.available = True
        return result

    def capabilities(self):
        result = super().capabilities()
        return replace(
            result,
            features=tuple(replace(item, available=item.available and self.available) for item in result.features),
        )


def account_observation(
    scenario: BuyingScenario,
    positions: tuple[AccountPosition, ...],
    *,
    orders: tuple[OrderEvidence, ...] = (),
    fills: tuple[FillEvidence, ...] = (),
    history_start: date | None = None,
) -> QueryObservation:
    """
    生成当前四类覆盖完整且五秒内的隔离查询观察，历史覆盖到今日。
    """
    now = scenario.clock.now()
    day = now.astimezone(BEIJING).date()
    start = history_start or day
    request = QueryRequest(day, history_start, day if history_start else None, f"regression-{day.isoformat()}")
    coverage = tuple(QueryCoverage(kind, day, now, now, True) for kind in EvidenceKind)
    account = AccountSnapshot(scenario.terminal.account_id, day, now, now, Decimal(10000), True)
    result = QueryResult(
        scenario.terminal.account_id,
        day,
        True,
        tuple(orders),
        tuple(fills),
        "",
        account,
        tuple(positions),
        coverage,
        HistoryCoverage(start, day, start, day, True),
    )
    return QueryObservation(request, now, result, "")


def recovery_service(
    scenario: BuyingScenario, storage: SQLiteStorage, observations: list[QueryObservation]
) -> RecoveryService:
    """
    用队列中的新鲜观察装配恢复服务；每次调用消费一条，便于验证先查询后校验。
    """

    def query(history_start: date) -> QueryObservation:
        assert observations, "缺少隔离查询观察"
        return observations.pop(0)

    return RecoveryService(storage, scenario.clock, scenario.portfolio, scenario.terminal.account_id, query)


def test_security_record_flags_do_not_participate_in_identity_or_recovery_matching() -> None:
    legacy = Security(Exchange.SZ, "000001", False, "旧记录未确认")
    current = Security(Exchange.SZ, "000001")
    assert legacy == current
    assert hash(legacy) == hash(current)
    assert len({legacy, current}) == 1
    assert {legacy: "旧记录"}[current] == "旧记录"
    now = datetime(2026, 11, 16, 10, tzinfo=BEIJING)
    assert TradingPause(legacy, None, "等待核对", now) == TradingPause(current, None, "等待核对", now)
    validate_recovery_facts(
        RecoveryState(quantities=(AccountQuantity(current, 100, 100, 0, 100, now, 0),)),
        RecoveryState(quantities=(AccountQuantity(legacy, 100, 100, 0, 100, now, 0),)),
    )


def test_account_query_does_not_require_scope_or_prior_capabilities(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    day = scenario.clock.now().date()
    terminal = QueryRefreshedTerminal(scenario.clock, available=False)
    terminal.result = replace(terminal.result, history=HistoryCoverage(day, day, day, day, True))
    scenario.terminal = terminal
    app = scenario.application()
    state = app.query_account()
    assert terminal.query_calls == 1
    assert state.observations[-1].error == ""
    assert state.boundary is not None and state.boundary.trusted
    assert state.query_scopes == ()
    storage.close()


def test_reconcile_queries_before_capability_check_and_recovers_expired_snapshot(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    scenario.candidates.batch = replace(scenario.candidates.batch, candidates=scenario.candidates.batch.candidates[:1])
    terminal = QueryRefreshedTerminal(scenario.clock, available=True)
    scenario.terminal = terminal
    app = scenario.application()
    app.submit(OperationRequest("expired", "pool-1"))
    sent = app.run_next()
    assert sent is not None and sent.status == TaskStatus.AWAITING_FILLS
    request = terminal.sent[0]
    reference = ExternalOrderReference(scenario.terminal.account_id, request.order_date, "00001")
    order = OrderEvidence(
        reference,
        request.security,
        Side.BUY,
        request.quantity,
        request.limit_price,
        request.quantity,
        request.limit_price * request.quantity,
        True,
        OrderStatus.FILLED,
    )
    fill = FillEvidence(
        reference,
        request.order_date,
        "fill-1",
        request.security,
        Side.BUY,
        request.quantity,
        request.limit_price * request.quantity,
        Decimal(2),
    )
    terminal.result = replace(
        terminal.result,
        orders=(order,),
        fills=(fill,),
        positions=(AccountPosition(scenario.security, request.quantity, 0),),
    )
    terminal.available = False
    queries_before = terminal.query_calls
    task = app.reconcile("expired")
    assert terminal.query_calls == queries_before + 1
    assert task.queries[-1].error == ""
    assert task.status == TaskStatus.COMPLETED
    assert app.get_ledger().pauses == ()
    assert app.get_ledger().reservations == ()
    storage.close()


def test_manual_reconciliation_queries_without_original_board(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    day = scenario.clock.now().date()
    context = RunContext("manual", "manual-operation", "pool-1", day, 1, scenario.snapshot.snapshot_id)
    plan = BuyPlan(
        "manual-plan", context, scenario.security, 900, Decimal(10), Decimal(10000), Decimal(9000), Decimal(5)
    )
    reference = ExternalOrderReference(scenario.terminal.account_id, day, "00001")
    order = OrderProgress(
        "manual-order",
        plan,
        TaskStatus.AWAITING_FILLS,
        scenario.clock.now(),
        SendEvidence(SendStatus.UNKNOWN, reference, "隔离未知回执"),
        state=OrderState.UNKNOWN,
    )
    task = TaskProgress(
        OperationRequest("manual", "pool-1"),
        context,
        scenario.snapshot,
        TaskStatus.REVIEW_REQUIRED,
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
    fill = FillEvidence(reference, day, "manual-fill", scenario.security, Side.BUY, 900, Decimal(9000), Decimal(5))
    evidence = OrderEvidence(
        reference, scenario.security, Side.BUY, 900, Decimal(10), 900, Decimal(9000), True, OrderStatus.FILLED
    )
    scenario.terminal.result = replace(
        scenario.terminal.result,
        orders=(evidence,),
        fills=(fill,),
        positions=(AccountPosition(scenario.security, 900, 900),),
    )
    request = ManualReconciliation(
        "manual-1",
        order.order_id,
        "00001",
        day,
        "filled",
        900,
        Decimal(9000),
        Decimal(5),
        "pool-1",
        900,
        "隔离逐笔证据",
        (ReconciledFill("manual-fill", day, 900, Decimal(9000), Decimal(5)),),
    )
    app = scenario.application()
    audit = app.reconcile_manual(request)
    assert audit.status == "passed"
    reconciled = app.get_progress("manual")
    assert reconciled is not None and reconciled.orders[0].state == "filled"
    storage.close()


def test_external_reconciliation_queries_without_board_or_scope(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    day = scenario.clock.now().date()
    observations = [account_observation(scenario, (AccountPosition(scenario.security, 600, 600),))]
    service = recovery_service(scenario, storage, observations)
    service.query_account()
    assert storage.tasks() == () and storage.get_recovery().query_scopes == ()
    fill = FillEvidence(
        ExternalOrderReference(scenario.terminal.account_id, day, "external-1"),
        day,
        "external-fill-1",
        scenario.security,
        Side.BUY,
        100,
        Decimal(1000),
        Decimal(5),
    )
    observations.append(account_observation(scenario, (AccountPosition(scenario.security, 700, 700),), fills=(fill,)))
    request = ExternalReconciliation(
        "external-check",
        scenario.security.code,
        day,
        day,
        "隔离逐笔证据",
        (
            ExternalFill(
                scenario.security.code,
                day,
                day,
                "external-1",
                "external-fill-1",
                Side.BUY,
                100,
                Decimal(1000),
                Decimal(5),
            ),
        ),
    )
    audit = service.reconcile_external(request)
    assert audit.status == "passed"
    quantity = storage.get_recovery().quantities[0]
    assert (quantity.observed_quantity, quantity.expected_quantity, quantity.external_quantity) == (700, 700, 700)
    storage.close()


def test_resume_queries_without_board_or_scope(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    pause = TradingPause(scenario.security, None, "等待恢复", scenario.clock.now())
    with storage.transaction() as transaction:
        transaction.put_ledger(replace(transaction.get_ledger(), pauses=(pause,)))
        assert transaction.commit() == CommitOutcome.COMMITTED
    observations = [account_observation(scenario, (AccountPosition(scenario.security, 600, 600),))]
    service = recovery_service(scenario, storage, observations)
    service.query_account()
    assert storage.tasks() == () and storage.get_recovery().query_scopes == ()
    observations.append(account_observation(scenario, (AccountPosition(scenario.security, 600, 600),)))
    audit = service.resume(ResumeRequest("resume", f"stock:{scenario.security.code}"))
    assert audit.status == "passed"
    assert storage.get_ledger().pauses == ()
    storage.close()


def test_catch_up_queries_without_board_or_scope(tmp_path: Path) -> None:
    scenario, storage = buying_scenario(tmp_path)
    day = scenario.clock.now().date()
    observations = [account_observation(scenario, (AccountPosition(scenario.security, 600, 600),))]
    service = recovery_service(scenario, storage, observations)
    service.query_account()
    source = RecoverySource(
        "source-1",
        "instance-1",
        1,
        scenario.clock.now(),
        day,
        (),
        True,
        account_id=scenario.terminal.account_id,
    )
    with storage.transaction() as transaction:
        state = transaction.get_recovery()
        transaction.put_recovery(replace(state, sources=(source,)))
        assert transaction.commit() == CommitOutcome.COMMITTED
    assert storage.tasks() == () and storage.get_recovery().query_scopes == ()
    observations.append(account_observation(scenario, (AccountPosition(scenario.security, 600, 600),)))
    audit = service.catch_up(RecoveryCatchUp("catch-up", "source-1", (), "隔离逐笔复核"))
    assert audit.status == "passed"
    quantity = storage.get_recovery().quantities[0]
    assert (quantity.observed_quantity, quantity.expected_quantity) == (600, 600)
    storage.close()
