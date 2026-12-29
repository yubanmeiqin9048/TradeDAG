"""
公式管理路由及批量对象试算；只装配依赖，业务拒绝由 HTTP 应用壳统一映射为 Problem。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from tradedag_sdk.types import Clock, Problem, Rejected

from tradedag.formula.models import Definition, FormulaSnapshot, Preset, Reference, SavedFormula
from tradedag.formula.service import FormulaService
from tradedag.formula.validation import validate_definition
from tradedag.http.forms import BatchTrialItem, BatchTrialRequest, BatchTrialResponse, FormulaValidation
from tradedag.kernel.types import EntryImpact, Page, SortOrder
from tradedag.market.models import MarketData
from tradedag.trading.models import Ledger
from tradedag.workflow.service import WorkflowService
from tradedag.workflow.trial import run_batch_trial

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]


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
    """
    按快照标识查询冻结的历史公式快照。
    """
    return service.get_snapshot(snapshot_id)


@router.get("/formulas", operation_id="list_formulas")
def listing(service: FormulasDep, clock: ClockDep, offset: Offset = 0, limit: Limit = 50) -> Page[Definition]:
    """
    分页列出当前已保存的公式定义。
    """
    return _page(clock, service.list_formulas(), offset, limit)


@router.post("/formulas/validate", operation_id="validate_formula")
def validate(body: Definition) -> FormulaValidation:
    """
    校验公式定义语法、输入要求与输出声明。
    """
    req = validate_definition(body)
    return FormulaValidation(valid=True, input_requirement=req)


@router.post("/formulas/trial-batch", operation_id="trial_formula_batch")
def trial_batch(
    service: FormulasDep,
    workflows: WorkflowsDep,
    market: MarketDep,
    ledger: LedgerDep,
    clock: ClockDep,
    body: BatchTrialRequest,
) -> BatchTrialResponse:
    """
    对批量候选证券或持仓主体执行公式、表达式或节点值规约试算。
    """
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
    """
    读取指定公式的当前定义。
    """
    return service.get_formula(formula_id)


@router.put("/formulas/{formula_id}", operation_id="save_formula")
def save(service: FormulasDep, formula_id: str, body: Definition) -> SavedFormula:
    """
    新建或更新指定公式定义。
    """
    if formula_id != body.formula_id:
        raise Rejected(Problem("invalid", "路径与正文的公式身份不一致", formula_id=formula_id))
    return service.save_formula(body)


@router.post("/formulas/{formula_id}/archive", operation_id="archive_formula")
def archive(service: FormulasDep, formula_id: str) -> Definition:
    """
    归档指定公式定义。
    """
    return service.archive(formula_id)


@router.get("/formulas/{formula_id}/references", operation_id="formula_references")
def references(
    service: FormulasDep,
    clock: ClockDep,
    formula_id: str,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Reference]:
    """
    分页查询引用了指定公式的工作流修订记录。
    """
    items = service.references(formula_id)
    return _page(clock, items[::-1] if order == "desc" else items, offset, limit)


@router.get("/formulas/{formula_id}/impact", operation_id="preview_formula_impact")
def preview_formula_impact(service: FormulasDep, formula_id: str) -> tuple[EntryImpact, ...]:
    """
    预估修改或归档指定公式对现有工作流入口的影响。
    """
    return service.preview_impact(formula_id)


@router.get("/formulas/{formula_id}/presets", operation_id="list_presets")
def presets(
    service: FormulasDep, clock: ClockDep, formula_id: str, offset: Offset = 0, limit: Limit = 50
) -> Page[Preset]:
    """
    分页查询指定公式的参数预设列表。
    """
    return _page(clock, service.presets(formula_id), offset, limit)


@router.put("/formulas/{formula_id}/presets/{preset_id}", operation_id="save_preset")
def save_preset(service: FormulasDep, formula_id: str, preset_id: str, body: Preset) -> Preset:
    """
    保存或更新公式参数预设。
    """
    if formula_id != body.formula_id or preset_id != body.preset_id:
        raise Rejected(Problem("invalid", "路径与正文的预设身份不一致", formula_id=formula_id))
    return service.save_preset(body)


@router.delete("/formulas/{formula_id}/presets/{preset_id}", operation_id="delete_preset")
def delete(service: FormulasDep, formula_id: str, preset_id: str) -> Preset:
    """
    删除指定的公式参数预设。
    """
    return service.delete_preset(formula_id, preset_id)


__all__ = ["router"]
