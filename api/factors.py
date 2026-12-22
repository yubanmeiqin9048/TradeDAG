"""
公式管理路由及可选单对象试算。只装配依赖，不连接服务；拒绝由应用统一映射为 Problem。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from api.forms import BatchTrialItem, BatchTrialRequest, BatchTrialResponse, Trial, TrialValue, Validation
from contracts.common import Clock, EntryImpact, Page, Problem, Rejected
from contracts.data import MarketData
from contracts.formulas import Definition, FormulaSnapshot, Reference, SavedFormula
from contracts.ledger import Ledger
from contracts.workbench import Preset
from factors.service import FormulaService
from factors.validation import validate_definition
from scheduler.service import WorkflowService
from scheduler.trial import run_batch_trial, run_formula_trial

Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1)]


def trial_formula(
    service: FormulaService, market: MarketData, ledger: Ledger, clock: Clock, trial: Trial
) -> TrialValue:
    """
    使用未保存的编辑内容独立试算；采集行情时不持数据库事务，不建立轮次或计划。
    """
    outcome = run_formula_trial(
        service,
        market,
        ledger,
        clock,
        definition=trial.definition,
        use=trial.use,
        subject=trial.subject,
    )
    return TrialValue(
        outputs=outcome.outputs,
        matched=outcome.matched,
        use=outcome.use,
        inputs=outcome.inputs,
    )


async def _formulas(request: Request) -> FormulaService:
    return request.app.state.formulas


async def _market(request: Request) -> MarketData:
    return request.app.state.market


async def _ledger(request: Request) -> Ledger:
    return request.app.state.ledger


async def _clock(request: Request) -> Clock:
    return request.app.state.clock


async def _workflows(request: Request) -> WorkflowService:
    return request.app.state.workflows


type FormulasDep = Annotated[FormulaService, Depends(_formulas)]
type MarketDep = Annotated[MarketData, Depends(_market)]
type LedgerDep = Annotated[Ledger, Depends(_ledger)]
type ClockDep = Annotated[Clock, Depends(_clock)]
type WorkflowsDep = Annotated[WorkflowService, Depends(_workflows)]

router = APIRouter(prefix="/api/workbench", tags=["P03"])


def _page[T](clock: Clock, items: tuple[T, ...], offset: int, limit: int) -> Page[T]:
    return Page(items[offset : offset + limit], len(items), clock.now())


@router.get("/snapshots/{snapshot_id}", operation_id="formula_snapshot")
def snapshot(service: FormulasDep, snapshot_id: str) -> FormulaSnapshot:
    return service.get_snapshot(snapshot_id)


@router.get("/formulas", operation_id="list_formulas")
def listing(service: FormulasDep, clock: ClockDep, offset: Offset = 0, limit: Limit = 50) -> Page[Definition]:
    return _page(clock, service.list_formulas(), offset, limit)


@router.post("/formulas/validate", operation_id="validate_formula")
def validate(body: Definition) -> Validation:
    validate_definition(body)
    return Validation(valid=True)


@router.post("/formulas/trial", operation_id="trial_formula")
def trial(service: FormulasDep, market: MarketDep, ledger: LedgerDep, clock: ClockDep, body: Trial) -> TrialValue:
    return trial_formula(service, market, ledger, clock, body)


@router.post("/formulas/trial-batch", operation_id="trial_formula_batch")
def trial_batch(
    service: FormulasDep,
    workflows: WorkflowsDep,
    market: MarketDep,
    ledger: LedgerDep,
    clock: ClockDep,
    body: BatchTrialRequest,
) -> BatchTrialResponse:
    if body.workflow_id is not None:
        workflows.get_workflow(body.workflow_id)
    outcome = run_batch_trial(
        service,
        workflows,
        market,
        ledger,
        clock,
        mode=body.mode,
        security=body.security,
        position=body.position,
        securities=body.securities,
        positions=body.positions,
        graph=body.graph,
        node_id=body.node_id,
        field_index=body.field_index,
        definition=body.definition,
        use=body.use,
        expression=body.expression,
        value_spec=body.value_spec,
    )
    items = tuple(
        BatchTrialItem(
            subject=item.subject,
            security_name=item.security_name,
            status=item.status,
            inputs=item.inputs,
            outputs=item.outputs,
            matched=item.matched,
            problem=item.problem,
        )
        for item in outcome.items
    )
    not_comp = sum(1 for item in items if item.status == "not_computable")
    return BatchTrialResponse(
        evaluated_at=outcome.evaluated_at,
        reference_security=outcome.reference_security,
        total=len(items),
        succeeded=len(items) - not_comp,
        not_computable=not_comp,
        items=items,
        stamps=outcome.stamps,
    )


@router.get("/formulas/{formula_id}", operation_id="get_formula")
def current(service: FormulasDep, formula_id: str) -> Definition:
    return service.get_formula(formula_id)


@router.put("/formulas/{formula_id}", operation_id="save_formula")
def save(service: FormulasDep, formula_id: str, body: Definition) -> SavedFormula:
    if formula_id != body.formula_id:
        raise Rejected(Problem("invalid", "路径与正文的公式身份不一致", formula_id=formula_id))
    return service.save_formula(body)


@router.post("/formulas/{formula_id}/archive", operation_id="archive_formula")
def archive(service: FormulasDep, formula_id: str) -> Definition:
    return service.archive(formula_id)


@router.get("/formulas/{formula_id}/references", operation_id="formula_references")
def references(
    service: FormulasDep, clock: ClockDep, formula_id: str, offset: Offset = 0, limit: Limit = 50
) -> Page[Reference]:
    return _page(clock, service.references(formula_id), offset, limit)


@router.get("/formulas/{formula_id}/impact", operation_id="preview_formula_impact")
def preview_formula_impact(service: FormulasDep, formula_id: str) -> tuple[EntryImpact, ...]:
    return service.preview_impact(formula_id)


@router.get("/formulas/{formula_id}/presets", operation_id="list_presets")
def presets(
    service: FormulasDep, clock: ClockDep, formula_id: str, offset: Offset = 0, limit: Limit = 50
) -> Page[Preset]:
    return _page(clock, service.presets(formula_id), offset, limit)


@router.put("/formulas/{formula_id}/presets/{preset_id}", operation_id="save_preset")
def save_preset(service: FormulasDep, formula_id: str, preset_id: str, body: Preset) -> Preset:
    if formula_id != body.formula_id or preset_id != body.preset_id:
        raise Rejected(Problem("invalid", "路径与正文的预设身份不一致", formula_id=formula_id))
    return service.save_preset(body)


@router.delete("/formulas/{formula_id}/presets/{preset_id}", operation_id="delete_preset")
def delete(service: FormulasDep, formula_id: str, preset_id: str) -> Preset:
    return service.delete_preset(formula_id, preset_id)
