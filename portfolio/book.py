"""
按单元和证券读取剩余批次、在途预占；外部证据只能限制本地资产，不能增加归属。
"""

from collections import defaultdict
from datetime import date, timedelta, timezone
from decimal import Decimal

from contracts.common import Clock, PositionKey, Security
from contracts.ledger import AccountSnapshot, Lot, Position, Reservation
from contracts.runtime import ReadTx
from storage._legacy_bridge import legacy_read_conn

ZERO = Decimal(0)
BEIJING = timezone(timedelta(hours=8))


class Book:
    """
    账本事务读视图。所有金额在 Python 中按十进制汇总，批次按成交日、同日入账次序排列。
    """

    clock: Clock

    def lots(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Lot, ...]:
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
            for lid, uid, market, code, day, qty, amount, fee, fill in legacy_read_conn(tx).execute(
                "SELECT id,unit_id,market,code,bought,shares,amount,fee,fill_id FROM wb_lot WHERE shares>0 ORDER BY bought,rowid"
            )
            if not unit_ids or uid in unit_ids
        )

    def reservations(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Reservation, ...]:
        """
        返回全部状态供核对；只有 active 仍占用资产。
        """
        return tuple(
            Reservation(rid, order, PositionKey(uid, Security(market, code)), Decimal(cash), shares, status)
            for rid, order, uid, market, code, cash, shares, status in legacy_read_conn(tx).execute(
                "SELECT id,order_id,unit_id,market,code,cash,shares,status FROM wb_reservation ORDER BY rowid"
            )
            if not unit_ids or uid in unit_ids
        )

    def positions(self, tx: ReadTx, unit_ids: tuple[str, ...], *, as_of: date | None = None) -> tuple[Position, ...]:
        """
        同单元同股才合并；可卖量为昨日及以前的余量扣除活动卖单预占。
        :param as_of: 可卖量的北京时间日期，默认当天；预览可沿用保存依据的日期。
        """
        today = as_of or self.clock.now().astimezone(BEIJING).date()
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

    def _resources(self, tx: ReadTx, account: AccountSnapshot) -> tuple[Decimal, dict[Security, int]]:
        # 快照只由终端适配层在采集边界校验一次；这里只用逐原单冻结抵扣本地预占。
        freezes = {f.order_id: f for f in account.order_freezes}
        cash = account.available_cash if account.available_cash is not None else ZERO
        shares = {h.security: h.sellable_shares for h in account.holdings}
        for r in self.reservations(tx, ()):
            if r.status != "active":
                continue
            freeze = freezes.get(r.order_id)
            cash -= max(ZERO, r.cash - (freeze.cash if freeze else ZERO))
            security = r.position.security
            shares[security] = shares.get(security, 0) - max(0, r.shares - (freeze.shares if freeze else 0))
        return max(ZERO, cash), {s: max(0, q) for s, q in shares.items()}
