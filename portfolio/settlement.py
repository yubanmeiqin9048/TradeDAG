"""
原单累计费用与成交核算；各方法只参与执行方的原单事务，信任调用方已完成的证据校验。
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import uuid4

from contracts.common import PositionKey, Problem, Rejected, Security, Side, is_etf_security
from contracts.data import MarketData
from contracts.execution import Fill, Plan
from contracts.formulas import PositionContext
from contracts.ledger import FeeRule, Lot
from contracts.runtime import ReadTx, WriteTx
from storage.portfolio import LotConsumption

from .book import ZERO, Book

CENT = Decimal("0.01")


def _proportional_lot_cost(total: Decimal, take: int, shares: int, remaining: int) -> Decimal:
    if remaining == 0:
        return total
    return (total * take / shares).quantize(CENT, rounding=ROUND_HALF_UP)


class Settlement(Book):
    """
    核算使用原单固定规则，不因账户设置后续编辑而变化。
    """

    market: MarketData

    def apply_fill(self, tx: WriteTx, plan: Plan, fill: Fill, previous_shares: int, previous_amount: Decimal) -> None:
        """
        在去重与原单进度的同一事务内按确认成交核算。费用取累计差额，不能按单笔重收最低佣金。

        :param tx: 调用方提供的活动写事务句柄。
        :param plan: 固定交易计划（含锁定费用规则与限价）。
        :param fill: 已通过去重与校验的成交明细。
        :param previous_shares: 本笔之前原单已入账的累计成交股数，来自执行方原单进度。
        :param previous_amount: 本笔之前原单已入账的累计成交金额（元）。
        """
        remaining = plan.shares - previous_shares - fill.shares
        pos = plan.position
        if plan.cycle_id is not None and not self.store.current_simulation_order(tx, fill.order_id, plan):
            raise Rejected(Problem("blocked", "模拟成交不属于当前周期的活动委托"))
        pre_fill_shares = sum(lot.remaining_shares for lot in self.lots(tx, (pos.unit_id,)) if lot.position == pos)
        self.store.ensure_day_start_position(
            tx,
            unit_id=pos.unit_id,
            cycle_id=plan.cycle_id,
            trading_date=fill.trading_date,
            security=pos.security,
            shares=pre_fill_shares,
        )
        total = previous_amount + fill.amount
        total_fee = self.cumulative_fee(plan.fee_rule, plan.side, total, pos.security)
        fee = total_fee - self.cumulative_fee(plan.fee_rule, plan.side, previous_amount, pos.security)
        cash = self.store.get_unit_cash(tx, pos.unit_id)
        removed = reserved = ZERO
        reserved_shares = 0
        new_lot: Lot | None = None
        lot_consumptions: tuple[LotConsumption, ...] = ()
        if plan.side == "buy":
            cash -= fill.amount + fee
            new_lot = Lot(
                uuid4().hex,
                pos,
                fill.trading_date,
                fill.shares,
                fill.amount,
                fee,
                fill.fill_id,
                same_day_sellable=(is_etf_security(pos.security) and plan.same_day_sellable),
            )
            rest = plan.limit_price * remaining
            reserved = rest + self.cumulative_fee(plan.fee_rule, "buy", total + rest, pos.security) - total_fee
        else:
            removed, lot_consumptions = self._plan_lot_consumptions(
                tx,
                pos,
                fill.shares,
                fill.trading_date,
                allow_same_day_etf=plan.environment == "live",
            )
            cash += fill.amount - fee
            reserved_shares = remaining
        self.store.record_fill_settlement(
            tx,
            unit_id=pos.unit_id,
            unit_cash=cash,
            fill=fill,
            fee=fee,
            cost_removed=removed,
            new_lot=new_lot,
            lot_consumptions=lot_consumptions,
            reserved_cash=reserved,
            reserved_shares=reserved_shares,
            reservation_status="active" if remaining else "consumed",
        )

    def _plan_lot_consumptions(
        self,
        tx: ReadTx,
        position: PositionKey,
        shares: int,
        sold_on: date,
        *,
        allow_same_day_etf: bool = False,
    ) -> tuple[Decimal, tuple[LotConsumption, ...]]:
        is_etf = is_etf_security(position.security)
        eligible = [
            lot
            for lot in self.lots(tx, (position.unit_id,))
            if lot.position == position
            and (
                lot.trading_date < sold_on
                or (is_etf and lot.trading_date == sold_on and (lot.same_day_sellable or allow_same_day_etf))
            )
        ]
        if sum(lot.remaining_shares for lot in eligible) < shares:
            raise Rejected(Problem("insufficient_evidence", "成交日原单元没有足够可卖批次"))
        removed = ZERO
        needed = shares
        updates: list[LotConsumption] = []
        for lot in eligible:
            take = min(needed, lot.remaining_shares)
            if not take:
                break
            left = lot.remaining_shares - take
            amount = _proportional_lot_cost(lot.remaining_amount, take, lot.remaining_shares, left)
            fee = _proportional_lot_cost(lot.remaining_fee, take, lot.remaining_shares, left)
            updates.append(LotConsumption(lot.lot_id, left, lot.remaining_amount - amount, lot.remaining_fee - fee))
            needed -= take
            removed += amount + fee
        return removed, tuple(updates)

    def context(
        self, tx: ReadTx, position: PositionKey, as_of: date, last: Decimal | None, *, need_held_days: bool = True
    ) -> PositionContext:
        """
        剩余含费成本和最早剩余批次对应的交易日数；无当前价时不伪造收益率。
        """
        lots = [lot for lot in self.lots(tx, (position.unit_id,)) if lot.position == position]
        if not lots:
            raise Rejected(Problem("missing_input", "单元没有此证券的剩余批次", subject=position))
        if any(lot.trading_date > as_of for lot in lots) or (last is not None and (not last.is_finite() or last <= 0)):
            raise Rejected(Problem("invalid", "持仓判定日或当前价格无效", subject=position))
        cost = sum((lot.remaining_amount + lot.remaining_fee for lot in lots), ZERO) / sum(
            lot.remaining_shares for lot in lots
        )
        bought = lots[0].trading_date
        return PositionContext(
            position,
            cost,
            bought,
            self.market.held_days(bought, as_of) if need_held_days else None,
            (last / cost - 1) if last is not None else None,
        )

    def cumulative_fee(self, rule: FeeRule, side: Side, amount: Decimal, security: Security | None = None) -> Decimal:
        """
        零成交不收费；按原单累计成交金额计算，佣金取最低值，各费用项分别四舍五入到分。
        场内 ETF 固定免征印花税与过户费并采用独立 ETF 佣金费率与最低佣金；普通股票维持四项计费。
        规则写入时已校验非负，金额来自已校验的成交或计划，这里只做计算。
        """
        if not amount:
            return ZERO
        if security is not None and is_etf_security(security):
            commission = max(rule.etf_minimum_commission, amount * rule.etf_commission_rate)
            return commission.quantize(CENT, rounding=ROUND_HALF_UP)
        commission = max(rule.minimum_commission, amount * rule.commission_rate)
        transfer_fee = amount * rule.transfer_fee_rate
        stamp_tax = amount * rule.stamp_tax_rate if side == "sell" else ZERO
        return (
            commission.quantize(CENT, rounding=ROUND_HALF_UP)
            + transfer_fee.quantize(CENT, rounding=ROUND_HALF_UP)
            + stamp_tax.quantize(CENT, rounding=ROUND_HALF_UP)
        )

    def release_remainder(self, tx: WriteTx, order_id: str) -> None:
        """
        调用方已证实终结才释放未成交余量；不撤回任何已发生的收支或批次。

        :param tx: 调用方提供的活动写事务句柄。
        :param order_id: 待释放余量的本地原单身份。
        :raises Rejected: 找不到对应原单预占时抛出。
        """
        if not self.store.release_reservation(tx, order_id):
            raise Rejected(Problem("not_found", "找不到原单预占"))
