"""
买入持续本金、费用预占及实际成交 lot 核算，全部返回不可变账本。
"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import ROUND_HALF_EVEN, Decimal

from contracts.common import Security
from contracts.configuration import ConfigurationSnapshot
from contracts.errors import ContractViolation
from contracts.execution_rules import BuyingCapacity, BuyPlan, HoldingAge, LotAllocation, SellingCapacity, SellPlan
from contracts.management import BudgetView, PositionView
from contracts.market import CalendarResult, ResultStatus
from contracts.portfolio import Holding, HoldingLot, Ledger, Reservation, SellReservation
from contracts.terminal import AccountSnapshot, FillEvidence


class PortfolioService:
    """
    不提交、不发送；本金与含费用成本分开，现金扣除全股池预占。
    """

    def public_budgets(
        self, ledger: Ledger, snapshots: tuple[ConfigurationSnapshot, ...], account: AccountSnapshot | None
    ) -> tuple[BudgetView, ...]:
        """
        本金与费用分别展示；账户未知仍可查询池预算，不依赖真实服务。
        """
        cash = account.available_cash if account else None
        result = []
        for snapshot in snapshots:
            holdings = tuple(item for item in ledger.holdings if item.pool_id == snapshot.pool_id and item.quantity > 0)
            reserves = tuple(
                item for item in ledger.reservations if item.pool_id == snapshot.pool_id and item.remaining_quantity > 0
            )
            principal = sum((item.principal for item in holdings), Decimal(0))
            reserved = sum((item.principal for item in reserves), Decimal(0))
            result.append(
                BudgetView(
                    snapshot.pool_id,
                    snapshot.budget if snapshot.configuration and snapshot.configuration.buying else None,
                    principal,
                    reserved,
                    sum((item.fee for item in reserves), Decimal(0)),
                    snapshot.budget - principal - reserved,
                    len({item.security for item in (*holdings, *reserves)}),
                    cash,
                    cash - sum((item.amount for item in ledger.reservations), Decimal(0)) if cash is not None else None,
                )
            )
        return tuple(result)

    def public_positions(
        self, ledger: Ledger, account: AccountSnapshot | None, calendars: tuple[CalendarResult, ...], today: date
    ) -> tuple[PositionView, ...]:
        """
        均价使用未含费本金；只按完整原日历和账户可卖扣除全部池预占。
        """
        result = []
        for holding in ledger.holdings:
            if holding.quantity <= 0:
                continue
            lots = tuple(
                lot
                for lot in ledger.lots
                if lot.pool_id == holding.pool_id and lot.security == holding.security and lot.quantity > 0
            )
            ages = []
            for lot in lots:
                days = None
                for calendar in reversed(calendars):
                    if calendar.request.exchange != lot.security.exchange or calendar.status != ResultStatus.AVAILABLE:
                        continue
                    by_date = {day.trading_date: day.is_trading_day for day in calendar.days}
                    dates = tuple(lot.filled_on + timedelta(days=i) for i in range((today - lot.filled_on).days + 1))
                    if (
                        dates
                        and all(day in by_date and by_date[day] is not None for day in dates)
                        and by_date[dates[0]] is True
                        and by_date[dates[-1]] is True
                    ):
                        days = sum(by_date[day] is True for day in dates[1:])
                        break
                ages.append(HoldingAge(lot.lot_id, days))
            sellable = (
                self.selling_capacity(ledger, holding.pool_id, holding.security, tuple(ages), account).allocations
                if account
                else ()
            )
            reserved = sum(
                item.remaining_quantity
                for item in ledger.sell_reservations
                if item.pool_id == holding.pool_id and item.security == holding.security
            )
            result.append(
                PositionView(
                    holding.pool_id,
                    holding.security,
                    holding.quantity,
                    holding.principal,
                    holding.principal / holding.quantity,
                    sum(item.quantity for item in sellable),
                    reserved,
                    tuple((lot, age.days) for lot, age in zip(lots, ages, strict=True)),
                )
            )
        return tuple(result)

    def buying_capacity(
        self, ledger: Ledger, snapshot: ConfigurationSnapshot, account: AccountSnapshot
    ) -> BuyingCapacity:
        """
        计算持续预算与同池防重；外部未归属数量和跨池未决预占仍阻断。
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
                    [
                        value.security
                        for value in ledger.holdings
                        if value.pool_id == snapshot.pool_id and value.quantity > 0
                    ]
                    + [value.security for value in ledger.reservations if value.remaining_quantity > 0]
                    + [
                        value.security
                        for value in account.positions
                        if value.quantity
                        != sum(item.quantity for item in ledger.holdings if item.security == value.security)
                    ]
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
            or any(
                value.security == plan.security and value.quantity > 0 and value.pool_id == snapshot.pool_id
                for value in ledger.holdings
            )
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

    def selling_capacity(
        self, ledger: Ledger, pool_id: str, security: Security, ages: tuple[HoldingAge, ...], account: AccountSnapshot
    ) -> SellingCapacity:
        """
        T+1 按每笔实际成交日；账户可卖扣所有池预占，均价仍含全部本池剩余 lot。
        """
        lots = sorted(
            (lot for lot in ledger.lots if lot.pool_id == pool_id and lot.security == security and lot.quantity > 0),
            key=lambda lot: (lot.filled_on, lot.lot_id),
        )
        position = next((item for item in account.positions if item.security == security), None)
        reserved = sum(item.remaining_quantity for item in ledger.sell_reservations if item.security == security)
        available = max(0, (position.sellable_quantity if position else 0) - reserved)
        allocations = []
        days = {age.lot_id: age.days for age in ages}
        if any(item.pool_id == pool_id and item.security == security for item in ledger.sell_reservations):
            available = 0
        for lot in lots:
            age = days.get(lot.lot_id)
            if age is not None and age > 0:
                quantity = min(lot.quantity, available)
                if quantity:
                    allocations.append(LotAllocation(lot.lot_id, quantity))
                    available -= quantity
        return SellingCapacity(
            sum(lot.quantity for lot in lots), sum((lot.principal for lot in lots), Decimal(0)), tuple(allocations)
        )

    def reserve_sell(self, ledger: Ledger, plan: SellPlan, order_id: str) -> Ledger:
        """
        固定份额、计划及 lot 分配共同预占，不改变本金或现金。
        """
        if (
            plan.quantity <= 0
            or sum(item.quantity for item in plan.allocations) != plan.quantity
            or len({item.lot_id for item in plan.allocations}) != len(plan.allocations)
            or any(
                item.pool_id == plan.context.pool_id and item.security == plan.security
                for item in ledger.sell_reservations
            )
        ):
            raise ContractViolation("卖出固定份额与分配冲突。")
        for item in plan.allocations:
            lot = next((lot for lot in ledger.lots if lot.lot_id == item.lot_id), None)
            if (
                lot is None
                or lot.pool_id != plan.context.pool_id
                or lot.security != plan.security
                or not 0 < item.quantity <= lot.quantity
            ):
                raise ContractViolation("卖出分配不能借用其他股池或外部份额。")
        reservation = SellReservation(
            order_id, plan.plan_id, plan.context.pool_id, plan.security, plan.quantity, plan.allocations
        )
        return replace(ledger, sell_reservations=(*ledger.sell_reservations, reservation))

    def account_fill(self, ledger: Ledger, plan: BuyPlan | SellPlan, order_id: str, fill: FillEvidence) -> Ledger:
        """
        核心完成关联与去重后核算实际金额和费用，保留逐笔实际成交日。
        """
        if fill.fee is None:
            raise ContractViolation("实际成交费用缺失。")
        if isinstance(plan, SellPlan):
            return self._sell_fill(ledger, plan, order_id, fill)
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

    def _sell_fill(self, ledger: Ledger, plan: SellPlan, order_id: str, fill: FillEvidence) -> Ledger:
        assert fill.fee is not None
        reservation = next((item for item in ledger.sell_reservations if item.order_id == order_id), None)
        if reservation is None or fill.quantity > reservation.remaining_quantity:
            raise ContractViolation("卖出成交超过剩余份额预占。")
        lots = {lot.lot_id: lot for lot in ledger.lots}
        allocations = []
        remaining = fill.quantity
        principal, cost = Decimal(0), Decimal(0)
        for allocation in reservation.allocations:
            lot = lots.get(allocation.lot_id)
            if (
                lot is None
                or lot.pool_id != plan.context.pool_id
                or lot.security != plan.security
                or allocation.quantity > lot.quantity
            ):
                raise ContractViolation("卖出预占 lot 或剩余份额冲突。")
            quantity = min(remaining, allocation.quantity)
            if quantity:
                # 部分释放按原本金及含费成本分别四舍六入五成双到分；卖完释放全部残值。
                released_principal = (
                    lot.principal
                    if quantity == lot.quantity
                    else (lot.principal * quantity / lot.quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                )
                released_cost = (
                    lot.cost
                    if quantity == lot.quantity
                    else (lot.cost * quantity / lot.quantity).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
                )
                principal += released_principal
                cost += released_cost
                lots[lot.lot_id] = replace(
                    lot,
                    quantity=lot.quantity - quantity,
                    principal=lot.principal - released_principal,
                    cost=lot.cost - released_cost,
                )
                remaining -= quantity
            if allocation.quantity > quantity:
                allocations.append(replace(allocation, quantity=allocation.quantity - quantity))
        if remaining:
            raise ContractViolation("卖出成交超出固定 lot 分配。")
        holding = next(
            (
                item
                for item in ledger.holdings
                if item.pool_id == plan.context.pool_id and item.security == plan.security
            ),
            None,
        )
        if holding is None or fill.quantity > holding.quantity:
            raise ContractViolation("卖出成交超出本池汇总份额。")
        holding_remaining = replace(
            holding,
            quantity=holding.quantity - fill.quantity,
            principal=holding.principal - principal,
            cost=holding.cost - cost,
        )
        reserve_remaining = replace(
            reservation,
            remaining_quantity=reservation.remaining_quantity - fill.quantity,
            allocations=tuple(allocations),
        )
        return replace(
            ledger,
            cash=ledger.cash + fill.amount - fill.fee,
            holdings=tuple(
                holding_remaining if item == holding else item
                for item in ledger.holdings
                if item != holding or holding_remaining.quantity
            ),
            lots=tuple(lots[lot.lot_id] for lot in ledger.lots if lots[lot.lot_id].quantity),
            sell_reservations=tuple(
                reserve_remaining if item == reservation else item
                for item in ledger.sell_reservations
                if item != reservation or reserve_remaining.remaining_quantity
            ),
        )
