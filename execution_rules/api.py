"""
P06 管理路由。路径已包含工作台前缀，业务拒绝由 P08 统一映射为 Problem 正文。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.exceptions import RequestValidationError

from contracts.common import Page, Problem, Rejected
from contracts.execution import Batch, BookedFill, Fill, Order, OrderEvidence, Plan, PlanningSkip, PlanResources

from .planning import EXPIRED_REASON, PLANNED_REASON
from .service import WorkbenchExecution
from .store import BATCHES, EVIDENCE, FILLS, ORDERS, PLANS

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]
type Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1)]


async def _no_body(request: Request) -> None:
    if (await request.body()).strip():
        raise RequestValidationError([{"loc": ("body",), "msg": "本操作不接受正文", "type": "extra_forbidden"}])


async def _evidence_fields(request: Request) -> None:
    if not (await request.body()).strip():
        return
    body = await request.json()
    if not isinstance(body, dict):
        return
    fills = body.get("fills")
    if set(body) - OrderEvidence.__dataclass_fields__.keys() or (
        isinstance(fills, list)
        and any(isinstance(f, dict) and set(f) - Fill.__dataclass_fields__.keys() for f in fills)
    ):
        raise Rejected(Problem("invalid", "核对证据不能包含费用或合同以外的字段"))


def router(execution: WorkbenchExecution) -> APIRouter:
    """
    创建绑定外部已装配服务的路由，不在导入或安装时读取数据库和终端。
    """
    api = APIRouter(prefix="/api/workbench", tags=["P06"])

    def page[T](items: tuple[T, ...], offset: int, limit: int) -> Page[T]:
        return Page(items[offset : offset + limit], len(items), execution.clock.now())

    @api.get("/batches", operation_id="list_batches")
    def list_batches(offset: Offset = 0, limit: Limit = 50, run_id: str | None = None) -> Page[Batch]:
        with execution.uow.read() as tx:
            return page(BATCHES.select(tx, **({"run_id": run_id} if run_id is not None else {})), offset, limit)

    @api.get("/batches/{batch_id}", operation_id="get_batch")
    def get_batch(batch_id: str) -> Batch:
        with execution.uow.read() as tx:
            return BATCHES.get(tx, batch_id)

    @api.get("/batches/{batch_id}/skips", operation_id="batch_skips")
    def batch_skips(batch_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[PlanningSkip]:
        """
        查询该批次未生成计划的意图及裁决时的阻挡身份。
        """
        with execution.uow.read() as tx:
            BATCHES.get(tx, batch_id)
            rows = tx.execute(
                "SELECT intent_id,reason,json_extract(basis,'$.blocking_plan_id'),"
                "json_extract(basis,'$.blocking_order_id') FROM ex_decision "
                "WHERE batch_id=? AND reason<>? ORDER BY rowid",
                (batch_id, PLANNED_REASON),
            )
            return page(tuple(PlanningSkip(*row) for row in rows), offset, limit)

    @api.get("/plans", operation_id="list_plans")
    def list_plans(
        offset: Offset = 0,
        limit: Limit = 50,
        batch_id: str | None = None,
        unit_id: str | None = None,
        status: str | None = None,
        expired: bool = False,
    ) -> Page[Plan]:
        criteria = {
            k: v
            for k, v in (("batch_id", batch_id), ("position.unit_id", unit_id), ("status", status))
            if v is not None
        }
        execution.expire_due_plans(execution.clock.now())
        with execution.uow.read() as tx:
            if expired:
                # 只读的最近失效视图：仍返回 invalid 状态，按截止时间倒序便于配合 limit。
                criteria.pop("status", None)
                criteria.update(status="invalid", reason=EXPIRED_REASON)
            plans = PLANS.select(tx, **criteria)
            if criteria.get("status") == "invalid":
                # 分页前按原截止时间排列。截止相同的计划先展示较晚生成的一张。
                newest_first = reversed(plans)
                plans = tuple(sorted(newest_first, key=lambda p: p.deadline, reverse=True))
            return page(plans, offset, limit)

    api.add_api_route("/plans/{plan_id}", execution.get_plan, methods=["GET"], operation_id="get_plan")

    @api.get("/plans/{plan_id}/resources", operation_id="plan_resources")
    def plan_resources(plan_id: str) -> PlanResources:
        """
        查询计划金额和未被在途原单占用的资源，使用最近的账户证据。
        """
        with execution.uow.read() as tx:
            return execution.ledger.plan_resources(tx, PLANS.get(tx, plan_id))

    @api.post("/plans/{plan_id}/confirm", operation_id="confirm_plan", dependencies=[Depends(_no_body)])
    def confirm_plan(plan_id: str, key: Key) -> Order:
        return execution.confirm_plan(plan_id)

    @api.post("/plans/{plan_id}/cancel", operation_id="cancel_plan", dependencies=[Depends(_no_body)])
    def cancel_plan(plan_id: str, key: Key) -> Plan:
        return execution.cancel_plan(plan_id)

    @api.get("/orders", operation_id="list_orders")
    def list_orders(
        offset: Offset = 0,
        limit: Limit = 50,
        plan_id: str | None = None,
        unit_id: str | None = None,
        reconciliation: str | None = None,
    ) -> Page[Order]:
        criteria = {k: v for k, v in (("plan_id", plan_id), ("reconciliation", reconciliation)) if v is not None}
        with execution.uow.read() as tx:
            orders = ORDERS.select(tx, **criteria)
            if unit_id is not None:
                plan_ids = {p.plan_id for p in PLANS.select(tx, **{"position.unit_id": unit_id})}
                orders = tuple(o for o in orders if o.plan_id in plan_ids)
            return page(orders, offset, limit)

    api.add_api_route("/orders/{order_id}", execution.get_order, methods=["GET"], operation_id="get_order")

    @api.post("/orders/{order_id}/query", operation_id="query_order", dependencies=[Depends(_no_body)])
    def query_order(order_id: str, key: Key) -> Order:
        return execution.query_order(order_id, key)

    @api.post("/orders/{order_id}/cancel", operation_id="cancel_order", dependencies=[Depends(_no_body)])
    def cancel_order(order_id: str, key: Key) -> Order:
        return execution.cancel_order(order_id, key)

    @api.get("/orders/{order_id}/fills", operation_id="order_fills")
    def order_fills(order_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[BookedFill]:
        with execution.uow.read() as tx:
            ORDERS.get(tx, order_id)
            return page(FILLS.select(tx, order_id=order_id), offset, limit)

    @api.get("/orders/{order_id}/evidence", operation_id="order_evidence")
    def order_evidence(order_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[OrderEvidence]:
        with execution.uow.read() as tx:
            ORDERS.get(tx, order_id)
            parked = tuple(
                EVIDENCE.adapter.validate_json(row[0])
                for row in tx.execute("SELECT body FROM ex_dispute WHERE order_id=? ORDER BY rowid", (order_id,))
            )
            return page(EVIDENCE.select(tx, order_id=order_id) + parked, offset, limit)

    @api.post("/orders/{order_id}/evidence", operation_id="reconcile_order", dependencies=[Depends(_evidence_fields)])
    def reconcile_order(order_id: str, key: Key, evidence: OrderEvidence) -> Order:
        return execution.reconcile_order(order_id, evidence, key)

    return api
