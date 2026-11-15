"""
买入持续本金、费用预占及实际成交 lot 核算，全部返回不可变账本。
"""

from dataclasses import replace
from decimal import Decimal

from contracts.configuration import ConfigurationSnapshot
from contracts.errors import ContractViolation
from contracts.execution_rules import BuyingCapacity, BuyPlan
from contracts.portfolio import Holding, HoldingLot, Ledger, Reservation
from contracts.terminal import AccountSnapshot, FillEvidence


class PortfolioService:
    """
    不提交、不发送；本金与含费用成本分开，现金扣除全股池预占。
    """

    def buying_capacity(
        self, ledger: Ledger, snapshot: ConfigurationSnapshot, account: AccountSnapshot
    ) -> BuyingCapacity:
        """
        计算持续预算剩余与全股票防重，不以卖出收入或含费成本代替本金。
        """
        if account.available_cash is None:
            raise ContractViolation("账户现金未确认。")
        own = tuple(value for value in (*ledger.holdings, *ledger.reservations) if value.pool_id == snapshot.pool_id)
        occupied = tuple(
            dict.fromkeys(
                [
                    value.security
                    for value in ledger.holdings
                    if value.pool_id == snapshot.pool_id and value.quantity > 0
                ]
                + [
                    value.security
                    for value in ledger.reservations
                    if value.pool_id == snapshot.pool_id and value.remaining_quantity > 0
                ]
            )
        )
        return BuyingCapacity(
            account.available_cash - sum((value.amount for value in ledger.reservations), Decimal(0)),
            snapshot.budget - sum((value.principal for value in own), Decimal(0)),
            occupied,
            tuple(
                dict.fromkeys(
                    [value.security for value in ledger.holdings if value.quantity > 0]
                    + [value.security for value in ledger.reservations if value.remaining_quantity > 0]
                    + [value.security for value in account.positions if value.quantity > 0]
                )
            ),
        )

    def reserve(self, ledger: Ledger, snapshot: ConfigurationSnapshot, plan: BuyPlan, order_id: str) -> Ledger:
        """
        整单预占本金加费；失败不改变账本，不能临时缩量。
        """
        own = tuple(value for value in (*ledger.holdings, *ledger.reservations) if value.pool_id == snapshot.pool_id)
        remaining = snapshot.budget - sum((value.principal for value in own), Decimal(0))
        buying = snapshot.configuration.buying if snapshot.configuration else None
        occupied = {value.security for value in own}
        if (
            plan.principal != plan.quantity * plan.limit_price
            or plan.principal <= 0
            or plan.fee < 0
            or remaining < plan.principal
            or ledger.cash - sum((value.amount for value in ledger.reservations), Decimal(0))
            < plan.principal + plan.fee
            or any(value.security == plan.security for value in ledger.reservations)
            or any(value.security == plan.security and value.quantity > 0 for value in ledger.holdings)
            or buying is not None
            and buying.allocation == "slots"
            and buying.slots is not None
            and len(occupied) >= buying.slots
        ):
            raise ContractViolation("固定计划的本金、现金或全账户防重不满足预占条件。")
        reservation = Reservation(
            order_id,
            plan.plan_id,
            snapshot.pool_id,
            plan.security,
            plan.principal + plan.fee,
            plan.quantity,
            plan.principal,
            plan.fee,
        )
        return replace(ledger, reservations=(*ledger.reservations, reservation))

    def account_fill(self, ledger: Ledger, plan: BuyPlan, order_id: str, fill: FillEvidence) -> Ledger:
        """
        核心完成关联与去重后核算实际金额和费用，保留逐笔实际成交日。
        """
        if fill.fee is None:
            raise ContractViolation("实际成交费用缺失。")
        reservation = next(value for value in ledger.reservations if value.order_id == order_id)
        if fill.quantity > reservation.remaining_quantity:
            raise ContractViolation("成交数量超过剩余预占。")
        quantity = reservation.remaining_quantity - fill.quantity
        principal = quantity * plan.limit_price
        fee = reservation.fee if quantity else Decimal(0)
        remaining = replace(
            reservation, remaining_quantity=quantity, principal=principal, fee=fee, amount=principal + fee
        )
        previous = next(
            (
                value
                for value in ledger.holdings
                if value.pool_id == plan.context.pool_id and value.security == plan.security
            ),
            None,
        )
        holding = Holding(plan.context.pool_id, plan.security, fill.quantity, fill.amount + fill.fee, fill.amount)
        if previous:
            holding = replace(
                holding,
                quantity=previous.quantity + fill.quantity,
                cost=previous.cost + holding.cost,
                principal=previous.principal + fill.amount,
            )
        lot = HoldingLot(
            f"{order_id}:{fill.fill_date}:{fill.fill_id}",
            order_id,
            plan.context.pool_id,
            plan.security,
            fill.fill_id,
            fill.fill_date,
            fill.quantity,
            fill.amount,
            fill.amount + fill.fee,
        )
        return replace(
            ledger,
            cash=ledger.cash - fill.amount - fill.fee,
            holdings=tuple(value for value in ledger.holdings if value != previous) + (holding,),
            reservations=tuple(
                remaining if value == reservation else value
                for value in ledger.reservations
                if value != reservation or quantity
            ),
            lots=(*ledger.lots, lot),
        )
