"""
集中构造工作台业务对象及必需的账户采集接线；宿主在装配完成后恢复和调度。
"""

from dataclasses import dataclass
from datetime import datetime

from account.service import AccountService
from contracts.common import Clock
from contracts.data import MarketData, Sources
from contracts.execution import Plan
from contracts.runtime import ReadTx, UnitOfWork
from execution_rules.collection import AccountCollection
from execution_rules.service import WorkbenchExecution
from execution_rules.terminal import WorkbenchTerminal
from factors.service import FormulaService
from portfolio.ledger import WorkbenchLedger
from scheduler.service import WorkflowService
from scheduler.store import SubmissionGate, WorkflowReferences
from storage.account import AccountStore
from storage.execution import ExecutionStore
from storage.formulas import FormulaStore
from storage.portfolio import PortfolioStore
from storage.workflows import WorkflowStore


@dataclass(frozen=True)
class Workbench:
    """
    已完成依赖接线的工作台；同一装配共享单库、时钟和有界外部资源。
    """

    workflows: WorkflowService
    formulas: FormulaService
    ledger: WorkbenchLedger
    account: AccountService
    execution: WorkbenchExecution
    collection: AccountCollection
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
    使用已打开的工作单元和外部适配器构造业务对象；不启动线程或调用终端。
    """
    workflow_store = WorkflowStore()
    refs = WorkflowReferences(workflow_store)
    formulas = FormulaService(uow, refs, FormulaStore())

    def references(tx: ReadTx, unit_id: str) -> tuple[str, ...]:
        return refs.unit_references(tx, unit_id) + execution.unit_references(tx, unit_id)

    def require_submission(tx: ReadTx, plan: Plan) -> None:
        collection.require_submission(tx, plan)

    def check_resources(plan: Plan, deadline: datetime) -> None:
        collection.check_resources(plan, deadline)

    ledger = WorkbenchLedger(uow, market, clock, store=PortfolioStore(), unit_references=references)
    account = AccountService(uow, ledger, clock, store=AccountStore())
    execution = WorkbenchExecution(
        uow,
        SubmissionGate(workflow_store),
        ledger,
        market,
        terminal,
        clock,
        store=ExecutionStore(),
        account_submission_check=require_submission,
        submission_resources=account.account_resources,
        check_resources=check_resources,
    )
    collection = AccountCollection(execution, ledger, terminal, account)
    execution.block_rejected_resource = collection.block_rejected_resource
    account.reconcile_account = collection.reconcile
    account.require_account_allocation = collection.require_allocation
    terminal.submission_permit = execution.permit_send
    terminal.on_dispatch = execution.mark_dispatched
    terminal.account_identity_failed = collection.identity_failed
    workflows = WorkflowService(uow, sources, market, formulas, ledger, execution, clock, store=workflow_store)
    return Workbench(workflows, formulas, ledger, account, execution, collection, sources, market)
