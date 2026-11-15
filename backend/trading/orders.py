import json
import sqlite3
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event, RLock
from typing import Any, Literal, cast
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from trading.automation import AutomationService
from trading.buying import BuyingService, money
from trading.factors import ScreeningService
from trading.market_data import Clock, SourceError, utc_now
from trading.models import (
    AccountEvidenceBoundary,
    AccountHolding,
    Base,
    BuyPlan,
    BuyReservation,
    ExternalAccountFill,
    PoolBatch,
    PoolPositionLedger,
    PoolRecord,
    PositionLot,
    ReconciliationRecord,
    RecoveryRecord,
    SellReservation,
    SourceState,
    TaskRecord,
    TradeFill,
    TradeOrder,
    TradingPause,
)
from trading.phases import trading_phase
from trading.terminal import (
    PendingOrder,
    Terminal,
    TerminalFill,
    TerminalOrder,
    TerminalReceipt,
    TerminalSnapshot,
)

ENDED_ORDERS = ("filled", "cancelled", "rejected", "blocked")
EXTERNAL_DIFFERENCE_MESSAGE = "账户持仓与系统成交及原有份额不符，请核对外部手工交易。"


class FillEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trade_id: str = Field(min_length=1, max_length=128)
    trading_date: date
    quantity: int = Field(gt=0)
    amount_yuan: Decimal = Field(gt=0, allow_inf_nan=False, decimal_places=2)
    fee_yuan: Decimal = Field(ge=0, allow_inf_nan=False, decimal_places=2)


class ManualReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    order_id: str
    contract_no: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_-]+$")
    trading_date: date
    final_status: Literal["filled", "cancelled", "rejected"]
    filled_quantity: int = Field(ge=0)
    filled_amount_yuan: Decimal = Field(ge=0, allow_inf_nan=False, decimal_places=2)
    filled_fee_yuan: Decimal = Field(ge=0, allow_inf_nan=False, decimal_places=2)
    pool_id: str
    pool_quantity: int = Field(ge=0)
    fills: list[FillEvidence] = Field(default_factory=list)
    source: str = Field(min_length=1, max_length=500)


class ResumeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    scope: str = Field(
        pattern=r"^(account|stock:[0-9]{6}|sell:[a-zA-Z0-9_-]+:[0-9]{6})$"
    )


class ExternalFillAttribution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trading_date: date
    contract_no: str
    trade_id: str
    stock_code: str = Field(pattern=r"^[0-9]{6}$")
    original_order_date: date
    side: Literal["buy", "sell"]
    quantity: int = Field(gt=0)
    amount_yuan: Decimal = Field(gt=0, decimal_places=2, allow_inf_nan=False)
    fee_yuan: Decimal = Field(ge=0, decimal_places=2, allow_inf_nan=False)
    ownership: Literal["account_external"]


class RecoveryCatchupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    recovery_id: str
    confirmed_differences: list[list[str]]
    external_fills: list[ExternalFillAttribution] = Field(default_factory=list)
    source: str = Field(min_length=1, max_length=500)


class ExternalReconciliationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    stock_code: str = Field(pattern=r"^[0-9]{6}$")
    history_start: date
    history_end: date
    external_fills: list[ExternalFillAttribution] = Field(min_length=1)
    source: str = Field(min_length=1, max_length=500)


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
        self.automation: AutomationService | None = None
        self.screening = screening
        self._lock = RLock()
        self._stopping = Event()
        self.recover_startup()

    def recover_startup(self) -> None:
        """
        只结束确实未发送的旧动作；可能发送者保留预占，受理者继续跟踪。
        """
        from trading.buying import ACTIVE_RESERVATIONS
        from trading.models import BusinessSettings

        with self._lock, Session(self.engine) as session:
            config = session.get_one(BusinessSettings, 1)
            config.auto_buy = config.auto_sell = False
            orders = list(session.scalars(select(TradeOrder)))
            for row in orders:
                reservation = self.reservation(session, row)
                if row.status in {"pending_submit", "submitting"}:
                    if (
                        row.possible_send_at is None
                        and row.contract_no is None
                        and not row.filled_quantity
                    ):
                        row.status = reservation.status = "blocked"
                        row.message = "重启结束明确尚未发送的旧动作，不补发。"
                        reservation.quantity = 0
                        if isinstance(reservation, BuyReservation):
                            reservation.principal_yuan = reservation.fee_yuan = "0.00"
                    else:
                        row.status = reservation.status = "unknown"
                        row.message = (
                            "核心在可能发送后中断，保留预占并核对，不自动重发。"
                        )
                        self._pause(session, f"stock:{row.stock_code}", row.message)
            associated = {row.reservation_id for row in orders}
            for model in (BuyReservation, SellReservation):
                for reservation in session.scalars(
                    select(model).where(model.status.in_(ACTIVE_RESERVATIONS))
                ):
                    if reservation.reservation_id in associated:
                        continue
                    if reservation.status == "pending_submit":
                        reservation.status = "blocked"
                        reservation.quantity = 0
                        if isinstance(reservation, BuyReservation):
                            reservation.principal_yuan = reservation.fee_yuan = "0.00"
                    else:
                        self._pause(
                            session,
                            "account",
                            "发现缺少具体委托关联的可能发送预占，保留并人工核对。",
                        )
            session.commit()

    def stop_submissions(self) -> None:
        authorization = (
            self.automation.lock if self.automation is not None else nullcontext()
        )
        with authorization:
            self._stopping.set()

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
                "reconciliations": [
                    {
                        column.name: getattr(row, column.name)
                        for column in ReconciliationRecord.__table__.columns
                    }
                    for row in session.scalars(select(ReconciliationRecord))
                ],
                "recoveries": [
                    {
                        column.name: json.loads(row.differences)
                        if column.name == "differences"
                        else getattr(row, column.name)
                        for column in RecoveryRecord.__table__.columns
                    }
                    for row in session.scalars(select(RecoveryRecord))
                ],
                "terminal": {
                    "accepted": self.terminal.capabilities().accepted,
                    "message": self.terminal.capabilities().message,
                },
                "external_reconciliation": self._boundary_view(session),
            }

    @staticmethod
    def _boundary_view(session: Session) -> dict[str, Any]:
        boundary = session.get(AccountEvidenceBoundary, 1)
        trusted = boundary is not None and boundary.trusted
        return {
            "available": trusted,
            "history_start": boundary.history_start if boundary else None,
            "message": "须提供覆盖初始证据边界至今日的完整终端历史及逐笔买卖方向。"
            if trusted
            else (
                "初始账户缺少可信历史边界及同日已反映成交集合，不能事后覆盖基线；"
                "请保留暂停并补齐可靠历史证据。"
            ),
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
            if not (
                self.buying.acceptance.terminal_ready(
                    self.terminal.capabilities().accepted
                )
                if self.buying.acceptance is not None
                else self.terminal.capabilities().accepted
            ):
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
            authorization = (
                self.automation.lock if self.automation is not None else nullcontext()
            )
            with authorization:
                try:
                    if self._stopping.is_set():
                        raise SourceError(
                            "shutdown", "核心正在停止，明确未发送的动作结束。"
                        )
                    if self.buying.safety is not None:
                        self.buying.safety.check(cached=True)
                    if self.automation is not None:
                        self.automation.authorize(
                            session,
                            session.get_one(TaskRecord, order.operation_id),
                            order.side,
                        )
                except SourceError as exc:
                    order.status = reservation.status = "blocked"
                    order.message = str(exc)
                    reservation.quantity = 0
                    if isinstance(reservation, BuyReservation):
                        reservation.principal_yuan = reservation.fee_yuan = "0.00"
                    session.commit()
                    return
                order.status = reservation.status = "submitting"
                order.possible_send_at = self.clock().isoformat()
                session.commit()
            try:
                receipt = self.terminal.submit(self.pending(order))
                if isinstance(receipt, TerminalReceipt):
                    order.contract_no = receipt.contract_no
                    order.message = receipt.message
                    session.commit()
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
        active_sells = list(
            session.scalars(
                select(TradeOrder).where(
                    TradeOrder.pool_id == order.pool_id,
                    TradeOrder.side == "sell",
                    TradeOrder.status.in_(ACTIVE_RESERVATIONS),
                )
            )
        )
        if any(row.stock_code == order.stock_code for row in active_sells):
            raise SourceError("duplicate_stock", "该股卖出委托尚未结束，继续保留槽位。")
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
            {row.stock_code for row in [*positions, *own, *active_sells]}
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
        if not (
            self.buying.acceptance.terminal_ready(self.terminal.capabilities().accepted)
            if self.buying.acceptance is not None
            else self.terminal.capabilities().accepted
        ):
            raise SourceError("terminal_pending", self.terminal.capabilities().message)

    def _query(
        self,
        session: Session,
        snapshot: TerminalSnapshot | None = None,
        *,
        include_order: str | None = None,
        commit: bool = True,
        observed_differences: set[str] | None = None,
    ) -> None:
        boundary = session.get(AccountEvidenceBoundary, 1)
        observed_differences = (
            observed_differences if observed_differences is not None else set()
        )
        # 兼容旧库仅保存差异暂停的证据，不能因当前总量恢复相等而遗忘。
        observed_differences.update(
            row.scope.split(":")[1]
            for row in session.scalars(
                select(TradingPause).where(
                    TradingPause.message == EXTERNAL_DIFFERENCE_MESSAGE,
                    TradingPause.scope.startswith("stock:"),
                )
            )
        )
        had_baseline = (
            session.scalar(select(AccountHolding.stock_code).limit(1)) is not None
        )
        had_fills = session.scalar(select(TradeFill.trade_id).limit(1)) is not None
        orders = list(
            session.scalars(
                select(TradeOrder).where(
                    (TradeOrder.status.not_in(ENDED_ORDERS))
                    | ((TradeOrder.order_id == include_order) | (include_order == "*"))
                )
            )
        )
        snapshot = snapshot or self.terminal.query(
            tuple(self.pending(row) for row in orders)
        )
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
        for recovery in session.scalars(
            select(RecoveryRecord).where(RecoveryRecord.status == "pending")
        ):
            differences = json.loads(recovery.differences)
            for fill in snapshot.fills:
                if any(
                    row.contract_no == fill.contract_no
                    and row.stock_code == fill.stock_code
                    and row.trading_date == fill.original_order_date.isoformat()
                    for row in orders
                ):
                    continue
                if (
                    session.get(
                        TradeFill,
                        (
                            fill.trading_date.isoformat(),
                            fill.contract_no,
                            fill.trade_id,
                        ),
                    )
                    is not None
                ):
                    continue
                identity = [
                    fill.trading_date.isoformat(),
                    fill.contract_no,
                    fill.trade_id,
                ]
                if any(item["identity"] == identity for item in differences):
                    continue
                differences.append(
                    {
                        "table": "terminal_fill",
                        "identity": identity,
                        "evidence": {
                            "stock_code": fill.stock_code,
                            "original_order_date": fill.original_order_date.isoformat(),
                            "quantity": fill.quantity,
                            "amount_yuan": money(fill.amount_yuan),
                            "fee_yuan": money(fill.fee_yuan),
                        },
                    }
                )
            recovery.differences = json.dumps(differences, ensure_ascii=False)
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
                if order.trading_date < self.buying.calendar.today().isoformat():
                    order.message = (
                        "跨日查询缺少历史委托证据，继续跟踪并等待具体人工核对。"
                    )
                    self._pause(session, f"stock:{order.stock_code}", order.message)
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
        for stock in sorted(
            old_codes
            | set(account_qty)
            | set(ledger_totals)
            | {row.stock_code for row in orders}
        ):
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
                    expected_quantity=ledger_totals.get(stock, 0)
                    if boundary is not None
                    else quantity,
                    external_quantity=0
                    if boundary is not None
                    else max(0, quantity - ledger_totals.get(stock, 0)),
                    fetched_at=snapshot.fetched_at.isoformat(),
                )
                session.add(holding)
            if quantity != holding.expected_quantity or quantity < ledger_totals.get(
                stock, 0
            ):
                observed_differences.add(stock)
                self._pause(
                    session,
                    f"stock:{stock}",
                    EXTERNAL_DIFFERENCE_MESSAGE,
                )
            holding.quantity = quantity
            holding.sellable_quantity = evidence.sellable_quantity if evidence else 0
            holding.fetched_at = snapshot.fetched_at.isoformat()
        if boundary is None:
            today = self.buying.calendar.today()
            trusted = (
                not had_baseline
                and not had_fills
                and snapshot.history_complete
                and snapshot.history_start is not None
                and snapshot.history_start <= today
                and snapshot.history_end is not None
                and snapshot.history_end >= today
            )
            reflected: dict[str, dict[str, Any]] = {}
            if trusted:
                try:
                    for fill in snapshot.fills:
                        evidence = self._external_evidence(fill)
                        key = self._fill_key(fill)
                        if key in reflected:
                            raise SourceError(
                                "fill_duplicate", "完整历史包含重复成交身份。"
                            )
                        reflected[key] = evidence
                except SourceError:
                    trusted = False
            boundary = AccountEvidenceBoundary(
                id=1,
                history_start=(snapshot.history_start or today).isoformat(),
                captured_at=snapshot.fetched_at.isoformat(),
                trusted=trusted,
                reflected_fills=json.dumps(reflected, ensure_ascii=False),
                unresolved_stocks="[]",
            )
            session.add(boundary)
        unresolved = set(json.loads(boundary.unresolved_stocks))
        boundary.unresolved_stocks = json.dumps(
            sorted(unresolved | observed_differences)
        )
        if commit:
            session.commit()

    def _retain_external_differences(self, session: Session, stocks: set[str]) -> None:
        if not stocks:
            return
        boundary = session.get(AccountEvidenceBoundary, 1)
        if boundary is None:
            # 失败事务只保留阻断证据，不能据本次总量创建可信历史边界。
            boundary = AccountEvidenceBoundary(
                id=1,
                history_start=self.buying.calendar.today().isoformat(),
                captured_at=self.clock().isoformat(),
                trusted=False,
                reflected_fills="{}",
                unresolved_stocks="[]",
            )
            session.add(boundary)
        unresolved = set(json.loads(boundary.unresolved_stocks))
        boundary.unresolved_stocks = json.dumps(sorted(unresolved | stocks))
        for stock in stocks:
            self._pause(session, f"stock:{stock}", EXTERNAL_DIFFERENCE_MESSAGE)

    @staticmethod
    def _fill_key(fill: TerminalFill | ExternalFillAttribution) -> str:
        return json.dumps(
            [fill.trading_date.isoformat(), fill.contract_no, fill.trade_id]
        )

    @staticmethod
    def _external_evidence(
        fill: TerminalFill | ExternalFillAttribution,
    ) -> dict[str, Any]:
        if (
            fill.side not in ("buy", "sell")
            or not fill.trade_id
            or not fill.contract_no
            or fill.quantity <= 0
            or not fill.amount_yuan.is_finite()
            or fill.amount_yuan <= 0
            or not fill.fee_yuan.is_finite()
            or fill.fee_yuan < 0
            or fill.amount_yuan % Decimal("0.01")
            or fill.fee_yuan % Decimal("0.01")
            or fill.original_order_date > fill.trading_date
        ):
            raise SourceError(
                "external_evidence_invalid",
                "终端外部成交缺少可信买卖方向、日期、数量、金额或费用。",
            )
        return {
            "stock_code": fill.stock_code,
            "original_order_date": fill.original_order_date.isoformat(),
            "trading_date": fill.trading_date.isoformat(),
            "contract_no": fill.contract_no,
            "trade_id": fill.trade_id,
            "side": fill.side,
            "quantity": fill.quantity,
            "amount_yuan": money(fill.amount_yuan),
            "fee_yuan": money(fill.fee_yuan),
        }

    @staticmethod
    def _external_delta(external_quantity: int, fills: list[dict[str, Any]]) -> int:
        remaining = external_quantity
        for day in sorted({item["trading_date"] for item in fills}):
            daily = [item for item in fills if item["trading_date"] == day]
            sold = sum(item["quantity"] for item in daily if item["side"] == "sell")
            if sold > remaining:
                raise SourceError(
                    "ownership_conflict",
                    "外部卖出超过此前已核实外部份额；缺少日内顺序证据，不能借用系统股池持仓。",
                )
            remaining += (
                sum(item["quantity"] for item in daily if item["side"] == "buy") - sold
            )
        return remaining - external_quantity

    def reconcile_external(
        self, request: ExternalReconciliationRequest
    ) -> dict[str, Any]:
        """
        以完整历史逐笔核实日常外部交易，不接管股池份额或解除暂停。
        """
        payload = request.model_dump_json()
        scope = f"stock:{request.stock_code}"
        with self._lock, Session(self.engine) as session:
            observed_differences: set[str] = set()
            previous = self._existing_record(session, request.request_id, payload)
            if previous is not None:
                return previous
            try:
                boundary = session.get(AccountEvidenceBoundary, 1)
                if boundary is None or not boundary.trusted:
                    raise SourceError(
                        "baseline_unproven", self._boundary_view(session)["message"]
                    )
                if (
                    session.scalar(
                        select(RecoveryRecord).where(RecoveryRecord.status != "passed")
                    )
                    is not None
                ):
                    raise SourceError(
                        "recovery_pending", "旧备份须先沿恢复入口完成逐笔补核。"
                    )
                start = date.fromisoformat(boundary.history_start)
                today = self.buying.calendar.today()
                if request.history_start != start or request.history_end != today:
                    raise SourceError(
                        "history_range_invalid",
                        "须明确确认初始历史边界至今日的完整范围。",
                    )
                orders = list(session.scalars(select(TradeOrder)))
                snapshot = self.terminal.query(
                    tuple(self.pending(row) for row in orders)
                )
                if (
                    not snapshot.history_complete
                    or snapshot.history_start is None
                    or snapshot.history_end is None
                    or snapshot.history_start > start
                    or snapshot.history_end < today
                ):
                    raise SourceError(
                        "history_incomplete", "终端未提供覆盖初始边界至今日的完整历史。"
                    )
                terminal: dict[str, dict[str, Any]] = {}
                for fill in snapshot.fills:
                    key = self._fill_key(fill)
                    if key in terminal:
                        raise SourceError(
                            "fill_duplicate", "终端历史包含重复成交身份。"
                        )
                    if not start <= fill.trading_date <= today:
                        if fill.trading_date > today:
                            raise SourceError(
                                "fill_date_invalid", "终端历史包含未来成交。"
                            )
                        continue
                    # 系统成交可继续沿原委托证明方向；外部成交必须由终端直接证明。
                    known = [
                        row
                        for row in orders
                        if row.contract_no == fill.contract_no
                        and row.trading_date == fill.original_order_date.isoformat()
                    ]
                    if known:
                        if (
                            len(known) != 1
                            or known[0].stock_code != fill.stock_code
                            or fill.side not in (None, known[0].side)
                        ):
                            raise SourceError(
                                "ownership_conflict", "成交身份或方向与系统委托冲突。"
                            )
                        fill = replace(
                            fill, side=cast(Literal["buy", "sell"], known[0].side)
                        )
                    terminal[key] = self._external_evidence(fill)
                reflected = json.loads(boundary.reflected_fills)
                for key, evidence in reflected.items():
                    if terminal.get(key) != evidence:
                        raise SourceError(
                            "baseline_conflict",
                            "初始快照已反映的成交集合与完整历史冲突。",
                        )
                included = {
                    json.dumps([row.trading_date, row.contract_no, row.trade_id]): {
                        column.name: getattr(row, column.name)
                        for column in ExternalAccountFill.__table__.columns
                    }
                    for row in session.scalars(select(ExternalAccountFill))
                }
                for key, evidence in included.items():
                    if terminal.get(key) != evidence:
                        raise SourceError(
                            "external_fill_conflict",
                            "已纳入的外部成交与当前完整历史冲突。",
                        )
                submitted = {
                    self._fill_key(fill): self._external_evidence(fill)
                    for fill in request.external_fills
                }
                if len(submitted) != len(request.external_fills):
                    raise SourceError("fill_duplicate", "人工证据包含重复成交身份。")
                new: dict[str, dict[str, Any]] = {}
                for key, evidence in terminal.items():
                    if evidence["stock_code"] != request.stock_code or key in reflected:
                        continue
                    if any(
                        row.contract_no == evidence["contract_no"]
                        and row.trading_date == evidence["original_order_date"]
                        for row in orders
                    ):
                        continue
                    if key not in included:
                        new[key] = evidence
                if not set(new) <= set(submitted):
                    raise SourceError(
                        "ownership_pending", "该股票仍有未逐笔确认归属的外部成交。"
                    )
                for key, evidence in submitted.items():
                    if (
                        evidence["stock_code"] != request.stock_code
                        or terminal.get(key) != evidence
                        or key not in new.keys() | included.keys()
                    ):
                        raise SourceError(
                            "ownership_conflict",
                            "人工外部归属与终端逐笔证据、方向或初始集合不符。",
                        )
                holding = session.get(AccountHolding, request.stock_code)
                if holding is None:
                    holding = AccountHolding(
                        stock_code=request.stock_code,
                        quantity=0,
                        sellable_quantity=0,
                        expected_quantity=0,
                        external_quantity=0,
                        fetched_at=self.clock().isoformat(),
                    )
                    session.add(holding)
                delta = self._external_delta(
                    holding.external_quantity, list(new.values())
                )
                holding.external_quantity += delta
                holding.expected_quantity += delta
                for evidence in new.values():
                    session.add(ExternalAccountFill(**evidence))
                self._query(
                    session,
                    snapshot,
                    include_order="*",
                    commit=False,
                    observed_differences=observed_differences,
                )
                if holding.quantity != holding.expected_quantity:
                    raise SourceError(
                        "ownership_conflict",
                        "完整逐笔核对后账户份额仍与原有及系统份额不符。",
                    )
                status, message = (
                    "passed",
                    "外部逐笔成交及归属核对通过；保留暂停，请单独明确恢复范围，自动开关保持原状态。",
                )
            except Exception as exc:
                session.rollback()
                self._retain_external_differences(session, observed_differences)
                status, message = (
                    "failed",
                    "外部核对未通过，账户基线和股池持仓保持原样，暂停保留。",
                )
                if isinstance(exc, SourceError):
                    message = f"{message} 原因：{exc}"
            self._pause(
                session, scope, "外部交易须核对后明确恢复该股票；自动开关保持原状态。"
            )
            boundary = session.get(AccountEvidenceBoundary, 1)
            if boundary is not None:
                unresolved = set(json.loads(boundary.unresolved_stocks))
                if status == "failed":
                    unresolved.add(request.stock_code)
                else:
                    unresolved.discard(request.stock_code)
                boundary.unresolved_stocks = json.dumps(sorted(unresolved))
            record = ReconciliationRecord(
                request_id=request.request_id,
                order_id=None,
                scope=scope,
                evidence=payload,
                status=status,
                message=message,
                created_at=self.clock().isoformat(),
            )
            session.add(record)
            session.commit()
            return self._record_view(record)

    def _pause(self, session: Session, scope: str, message: str) -> None:
        session.merge(
            TradingPause(
                scope=scope, message=message, updated_at=self.clock().isoformat()
            )
        )

    @staticmethod
    def _record_view(record: ReconciliationRecord) -> dict[str, Any]:
        return {
            column.name: getattr(record, column.name)
            for column in ReconciliationRecord.__table__.columns
        }

    def _existing_record(
        self, session: Session, request_id: str, evidence: str
    ) -> dict[str, Any] | None:
        old = session.get(ReconciliationRecord, request_id)
        if old is None:
            return None
        if old.evidence != evidence:
            raise SourceError(
                "reconciliation_conflict",
                "该核对请求标识已用于其他证据，请查询原记录。",
            )
        return self._record_view(old)

    def reconcile(self, request: ManualReconciliationRequest) -> dict[str, Any]:
        """
        用具体委托人工证据与新账户快照核对，通过后仍保留暂停。
        """
        payload = request.model_dump_json()
        with self._lock, Session(self.engine) as session:
            observed_differences: set[str] = set()
            previous = self._existing_record(session, request.request_id, payload)
            if previous is not None:
                return previous
            scope = "account"
            try:
                order = session.get(TradeOrder, request.order_id)
                if order is None:
                    raise SourceError(
                        "order_missing", "具体委托不存在，不能直接改状态。"
                    )
                scope = f"stock:{order.stock_code}"
                if (
                    order.pool_id != request.pool_id
                    or order.trading_date != request.trading_date.isoformat()
                    or (
                        order.contract_no is not None
                        and order.contract_no != request.contract_no
                    )
                    or request.filled_quantity < order.filled_quantity
                    or request.filled_quantity > order.quantity
                    or request.filled_amount_yuan < Decimal(order.filled_amount_yuan)
                    or request.filled_fee_yuan < Decimal(order.filled_fee_yuan)
                ):
                    raise SourceError(
                        "manual_conflict",
                        "合同、交易日期、股池或累计成交与已有证据冲突。",
                    )
                snapshot = self.terminal.query(
                    tuple(
                        self.pending(row)
                        for row in session.scalars(
                            select(TradeOrder).where(
                                TradeOrder.status.not_in(ENDED_ORDERS)
                            )
                        )
                    )
                )
                reliable = next(
                    (
                        item
                        for item in snapshot.orders
                        if item.order_id == order.order_id
                    ),
                    None,
                )
                if reliable is not None and (
                    reliable.contract_no != request.contract_no
                    or reliable.trading_date != request.trading_date
                    or reliable.stock_code != order.stock_code
                    or reliable.quantity != order.quantity
                    or reliable.price_yuan != Decimal(order.price_yuan)
                    or reliable.filled_quantity != request.filled_quantity
                    or reliable.filled_amount_yuan != request.filled_amount_yuan
                    or reliable.status != request.final_status
                ):
                    raise SourceError(
                        "manual_conflict",
                        "人工终态与当前可靠终端证据冲突，请先在终端核实。",
                    )
                evidence = TerminalOrder(
                    order.order_id,
                    order.stock_code,
                    request.trading_date,
                    request.contract_no,
                    order.quantity,
                    Decimal(order.price_yuan),
                    request.final_status,
                    request.filled_quantity,
                    request.filled_amount_yuan,
                )
                fills = tuple(
                    TerminalFill(
                        item.trade_id,
                        request.contract_no,
                        order.stock_code,
                        item.trading_date,
                        item.quantity,
                        item.amount_yuan,
                        item.fee_yuan,
                        request.trading_date,
                    )
                    for item in request.fills
                )
                # 可靠明细和人工明细共同走原有去重及买卖核算，不直接修改账本。
                snapshot = replace(
                    snapshot,
                    orders=tuple(
                        item
                        for item in snapshot.orders
                        if item.order_id != order.order_id
                    )
                    + (evidence,),
                    fills=snapshot.fills + fills,
                )
                self._query(
                    session,
                    snapshot,
                    include_order=order.order_id,
                    commit=False,
                    observed_differences=observed_differences,
                )
                session.flush()
                if order.filled_fee_yuan != money(request.filled_fee_yuan):
                    raise SourceError(
                        "manual_fee_conflict", "累计费用与完整成交明细不一致。"
                    )
                position = session.get(
                    PoolPositionLedger, (order.pool_id, order.stock_code)
                )
                if (position.quantity if position else 0) != request.pool_quantity:
                    raise SourceError(
                        "ownership_conflict", "核实股池份额与可靠成交核算不符。"
                    )
                holding = session.get(AccountHolding, order.stock_code)
                if holding is None or holding.quantity != holding.expected_quantity:
                    raise SourceError(
                        "account_mismatch",
                        "账户持仓与已有基线及可靠成交不符，仍需核对归属。",
                    )
                status, message = (
                    "passed",
                    "具体委托核对通过；暂停保留，须另行明确恢复，自动买卖仍关闭。",
                )
            except Exception as exc:
                session.rollback()
                self._retain_external_differences(session, observed_differences)
                status, message = (
                    "failed",
                    "核对未通过：终态、累计成交、费用、归属或账户证据不一致或不完整；原预占及暂停保留。",
                )
                self._pause(session, scope, message)
                if isinstance(exc, SourceError):
                    message = f"{message} 原因：{exc}"
            record = ReconciliationRecord(
                request_id=request.request_id,
                order_id=request.order_id,
                scope=scope,
                evidence=payload,
                status=status,
                message=message,
                created_at=self.clock().isoformat(),
            )
            session.add(record)
            session.commit()
            return self._record_view(record)

    def catch_up(self, request: RecoveryCatchupRequest) -> dict[str, Any]:
        """
        逐笔校验恢复前可靠副本和完整历史证据，恢复其已核算归属后沿用原成交核算。
        """
        from trading.backups import validate_backup

        payload = request.model_dump_json()
        with self._lock, Session(self.engine) as session:
            observed_differences: set[str] = set()
            previous = self._existing_record(session, request.request_id, payload)
            if previous is not None:
                return previous
            try:
                recovery = session.get_one(RecoveryRecord, request.recovery_id)
                differences = json.loads(recovery.differences)
                if sorted(request.confirmed_differences) != sorted(
                    item["identity"] for item in differences
                ):
                    raise SourceError(
                        "differences_pending", "必须逐项确认缺失交易及具体股池归属。"
                    )
                backup = Path(recovery.preserved_backup)
                with self.engine.connect() as connection:
                    from alembic.runtime.migration import MigrationContext

                    revision = MigrationContext.configure(
                        connection
                    ).get_current_revision()
                assert revision is not None
                validate_backup(backup, revision)
                with sqlite3.connect(backup / "trading.sqlite3") as source:
                    source.row_factory = sqlite3.Row
                    table_names = (
                        "buy_reservations",
                        "sell_reservations",
                        "trade_orders",
                        "trade_fills",
                        "position_lots",
                        "pool_position_ledger",
                        "account_holdings",
                        "account_evidence_boundary",
                        "external_account_fills",
                    )
                    saved = {
                        name: [
                            dict(row) for row in source.execute(f"SELECT * FROM {name}")
                        ]
                        for name in table_names
                    }
                pending = tuple(
                    PendingOrder(
                        row["order_id"],
                        row["stock_code"],
                        date.fromisoformat(row["trading_date"]),
                        row["quantity"],
                        Decimal(row["price_yuan"]),
                        row["contract_no"],
                        cast(Literal["buy", "sell"], row["side"]),
                    )
                    for row in saved["trade_orders"]
                )
                snapshot = self.terminal.query(pending)
                start = date.fromisoformat(recovery.backup_created_at[:10])
                if (
                    not snapshot.history_complete
                    or snapshot.history_start is None
                    or snapshot.history_end is None
                    or snapshot.history_start > start
                    or snapshot.history_end < self.buying.calendar.today()
                ):
                    raise SourceError(
                        "history_incomplete",
                        "缺少备份后完整历史委托和成交覆盖，不能据当日空查询解除暂停。",
                    )
                for row in saved["trade_orders"]:
                    evidence = next(
                        (
                            item
                            for item in snapshot.orders
                            if item.order_id == row["order_id"]
                        ),
                        None,
                    )
                    if row["possible_send_at"] and row["status"] not in {
                        "unknown",
                        "submitting",
                        "pending_submit",
                    }:
                        if (
                            evidence is None
                            or evidence.contract_no != row["contract_no"]
                            or evidence.trading_date.isoformat() != row["trading_date"]
                            or evidence.stock_code != row["stock_code"]
                            or evidence.quantity != row["quantity"]
                            or evidence.price_yuan != Decimal(row["price_yuan"])
                            or evidence.filled_quantity < row["filled_quantity"]
                            or evidence.filled_amount_yuan
                            < Decimal(row["filled_amount_yuan"])
                        ):
                            raise SourceError(
                                "history_conflict", "恢复前委托与完整历史证据不符。"
                            )
                terminal_fills = {
                    (
                        item.trading_date.isoformat(),
                        item.contract_no,
                        item.trade_id,
                    ): item
                    for item in snapshot.fills
                }
                if len(terminal_fills) != len(snapshot.fills):
                    raise SourceError("fill_duplicate", "完整历史包含重复成交身份。")
                saved_keys = set()
                for row in saved["trade_fills"]:
                    key = (row["trading_date"], row["contract_no"], row["trade_id"])
                    saved_keys.add(key)
                    fill = terminal_fills.get(key)
                    order = next(
                        item
                        for item in saved["trade_orders"]
                        if item["order_id"] == row["order_id"]
                    )
                    if (
                        fill is None
                        or fill.original_order_date.isoformat() != order["trading_date"]
                        or fill.stock_code != row["stock_code"]
                        or fill.quantity != row["quantity"]
                        or fill.amount_yuan != Decimal(row["amount_yuan"])
                        or fill.fee_yuan != Decimal(row["fee_yuan"])
                    ):
                        raise SourceError(
                            "history_conflict",
                            "恢复前成交身份、日期、金额或费用未获历史证据确认。",
                        )
                external = {
                    (
                        item.trading_date.isoformat(),
                        item.contract_no,
                        item.trade_id,
                    ): item
                    for item in request.external_fills
                }
                if len(external) != len(request.external_fills):
                    raise SourceError("fill_duplicate", "人工归属包含重复成交身份。")
                accounted: dict[str, dict[str, Any]] = {}
                for boundary in saved["account_evidence_boundary"]:
                    accounted.update(json.loads(boundary["reflected_fills"]))
                for row in saved["external_account_fills"]:
                    key = json.dumps(
                        [row["trading_date"], row["contract_no"], row["trade_id"]]
                    )
                    accounted[key] = row
                for key, fill in terminal_fills.items():
                    known = any(
                        row["contract_no"] == fill.contract_no
                        and row["stock_code"] == fill.stock_code
                        and row["trading_date"] == fill.original_order_date.isoformat()
                        for row in saved["trade_orders"]
                    )
                    if known:
                        continue
                    old = accounted.get(self._fill_key(fill))
                    if old is not None:
                        if self._external_evidence(fill) != old:
                            raise SourceError(
                                "history_conflict", "已反映的外部成交与完整历史冲突。"
                            )
                        continue
                    ownership = external.pop(key, None)
                    if (
                        ownership is None
                        or fill.side is None
                        or ownership.side != fill.side
                        or ownership.original_order_date != fill.original_order_date
                        or ownership.stock_code != fill.stock_code
                        or ownership.quantity != fill.quantity
                        or ownership.amount_yuan != fill.amount_yuan
                        or ownership.fee_yuan != fill.fee_yuan
                    ):
                        raise SourceError(
                            "ownership_pending",
                            "新发现的账户成交缺少逐笔归属；股池成交须先恢复其具体委托证据。",
                        )
                if not all(
                    tuple(json.loads(key)) in terminal_fills for key in accounted
                ):
                    raise SourceError(
                        "history_incomplete", "历史缺少已核实外部成交身份。"
                    )
                if external:
                    raise SourceError(
                        "ownership_conflict", "人工归属包含历史查询未确认的成交。"
                    )
                current_boundary = session.get(AccountEvidenceBoundary, 1)
                pending_external = (
                    set(json.loads(current_boundary.unresolved_stocks))
                    if current_boundary is not None
                    else set()
                )
                # 采用校验后的可靠副本，沿用原始成交身份和已经核算的 lot。
                for name in table_names:
                    table = Base.metadata.tables[name]
                    session.execute(table.delete())
                    if saved[name]:
                        session.execute(table.insert(), saved[name])
                session.expire_all()
                for stock in sorted(
                    {item.stock_code for item in request.external_fills}
                ):
                    holding = session.get(AccountHolding, stock)
                    if holding is None:
                        holding = AccountHolding(
                            stock_code=stock,
                            quantity=0,
                            sellable_quantity=0,
                            expected_quantity=0,
                            external_quantity=0,
                            fetched_at=self.clock().isoformat(),
                        )
                        session.add(holding)
                    delta = self._external_delta(
                        holding.external_quantity,
                        [
                            self._external_evidence(item)
                            for item in request.external_fills
                            if item.stock_code == stock
                        ],
                    )
                    holding.expected_quantity += delta
                    holding.external_quantity += delta
                for item in request.external_fills:
                    session.add(ExternalAccountFill(**self._external_evidence(item)))
                if any(
                    item.order_id
                    not in {row["order_id"] for row in saved["trade_orders"]}
                    for item in snapshot.orders
                ):
                    raise SourceError(
                        "order_ownership_pending",
                        "历史查询发现无法关联的委托，须补齐具体委托及归属证据。",
                    )
                self._query(
                    session,
                    snapshot,
                    include_order="*",
                    commit=False,
                    observed_differences=observed_differences,
                )
                if any(
                    row.quantity != row.expected_quantity
                    for row in session.scalars(select(AccountHolding))
                ):
                    raise SourceError(
                        "ownership_conflict",
                        "完整历史补核后账户持仓仍与股池及原有份额不符。",
                    )
                boundary = session.get(AccountEvidenceBoundary, 1)
                proven_external: set[str] = set()
                if boundary is not None:
                    pending_external.update(json.loads(boundary.unresolved_stocks))
                    if (
                        boundary.trusted
                        and snapshot.history_start
                        <= date.fromisoformat(boundary.history_start)
                    ):
                        proven_external = {
                            item.stock_code for item in request.external_fills
                        }
                self._retain_external_differences(session, pending_external)
                boundary = session.get(AccountEvidenceBoundary, 1)
                if boundary is not None:
                    boundary.unresolved_stocks = json.dumps(
                        sorted(pending_external - proven_external)
                    )
                for stock in proven_external:
                    self._pause(
                        session,
                        f"stock:{stock}",
                        "外部交易须核对后明确恢复该股票；自动开关保持原状态。",
                    )
                recovery = session.get_one(RecoveryRecord, request.recovery_id)
                recovery.status = "passed"
                status, message = (
                    "passed",
                    "备份后逐笔交易及股池归属补核通过；仍须单独恢复暂停范围。",
                )
            except Exception as exc:
                session.rollback()
                self._retain_external_differences(session, observed_differences)
                status, message = (
                    "failed",
                    "补核未通过：逐笔差异、历史覆盖或股池归属证据不足；全账户暂停保留。",
                )
                if isinstance(exc, SourceError):
                    message = f"{message} 原因：{exc}"
            record = ReconciliationRecord(
                request_id=request.request_id,
                order_id=None,
                scope="account",
                evidence=payload,
                status=status,
                message=message,
                created_at=self.clock().isoformat(),
            )
            session.add(record)
            session.commit()
            return self._record_view(record)

    def resume(self, request: ResumeRequest) -> dict[str, Any]:
        """
        重新查询后只解除明确指定范围的暂停，不开启自动买卖。
        """
        payload = request.model_dump_json()
        with self._lock, Session(self.engine) as session:
            observed_differences: set[str] = set()
            previous = self._existing_record(session, request.request_id, payload)
            if previous is not None:
                return previous
            try:
                self._query(
                    session, commit=False, observed_differences=observed_differences
                )
                stock = (
                    request.scope.split(":")[-1] if request.scope != "account" else None
                )
                unresolved = list(
                    session.scalars(
                        select(TradeOrder).where(
                            TradeOrder.status.in_(
                                ("unknown", "submitting", "pending_submit")
                            )
                        )
                    )
                )
                if any(
                    stock is None or row.stock_code == stock for row in unresolved
                ) or any(
                    (stock is None or row.stock_code == stock)
                    and "缺少历史" in row.message
                    for row in session.scalars(
                        select(TradeOrder).where(TradeOrder.status.not_in(ENDED_ORDERS))
                    )
                ):
                    raise SourceError("unresolved_orders", "该范围仍有未核实委托。")
                if any(
                    row.status != "passed"
                    for row in session.scalars(select(RecoveryRecord))
                ):
                    raise SourceError(
                        "recovery_pending", "旧备份后交易及归属尚未补核完成。"
                    )
                for holding in session.scalars(select(AccountHolding)):
                    if (
                        stock is None or holding.stock_code == stock
                    ) and holding.quantity != holding.expected_quantity:
                        raise SourceError(
                            "ownership_conflict", "账户份额与预期基线不符。"
                        )
                boundary = session.get(AccountEvidenceBoundary, 1)
                unresolved_stocks = (
                    json.loads(boundary.unresolved_stocks) if boundary else []
                )
                if any(stock is None or code == stock for code in unresolved_stocks):
                    raise SourceError(
                        "external_evidence_pending",
                        "外部逐笔证据尚未核实，不能仅据总量恢复。",
                    )
                if (
                    request.scope != "account"
                    and session.get(TradingPause, "account") is not None
                ):
                    raise SourceError("account_paused", "全账户暂停尚未解除。")
                pause = session.get(TradingPause, request.scope)
                if pause is not None:
                    session.delete(pause)
                status, message = (
                    "passed",
                    "指定范围已明确恢复；其他范围暂停继续生效，自动买卖仍关闭。",
                )
            except Exception as exc:
                session.rollback()
                self._retain_external_differences(session, observed_differences)
                status, message = (
                    "failed",
                    "恢复未通过：仍有未知委托、账户差异、旧备份补核或其他范围暂停。",
                )
                if isinstance(exc, SourceError):
                    message = f"{message} 原因：{exc}"
            record = ReconciliationRecord(
                request_id=request.request_id,
                order_id=None,
                scope=request.scope,
                evidence=payload,
                status=status,
                message=message,
                created_at=self.clock().isoformat(),
            )
            session.add(record)
            session.commit()
            return self._record_view(record)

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
                    if not (
                        self.buying.acceptance.terminal_ready(
                            self.terminal.capabilities().accepted
                        )
                        if self.buying.acceptance is not None
                        else self.terminal.capabilities().accepted
                    ):
                        raise SourceError(
                            "terminal_pending", self.terminal.capabilities().message
                        )
                    if self.buying.safety is not None:
                        self.buying.safety.check(cancel=True)
                    current = self.buying.calendar.current_trading_date()
                    if current.state != "valid":
                        raise SourceError("date_invalid", current.message)
                    if not trading_phase(self.clock()).can_cancel:
                        raise SourceError(
                            "phase_cancel_blocked",
                            "当前北京时间阶段不允许撤单，请在终端核对并等待允许阶段。",
                        )
                    authorization = (
                        self.automation.lock
                        if self.automation is not None
                        else nullcontext()
                    )
                    with authorization:
                        if self._stopping.is_set():
                            raise SourceError(
                                "shutdown", "核心正在停止，不能开始新的撤单发送。"
                            )
                        if self.buying.safety is not None:
                            self.buying.safety.check(cancel=True, cached=True)
                        should_send = order.cancel_status != "pending"
                        if should_send:
                            order.cancel_status = "pending"
                            session.commit()
                    if should_send:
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
