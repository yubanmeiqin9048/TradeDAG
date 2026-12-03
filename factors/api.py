"""
公式管理路由及可选单对象试算。只装配依赖，不连接服务；拒绝由应用统一映射为 Problem。
"""

from dataclasses import replace
from datetime import timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Query

from contracts.common import Clock, EntryImpact, Page, PositionKey, Problem, Rejected
from contracts.data import MarketData
from contracts.formulas import Definition, FormulaInputs, FormulaSnapshot, Reference, SavedFormula
from contracts.ledger import Ledger
from management.workbench_forms import Preset, Trial, TrialValue, Validation
from management.workbench_http import Key

from .service import FormulaService
from .validation import dependencies, select, validate_definition

Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1)]


def trial_formula(
    service: FormulaService, market: MarketData, ledger: Ledger, clock: Clock, trial: Trial
) -> TrialValue:
    """
    使用未保存的编辑内容独立试算；采集行情时不持数据库事务，不建立轮次或计划。
    """
    use = trial.use
    subject = trial.subject
    sec = subject.security if isinstance(subject, PositionKey) else subject
    where = Problem(
        "invalid",
        "试算输入不合法",
        formula_id=use.formula_id,
        output=use.outputs[0] if len(use.outputs) == 1 else None,
        subject=subject,
        line=1,
        column=1,
    )
    try:
        validate_definition(trial.definition)
        plans = select(trial.definition, use)
        deps = dependencies(plans)
        if len(plans) == 1:
            root = next(iter(plans.values())).root
            where = replace(where, line=root.token.line, column=root.token.column, function=root.op)
        for output, plan in plans.items():
            if plan.deps.position_fields and not isinstance(subject, PositionKey):
                raise Rejected(
                    replace(
                        where,
                        message="候选不能使用持仓字段",
                        output=output,
                        line=plan.root.token.line,
                        column=plan.root.token.column,
                        function=plan.root.op,
                    )
                )
        now = clock.now()
        deadline = now + timedelta(seconds=60)
        facts = None
        if deps.fact_fields:
            facts = market.facts_many((sec,), deadline, fields=deps.fact_fields)[sec]
            if isinstance(facts, Problem):
                raise Rejected(facts)
        history = market.history(sec, use.inputs, now, deadline) if deps.minimum_bars else None
        current = market.quote_many((sec,), deadline, fields=deps.current_fields)[sec] if deps.current_fields else None
        if isinstance(current, Problem):
            raise Rejected(current)
        position = None
        as_of = clock.now().astimezone(ZoneInfo("Asia/Shanghai")).date()
        if facts and (
            facts.stamp.trading_date != as_of or facts.finance_stamp and facts.finance_stamp.trading_date != as_of
        ):
            raise Rejected(replace(where, code="expired", message="证券资料已跨日"))
        if current and (
            current.stamp.trading_date != as_of
            or (
                set(deps.current_fields) & {"last", "change_pct", "high", "low", "volume_shares", "amount"}
                and clock.now() - current.stamp.received_at > timedelta(seconds=5)
            )
        ):
            raise Rejected(replace(where, code="expired", message="当前行情不在要求的有效期内"))
        if deps.position_fields and isinstance(subject, PositionKey):
            with service.uow.read() as tx:
                position = ledger.context(
                    tx,
                    subject,
                    as_of,
                    current.last if current else None,
                    need_held_days="held_days" in deps.position_fields,
                )
        result = service.evaluate(
            FormulaSnapshot("", "", trial.definition, use), FormulaInputs(subject, history, current, position, facts)
        )
        return TrialValue(
            outputs=result,
            use=use,
            inputs=tuple(data.stamp for data in (history, current, facts) if data is not None)
            + ((facts.finance_stamp,) if facts and facts.finance_stamp else ()),
        )
    except Rejected as exc:
        p = exc.problem
        raise Rejected(
            replace(
                p,
                formula_id=p.formula_id or use.formula_id,
                output=p.output or where.output,
                subject=subject,
                line=p.line or where.line,
                column=p.column or where.column,
                function=p.function or where.function,
            )
        ) from exc


def create_router(service: FormulaService, market: MarketData, ledger: Ledger, clock: Clock) -> APIRouter:
    """
    返回带完整工作台前缀的 P03 路由；宿主安装统一的业务及表单错误处理器。
    """
    router = APIRouter(prefix="/api/workbench", tags=["P03"])

    def page[T](items: tuple[T, ...], offset: int, limit: int) -> Page[T]:
        return Page(items[offset : offset + limit], len(items), clock.now())

    @router.get("/snapshots/{snapshot_id}", operation_id="formula_snapshot")
    def snapshot(snapshot_id: str) -> FormulaSnapshot:
        return service.get_snapshot(snapshot_id)

    @router.get("/formulas", operation_id="list_formulas")
    def listing(offset: Offset = 0, limit: Limit = 50) -> Page[Definition]:
        return page(service.list_formulas(), offset, limit)

    @router.post("/formulas/validate", operation_id="validate_formula")
    def validate(body: Definition, key: Key) -> Validation:
        validate_definition(body)
        return Validation(valid=True)

    @router.post("/formulas/trial", operation_id="trial_formula")
    def trial(body: Trial, key: Key) -> TrialValue:
        return trial_formula(service, market, ledger, clock, body)

    @router.get("/formulas/{formula_id}", operation_id="get_formula")
    def current(formula_id: str) -> Definition:
        return service.get_formula(formula_id)

    @router.put("/formulas/{formula_id}", operation_id="save_formula")
    def save(formula_id: str, body: Definition, key: Key) -> SavedFormula:
        if formula_id != body.formula_id:
            raise Rejected(Problem("invalid", "路径与正文的公式身份不一致", formula_id=formula_id))
        return service.save_formula(body, key)

    @router.post("/formulas/{formula_id}/archive", operation_id="archive_formula")
    def archive(formula_id: str, key: Key) -> Definition:
        return service.archive(formula_id, key)

    @router.get("/formulas/{formula_id}/references", operation_id="formula_references")
    def references(formula_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[Reference]:
        return page(service.references(formula_id), offset, limit)

    @router.get("/formulas/{formula_id}/impact", operation_id="preview_formula_impact")
    def preview_formula_impact(formula_id: str) -> tuple[EntryImpact, ...]:
        return service.preview_impact(formula_id)

    @router.get("/formulas/{formula_id}/presets", operation_id="list_presets")
    def presets(formula_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[Preset]:
        return page(service.presets(formula_id), offset, limit)

    @router.put("/formulas/{formula_id}/presets/{preset_id}", operation_id="save_preset")
    def save_preset(formula_id: str, preset_id: str, body: Preset, key: Key) -> Preset:
        if formula_id != body.formula_id or preset_id != body.preset_id:
            raise Rejected(Problem("invalid", "路径与正文的预设身份不一致", formula_id=formula_id))
        return service.save_preset(body, key)

    @router.delete("/formulas/{formula_id}/presets/{preset_id}", operation_id="delete_preset")
    def delete(formula_id: str, preset_id: str, key: Key) -> Preset:
        return service.delete_preset(formula_id, preset_id, key)

    return router
