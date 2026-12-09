"""
原单累计费用与成交核算；各方法只参与执行方的原单事务，信任调用方已完成的证据校验。
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from uuid import uuid4

from pydantic import TypeAdapter

from contracts.common import PositionKey, Problem, Rejected, Side
from contracts.data import MarketData
from contracts.execution import Fill, Plan
from contracts.formulas import PositionContext
from contracts.ledger import FeeRule
from contracts.runtime import ReadTx, WriteTx
from storage._legacy_bridge import legacy_write_conn

from .book import ZERO, Book

CENT = Decimal("0.01")


class Settlement(Book):
    """
    核算使用原单固定规则，不因账户设置后续编辑而变化。
    """

    market: MarketData

    def apply_fill(self, tx: WriteTx, plan: Plan, fill: Fill, previous_shares: int, previous_amount: Decimal) -> None:
        """
        在去重与原单进度的同一事务内按确认成交核算。费用取累计差额，不能按单笔重收最低佣金。

        :param previous_shares: 本笔之前原单已入账的累计成交股数，来自执行方原单进度。
        :param previous_amount: 本笔之前原单已入账的累计成交金额（元）。
        """
        conn = legacy_write_conn(tx)
        remaining = plan.shares - previous_shares - fill.shares
        pos = plan.position
        total = previous_amount + fill.amount
        total_fee = self.cumulative_fee(plan.fee_rule, plan.side, total)
        fee = total_fee - self.cumulative_fee(plan.fee_rule, plan.side, previous_amount)
        cash = Decimal(conn.execute("SELECT cash FROM wb_unit WHERE id=?", (pos.unit_id,)).fetchone()[0])
        removed = reserved = ZERO
        reserved_shares = 0
        if plan.side == "buy":
            cash -= fill.amount + fee
            conn.execute(
                "INSERT INTO wb_lot VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    uuid4().hex,
                    pos.unit_id,
                    pos.security.market,
                    pos.security.code,
                    fill.trading_date.isoformat(),
                    fill.shares,
                    str(fill.amount),
                    str(fee),
                    fill.fill_id,
                ),
            )
            rest = plan.limit_price * remaining
            reserved = rest + self.cumulative_fee(plan.fee_rule, "buy", total + rest) - total_fee
        else:
            removed = self._sell_lots(tx, plan, fill)
            cash += fill.amount - fee
            reserved_shares = remaining
        conn.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(cash), pos.unit_id))
        conn.execute(
            "INSERT INTO wb_posting VALUES(?,?,?,?,?)",
            (fill.fill_id, fill.order_id, TypeAdapter(Fill).dump_json(fill).decode(), str(fee), str(removed)),
        )
        conn.execute(
            "UPDATE wb_reservation SET cash=?,shares=?,status=? WHERE order_id=?",
            (str(reserved), reserved_shares, "active" if remaining else "consumed", fill.order_id),
        )

    def _sell_lots(self, tx: WriteTx, plan: Plan, fill: Fill) -> Decimal:
        return self._consume_lots(tx, plan.position, fill.shares, fill.trading_date)

    def _consume_lots(self, tx: WriteTx, position: PositionKey, shares: int, sold_on: date) -> Decimal:
        conn = legacy_write_conn(tx)
        eligible = [
            lot for lot in self.lots(tx, (position.unit_id,)) if lot.position == position and lot.trading_date < sold_on
        ]
        if sum(lot.remaining_shares for lot in eligible) < shares:
            raise Rejected(Problem("insufficient_evidence", "成交日原单元没有足够可卖批次"))
        removed = ZERO
        needed = shares
        for lot in eligible:
            take = min(needed, lot.remaining_shares)
            if not take:
                break
            left = lot.remaining_shares - take
            # 分摊累计到分，最后一份带走该批次全部余数，不留下无股成本。
            amount = (
                (lot.remaining_amount * take / lot.remaining_shares).quantize(CENT, rounding=ROUND_HALF_UP)
                if left
                else lot.remaining_amount
            )
            fee = (
                (lot.remaining_fee * take / lot.remaining_shares).quantize(CENT, rounding=ROUND_HALF_UP)
                if left
                else lot.remaining_fee
            )
            conn.execute(
                "UPDATE wb_lot SET shares=?,amount=?,fee=? WHERE id=?",
                (left, str(lot.remaining_amount - amount), str(lot.remaining_fee - fee), lot.lot_id),
            )
            needed -= take
            removed += amount + fee
        return removed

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
            (last / cost - 1) * 100 if last is not None else None,
        )

    def cumulative_fee(self, rule: FeeRule, side: Side, amount: Decimal) -> Decimal:
        """
        零成交不收费；按原单累计成交金额计算，佣金取最低值，各费用项分别四舍五入到分。
        规则写入时已校验非负，金额来自已校验的成交或计划，这里只做计算。
        """
        if not amount:
            return ZERO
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
        """
        conn = legacy_write_conn(tx)
        row = conn.execute("SELECT status FROM wb_reservation WHERE order_id=?", (order_id,)).fetchone()
        if not row:
            raise Rejected(Problem("not_found", "找不到原单预占"))
        if row[0] == "active":
            conn.execute("UPDATE wb_reservation SET cash='0',shares=0,status='released' WHERE order_id=?", (order_id,))
