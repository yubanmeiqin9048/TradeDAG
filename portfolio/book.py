"""
按单元和证券读取剩余批次、在途预占；外部证据只能限制本地资产，不能增加归属。
"""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from contracts.common import BEIJING, Clock, PositionKey, Security
from contracts.ledger import AccountFreeze, AccountSnapshot, Lot, Position, Reservation
from contracts.runtime import ReadTx
from storage.portfolio import PortfolioStore

ZERO = Decimal(0)


def _reservation_overage(reservation: Reservation, freeze: AccountFreeze | None) -> tuple[Decimal, int]:
    if freeze is None:
        return ZERO, 0
    return max(ZERO, reservation.cash - freeze.cash), max(0, reservation.shares - freeze.shares)


class Book:
    """
    账本事务读视图。所有金额在 Python 中按十进制汇总，批次按成交日、同日入账次序排列。
    """

    clock: Clock
    store: PortfolioStore

    def lots(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Lot, ...]:
        """
        返回仍有份额的批次；已清仓批次不参与 FIFO 和持有日数。
        """
        return self.store.list_active_lots(tx, unit_ids)

    def reservations(self, tx: ReadTx, unit_ids: tuple[str, ...]) -> tuple[Reservation, ...]:
        """
        返回全部状态供核对；只有 active 仍占用资产。
        """
        return self.store.list_reservations(tx, unit_ids)

    def active_reservations(self, tx: ReadTx, *, exclude_order_id: str | None = None) -> tuple[Reservation, ...]:
        """
        返回当前处于 active 状态的实盘在途预占，供账户资源推算与核对在同一事务内复用。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param exclude_order_id: 可选的排除原单身份（用于发送前复查排除本原单占用）。
        :return: 按创建顺序排列的活动预占元组。
        """
        return self.store.list_active_reservations(tx, exclude_order_id=exclude_order_id)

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
            sellable = sum(
                lot.remaining_shares
                for lot in lots
                if lot.trading_date < today or (lot.trading_date == today and lot.same_day_sellable)
            )
            cost = sum((lot.remaining_amount + lot.remaining_fee for lot in lots), ZERO) / shares
            latest = next((lot.position for lot in reversed(lots) if lot.position.security.name), position)
            result.append(Position(latest, shares, max(0, sellable - reserved[position]), reserved[position], cost))
        return tuple(result)

    def day_start_positions(
        self, tx: ReadTx, unit_ids: tuple[str, ...], *, as_of: date | None = None
    ) -> dict[PositionKey, int]:
        """
        返回指定单元在目标北京交易日开盘前的日初持仓股数；盘中首笔成交前自动沿用当前持仓，首笔成交后保持冻结基准。

        :param tx: 调用方提供的活动只读或写事务句柄。
        :param unit_ids: 待查询的交易单元身份元组；为空表示全部单元。
        :param as_of: 北京时间交易日，默认当前时钟日期。
        :return: PositionKey 到日初持仓股数的映射；未出现在映射中的证券日初持仓为 0。
        """
        today = as_of or self.clock.now().astimezone(BEIJING).date()
        records = self.store.list_units(tx, unit_ids)
        scoped_ids = tuple(r.unit_id for r in records)
        if not scoped_ids:
            return {}
        active_cycles = {r.unit_id: r.cycle_id for r in records}
        snapshots = self.store.list_day_start_positions(tx, scoped_ids, trading_date=today, active_cycles=active_cycles)
        for pos in self.positions(tx, scoped_ids, as_of=today):
            snapshots.setdefault(pos.position, pos.shares)
        return snapshots

    def _resources(self, tx: ReadTx, account: AccountSnapshot) -> tuple[Decimal, dict[Security, int]]:
        freezes = {f.order_id: f for f in account.order_freezes}
        cash = account.available_cash if account.available_cash is not None else ZERO
        shares = {h.security: h.sellable_shares for h in account.holdings}
        for r in self.active_reservations(tx):
            overage_cash, overage_shares = _reservation_overage(r, freezes.get(r.order_id))
            cash -= overage_cash
            security = r.position.security
            shares[security] = shares.get(security, 0) - overage_shares
        return max(ZERO, cash), {s: max(0, q) for s, q in shares.items()}
