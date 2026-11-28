"""
P05 管理路由。P08 负责安装及统一异常映射；这里只调用本线账本，不从执行方读表。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import ConfigDict, with_config

from contracts.common import Page, Problem, Rejected
from contracts.ledger import AccountSnapshot, ExternalTrade, FeeRule, Lot, Position, Reservation, Unit, UnitConfig
from management.workbench_forms import Allocation, AllocationView, Unassigned

from .ledger import WorkbenchLedger

Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1)]
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1)]


@with_config(ConfigDict(extra="forbid"))
class _ConfigBody(UnitConfig):
    pass


@with_config(ConfigDict(extra="forbid"))
class _FeeBody(FeeRule):
    pass


async def _no_body(request: Request) -> None:
    if await request.body():
        raise Rejected(Problem("invalid", "该操作不接受请求正文"))


def router(ledger: WorkbenchLedger) -> APIRouter:
    """
    返回含完整 /api/workbench 前缀的同步业务路由，构造时不查询账户。
    """
    api = APIRouter(prefix="/api/workbench", tags=["P05"])

    def page[T](items: tuple[T, ...], offset: int, limit: int) -> Page[T]:
        return Page(items[offset : offset + limit], len(items), ledger.clock.now())

    @api.get("/units", operation_id="list_units")
    def list_units(offset: Offset = 0, limit: Limit = 50) -> Page[Unit]:
        with ledger.uow.read() as tx:
            return page(ledger.units(tx, ()), offset, limit)

    @api.post("/units", operation_id="create_unit")
    def create_unit(body: _ConfigBody, key: Key) -> Unit:
        return ledger.create_unit(UnitConfig(body.name, body.max_holdings, body.allocation), key)

    @api.get("/units/{unit_id}", operation_id="get_unit")
    def get_unit(unit_id: str) -> Unit:
        with ledger.uow.read() as tx:
            return ledger.get_unit(tx, unit_id)

    @api.put("/units/{unit_id}", operation_id="edit_unit")
    def edit_unit(unit_id: str, body: _ConfigBody, key: Key) -> Unit:
        return ledger.edit_unit(unit_id, UnitConfig(body.name, body.max_holdings, body.allocation), key)

    @api.post("/units/{unit_id}/archive", operation_id="archive_unit", dependencies=[Depends(_no_body)])
    def archive_unit(unit_id: str, key: Key) -> Unit:
        return ledger.archive_unit(unit_id, key)

    @api.get("/positions", operation_id="list_positions")
    def list_positions(unit_id: str | None = None, offset: Offset = 0, limit: Limit = 50) -> Page[Position]:
        with ledger.uow.read() as tx:
            return page(ledger.positions(tx, () if unit_id is None else (unit_id,)), offset, limit)

    @api.get("/lots", operation_id="list_lots")
    def list_lots(
        unit_id: str | None = None,
        market: str | None = None,
        code: str | None = None,
        offset: Offset = 0,
        limit: Limit = 50,
    ) -> Page[Lot]:
        with ledger.uow.read() as tx:
            lots = ledger.lots(tx, () if unit_id is None else (unit_id,))
            return page(
                tuple(
                    lot
                    for lot in lots
                    if (market is None or market == lot.position.security.market)
                    and (code is None or code == lot.position.security.code)
                ),
                offset,
                limit,
            )

    @api.get("/reservations", operation_id="list_reservations")
    def list_reservations(
        unit_id: str | None = None, order_id: str | None = None, offset: Offset = 0, limit: Limit = 50
    ) -> Page[Reservation]:
        with ledger.uow.read() as tx:
            rs = ledger.reservations(tx, () if unit_id is None else (unit_id,))
            return page(tuple(r for r in rs if order_id is None or r.order_id == order_id), offset, limit)

    @api.get("/account", operation_id="account_snapshot")
    def account_snapshot() -> AccountSnapshot:
        return ledger.latest_account()

    @api.post("/account/refresh", operation_id="refresh_account", dependencies=[Depends(_no_body)])
    def refresh_account(key: Key) -> AccountSnapshot:
        return ledger.refresh_account()

    @api.get("/account/unassigned", operation_id="unassigned_assets")
    def unassigned_assets() -> Unassigned:
        return ledger.latest_unassigned()

    @api.get("/account/external-trades", operation_id="external_trades")
    def external_trades(offset: Offset = 0, limit: Limit = 50) -> Page[ExternalTrade]:
        with ledger.uow.read() as tx:
            return page(ledger.external_trades(tx), offset, limit)

    @api.get("/account/fee-rule", operation_id="get_fee_rule")
    def get_fee_rule() -> FeeRule:
        with ledger.uow.read() as tx:
            return ledger.fee_rule(tx)

    @api.put("/account/fee-rule", operation_id="set_fee_rule")
    def set_fee_rule(body: _FeeBody, key: Key) -> FeeRule:
        return ledger.set_fee_rule(
            FeeRule(body.commission_rate, body.minimum_commission, body.buy_tax_rate, body.sell_tax_rate), key
        )

    @api.post("/allocations", operation_id="preview_allocation")
    def preview_allocation(body: Allocation, key: Key) -> AllocationView:
        return ledger.preview_allocation(body, key)

    @api.post(
        "/allocations/{allocation_id}/confirm", operation_id="confirm_allocation", dependencies=[Depends(_no_body)]
    )
    def confirm_allocation(allocation_id: str, key: Key) -> AllocationView:
        return ledger.confirm_allocation(allocation_id, key)

    return api
