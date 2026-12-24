"""
P05 资产账本管理路由。P08 负责安装及统一异常映射；这里只调用本线账本，不耦合账户核对或执行表。
"""

from collections import defaultdict
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from api.forms import AdjustCash, CopyUnit, CreateUnit, ResetSimulation, ReturnCash, SetUnitRiskOverride
from contracts.boundaries import capture_untrusted
from contracts.common import Page, Rejected, Security
from contracts.data import MarketData, Quote
from contracts.ledger import (
    ExternalTrade,
    FeeRule,
    Lot,
    Position,
    Reservation,
    SimulationCycle,
    TradingEnvironment,
    Unit,
    UnitConfig,
    compute_unit_risk_metrics,
)
from contracts.runtime import ReadTx
from portfolio.ledger import WorkbenchLedger

_QUOTE_TIMEOUT = timedelta(seconds=2)

Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1)]


async def _ledger(request: Request) -> WorkbenchLedger:
    return request.app.state.ledger


async def _market(request: Request) -> MarketData:
    return request.app.state.market


type LedgerDep = Annotated[WorkbenchLedger, Depends(_ledger)]
type MarketDep = Annotated[MarketData, Depends(_market)]

router = APIRouter(prefix="/api/workbench", tags=["P05"])


def _fetch_unit_prices(
    market: MarketData,
    securities: tuple[Security, ...],
    now: datetime,
) -> tuple[dict[Security, Decimal], str | None]:
    if not securities:
        return {}, None
    outcome = capture_untrusted(
        lambda: market.quote_many(securities, now + _QUOTE_TIMEOUT, fields=("last",)),
        catch_system_exit=False,
    )
    if outcome.failure is not None:
        if isinstance(outcome.failure, Rejected):
            return {}, outcome.failure.problem.message or "行情服务暂不可用"
        return {}, "行情读取暂不可用"
    raw = outcome.value
    assert raw is not None
    prices: dict[Security, Decimal] = {}
    for security, entry in raw.items():
        if isinstance(entry, Quote) and entry.last is not None:
            prices[security] = entry.last
    return prices, None


def _attach_risk_metrics(
    ledger: WorkbenchLedger,
    market: MarketData,
    units: tuple[Unit, ...],
    positions_by_unit: dict[str, tuple[Position, ...]],
) -> tuple[Unit, ...]:
    securities = tuple(dict.fromkeys(p.position.security for items in positions_by_unit.values() for p in items))
    prices, fallback_reason = _fetch_unit_prices(market, securities, ledger.clock.now())
    return tuple(
        replace(
            unit,
            risk_metrics=compute_unit_risk_metrics(
                unit,
                positions_by_unit.get(unit.unit_id, ()),
                prices,
                fallback_reason=fallback_reason,
            ),
        )
        for unit in units
    )


def _enrich_unit(ledger: WorkbenchLedger, market: MarketData, unit: Unit) -> Unit:
    with ledger.uow.read() as tx:
        positions = ledger.positions(tx, (unit.unit_id,))
    return _attach_risk_metrics(ledger, market, (unit,), {unit.unit_id: positions})[0]


def _group_positions(positions: tuple[Position, ...]) -> dict[str, tuple[Position, ...]]:
    grouped: defaultdict[str, list[Position]] = defaultdict(list)
    for pos in positions:
        grouped[pos.position.unit_id].append(pos)
    return {uid: tuple(items) for uid, items in grouped.items()}


def _page[T](ledger: WorkbenchLedger, items: tuple[T, ...], offset: int, limit: int) -> Page[T]:
    return Page(items[offset : offset + limit], len(items), ledger.clock.now())


def _scoped_unit_ids(
    ledger: WorkbenchLedger, tx: ReadTx, unit_id: str | None, environment: TradingEnvironment | None
) -> tuple[str, ...] | None:
    """
    结合 unit_id 与 environment 解析需查询的单元身份集合；返回 None 表示匹配结果为空集。
    """
    if environment is None:
        return () if unit_id is None else (unit_id,)
    matched = tuple(u.unit_id for u in ledger.units(tx, () if unit_id is None else (unit_id,), environment=environment))
    return matched if matched else None


@router.get("/units", operation_id="list_units")
def list_units(
    ledger: LedgerDep,
    market: MarketDep,
    offset: Offset = 0,
    limit: Limit = 50,
    environment: TradingEnvironment | None = None,
) -> Page[Unit]:
    with ledger.uow.read() as tx:
        all_units = ledger.units(tx, (), environment=environment)
        sliced = all_units[offset : offset + limit]
        scoped_ids = tuple(u.unit_id for u in sliced)
        positions = ledger.positions(tx, scoped_ids) if scoped_ids else ()
    enriched = _attach_risk_metrics(ledger, market, sliced, _group_positions(positions))
    return Page(enriched, len(all_units), ledger.clock.now())


@router.post("/units", operation_id="create_unit")
def create_unit(ledger: LedgerDep, market: MarketDep, body: CreateUnit) -> Unit:
    config = UnitConfig(
        body.name,
        body.max_holdings,
        body.max_single_position_pct,
        body.max_total_position_pct,
        body.default_trading_mode,
        body.default_total_position_pct,
    )
    return _enrich_unit(
        ledger, market, ledger.create_unit(config, environment=body.environment, initial_cash=body.initial_cash)
    )


@router.post("/units/{unit_id}/copy", operation_id="copy_unit")
def copy_unit(ledger: LedgerDep, market: MarketDep, unit_id: str, body: CopyUnit) -> Unit:
    return _enrich_unit(ledger, market, ledger.copy_unit(unit_id, body.name, body.environment, body.initial_cash))


@router.get("/units/{unit_id}", operation_id="get_unit")
def get_unit(ledger: LedgerDep, market: MarketDep, unit_id: str) -> Unit:
    with ledger.uow.read() as tx:
        unit = ledger.get_unit(tx, unit_id)
        positions = ledger.positions(tx, (unit_id,))
    return _attach_risk_metrics(ledger, market, (unit,), {unit_id: positions})[0]


@router.put("/units/{unit_id}", operation_id="edit_unit")
def edit_unit(ledger: LedgerDep, market: MarketDep, unit_id: str, body: UnitConfig) -> Unit:
    return _enrich_unit(ledger, market, ledger.edit_unit(unit_id, body))


@router.put("/units/{unit_id}/risk", operation_id="set_unit_risk_override")
def set_unit_risk_override(ledger: LedgerDep, market: MarketDep, unit_id: str, body: SetUnitRiskOverride) -> Unit:
    unit = ledger.set_unit_risk_override(
        unit_id,
        trading_mode=body.trading_mode,
        total_position_pct=body.total_position_pct,
        locked_today=body.locked_today,
        note=body.note,
    )
    return _enrich_unit(ledger, market, unit)


@router.delete("/units/{unit_id}/risk/override", operation_id="clear_unit_risk_override")
def clear_unit_risk_override(ledger: LedgerDep, market: MarketDep, unit_id: str) -> Unit:
    return _enrich_unit(ledger, market, ledger.clear_unit_risk_override(unit_id))


@router.delete("/units/{unit_id}/risk/constraints/{workflow_id}/{entry_id}", operation_id="clear_unit_risk_constraint")
def clear_unit_risk_constraint(
    ledger: LedgerDep, market: MarketDep, unit_id: str, workflow_id: str, entry_id: str
) -> Unit:
    return _enrich_unit(ledger, market, ledger.clear_unit_risk_constraint(unit_id, workflow_id, entry_id))


@router.post("/units/{unit_id}/reset", operation_id="reset_simulation")
def reset_simulation(ledger: LedgerDep, market: MarketDep, unit_id: str, body: ResetSimulation) -> Unit:
    return _enrich_unit(ledger, market, ledger.reset_simulation(unit_id, body.cycle_id, body.initial_cash))


@router.post("/units/{unit_id}/adjustments", operation_id="adjust_simulation_cash")
def adjust_simulation_cash(ledger: LedgerDep, market: MarketDep, unit_id: str, body: AdjustCash) -> Unit:
    return _enrich_unit(ledger, market, ledger.adjust_cash(unit_id, body.cycle_id, body.amount))


@router.get("/units/{unit_id}/cycles", operation_id="list_simulation_cycles")
def list_simulation_cycles(
    ledger: LedgerDep, unit_id: str, offset: Offset = 0, limit: Limit = 50
) -> Page[SimulationCycle]:
    with ledger.uow.read() as tx:
        return _page(ledger, ledger.cycles(tx, unit_id), offset, limit)


@router.put("/units/{unit_id}/fee-rule", operation_id="set_unit_fee")
def set_unit_fee(ledger: LedgerDep, market: MarketDep, unit_id: str, body: FeeRule) -> Unit:
    return _enrich_unit(ledger, market, ledger.set_unit_fee(unit_id, body))


@router.post("/units/{unit_id}/archive", operation_id="archive_unit")
def archive_unit(ledger: LedgerDep, market: MarketDep, unit_id: str) -> Unit:
    return _enrich_unit(ledger, market, ledger.archive_unit(unit_id))


@router.post("/units/{unit_id}/return-cash", operation_id="return_unit_cash")
def return_unit_cash(ledger: LedgerDep, market: MarketDep, unit_id: str, body: ReturnCash) -> Unit:
    return _enrich_unit(ledger, market, ledger.return_unit_cash(unit_id, body.amount))


@router.get("/positions", operation_id="list_positions")
def list_positions(
    ledger: LedgerDep,
    unit_id: str | None = None,
    environment: TradingEnvironment | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Position]:
    with ledger.uow.read() as tx:
        unit_ids = _scoped_unit_ids(ledger, tx, unit_id, environment)
        if unit_ids is None:
            return _page(ledger, (), offset, limit)
        return _page(ledger, ledger.positions(tx, unit_ids), offset, limit)


@router.get("/lots", operation_id="list_lots")
def list_lots(
    ledger: LedgerDep,
    unit_id: str | None = None,
    environment: TradingEnvironment | None = None,
    market: str | None = None,
    code: str | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Lot]:
    with ledger.uow.read() as tx:
        unit_ids = _scoped_unit_ids(ledger, tx, unit_id, environment)
        if unit_ids is None:
            return _page(ledger, (), offset, limit)
        lots = ledger.lots(tx, unit_ids)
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
    environment: TradingEnvironment | None = None,
    order_id: str | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Reservation]:
    with ledger.uow.read() as tx:
        unit_ids = _scoped_unit_ids(ledger, tx, unit_id, environment)
        if unit_ids is None:
            return _page(ledger, (), offset, limit)
        rs = ledger.reservations(tx, unit_ids)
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
