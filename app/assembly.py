"""
集中构造工作台业务对象、账户采集及外层编排；宿主在装配完成后恢复和调度。
"""

from dataclasses import dataclass

from account.reconciliation import AccountCollection, AccountReadiness
from account.service import AccountService
from app.orchestration import WorkbenchOrchestrator
from contracts.common import Clock
from contracts.data import MarketData
from contracts.runtime import ReadTx, UnitOfWork
from contracts.sources import Sources
from execution_rules.service import WorkbenchExecution
from execution_rules.terminal import WorkbenchTerminal
from factors.service import FormulaService
from portfolio.ledger import WorkbenchLedger
from scheduler.service import WorkflowService
from scheduler.store import SubmissionGate, WorkflowReferences
from scheduler.watchlists import WatchlistService
from storage.account import AccountStore
from storage.execution import ExecutionStore
from storage.formulas import FormulaStore
from storage.portfolio import PortfolioStore
from storage.registry import get_workbench_setting, set_workbench_setting
from storage.watchlists import WatchlistStore
from storage.workflows import WorkflowStore


@dataclass(frozen=True)
class Workbench:
    """
    已完成依赖接线的工作台；同一装配共享单库、时钟、有界外部资源与外层编排。
    """

    workflows: WorkflowService
    watchlists: WatchlistService
    formulas: FormulaService
    ledger: WorkbenchLedger
    account: AccountService
    execution: WorkbenchExecution
    collection: AccountCollection
    orchestrator: WorkbenchOrchestrator
    sources: Sources
    market: MarketData


def assemble(
    uow: UnitOfWork,
    clock: Clock,
    sources: Sources,
    market: MarketData,
    terminal: WorkbenchTerminal,
) -> Workbench:
    """
    使用已打开的工作单元和外部适配器按单向依赖顺序构造业务对象与外层编排；不启动线程或调用终端。
    """
    workflow_store = WorkflowStore()
    execution_store = ExecutionStore()
    refs = WorkflowReferences(workflow_store)
    formulas = FormulaService(uow, refs, FormulaStore())

    def references(tx: ReadTx, unit_id: str) -> tuple[str, ...]:
        return refs.unit_references(tx, unit_id) + execution.unit_references(tx, unit_id)

    ledger = WorkbenchLedger(
        uow,
        market,
        clock,
        store=PortfolioStore(),
        unit_references=references,
        end_simulation_cycle=lambda tx, uid, cycle: execution.end_simulation_cycle(tx, uid, cycle),
        on_unit_risk_mode_changed=lambda tx, uid, mode: execution.invalidate_unsent_for_unit(tx, uid, mode),
    )
    account = AccountService(uow, ledger, clock, store=AccountStore())
    readiness = AccountReadiness(account, clock)
    execution = WorkbenchExecution(
        uow,
        SubmissionGate(workflow_store),
        ledger,
        market,
        terminal,
        clock,
        store=execution_store,
        account_submission_check=readiness.require_submission,
        submission_resources=account.account_resources,
    )
    collection = AccountCollection(execution, ledger, terminal, account, readiness=readiness)
    orchestrator = WorkbenchOrchestrator(uow, clock, account, execution, collection)
    execution.cancel_reconciler = orchestrator.reconcile_order
    terminal.submission_permit = execution.permit_send
    terminal.on_dispatch = execution.mark_dispatched
    terminal.account_identity_failed = readiness.identity_failed
    watchlists = WatchlistService(
        uow,
        clock,
        market,
        store=WatchlistStore(),
        workflow_references=refs.watchlist_references,
    )
    workflows = WorkflowService(
        uow,
        sources,
        market,
        formulas,
        ledger,
        execution,
        clock,
        store=workflow_store,
        watchlists=watchlists,
        read_setting=get_workbench_setting,
        write_setting=set_workbench_setting,
    )
    return Workbench(
        workflows, watchlists, formulas, ledger, account, execution, collection, orchestrator, sources, market
    )
