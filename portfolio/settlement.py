"""
原单累计费用与成交核算；各方法只参与执行方的原单事务。
"""

from dataclasses import replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from sqlite3 import Connection
from uuid import uuid4

from pydantic import TypeAdapter

from contracts.common import PositionKey, Problem, Rejected, Side
from contracts.data import MarketData
from contracts.execution import Fill, Plan
from contracts.formulas import PositionContext
from contracts.ledger import FeeRule

from .book import BEIJING, ZERO, Book

CENT = Decimal("0.01")


def check_rule(rule: FeeRule) -> None:
    """
    费率和最低佣金均为有限非负数，不从终端猜测收费口径。
    """
    values = (rule.commission_rate, rule.minimum_commission, rule.transfer_fee_rate, rule.stamp_tax_rate)
    if any(not v.is_finite() or v < 0 for v in values):
        raise Rejected(Problem("invalid", "费用规则必须为有限非负数"))


class Settlement(Book):
    """
    核算使用原单固定规则，不因账户设置后续编辑而变化。
    """

    market: MarketData

    def apply_fill(self, tx: Connection, plan: Plan, fill: Fill, previous_amount: Decimal) -> None:
        """
        在去重与原单进度的同一事务内按确认成交核算。费用取累计差额，不能按单笔重收最低佣金。
        """
        row = tx.execute(
            "SELECT plan,filled_shares,filled_amount,status FROM wb_reservation WHERE order_id=?", (fill.order_id,)
        ).fetchone()
        if row is None or not self._same_plan(row[0], plan):
            raise Rejected(Problem("insufficient_evidence", "成交不能对应原单固定计划"))
        prior = tx.execute("SELECT evidence FROM wb_posting WHERE fill_id=?", (fill.fill_id,)).fetchone()
        adapter = TypeAdapter(Fill)
        if prior:
            if adapter.validate_json(prior[0]) != fill:
                raise Rejected(Problem("insufficient_evidence", "同一成交身份出现矛盾证据"))
            return
        if row[3] != "active":
            raise Rejected(Problem("insufficient_evidence", "原单预占已经消耗或释放，新成交与终结事实矛盾"))
        remaining = plan.shares - row[1] - fill.shares
        if (
            not fill.fill_id
            or not fill.external_order_id
            or not fill.amount.is_finite()
            or fill.amount <= 0
            or fill.shares <= 0
            or remaining < 0
            or previous_amount != Decimal(row[2])
            or fill.trading_date > self.clock.now().astimezone(BEIJING).date()
            or self.market.trading_day(fill.trading_date) != "open"
        ):
            raise Rejected(Problem("insufficient_evidence", "成交证据或累计进度无效"))
        limit = plan.limit_price * fill.shares
        if (plan.side == "buy" and fill.amount > limit) or (plan.side == "sell" and fill.amount < limit):
            raise Rejected(Problem("insufficient_evidence", "成交金额不符合原单限价"))
        pos = plan.position
        total = previous_amount + fill.amount
        total_fee = self.cumulative_fee(plan.fee_rule, plan.side, total)
        fee = total_fee - self.cumulative_fee(plan.fee_rule, plan.side, previous_amount)
        cash = Decimal(tx.execute("SELECT cash FROM wb_unit WHERE id=?", (pos.unit_id,)).fetchone()[0])
        removed = reserved = ZERO
        reserved_shares = 0
        if plan.side == "buy":
            cash -= fill.amount + fee
            tx.execute(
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
        tx.execute("UPDATE wb_unit SET cash=? WHERE id=?", (str(cash), pos.unit_id))
        tx.execute(
            "INSERT INTO wb_posting VALUES(?,?,?,?,?)",
            (fill.fill_id, fill.order_id, adapter.dump_json(fill).decode(), str(fee), str(removed)),
        )
        tx.execute(
            "UPDATE wb_reservation SET cash=?,shares=?,status=?,filled_shares=?,filled_amount=? WHERE order_id=?",
            (
                str(reserved),
                reserved_shares,
                row[3] if remaining else "consumed",
                row[1] + fill.shares,
                str(total),
                fill.order_id,
            ),
        )

    def _sell_lots(self, tx: Connection, plan: Plan, fill: Fill) -> Decimal:
        return self._consume_lots(tx, plan.position, fill.shares, fill.trading_date)

    def _consume_lots(self, tx: Connection, position: PositionKey, shares: int, sold_on: date) -> Decimal:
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
            tx.execute(
                "UPDATE wb_lot SET shares=?,amount=?,fee=? WHERE id=?",
                (left, str(lot.remaining_amount - amount), str(lot.remaining_fee - fee), lot.lot_id),
            )
            needed -= take
            removed += amount + fee
        return removed

    def context(
        self, tx: Connection, position: PositionKey, as_of: date, last: Decimal | None, *, need_held_days: bool = True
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

    @staticmethod
    def _same_plan(stored: str, plan: Plan) -> bool:
        fixed = TypeAdapter(Plan).validate_json(stored)
        return fixed == replace(plan, status=fixed.status, reason=fixed.reason)

    def cumulative_fee(self, rule: FeeRule, side: Side, amount: Decimal) -> Decimal:
        """
        零成交不收费；按原单累计成交金额计算，佣金取最低值，各费用项分别四舍五入到分。
        """
        check_rule(rule)
        if not amount.is_finite() or amount < 0 or side not in ("buy", "sell"):
            raise Rejected(Problem("invalid", "成交金额或方向无效"))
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

    def release_remainder(self, tx: Connection, order_id: str) -> None:
        """
        调用方已证实终结才释放未成交余量；不撤回任何已发生的收支或批次。
        """
        row = tx.execute("SELECT status FROM wb_reservation WHERE order_id=?", (order_id,)).fetchone()
        if not row:
            raise Rejected(Problem("not_found", "找不到原单预占"))
        if row[0] == "active":
            tx.execute("UPDATE wb_reservation SET cash='0',shares=0,status='released' WHERE order_id=?", (order_id,))
