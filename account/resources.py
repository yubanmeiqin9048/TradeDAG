"""
账户推算资源的纯逻辑投影与账户模块依赖的账本同事务事实协议。
"""

from __future__ import annotations

from collections import Counter
from datetime import date
from decimal import Decimal
from typing import Protocol

from contracts.common import Security
from contracts.ledger import (
    AccountFreeze,
    AccountHolding,
    AccountSnapshot,
    CashSync,
    Position,
    ProjectedAccountHolding,
    Reservation,
    Unit,
)
from contracts.runtime import ReadTx, WriteTx
from contracts.workbench import Allocation, AllocationView, Unassigned

ZERO = Decimal(0)


def _covered_freezes(
    snapshot: AccountSnapshot, covered_reservations: dict[str, Reservation]
) -> tuple[dict[str, AccountFreeze], Counter[Security]]:
    freezes = {f.order_id: f for f in snapshot.order_freezes if f.order_id in covered_reservations}
    frozen_shares: Counter[Security] = Counter()
    for order_id, freeze in freezes.items():
        frozen_shares[covered_reservations[order_id].position.security] += freeze.shares
    return freezes, frozen_shares


def _uncovered_reservation_usage(
    reservation: Reservation, freezes: dict[str, AccountFreeze], covered: dict[str, Reservation]
) -> tuple[Decimal, int]:
    freeze = freezes.get(reservation.order_id)
    covered_reservation = covered.get(reservation.order_id)
    if freeze is None or covered_reservation is None:
        return ZERO, 0
    return max(ZERO, freeze.cash - covered_reservation.cash), max(0, freeze.shares - covered_reservation.shares)


class AccountLedger(Protocol):
    """
    账户模块在调用方短事务内复用的账本事实与归属落盘接口；账本绝不反向依赖账户模块。
    """

    def units(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Unit, ...]: ...
    def get_unit(self, tx: ReadTx, unit_id: str) -> Unit: ...
    def positions(
        self, tx: ReadTx, unit_ids: tuple[str, ...], *, as_of: date | None = None
    ) -> tuple[Position, ...]: ...
    def active_reservations(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> tuple[Reservation, ...]: ...
    def account_book(self, tx: ReadTx, day: date) -> tuple[Decimal, dict[Security, AccountHolding]]: ...
    def latest_cash_sync(self, tx: ReadTx) -> CashSync | None: ...
    def account_totals_match(self, tx: ReadTx, account: AccountSnapshot) -> tuple[bool, set[Security]]: ...
    def replace_unit_differences(self, tx: WriteTx, snapshot: AccountSnapshot) -> None: ...
    def unassigned_from_snapshot(self, tx: ReadTx, snapshot: AccountSnapshot) -> Unassigned: ...
    def get_allocation(self, tx: ReadTx, allocation_id: str) -> AllocationView: ...
    def preview_allocation_in_tx(
        self, tx: WriteTx, assets: Unassigned, request: Allocation, *, day: date
    ) -> AllocationView: ...
    def commit_allocation(
        self,
        tx: WriteTx,
        allocation_id: str,
        assets: Unassigned,
        confirmed_snapshot_id: str,
        *,
        day: date,
    ) -> AllocationView: ...


def project_resources(
    snapshot: AccountSnapshot,
    cash_at_read: Decimal,
    holdings_at_read: tuple[AccountHolding, ...],
    reservations_at_read: tuple[Reservation, ...],
    cash: Decimal,
    holdings: dict[Security, AccountHolding],
    active: tuple[Reservation, ...],
) -> tuple[Decimal | None, dict[Security, ProjectedAccountHolding]]:
    """
    从核对基准时的实测快照与账本余额出发，结合当前最新账本和在途预占推算账户可用资金及逐股可卖份额。

    :param snapshot: 基准对应的终端实测账户快照。
    :param cash_at_read: 建立基准时的账本总现金（元）。
    :param holdings_at_read: 建立基准时的账本逐股持仓。
    :param reservations_at_read: 建立基准时处于活动状态的原单预占。
    :param cash: 当前事务内最新的账本总现金（元）。
    :param holdings: 当前事务内最新的账本逐股持仓。
    :param active: 当前事务内需扣除的活动预占（复查本原单发送时由调用方预先排除本原单）。
    :return: (扣除冻结及预占后的推算可用现金元或 None, 证券到推算持仓的映射)。
    """
    covered_holdings = {h.security: h for h in holdings_at_read}
    covered_reservations = {r.order_id: r for r in reservations_at_read}
    freezes, frozen_shares = _covered_freezes(snapshot, covered_reservations)
    available = snapshot.available_cash
    if available is not None:
        available += sum((f.cash for f in freezes.values()), ZERO) + cash - cash_at_read
    reserved_shares: Counter[Security] = Counter()
    for reservation in active:
        excess_cash, excess_shares = _uncovered_reservation_usage(reservation, freezes, covered_reservations)
        if available is not None:
            available -= reservation.cash + excess_cash
        reserved_shares[reservation.position.security] += reservation.shares + excess_shares
    measured = {h.security: h for h in snapshot.holdings}
    projected: dict[Security, ProjectedAccountHolding] = {}
    for security in measured.keys() | holdings.keys():
        actual = measured.get(security, AccountHolding(security, 0, 0))
        covered_holding = covered_holdings.get(security, AccountHolding(security, 0, 0))
        current = holdings.get(security, AccountHolding(security, 0, 0))
        shares = actual.shares + current.shares - covered_holding.shares
        sellable = actual.sellable_shares + frozen_shares[security] + current.sellable_shares
        sellable -= covered_holding.sellable_shares + reserved_shares[security]
        if shares > 0:
            projected[security] = ProjectedAccountHolding(
                actual.security if actual.security.name else current.security, shares, min(shares, max(0, sellable))
            )
    return (None if available is None else max(ZERO, available)), projected
