"""
股池归属与可卖性；订单发送及查询统一由 OrderService 负责。
"""

import json
from datetime import date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Any
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from trading.buying import ACTIVE_RESERVATIONS, BuyingService, money
from trading.market_data import SHANGHAI, SourceError
from trading.models import (
    AccountHolding,
    PoolPositionLedger,
    PositionLot,
    SellCheck,
    SellReservation,
    TaskRecord,
    TradeOrder,
    TradingPause,
)
from trading.orders import OrderService
from trading.quotes import Quote, stock_board
from trading.sell_rules import SellConfiguration


class SellingService:
    def __init__(
        self, engine: Engine, buying: BuyingService, orders: OrderService
    ) -> None:
        self.engine, self.buying, self.orders = engine, buying, orders

    def view(self) -> dict[str, Any]:
        with Session(self.engine) as session:
            account = list(
                session.scalars(
                    select(AccountHolding).order_by(AccountHolding.stock_code)
                )
            )
            reservations = list(
                session.scalars(
                    select(SellReservation).where(
                        SellReservation.status.in_(ACTIVE_RESERVATIONS)
                    )
                )
            )
            positions = []
            for row in session.scalars(
                select(PoolPositionLedger)
                .where(PoolPositionLedger.quantity > 0)
                .order_by(PoolPositionLedger.pool_id, PoolPositionLedger.stock_code)
            ):
                lots = list(
                    session.scalars(
                        select(PositionLot)
                        .where(
                            PositionLot.pool_id == row.pool_id,
                            PositionLot.stock_code == row.stock_code,
                            PositionLot.quantity > 0,
                        )
                        .order_by(PositionLot.filled_on, PositionLot.lot_id)
                    )
                )
                holding = next(
                    (item for item in account if item.stock_code == row.stock_code),
                    None,
                )
                eligible = 0
                lot_views = []
                for lot in lots:
                    days = self.buying.calendar.holding_days(
                        date.fromisoformat(lot.filled_on)
                    )
                    if days.state == "valid" and (days.count or 0) > 0:
                        eligible += lot.quantity
                    lot_views.append(
                        {
                            "filled_on": lot.filled_on,
                            "quantity": lot.quantity,
                            "principal_yuan": lot.principal_yuan,
                            "holding_days": days.count
                            if days.state == "valid"
                            else None,
                        }
                    )
                reserved = sum(
                    item.quantity
                    for item in reservations
                    if item.pool_id == row.pool_id and item.stock_code == row.stock_code
                )
                account_reserved = sum(
                    item.quantity
                    for item in reservations
                    if item.stock_code == row.stock_code
                )
                fresh = holding is not None and timedelta(
                    0
                ) <= self.buying.clock() - datetime.fromisoformat(
                    holding.fetched_at
                ) <= timedelta(seconds=5)
                sellable = max(
                    0,
                    min(
                        eligible - reserved,
                        (holding.sellable_quantity if holding and fresh else 0)
                        - account_reserved,
                    ),
                )
                positions.append(
                    {
                        "pool_id": row.pool_id,
                        "stock_code": row.stock_code,
                        "quantity": row.quantity,
                        "principal_yuan": row.principal_yuan,
                        "average_buy_price_yuan": money(
                            Decimal(row.principal_yuan) / row.quantity
                        ),
                        "sellable_quantity": sellable,
                        "reserved_quantity": reserved,
                        "lots": lot_views,
                    }
                )
            checks = list(
                session.scalars(
                    select(SellCheck).order_by(
                        SellCheck.created_at.desc(), SellCheck.operation_id
                    )
                )
            )
            return {
                "checks": [
                    {
                        "operation_id": row.operation_id,
                        "pool_id": row.pool_id,
                        "items": json.loads(row.items),
                    }
                    for row in checks
                ],
                "positions": positions,
                "account_positions": [
                    {
                        column.name: getattr(row, column.name)
                        for column in AccountHolding.__table__.columns
                    }
                    for row in account
                ],
            }

    def execute(self, task: "TaskRecord") -> None:
        from trading.pools import PoolConfiguration

        try:
            if task.target_id is None or task.configuration_snapshot is None:
                raise SourceError("pool_missing", "请先选择并保存股池配置。")
            config = PoolConfiguration.model_validate_json(task.configuration_snapshot)
            rules = config.selling or SellConfiguration()
            if task.action == "sell_resume":
                self._resume(task)
            self.orders.refresh()
            with Session(self.engine) as session:
                original = (
                    session.get(TradeOrder, task.target_id)
                    if task.action == "sell_resume"
                    else None
                )
                pool_id = original.pool_id if original else task.target_id
                positions = list(
                    session.scalars(
                        select(PoolPositionLedger).where(
                            PoolPositionLedger.pool_id == pool_id,
                            PoolPositionLedger.quantity > 0,
                        )
                    )
                )
                items = []
                for position in positions:
                    if (
                        original is not None
                        and position.stock_code != original.stock_code
                    ):
                        continue
                    code = position.stock_code
                    item: dict[str, Any] = {
                        "stock_code": code,
                        "triggers": [],
                        "reason": "未配置或未满足卖出条件。",
                        "order_id": None,
                    }
                    items.append(item)
                    lots = list(
                        session.scalars(
                            select(PositionLot)
                            .where(
                                PositionLot.pool_id == pool_id,
                                PositionLot.stock_code == code,
                                PositionLot.quantity > 0,
                            )
                            .order_by(PositionLot.filled_on, PositionLot.lot_id)
                        )
                    )
                    triggers = self._due(lots, rules)
                    session.commit()
                    item["triggers"] = triggers
                    if (
                        not triggers
                        and rules.take_profit_pct is None
                        and rules.stop_loss_pct is None
                    ):
                        continue
                    try:
                        quote = self.buying.quotes.fetch(code)
                        price = self.sell_price(quote, code, rules)
                        average = Decimal(position.principal_yuan) / position.quantity
                        assert quote.last is not None
                        change = (quote.last / average - 1) * 100
                        if (
                            rules.take_profit_pct is not None
                            and change >= rules.take_profit_pct
                        ):
                            triggers.append("take_profit")
                        if (
                            rules.stop_loss_pct is not None
                            and change <= -rules.stop_loss_pct
                        ):
                            triggers.append("stop_loss")
                        if not triggers:
                            continue
                        self._unpaused(session, pool_id, code)
                        active = list(
                            session.scalars(
                                select(SellReservation).where(
                                    SellReservation.status.in_(ACTIVE_RESERVATIONS)
                                )
                            )
                        )
                        if any(
                            row.pool_id == pool_id and row.stock_code == code
                            for row in active
                        ):
                            raise SourceError(
                                "sell_reserved",
                                "该股池该股票已有未结束卖出委托及份额预占。",
                            )
                        holding = session.get(AccountHolding, code)
                        if holding is None:
                            raise SourceError(
                                "account_missing", "缺少可靠账户可卖数量。"
                            )
                        available = holding.sellable_quantity - sum(
                            row.quantity for row in active if row.stock_code == code
                        )
                        allocations = []
                        for lot in lots:
                            days = self.buying.calendar.holding_days(
                                date.fromisoformat(lot.filled_on)
                            )
                            if days.state != "valid" or not days.count:
                                continue
                            take = min(lot.quantity, max(0, available))
                            if take:
                                allocations.append(
                                    {"lot_id": lot.lot_id, "quantity": take}
                                )
                                available -= take
                        quantity = sum(int(row["quantity"]) for row in allocations)
                        if not quantity:
                            raise SourceError(
                                "not_sellable",
                                "T+1、账户可卖数量或卖出预占限制，等待可卖后重检。",
                            )
                        self._quantity(quantity, code, holding.quantity)
                        reservation_id, order_id = str(uuid4()), str(uuid4())
                        current = self.buying.calendar.current_trading_date()
                        if current.state != "valid" or current.day is None:
                            raise SourceError("date_invalid", current.message)
                        session.add(
                            SellReservation(
                                reservation_id=reservation_id,
                                operation_id=task.operation_id,
                                pool_id=pool_id,
                                stock_code=code,
                                quantity=quantity,
                                status="pending_submit",
                                allocations=json.dumps(allocations),
                                triggers=json.dumps(triggers),
                                created_at=self.buying.clock().isoformat(),
                            )
                        )
                        session.add(
                            TradeOrder(
                                order_id=order_id,
                                reservation_id=reservation_id,
                                operation_id=task.operation_id,
                                pool_id=pool_id,
                                stock_code=code,
                                batch_id="",
                                trading_date=current.day.isoformat(),
                                configuration_version=task.configuration_version,
                                configuration_snapshot=task.configuration_snapshot,
                                side="sell",
                                quantity=quantity,
                                price_yuan=money(price),
                                status="pending_submit",
                                contract_no=None,
                                possible_send_at=None,
                                cancel_status="none",
                                filled_quantity=0,
                                filled_amount_yuan="0.00",
                                filled_fee_yuan="0.00",
                                message="卖出条件已满足，等待提交前重检。",
                                updated_at=self.buying.clock().isoformat(),
                            )
                        )
                        session.commit()
                        self.orders.submit_order(order_id, self._preflight)
                        item.update(
                            order_id=order_id,
                            reason="卖出条件已触发，委托及份额预占已保存；受理不表示成交。",
                        )
                    except SourceError as exc:
                        item["reason"] = str(exc)
                session.add(
                    SellCheck(
                        operation_id=task.operation_id,
                        pool_id=pool_id,
                        items=json.dumps(items, ensure_ascii=False),
                        created_at=self.buying.clock().isoformat(),
                    )
                )
                session.commit()
            task.status, task.message = (
                "completed",
                "卖出检查已保存，未满足条件不会提交；请查看逐股原因和委托进度。",
            )
        except (SourceError, ValidationError) as exc:
            task.status, task.error_code, task.message = (
                "blocked",
                getattr(exc, "code", "sell_configuration_invalid"),
                str(exc),
            )
        except Exception:
            task.status, task.error_code, task.message = (
                "blocked",
                "sell_query_failed",
                "卖出所需账户查询失败，保留原持仓及预占，请查询核对。",
            )

    def _due(self, lots: list[PositionLot], rules: SellConfiguration) -> list[str]:
        triggers = []
        now = self.buying.clock().astimezone(SHANGHAI).strftime("%H:%M")
        for lot in lots:
            days = self.buying.calendar.holding_days(date.fromisoformat(lot.filled_on))
            if days.state == "valid" and days.count is not None:
                if (
                    rules.max_holding_days is not None
                    and days.count >= rules.max_holding_days
                ):
                    lot.duration_due = True
                if rules.timed is not None and (
                    days.count > rules.timed.trading_days
                    or days.count == rules.timed.trading_days
                    and now >= rules.timed.submit_time
                ):
                    lot.timed_due = True
            if (
                rules.max_holding_days is not None
                and lot.duration_due
                and "duration" not in triggers
            ):
                triggers.append("duration")
            if rules.timed is not None and lot.timed_due and "timed" not in triggers:
                triggers.append("timed")
        return triggers

    @staticmethod
    def _unpaused(session: Session, pool_id: str, code: str) -> None:
        for scope in ("account", f"stock:{code}", f"sell:{pool_id}:{code}"):
            pause = session.get(TradingPause, scope)
            if pause is not None:
                raise SourceError("sell_paused", pause.message)

    def _resume(self, task: "TaskRecord") -> None:
        if task.trigger != "manual":
            raise SourceError("resume_manual", "卖出暂停必须由用户明确恢复。")
        with Session(self.engine) as session:
            order = session.get(TradeOrder, task.target_id)
            if (
                order is None
                or order.side != "sell"
                or order.status not in ("rejected", "cancelled")
            ):
                raise SourceError(
                    "resume_unavailable",
                    "仅能按已拒绝或已撤余量卖出委托恢复对应股池该股票。",
                )
            code = order.stock_code
            if session.get(TradingPause, "account") or session.get(
                TradingPause, f"stock:{code}"
            ):
                raise SourceError(
                    "resume_unknown",
                    "账户或股票核对暂停尚未解除，不能绕过结果未知恢复。",
                )
            pause = session.get(TradingPause, f"sell:{order.pool_id}:{code}")
            if pause is not None:
                session.delete(pause)
            session.commit()

    def _preflight(self, session: Session, order: TradeOrder) -> None:
        from trading.pools import PoolConfiguration

        rules = (
            PoolConfiguration.model_validate_json(order.configuration_snapshot).selling
            or SellConfiguration()
        )
        self.orders.refresh()
        session.expire_all()
        self._unpaused(session, order.pool_id, order.stock_code)
        current = self.buying.calendar.current_trading_date()
        if (
            current.state != "valid"
            or current.day is None
            or current.day.isoformat() != order.trading_date
        ):
            raise SourceError(
                "date_invalid", "发送前本次交易日失效，不能提交旧日委托。"
            )
        holding = session.get_one(AccountHolding, order.stock_code)
        reserved = sum(
            row.quantity
            for row in session.scalars(
                select(SellReservation).where(
                    SellReservation.stock_code == order.stock_code,
                    SellReservation.status.in_(ACTIVE_RESERVATIONS),
                )
            )
        )
        if (
            not timedelta(0)
            <= self.buying.clock() - datetime.fromisoformat(holding.fetched_at)
            <= timedelta(seconds=5)
            or holding.sellable_quantity < reserved
        ):
            raise SourceError("account_sellable", "发送前账户可卖数量不足或快照过期。")
        quote = self.buying.quotes.fetch(order.stock_code)
        if self.sell_price(quote, order.stock_code, rules) != Decimal(order.price_yuan):
            raise SourceError(
                "price_changed", "发送前卖出价格变化，请重新检查，不沿用旧价格。"
            )
        reservation = session.get_one(SellReservation, order.reservation_id)
        position = session.get_one(
            PoolPositionLedger, (order.pool_id, order.stock_code)
        )
        triggers = json.loads(reservation.triggers)
        average = Decimal(position.principal_yuan) / position.quantity
        assert quote.last is not None
        change = (quote.last / average - 1) * 100
        if not (
            "duration" in triggers
            or "timed" in triggers
            or rules.take_profit_pct is not None
            and change >= rules.take_profit_pct
            or rules.stop_loss_pct is not None
            and change <= -rules.stop_loss_pct
        ):
            raise SourceError(
                "condition_changed", "发送前价格条件已不满足，等待重新检查。"
            )

    @staticmethod
    def _quantity(quantity: int, code: str, account_quantity: int) -> None:
        maximum = {
            "main": 1000000,
            "chinext": 300000,
            "star": 100000,
            "beijing": 1000000,
        }[stock_board(code)]
        board = stock_board(code)
        minimum = 200 if board == "star" else 100
        if quantity < minimum or board in ("main", "chinext") and quantity % 100:
            if quantity != account_quantity:
                raise SourceError(
                    "sell_odd_lot",
                    "股池份额不是账户全部零股余额，不能绕过最低量或整手限制；请在终端处理。",
                )
        if quantity > maximum:
            raise SourceError(
                "sell_quantity_invalid", "全部可卖份额超过单笔上限，不自动拆单。"
            )

    def sell_price(self, quote: Quote, code: str, rules: SellConfiguration) -> Decimal:
        current = self.buying.calendar.current_trading_date()
        if current.state != "valid" or current.day is None:
            raise SourceError("date_invalid", current.message or "无法确认本次交易日。")
        if quote.stock_code != code or quote.board != stock_board(code):
            raise SourceError("quote_identity_invalid", "报价证券身份与持仓不一致。")
        if not quote.market_accepted:
            raise SourceError("market_pending", "证券所属市场尚未验收。")
        if (
            quote.validity != "valid"
            or quote.source_trading_date != current.day
            or quote.source_time is None
            or quote.source_time.tzinfo is None
            or quote.fetched_at.tzinfo is None
        ):
            raise SourceError("quote_pending", "行情源日期、时刻或有效性证据缺失。")
        now = self.buying.clock()
        if (
            not 0 <= self.buying.monotonic() - quote.fetched_monotonic <= 5
            or not timedelta(0) <= now - quote.fetched_at <= timedelta(seconds=5)
            or not timedelta(0) <= now - quote.source_time <= timedelta(seconds=5)
        ):
            raise SourceError("quote_stale", "行情采集时间或源时刻过期、在未来或无效。")

        def phase(value: datetime) -> str:
            time = value.astimezone(SHANGHAI).strftime("%H:%M:%S")
            if "09:15:00" <= time < "09:25:00" or "14:57:00" <= time < "15:00:00":
                return "auction"
            if "09:25:00" <= time < "14:57:00":
                return "continuous"
            return "closed"

        stage = phase(now)
        if (
            quote.tradable is not True
            or stage == "closed"
            or phase(quote.source_time) != stage
            or quote.phase != stage
        ):
            raise SourceError(
                "quote_phase_invalid",
                "当前交易阶段与有效行情不一致，或证券停牌不可卖。",
            )
        prices = (
            quote.last,
            quote.lower_limit,
            quote.upper_limit,
            quote.previous_close if stage == "auction" else quote.bid1,
        )
        if (
            quote.tick != Decimal("0.01")
            or quote.price_unit != "元"
            or any(
                value is None
                or not value.is_finite()
                or value <= 0
                or value % Decimal("0.01")
                for value in prices
            )
        ):
            raise SourceError(
                "quote_price_invalid",
                "最新成交价、买一或昨收及合法价格边界、档位缺失。",
            )
        last, lower, upper, basis = prices
        assert (
            last is not None
            and lower is not None
            and upper is not None
            and basis is not None
        )
        if (
            lower > upper
            or not lower <= last <= upper
            or stage == "continuous"
            and not lower <= basis <= upper
        ):
            raise SourceError("quote_price_invalid", "最新价、买一或涨跌停边界无效。")
        discount = (
            rules.auction_discount_pct
            if stage == "auction"
            else rules.sell_slippage_pct
        )
        if discount is None:
            raise SourceError(
                "auction_unconfigured",
                "集合竞价昨收下浮比例未配置，等待当前阶段定价配置。",
            )
        adjusted = (basis * (1 - discount / 100)).quantize(
            Decimal("0.01"), rounding=ROUND_FLOOR
        )
        return min(upper, max(lower, adjusted))
