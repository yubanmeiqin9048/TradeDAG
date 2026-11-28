"""
按单元和证券读取剩余批次、在途预占；外部证据只能限制本地资产，不能增加归属。
"""

import re
from collections import defaultdict
from datetime import date, timedelta, timezone
from decimal import Decimal
from sqlite3 import Connection

from contracts.common import Clock, PositionKey, Problem, Rejected, Security
from contracts.ledger import AccountSnapshot, Lot, Position, Reservation

ZERO = Decimal(0)
BEIJING = timezone(timedelta(hours=8))


class Book:
    """
    账本事务读视图。所有金额在 Python 中按十进制汇总，批次按成交日、同日入账次序排列。
    """

    clock: Clock

    def lots(self, tx: Connection, unit_ids: tuple[str, ...]) -> tuple[Lot, ...]:
        """
        返回仍有份额的批次；已清仓批次不参与 FIFO 和持有日数。
        """
        return tuple(
            Lot(
                lid,
                PositionKey(uid, Security(market, code)),
                date.fromisoformat(day),
                qty,
                Decimal(amount),
                Decimal(fee),
                fill,
            )
            for lid, uid, market, code, day, qty, amount, fee, fill in tx.execute(
                "SELECT id,unit_id,market,code,bought,shares,amount,fee,fill_id FROM wb_lot WHERE shares>0 ORDER BY bought,rowid"
            )
            if not unit_ids or uid in unit_ids
        )

    def reservations(self, tx: Connection, unit_ids: tuple[str, ...]) -> tuple[Reservation, ...]:
        """
        返回全部状态供核对；只有 active 仍占用资产。
        """
        return tuple(
            Reservation(rid, order, PositionKey(uid, Security(market, code)), Decimal(cash), shares, status)
            for rid, order, uid, market, code, cash, shares, status in tx.execute(
                "SELECT id,order_id,unit_id,market,code,cash,shares,status FROM wb_reservation ORDER BY rowid"
            )
            if not unit_ids or uid in unit_ids
        )

    def positions(self, tx: Connection, unit_ids: tuple[str, ...]) -> tuple[Position, ...]:
        """
        同单元同股才合并；可卖量为昨日及以前的余量扣除活动卖单预占。
        """
        today = self.clock.now().astimezone(BEIJING).date()
        groups: dict[PositionKey, list[Lot]] = defaultdict(list)
        for lot in self.lots(tx, unit_ids):
            groups[lot.position].append(lot)
        reserved: dict[PositionKey, int] = defaultdict(int)
        for r in self.reservations(tx, unit_ids):
            if r.status == "active":
                reserved[r.position] += r.shares
        result = []
        for position, lots in groups.items():
            shares = sum(lot.remaining_shares for lot in lots)
            sellable = sum(lot.remaining_shares for lot in lots if lot.trading_date < today)
            cost = sum((lot.remaining_amount + lot.remaining_fee for lot in lots), ZERO) / shares
            result.append(Position(position, shares, max(0, sellable - reserved[position]), reserved[position], cost))
        return tuple(result)

    def _resources(self, tx: Connection, account: AccountSnapshot) -> tuple[Decimal, dict[Security, int]]:
        invalid = Rejected(Problem("insufficient_evidence", "账户快照或原单冻结证据不一致"))
        if (
            not account.account_snapshot_id
            or account.received_at.utcoffset() is None
            or any(
                n is not None and (not n.is_finite() or n < 0) for n in (account.available_cash, account.frozen_cash)
            )
            or (account.available_cash is None) != (account.frozen_cash is None)
        ):
            raise invalid
        holdings = {h.security: h for h in account.holdings}
        if len(holdings) != len(account.holdings) or any(
            (h.security.market not in ("SH", "SZ") or re.fullmatch(r"[0-9]{6}", h.security.code) is None)
            or not 0 <= h.sellable_shares <= h.shares
            for h in account.holdings
        ):
            raise invalid
        reservations = {r.order_id: r for r in self.reservations(tx, ())}
        freezes = {f.order_id: f for f in account.order_freezes}
        if len(freezes) != len(account.order_freezes):
            raise invalid
        frozen_cash = ZERO
        frozen_shares: dict[Security, int] = defaultdict(int)
        for f in freezes.values():
            r = reservations.get(f.order_id)
            if (
                r is None
                or not f.cash.is_finite()
                or f.cash < 0
                or f.shares < 0
                or (f.cash and f.shares)
                or (r.status == "active" and ((r.shares and f.cash) or (r.cash and f.shares)))
            ):
                raise invalid
            frozen_cash += f.cash
            frozen_shares[r.position.security] += f.shares
        if (account.frozen_cash is not None and frozen_cash > account.frozen_cash) or any(
            q > (holdings[s].shares - holdings[s].sellable_shares if s in holdings else 0)
            for s, q in frozen_shares.items()
        ):
            raise invalid
        cash = account.available_cash if account.available_cash is not None else ZERO
        shares = {s: h.sellable_shares for s, h in holdings.items()}
        for r in reservations.values():
            if r.status != "active":
                continue
            freeze = freezes.get(r.order_id)
            cash -= max(ZERO, r.cash - (freeze.cash if freeze else ZERO))
            security = r.position.security
            shares[security] = shares.get(security, 0) - max(0, r.shares - (freeze.shares if freeze else 0))
        return max(ZERO, cash), {s: max(0, q) for s, q in shares.items()}

    def available_cash(self, tx: Connection, account: AccountSnapshot) -> Decimal:
        """
        实际可用资金扣除未被逐原单冻结证据覆盖的本地预占，不含单元内限额。
        """
        if account.available_cash is None or account.frozen_cash is None:
            raise Rejected(Problem("read_failed", "尚未取得有效现金证据"))
        return self._resources(tx, account)[0]

    def available_shares(self, tx: Connection, account: AccountSnapshot, security: Security) -> int:
        """
        账户层还能卖出的股数；不代替原单元的 T+1 和批次校验。
        """
        return self._resources(tx, account)[1].get(security, 0)
