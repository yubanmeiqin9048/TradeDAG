from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, Depends, Query, Request, Response

from tradedag.http.forms import (
    AdjustCash,
    CopyUnit,
    CreateUnit,
    CurrentCycle,
    ResetSimulation,
    ReturnCash,
    SetDailyPositionLimit,
)
from tradedag.kernel.tx import ReadTx
from tradedag.kernel.types import Page, SortOrder
from tradedag.trading.ledger.service import WorkbenchLedger
from tradedag.trading.models import (
    ExternalTrade,
    FeeRule,
    Lot,
    Position,
    Reservation,
    SimulationCycle,
    TradingEnvironment,
    Unit,
    UnitConfig,
    resolve_manual_limit_trading_date,
)

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]
type UnitPositionSortKey = Literal[
    "default",
    "security",
    "shares",
    "sellable_shares",
    "reserved_shares",
    "cost_price",
]
type LotSortKey = Literal["trading_date", "security", "remaining_shares", "remaining_amount"]
type ReservationSortKey = Literal["default", "security", "cash", "shares"]
type ReservationStatusFilter = Literal["active", "released", "consumed"]


class PortfolioCoordinator(Protocol):
    """
    外层交易编排器向资产账本路由提供的跨模块写命令协议。
    """

    def archive_unit(self, unit_id: str) -> Unit: ...
    def delete_unit(self, unit_id: str) -> None: ...
    def reset_simulation_cycle(self, unit_id: str, cycle_id: str, initial_cash: Decimal) -> Unit: ...


async def _ledger(request: Request) -> WorkbenchLedger:
    return request.app.state.ledger


async def _coordinator(request: Request) -> PortfolioCoordinator | None:
    return getattr(request.app.state, "coordinator", None)


type LedgerDep = Annotated[WorkbenchLedger, Depends(_ledger)]
type CoordinatorDep = Annotated[PortfolioCoordinator | None, Depends(_coordinator)]

router = APIRouter(prefix="/api/workbench", tags=["P05"])


def _page[T](ledger: WorkbenchLedger, items: tuple[T, ...], offset: int, limit: int) -> Page[T]:
    return Page(items[offset : offset + limit], len(items), ledger.clock.now())


def _scoped_unit_ids(
    ledger: WorkbenchLedger, tx: ReadTx, unit_id: str | None, environment: TradingEnvironment | None
) -> tuple[str, ...] | None:
    if environment is None:
        return () if unit_id is None else (unit_id,)
    matched = tuple(u.unit_id for u in ledger.units(tx, () if unit_id is None else (unit_id,), environment=environment))
    return matched if matched else None


@router.get("/units", operation_id="list_units")
def list_units(
    ledger: LedgerDep,
    offset: Offset = 0,
    limit: Limit = 50,
    environment: TradingEnvironment | None = None,
) -> Page[Unit]:
    """
    分页列出交易单元，可按交易环境过滤。
    """
    with ledger.uow.read() as tx:
        return _page(ledger, ledger.units(tx, (), environment=environment), offset, limit)


@router.post("/units", operation_id="create_unit")
def create_unit(ledger: LedgerDep, body: CreateUnit) -> Unit:
    """
    创建新的实盘或模拟交易单元。
    """
    config = UnitConfig(
        body.name,
        body.max_holdings,
        body.max_single_position_pct,
        body.base_position_limit_pct,
    )
    return ledger.create_unit(
        config, environment=body.environment, initial_cash=body.initial_cash, fee_rule=body.fee_rule
    )


@router.post("/units/{unit_id}/copy", operation_id="copy_unit")
def copy_unit(ledger: LedgerDep, unit_id: str, body: CopyUnit) -> Unit:
    """
    复制既有交易单元配置创建新单元。
    """
    return ledger.copy_unit(unit_id, body.name, body.environment, body.initial_cash)


@router.get("/units/{unit_id}", operation_id="get_unit")
def get_unit(ledger: LedgerDep, unit_id: str) -> Unit:
    """
    查询单个交易单元详情。
    """
    with ledger.uow.read() as tx:
        return ledger.get_unit(tx, unit_id)


@router.put("/units/{unit_id}", operation_id="edit_unit")
def edit_unit(ledger: LedgerDep, unit_id: str, body: UnitConfig) -> Unit:
    """
    编辑交易单元名称、最大持股数、单股仓位上限与持久基准总仓位上限。
    """
    return ledger.edit_unit(unit_id, body)


@router.put("/units/{unit_id}/daily-position-limit", operation_id="set_daily_position_limit")
def set_daily_position_limit(ledger: LedgerDep, unit_id: str, body: SetDailyPositionLimit) -> Unit:
    """
    手动设置交易单元单交易日临时总仓位上限；开市日 15:00 前绑定当日，盘后或休市绑定下一交易日。
    """
    effective_date = resolve_manual_limit_trading_date(ledger.clock.now(), ledger.market.trading_day)
    return ledger.set_daily_position_limit(unit_id, body.position_limit_pct, effective_date=effective_date)


@router.delete("/units/{unit_id}/daily-position-limit", operation_id="clear_daily_position_limit")
def clear_daily_position_limit(ledger: LedgerDep, unit_id: str) -> Unit:
    """
    清除交易单元的单交易日临时总仓位覆盖，恢复为持久基准总仓位上限。
    """
    return ledger.clear_daily_position_limit(unit_id)


@router.delete("/units/{unit_id}", operation_id="delete_unit", status_code=204)
def delete_unit(ledger: LedgerDep, coordinator: CoordinatorDep, unit_id: str) -> Response:
    """
    校验工作流、执行域与账本无活动占用和历史记账后删除空交易单元。
    """
    if coordinator is not None:
        coordinator.delete_unit(unit_id)
    else:
        with ledger.uow.write() as tx:
            ledger.delete_unit_in_tx(tx, unit_id)
    return Response(status_code=204)


@router.post("/units/{unit_id}/reset", operation_id="reset_simulation")
def reset_simulation(ledger: LedgerDep, coordinator: CoordinatorDep, unit_id: str, body: ResetSimulation) -> Unit:
    """
    终结当前模拟周期并按新初始资金开启空仓周期，经由交易编排器同步结束在途模拟计划与委托。
    """
    if coordinator is not None:
        return coordinator.reset_simulation_cycle(unit_id, body.cycle_id, body.initial_cash)
    return ledger.reset_simulation(unit_id, body.cycle_id, body.initial_cash)


@router.post("/units/{unit_id}/resume", operation_id="resume_simulation")
def resume_simulation(ledger: LedgerDep, unit_id: str, body: CurrentCycle) -> Unit:
    """
    恢复模拟交易单元当前周期的新委托提交。
    """
    return ledger.resume_simulation(unit_id, body.cycle_id)


@router.post("/units/{unit_id}/adjustments", operation_id="adjust_simulation_cash")
def adjust_simulation_cash(ledger: LedgerDep, unit_id: str, body: AdjustCash) -> Unit:
    """
    对模拟交易单元当前周期执行资金追加或减少。
    """
    return ledger.adjust_cash(unit_id, body.cycle_id, body.amount)


@router.get("/units/{unit_id}/cycles", operation_id="list_simulation_cycles")
def list_simulation_cycles(
    ledger: LedgerDep,
    unit_id: str,
    order: SortOrder = "desc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[SimulationCycle]:
    """
    分页查询虚拟交易单元的历次模拟周期明细。
    """
    with ledger.uow.read() as tx:
        items = ledger.cycles(tx, unit_id)
        return _page(ledger, items[::-1] if order == "asc" else items, offset, limit)


@router.put("/units/{unit_id}/fee-rule", operation_id="set_unit_fee")
def set_unit_fee(ledger: LedgerDep, unit_id: str, body: FeeRule) -> Unit:
    """
    更新模拟交易单元独立费用规则。
    """
    return ledger.set_unit_fee(unit_id, body)


@router.post("/units/{unit_id}/archive", operation_id="archive_unit")
def archive_unit(ledger: LedgerDep, coordinator: CoordinatorDep, unit_id: str) -> Unit:
    """
    校验工作流、执行域与账本无活动占用后归档交易单元。
    """
    if coordinator is not None:
        return coordinator.archive_unit(unit_id)
    return ledger.archive_unit(unit_id)


@router.post("/units/{unit_id}/return-cash", operation_id="return_unit_cash")
def return_unit_cash(ledger: LedgerDep, unit_id: str, body: ReturnCash) -> Unit:
    """
    将实盘交易单元未预占现金转回未分配现金。
    """
    return ledger.return_unit_cash(unit_id, body.amount)


@router.get("/positions", operation_id="list_positions")
def list_positions(
    ledger: LedgerDep,
    unit_id: str | None = None,
    environment: TradingEnvironment | None = None,
    sort: UnitPositionSortKey = "default",
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Position]:
    """
    分页查询当前持仓汇总。
    """
    with ledger.uow.read() as tx:
        unit_ids = _scoped_unit_ids(ledger, tx, unit_id, environment)
        if unit_ids is None:
            return _page(ledger, (), offset, limit)
        raw = ledger.positions(tx, unit_ids)
        if sort == "default":
            ordered = raw[::-1] if order == "desc" else raw
        else:
            items = list(raw)
            items.sort(key=lambda p: (p.position.security.market, p.position.security.code, p.position.unit_id))
            if sort == "security":
                items.sort(
                    key=lambda p: (p.position.security.market, p.position.security.code), reverse=order == "desc"
                )
            elif sort == "shares":
                items.sort(key=lambda p: p.shares, reverse=order == "desc")
            elif sort == "sellable_shares":
                items.sort(key=lambda p: p.sellable_shares, reverse=order == "desc")
            elif sort == "reserved_shares":
                items.sort(key=lambda p: p.reserved_shares, reverse=order == "desc")
            else:
                items.sort(key=lambda p: p.cost_price, reverse=order == "desc")
            ordered = tuple(items)
        return _page(ledger, ordered, offset, limit)


@router.get("/lots", operation_id="list_lots")
def list_lots(
    ledger: LedgerDep,
    unit_id: str | None = None,
    environment: TradingEnvironment | None = None,
    market: str | None = None,
    code: str | None = None,
    sort: LotSortKey = "trading_date",
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Lot]:
    """
    分页查询当前剩余持仓批次。
    """
    with ledger.uow.read() as tx:
        unit_ids = _scoped_unit_ids(ledger, tx, unit_id, environment)
        if unit_ids is None:
            return _page(ledger, (), offset, limit)
        lots = [
            lot
            for lot in ledger.lots(tx, unit_ids)
            if (market is None or market == lot.position.security.market)
            and (code is None or code == lot.position.security.code)
        ]
        lots.sort(key=lambda lot: (lot.position.security.market, lot.position.security.code, lot.lot_id))
        if sort == "trading_date":
            lots.sort(key=lambda lot: lot.trading_date, reverse=order == "desc")
        elif sort == "security":
            lots.sort(
                key=lambda lot: (lot.position.security.market, lot.position.security.code), reverse=order == "desc"
            )
        elif sort == "remaining_shares":
            lots.sort(key=lambda lot: lot.remaining_shares, reverse=order == "desc")
        else:
            lots.sort(key=lambda lot: lot.remaining_amount, reverse=order == "desc")
        return _page(ledger, tuple(lots), offset, limit)


@router.get("/reservations", operation_id="list_reservations")
def list_reservations(
    ledger: LedgerDep,
    unit_id: str | None = None,
    environment: TradingEnvironment | None = None,
    order_id: str | None = None,
    status: ReservationStatusFilter | None = None,
    sort: ReservationSortKey = "default",
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Reservation]:
    """
    分页查询原单资金与份额预占记录。
    """
    with ledger.uow.read() as tx:
        unit_ids = _scoped_unit_ids(ledger, tx, unit_id, environment)
        if unit_ids is None:
            return _page(ledger, (), offset, limit)
        rs = tuple(
            r
            for r in ledger.reservations(tx, unit_ids)
            if (order_id is None or r.order_id == order_id) and (status is None or r.status == status)
        )
        if sort == "default":
            ordered = rs[::-1] if order == "desc" else rs
        else:
            items = list(rs)
            items.sort(
                key=lambda r: (
                    r.position.security.market,
                    r.position.security.code,
                    r.order_id,
                    r.reservation_id,
                )
            )
            if sort == "security":
                items.sort(
                    key=lambda r: (r.position.security.market, r.position.security.code), reverse=order == "desc"
                )
            elif sort == "cash":
                items.sort(key=lambda r: r.cash, reverse=order == "desc")
            else:
                items.sort(key=lambda r: r.shares, reverse=order == "desc")
            ordered = tuple(items)
        return _page(ledger, ordered, offset, limit)


@router.get("/account/external-trades", operation_id="external_trades")
def external_trades(
    ledger: LedgerDep,
    order: SortOrder = "desc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[ExternalTrade]:
    """
    分页查询已入账的账户外部成交记录。
    """
    with ledger.uow.read() as tx:
        items = ledger.external_trades(tx)
        return _page(ledger, items[::-1] if order == "asc" else items, offset, limit)


@router.get("/account/fee-rule", operation_id="get_fee_rule")
def get_fee_rule(ledger: LedgerDep) -> FeeRule | None:
    """
    查询账户级实盘交易费用规则，尚未配置时返回 null。
    """
    with ledger.uow.read() as tx:
        return ledger.saved_fee_rule(tx)


@router.put("/account/fee-rule", operation_id="set_fee_rule")
def set_fee_rule(ledger: LedgerDep, body: FeeRule) -> FeeRule:
    """
    设置账户级实盘交易费用规则。
    """
    return ledger.set_fee_rule(body)
