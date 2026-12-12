"""
P05 资产账本管理路由。P08 负责安装及统一异常映射；这里只调用本线账本，不耦合账户核对或执行表。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from api.forms import ReturnCash
from contracts.common import Page
from contracts.ledger import (
    ExternalTrade,
    FeeRule,
    Lot,
    Position,
    Reservation,
    Unit,
    UnitConfig,
)
from portfolio.ledger import WorkbenchLedger

Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1)]


async def _ledger(request: Request) -> WorkbenchLedger:
    return request.app.state.ledger


type LedgerDep = Annotated[WorkbenchLedger, Depends(_ledger)]

router = APIRouter(prefix="/api/workbench", tags=["P05"])


def _page[T](ledger: WorkbenchLedger, items: tuple[T, ...], offset: int, limit: int) -> Page[T]:
    return Page(items[offset : offset + limit], len(items), ledger.clock.now())


@router.get("/units", operation_id="list_units")
def list_units(ledger: LedgerDep, offset: Offset = 0, limit: Limit = 50) -> Page[Unit]:
    with ledger.uow.read() as tx:
        return _page(ledger, ledger.units(tx, ()), offset, limit)


@router.post("/units", operation_id="create_unit")
def create_unit(ledger: LedgerDep, body: UnitConfig) -> Unit:
    return ledger.create_unit(body)


@router.get("/units/{unit_id}", operation_id="get_unit")
def get_unit(ledger: LedgerDep, unit_id: str) -> Unit:
    with ledger.uow.read() as tx:
        return ledger.get_unit(tx, unit_id)


@router.put("/units/{unit_id}", operation_id="edit_unit")
def edit_unit(ledger: LedgerDep, unit_id: str, body: UnitConfig) -> Unit:
    return ledger.edit_unit(unit_id, body)


@router.post("/units/{unit_id}/archive", operation_id="archive_unit")
def archive_unit(ledger: LedgerDep, unit_id: str) -> Unit:
    return ledger.archive_unit(unit_id)


@router.post("/units/{unit_id}/return-cash", operation_id="return_unit_cash")
def return_unit_cash(ledger: LedgerDep, unit_id: str, body: ReturnCash) -> Unit:
    return ledger.return_unit_cash(unit_id, body.amount)


@router.get("/positions", operation_id="list_positions")
def list_positions(
    ledger: LedgerDep, unit_id: str | None = None, offset: Offset = 0, limit: Limit = 50
) -> Page[Position]:
    with ledger.uow.read() as tx:
        return _page(ledger, ledger.positions(tx, () if unit_id is None else (unit_id,)), offset, limit)


@router.get("/lots", operation_id="list_lots")
def list_lots(
    ledger: LedgerDep,
    unit_id: str | None = None,
    market: str | None = None,
    code: str | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Lot]:
    with ledger.uow.read() as tx:
        lots = ledger.lots(tx, () if unit_id is None else (unit_id,))
        return _page(
            ledger,
            tuple(
                lot
                for lot in lots
                if (market is None or market == lot.position.security.market)
                and (code is None or code == lot.position.security.code)
            ),
            offset,
            limit,
        )


@router.get("/reservations", operation_id="list_reservations")
def list_reservations(
    ledger: LedgerDep,
    unit_id: str | None = None,
    order_id: str | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Reservation]:
    with ledger.uow.read() as tx:
        rs = ledger.reservations(tx, () if unit_id is None else (unit_id,))
        return _page(ledger, tuple(r for r in rs if order_id is None or r.order_id == order_id), offset, limit)


@router.get("/account/external-trades", operation_id="external_trades")
def external_trades(ledger: LedgerDep, offset: Offset = 0, limit: Limit = 50) -> Page[ExternalTrade]:
    with ledger.uow.read() as tx:
        return _page(ledger, ledger.external_trades(tx), offset, limit)


@router.get("/account/fee-rule", operation_id="get_fee_rule")
def get_fee_rule(ledger: LedgerDep) -> FeeRule:
    with ledger.uow.read() as tx:
        return ledger.fee_rule(tx)


@router.put("/account/fee-rule", operation_id="set_fee_rule")
def set_fee_rule(ledger: LedgerDep, body: FeeRule) -> FeeRule:
    return ledger.set_fee_rule(body)
