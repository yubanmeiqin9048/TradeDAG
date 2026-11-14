import json
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from threading import RLock
from typing import Any, Literal, cast
from uuid import uuid4

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from trading.buying import BuyingService, money
from trading.factors import ScreeningService
from trading.market_data import Clock, SourceError, utc_now
from trading.models import (
    AccountHolding,
    BuyPlan,
    BuyReservation,
    PoolBatch,
    PoolPositionLedger,
    PoolRecord,
    PositionLot,
    SellReservation,
    SourceState,
    TaskRecord,
    TradeFill,
    TradeOrder,
    TradingPause,
)
from trading.terminal import PendingOrder, Terminal

ENDED_ORDERS = ("filled", "cancelled", "rejected", "blocked")


class OrderService:
    def __init__(
        self,
        engine: Engine,
        buying: BuyingService,
        terminal: Terminal,
        *,
        clock: Clock = utc_now,
        screening: ScreeningService | None = None,
    ) -> None:
        self.engine, self.buying, self.terminal, self.clock = (
            engine,
            buying,
            terminal,
            clock,
        )
        self.screening = screening
        self._lock = RLock()
        with Session(engine) as session:
            for row in session.scalars(
                select(TradeOrder).where(TradeOrder.status == "submitting")
            ):
                row.status = "unknown"
                row.message = "核心在可能发送后中断，保留预占并核对，不自动重发。"
                self.reservation(session, row).status = "unknown"
                self._pause(session, f"stock:{row.stock_code}", row.message)
            session.commit()

    @staticmethod
    def reservation(
        session: Session, order: TradeOrder
    ) -> BuyReservation | SellReservation:
        model = BuyReservation if order.side == "buy" else SellReservation
        return session.get_one(model, order.reservation_id)

    def refresh(self) -> None:
        """
        串行查询并保存可靠账户、委托及成交证据；失败不保存部分结果。
        """
        with self._lock, Session(self.engine) as session:
            try:
                self._query(session)
            except Exception:
                session.rollback()
                self._pause(
                    session,
                    "account",
                    "账户整体查询失败或证据不完整，保留原持仓及预占并等待核对。",
                )
                session.commit()
                raise SourceError(
                    "account_query_failed",
                    "账户整体查询失败或证据不完整，不能提交新委托。",
                ) from None

    @staticmethod
    def pending(order: TradeOrder) -> PendingOrder:
        return PendingOrder(
            order.order_id,
            order.stock_code,
            date.fromisoformat(order.trading_date),
            order.quantity,
            Decimal(order.price_yuan),
            order.contract_no,
            cast(Literal["buy", "sell"], order.side),
        )

    def view(self) -> dict[str, Any]:
        with Session(self.engine) as session:
            orders = list(
                session.scalars(
                    select(TradeOrder).order_by(TradeOrder.updated_at.desc())
                )
            )
            return {
                "orders": [
                    {
                        column.name: getattr(row, column.name)
                        for column in TradeOrder.__table__.columns
                        if column.name != "configuration_snapshot"
                    }
                    | {
                        "reservation": self._reservation_view(
                            self.reservation(session, row)
                        )
                    }
                    for row in orders
                ],
                "fills": [
                    {
                        column.name: getattr(row, column.name)
                        for column in TradeFill.__table__.columns
                    }
                    for row in session.scalars(select(TradeFill))
                ],
                "pauses": [
                    {"scope": row.scope, "message": row.message}
                    for row in session.scalars(select(TradingPause))
                ],
                "terminal": {
                    "accepted": self.terminal.capabilities().accepted,
                    "message": self.terminal.capabilities().message,
                },
            }

    @staticmethod
    def _reservation_view(row: BuyReservation | SellReservation) -> dict[str, Any]:
        return {
            "quantity": row.quantity,
            "principal_yuan": row.principal_yuan
            if isinstance(row, BuyReservation)
            else "0.00",
            "fee_yuan": row.fee_yuan if isinstance(row, BuyReservation) else "0.00",
            "status": row.status,
        }

    def submit_plan(self, task: TaskRecord) -> None:
        with self._lock, Session(self.engine) as session:
            plan = session.scalar(
                select(BuyPlan).where(BuyPlan.operation_id == task.operation_id)
            )
            if plan is None:
                return
            for item in json.loads(plan.items):
                if not item.get("reservation_id"):
                    continue
                order = TradeOrder(
                    order_id=str(uuid4()),
                    reservation_id=item["reservation_id"],
                    operation_id=task.operation_id,
                    pool_id=plan.pool_id,
                    stock_code=item["stock_code"],
                    batch_id=plan.batch_id,
                    trading_date=plan.trading_date,
                    configuration_version=plan.configuration_version,
                    configuration_snapshot=plan.configuration_snapshot,
                    side="buy",
                    quantity=item["quantity"],
                    price_yuan=item["price_yuan"],
                    status="pending_submit",
                    contract_no=None,
                    possible_send_at=None,
                    cancel_status="none",
                    filled_quantity=0,
                    filled_amount_yuan="0.00",
                    filled_fee_yuan="0.00",
                    message="等待提交前重新校验。",
                    updated_at=self.clock().isoformat(),
                )
                session.add(order)
                session.commit()
                self.submit_order(order.order_id, self._preflight)
            task.message = (
                "买入计划与委托进度已保存；受理和成交须分别以可靠查询证据确认。"
            )

    def submit_order(
        self, order_id: str, preflight: Callable[[Session, TradeOrder], None]
    ) -> None:
        """
        共用买卖发送边界；发送前持久化，可能发送后保留未知状态及预占。
        """
        with self._lock, Session(self.engine) as session:
            order = session.get_one(TradeOrder, order_id)
            if order.status != "pending_submit":
                return
            if not self.terminal.capabilities().accepted:
                order.message = self.terminal.capabilities().message
                session.commit()
                return
            reservation = self.reservation(session, order)
            try:
                preflight(session, order)
            except SourceError as exc:
                order.status = reservation.status = "blocked"
                order.message = str(exc)
                reservation.quantity = 0
                if isinstance(reservation, BuyReservation):
                    reservation.principal_yuan = reservation.fee_yuan = "0.00"
                if exc.code.startswith("account_"):
                    self._pause(session, "account", str(exc))
                session.commit()
                return
            order.status = reservation.status = "submitting"
            order.possible_send_at = self.clock().isoformat()
            session.commit()
            try:
                self.terminal.submit(self.pending(order))
            except Exception:
                session.rollback()
                order = session.get_one(TradeOrder, order_id)
                self.reservation(session, order).status = order.status = "unknown"
                order.message = "委托可能已发送；保留预占并等待查询，不会重发。"
                self._pause(session, f"stock:{order.stock_code}", order.message)
                session.commit()
                return
            try:
                self._query(session)
            except Exception:
                session.rollback()
                order = session.get_one(TradeOrder, order_id)
                self.reservation(session, order).status = order.status = "unknown"
                order.message = "发送后整体查询失败；保留预占并暂停全账户新委托。"
                self._pause(session, "account", order.message)
                self._pause(session, f"stock:{order.stock_code}", order.message)
                session.commit()

    def _sell_fill(self, session: Session, order: TradeOrder, quantity: int) -> None:
        reservation = session.get_one(SellReservation, order.reservation_id)
        allocations = json.loads(reservation.allocations)
        remaining = quantity
        released = Decimal(0)
        for allocation in allocations:
            take = min(remaining, allocation["quantity"])
            if not take:
                continue
            lot = session.get_one(PositionLot, allocation["lot_id"])
            if take > lot.quantity:
                raise SourceError(
                    "sell_fill_invalid", "卖出成交超过对应股池份额，需核对。"
                )
            principal = Decimal(lot.principal_yuan)
            cost = (
                principal
                if take == lot.quantity
                else (principal * take / lot.quantity).quantize(Decimal("0.01"))
            )
            lot.quantity -= take
            lot.principal_yuan = money(principal - cost)
            allocation["quantity"] -= take
            remaining -= take
            released += cost
        if remaining:
            raise SourceError("sell_fill_invalid", "卖出成交超过已预占的成交批次份额。")
        reservation.allocations = json.dumps(allocations, ensure_ascii=False)
        position = session.get_one(
            PoolPositionLedger, (order.pool_id, order.stock_code)
        )
        position.quantity -= quantity
        position.principal_yuan = money(Decimal(position.principal_yuan) - released)

    def _preflight(self, session: Session, order: TradeOrder) -> None:
        from trading.buying import ACTIVE_RESERVATIONS
        from trading.pools import PoolConfiguration

        config = PoolConfiguration.model_validate_json(order.configuration_snapshot)
        budget = config.buying
        if budget is None:
            raise SourceError("budget_missing", "缺少买入预算。")
        current = self.buying.calendar.current_trading_date()
        if (
            current.state != "valid"
            or current.day is None
            or current.day.isoformat() != order.trading_date
        ):
            raise SourceError("date_mismatch", "发送前日期已失效，不能提交旧日动作。")
        pauses = list(
            session.scalars(
                select(TradingPause).where(
                    TradingPause.scope.in_(("account", f"stock:{order.stock_code}"))
                )
            )
        )
        if pauses:
            raise SourceError("trading_paused", pauses[0].message)
        batch = session.get(PoolBatch, (order.pool_id, order.trading_date))
        state = session.get(SourceState, f"pool:{order.pool_id}")
        if (
            batch is None
            or batch.batch_id != order.batch_id
            or batch.source != config.source
            or (state and state.error_code)
        ):
            raise SourceError("batch_invalid", "发送前候选批次或来源状态无效。")
        candidate = next(
            (
                row
                for row in json.loads(batch.candidates)
                if row["stock_code"] == order.stock_code
            ),
            None,
        )
        if (
            candidate is None
            or candidate["identity_validity"] != "valid"
            or self.screening is None
        ):
            raise SourceError("candidate_invalid", "发送前候选身份或筛选能力不可用。")
        results = self.screening.screen([candidate], config.factors, current.day)
        if results[0]["status"] != "passed":
            raise SourceError("factor_blocked", "发送前重新计算因子未通过。")
        price = self.buying.buy_price(
            self.buying.quotes.fetch(order.stock_code),
            order.stock_code,
            budget.buy_slippage_pct,
        )
        if price != Decimal(order.price_yuan):
            raise SourceError(
                "price_changed",
                "发送前行情价格已变化，本动作结束，请重新检查；不自动改价。",
            )
        active = list(
            session.scalars(
                select(BuyReservation).where(
                    BuyReservation.status.in_(ACTIVE_RESERVATIONS)
                )
            )
        )
        positions = list(
            session.scalars(
                select(PoolPositionLedger).where(
                    PoolPositionLedger.pool_id == order.pool_id,
                    PoolPositionLedger.quantity > 0,
                )
            )
        )
        if any(row.stock_code == order.stock_code for row in positions) or any(
            row.pool_id == order.pool_id
            and row.stock_code == order.stock_code
            and row.reservation_id != order.reservation_id
            for row in active
        ):
            raise SourceError("duplicate_stock", "本股池已有该股持仓或其他未结束委托。")
        own = [row for row in active if row.pool_id == order.pool_id]
        if (
            sum((Decimal(row.principal_yuan) for row in [*positions, *own]), Decimal(0))
            > budget.budget_yuan
        ):
            raise SourceError("budget_exceeded", "发送前股池本金预算不足。")
        if budget.allocation == "slots" and len(
            {row.stock_code for row in [*positions, *own]}
        ) > (budget.slots or 0):
            raise SourceError("slots_exceeded", "发送前股池槽位不足。")
        snapshot = self.buying._account()
        if order.stock_code in snapshot.blocked_stocks:
            raise SourceError("account_mismatch", "账户该股票归属差异尚未核对。")
        cash = snapshot.available_cash_yuan
        assert cash is not None
        if (
            sum(
                (Decimal(row.principal_yuan) + Decimal(row.fee_yuan) for row in active),
                Decimal(0),
            )
            > cash
        ):
            raise SourceError(
                "cash_insufficient",
                "发送前账户可用现金不足；保守额外扣本地预占，券商已冻结部分可能重复计入，不缩量。",
            )
        if self.buying.calendar.today() != current.day:
            raise SourceError("date_mismatch", "发送前检查已跨日。")
        if self.buying.buy_price(
            self.buying.quotes.fetch(order.stock_code),
            order.stock_code,
            budget.buy_slippage_pct,
        ) != Decimal(order.price_yuan):
            raise SourceError(
                "price_changed", "发送前最后行情价格变化，不能沿用旧价格。"
            )
        if not self.terminal.capabilities().accepted:
            raise SourceError("terminal_pending", self.terminal.capabilities().message)

    def _query(self, session: Session) -> None:
        orders = list(
            session.scalars(
                select(TradeOrder).where(TradeOrder.status.not_in(ENDED_ORDERS))
            )
        )
        snapshot = self.terminal.query(tuple(self.pending(row) for row in orders))
        if (
            not snapshot.complete
            or snapshot.fetched_at.tzinfo is None
            or not timedelta(0)
            <= self.clock() - snapshot.fetched_at
            <= timedelta(seconds=5)
            or not snapshot.account.complete
            or snapshot.account.available_cash_yuan is None
            or not snapshot.account.available_cash_yuan.is_finite()
            or snapshot.account.available_cash_yuan < 0
            or snapshot.account.fetched_at.tzinfo is None
            or not timedelta(0)
            <= self.clock() - snapshot.account.fetched_at
            <= timedelta(seconds=5)
        ):
            raise SourceError(
                "terminal_query_incomplete",
                "终端资金、持仓、委托及成交快照无效或不完整。",
            )
        if not snapshot.complete:
            raise SourceError(
                "terminal_query_incomplete", "终端查询不完整，保留全部旧证据与预占。"
            )
        for evidence in snapshot.orders:
            order = next(
                (row for row in orders if row.order_id == evidence.order_id), None
            )
            if order is None:
                continue
            if (
                order.stock_code,
                order.trading_date,
                order.quantity,
                Decimal(order.price_yuan),
            ) != (
                evidence.stock_code,
                evidence.trading_date.isoformat(),
                evidence.quantity,
                evidence.price_yuan,
            ):
                raise SourceError(
                    "terminal_identity_invalid", "查询证据与具体待确认委托不符。"
                )
            if (
                not evidence.contract_no
                or any(char.isspace() for char in evidence.contract_no)
                or (
                    order.contract_no is not None
                    and order.contract_no != evidence.contract_no
                )
                or any(
                    row.order_id != order.order_id
                    and row.trading_date == order.trading_date
                    and row.contract_no == evidence.contract_no
                    for row in session.scalars(select(TradeOrder))
                )
            ):
                raise SourceError(
                    "contract_invalid", "合同号缺失、变动或无法唯一关联具体委托。"
                )
            order.contract_no = evidence.contract_no
            order.message = "可靠委托查询已关联；受理不表示成交。"
        for fill in snapshot.fills:
            matching = [
                row
                for row in orders
                if row.contract_no == fill.contract_no
                and row.stock_code == fill.stock_code
                and row.trading_date == fill.original_order_date.isoformat()
                and row.trading_date
                <= fill.trading_date.isoformat()
                <= self.buying.calendar.today().isoformat()
            ]
            if len(matching) != 1:
                continue
            order = matching[0]
            key = (fill.trading_date.isoformat(), fill.contract_no, fill.trade_id)
            old = session.get(TradeFill, key)
            if old is not None:
                if (
                    old.order_id,
                    old.quantity,
                    Decimal(old.amount_yuan),
                    Decimal(old.fee_yuan),
                ) != (order.order_id, fill.quantity, fill.amount_yuan, fill.fee_yuan):
                    raise SourceError(
                        "fill_conflict", "相同成交标识的证据冲突，需人工核对。"
                    )
                continue
            if (
                not fill.trade_id
                or fill.quantity <= 0
                or not fill.amount_yuan.is_finite()
                or fill.amount_yuan <= 0
                or not fill.fee_yuan.is_finite()
                or fill.fee_yuan < 0
                or order.filled_quantity + fill.quantity > order.quantity
                or (
                    order.side == "buy"
                    and fill.amount_yuan > Decimal(order.price_yuan) * fill.quantity
                )
                or (
                    order.side == "sell"
                    and fill.amount_yuan < Decimal(order.price_yuan) * fill.quantity
                )
            ):
                raise SourceError("fill_invalid", "成交证据的数量、金额或费用无效。")
            session.add(
                TradeFill(
                    trading_date=key[0],
                    contract_no=key[1],
                    trade_id=key[2],
                    order_id=order.order_id,
                    pool_id=order.pool_id,
                    stock_code=order.stock_code,
                    side=order.side,
                    quantity=fill.quantity,
                    amount_yuan=money(fill.amount_yuan),
                    fee_yuan=money(fill.fee_yuan),
                )
            )
            if order.side == "buy":
                session.add(
                    PositionLot(
                        lot_id="|".join(key),
                        pool_id=order.pool_id,
                        stock_code=order.stock_code,
                        filled_on=key[0],
                        quantity=fill.quantity,
                        principal_yuan=money(fill.amount_yuan),
                        duration_due=False,
                        timed_due=False,
                    )
                )
                position = session.get(
                    PoolPositionLedger, (order.pool_id, order.stock_code)
                )
                if position is None:
                    position = PoolPositionLedger(
                        pool_id=order.pool_id,
                        stock_code=order.stock_code,
                        quantity=0,
                        principal_yuan="0.00",
                    )
                    session.add(position)
                position.quantity += fill.quantity
                position.principal_yuan = money(
                    Decimal(position.principal_yuan) + fill.amount_yuan
                )
            else:
                self._sell_fill(session, order, fill.quantity)
            holding = session.get(AccountHolding, order.stock_code)
            if holding is not None:
                holding.expected_quantity += (
                    fill.quantity if order.side == "buy" else -fill.quantity
                )
            order.filled_quantity += fill.quantity
            order.filled_amount_yuan = money(
                Decimal(order.filled_amount_yuan) + fill.amount_yuan
            )
            order.filled_fee_yuan = money(
                Decimal(order.filled_fee_yuan) + fill.fee_yuan
            )
        for order in orders:
            evidence = next(
                (row for row in snapshot.orders if row.order_id == order.order_id), None
            )
            if evidence is None:
                if order.status == "submitting":
                    order.status = "unknown"
                    self.reservation(session, order).status = "unknown"
                    order.message = (
                        "查询未发现可关联受理证据，委托可能已发送；保留预占并核对。"
                    )
                    self._pause(session, f"stock:{order.stock_code}", order.message)
                continue
            if (
                evidence.filled_quantity != order.filled_quantity
                or evidence.filled_amount_yuan != Decimal(order.filled_amount_yuan)
            ):
                raise SourceError(
                    "fill_missing",
                    "委托累计成交与完整成交明细不一致，不能释放余量预占。",
                )
            if evidence.status == "filled" and order.filled_quantity != order.quantity:
                raise SourceError(
                    "fill_missing", "委托显示全成但成交明细不完整，不能释放预占。"
                )
            if evidence.status == "rejected" and order.filled_quantity:
                raise SourceError("fill_conflict", "拒绝状态与已有成交冲突。")
            order.status = (
                "filled"
                if order.filled_quantity == order.quantity
                else "cancelled"
                if evidence.status == "cancelled"
                else "partially_filled"
                if order.filled_quantity
                else evidence.status
            )
            reservation = self.reservation(session, order)
            reservation.status = order.status
            reservation.quantity = order.quantity - order.filled_quantity
            if isinstance(reservation, BuyReservation):
                reservation.principal_yuan = money(
                    Decimal(order.price_yuan) * reservation.quantity
                )
            if order.status in ENDED_ORDERS:
                reservation.quantity = 0
                if isinstance(reservation, BuyReservation):
                    reservation.principal_yuan = reservation.fee_yuan = "0.00"
                elif order.status in ("cancelled", "rejected"):
                    self._pause(
                        session,
                        f"sell:{order.pool_id}:{order.stock_code}",
                        "卖出已拒绝或已撤余量，请明确恢复该股池该股票卖出检查。",
                    )
                if order.status == "cancelled":
                    order.cancel_status = "confirmed"
            order.updated_at = self.clock().isoformat()
        if snapshot.positions:
            account_qty = {row.stock_code: row.quantity for row in snapshot.positions}
            if len(account_qty) != len(snapshot.positions) or any(
                row.quantity < 0 or not 0 <= row.sellable_quantity <= row.quantity
                for row in snapshot.positions
            ):
                raise SourceError(
                    "account_position_invalid", "账户持仓快照数量或完整性无效。"
                )
        else:
            account_qty = {}
        session.flush()
        ledger_totals: dict[str, int] = {}
        for position in session.scalars(select(PoolPositionLedger)):
            ledger_totals[position.stock_code] = (
                ledger_totals.get(position.stock_code, 0) + position.quantity
            )
        old_codes = {row.stock_code for row in session.scalars(select(AccountHolding))}
        for stock in sorted(old_codes | set(account_qty) | set(ledger_totals)):
            quantity = account_qty.get(stock, 0)
            evidence = next(
                (row for row in snapshot.positions if row.stock_code == stock), None
            )
            holding = session.get(AccountHolding, stock)
            if holding is None:
                holding = AccountHolding(
                    stock_code=stock,
                    quantity=quantity,
                    sellable_quantity=0,
                    expected_quantity=quantity,
                    external_quantity=max(0, quantity - ledger_totals.get(stock, 0)),
                    fetched_at=snapshot.fetched_at.isoformat(),
                )
                session.add(holding)
            if quantity != holding.expected_quantity or quantity < ledger_totals.get(
                stock, 0
            ):
                self._pause(
                    session,
                    f"stock:{stock}",
                    "账户持仓与系统成交及原有份额不符，请核对外部手工交易。",
                )
            holding.quantity = quantity
            holding.sellable_quantity = evidence.sellable_quantity if evidence else 0
            holding.fetched_at = snapshot.fetched_at.isoformat()
        session.commit()

    def _pause(self, session: Session, scope: str, message: str) -> None:
        session.merge(
            TradingPause(
                scope=scope, message=message, updated_at=self.clock().isoformat()
            )
        )

    def execute(self, task: TaskRecord) -> None:
        with self._lock, Session(self.engine) as session:
            try:
                if task.action == "order_retry":
                    original = session.get(TradeOrder, task.target_id)
                    if (
                        task.trigger != "manual"
                        or original is None
                        or original.side != "buy"
                        or original.status not in ("rejected", "cancelled")
                        or original.filled_quantity
                    ):
                        raise SourceError(
                            "retry_unavailable",
                            "仅明确拒绝或全部撤销且未成交的买入允许人工重试；未知、部分成交及未结束委托不能重试。",
                        )
                    pool = session.get(PoolRecord, original.pool_id)
                    if pool is None:
                        raise SourceError("pool_missing", "原委托股池配置不存在。")
                    task.configuration_snapshot = pool.configuration
                    task.configuration_version = pool.version
                    original_target = task.target_id
                    try:
                        task.target_id = original.pool_id
                        self.buying.execute(task, retry_stock=original.stock_code)
                        if task.status == "completed":
                            self.submit_plan(task)
                    finally:
                        task.target_id = original_target
                    return
                if task.action == "order_cancel":
                    order = session.get(TradeOrder, task.target_id)
                    if (
                        order is None
                        or not order.contract_no
                        or order.status in ENDED_ORDERS
                    ):
                        raise SourceError(
                            "cancel_unavailable", "仅可按合同号撤销本系统未结束委托。"
                        )
                    if not self.terminal.capabilities().accepted:
                        raise SourceError(
                            "terminal_pending", self.terminal.capabilities().message
                        )
                    if order.cancel_status != "pending":
                        order.cancel_status = "pending"
                        session.commit()
                        self.terminal.cancel(self.pending(order))
                    task.status, task.message = (
                        "completed",
                        "撤单已尝试发送；确认前保留余量预占，原单仍可能成交。",
                    )
                    return
                self._query(session)
                task.status, task.message = (
                    "completed",
                    "查询完成；缺少旧单证据时继续保留未知状态与预占。",
                )
            except SourceError as exc:
                session.rollback()
                task.status, task.error_code, task.message = (
                    "blocked",
                    exc.code,
                    str(exc),
                )
                if task.action == "order_query":
                    self._pause(
                        session,
                        "account",
                        "账户整体查询失败或证据不完整，暂停全账户新委托；继续跟踪旧单。",
                    )
                    session.commit()
            except Exception:
                session.rollback()
                self._pause(
                    session,
                    "account",
                    "账户整体查询失败或证据不完整，暂停全账户新委托；继续跟踪旧单。",
                )
                session.commit()
                task.status, task.error_code, task.message = (
                    "blocked",
                    "terminal_query_failed",
                    "终端查询失败，保留原持仓、成交与预占，不记为零。",
                )
