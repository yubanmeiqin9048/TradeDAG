import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from threading import RLock
from typing import Any, Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from trading.acceptance import AcceptanceService
from trading.market_data import CalendarService, Clock, SourceError, utc_now
from trading.models import (
    BuyPlan,
    BuyReservation,
    PoolBatch,
    PoolPositionLedger,
    ScreeningRound,
    SourceState,
    TaskRecord,
    TradeOrder,
    TradingPause,
)
from trading.phases import trading_phase
from trading.quotes import MonotonicClock, Quote, QuoteSource, stock_board
from trading.safety import TimeSafety

CENT = Decimal("0.01")
ACTIVE_RESERVATIONS = (
    "pending_submit",
    "submitting",
    "accepted",
    "partially_filled",
    "unknown",
)


def money(value: Decimal) -> str:
    return f"{value:.2f}"


class BudgetConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    budget_yuan: Decimal = Field(gt=0, max_digits=16, decimal_places=2)
    allocation: Literal["equal_cash", "slots"]
    slots: int | None = Field(default=None, ge=1, le=9999)
    commission_rate: Decimal = Field(ge=0, le=1)
    minimum_commission_yuan: Decimal = Field(ge=0, max_digits=16, decimal_places=2)
    transfer_rate: Decimal = Field(ge=0, le=1)
    fee_basis: str = Field(min_length=1, max_length=200)
    buy_slippage_pct: Decimal = Field(default=Decimal(0), ge=0, le=100)

    @model_validator(mode="after")
    def valid_slots(self) -> "BudgetConfiguration":
        if self.allocation == "slots" and self.slots is None:
            raise ValueError("槽位分配必须填写槽位数。")
        if not self.fee_basis.strip():
            raise ValueError("请填写费用预估依据。")
        return self


@dataclass(frozen=True)
class AccountSnapshot:
    available_cash_yuan: Decimal | None
    fetched_at: datetime
    complete: bool
    message: str
    blocked_stocks: tuple[str, ...] = ()


class AccountSource(Protocol):
    def snapshot(self) -> AccountSnapshot: ...


class PendingAccountSource:
    def snapshot(self) -> AccountSnapshot:
        return AccountSnapshot(
            None, utc_now(), False, "账户查询与 Windows 终端尚未验收，不能预占资金。"
        )


class BuyingService:
    def __init__(
        self,
        engine: Engine,
        calendar: CalendarService,
        account: AccountSource,
        quotes: QuoteSource,
        *,
        clock: Clock = utc_now,
        monotonic: MonotonicClock = time.monotonic,
        safety: TimeSafety | None = None,
        acceptance: AcceptanceService | None = None,
    ) -> None:
        self.engine, self.calendar, self.account, self.quotes = (
            engine,
            calendar,
            account,
            quotes,
        )
        self.clock, self.monotonic = clock, monotonic
        self.safety = safety
        self.acceptance = acceptance
        self._lock = RLock()

    def _account(self) -> AccountSnapshot:
        snapshot = self.account.snapshot()
        cash = snapshot.available_cash_yuan
        if (
            not snapshot.complete
            or cash is None
            or not cash.is_finite()
            or cash < 0
            or snapshot.fetched_at.tzinfo is None
        ):
            raise SourceError(
                "account_unavailable", "账户资金快照不可用或不完整；不能预占资金。"
            )
        if (
            not timedelta(0)
            <= self.clock() - snapshot.fetched_at
            <= timedelta(seconds=5)
        ):
            raise SourceError("account_stale", "账户资金快照过期或时间无效。")
        return snapshot

    def view(self, pool_id: str, configuration: dict[str, Any]) -> dict[str, Any]:
        with Session(self.engine) as session:
            reservations = list(
                session.scalars(
                    select(BuyReservation).where(
                        BuyReservation.status.in_(ACTIVE_RESERVATIONS)
                    )
                )
            )
            active_sells = list(
                session.scalars(
                    select(TradeOrder).where(
                        TradeOrder.pool_id == pool_id,
                        TradeOrder.side == "sell",
                        TradeOrder.status.in_(ACTIVE_RESERVATIONS),
                    )
                )
            )
            own = [row for row in reservations if row.pool_id == pool_id]
            positions = list(
                session.scalars(
                    select(PoolPositionLedger).where(
                        PoolPositionLedger.pool_id == pool_id,
                        PoolPositionLedger.quantity > 0,
                    )
                )
            )
            principal = sum(
                (Decimal(row.principal_yuan) for row in positions), Decimal(0)
            )
            reserved = sum((Decimal(row.principal_yuan) for row in own), Decimal(0))
            fees = sum((Decimal(row.fee_yuan) for row in own), Decimal(0))
            buying = configuration.get("buying")
            configured = Decimal(str(buying["budget_yuan"])) if buying else Decimal(0)
            plans = list(
                session.scalars(
                    select(BuyPlan)
                    .where(BuyPlan.pool_id == pool_id)
                    .order_by(BuyPlan.id.desc())
                )
            )
            plan_views = [
                {
                    "operation_id": row.operation_id,
                    "batch_id": row.batch_id,
                    "screening_operation_id": row.screening_operation_id,
                    "trading_date": row.trading_date,
                    "configuration_version": row.configuration_version,
                    "configuration_snapshot": json.loads(row.configuration_snapshot),
                    "items": json.loads(row.items),
                    "created_at": row.created_at,
                    "message": (
                        "买入计划仅预占，不表示已提交、受理或成交；提交前须重新校验。"
                    ),
                }
                for row in plans
            ]
        account: dict[str, Any]
        try:
            snapshot = self._account()
            cash = snapshot.available_cash_yuan
            assert cash is not None
            total = sum(
                (
                    Decimal(row.principal_yuan) + Decimal(row.fee_yuan)
                    for row in reservations
                ),
                Decimal(0),
            )
            account = {
                "available_cash_yuan": money(cash),
                "unreserved_cash_yuan": money(max(Decimal(0), cash - total)),
                "fetched_at": snapshot.fetched_at.isoformat(),
                "message": snapshot.message,
            }
        except SourceError as exc:
            account = {
                "available_cash_yuan": None,
                "unreserved_cash_yuan": None,
                "message": str(exc),
            }
        return {
            "budget": {
                "configured_yuan": money(configured) if buying else None,
                "position_principal_yuan": money(principal),
                "reserved_principal_yuan": money(reserved),
                "reserved_fee_yuan": money(fees),
                "remaining_yuan": money(
                    max(Decimal(0), configured - principal - reserved)
                ),
                "occupied_slots": len(
                    {row.stock_code for row in own}
                    | {row.stock_code for row in positions}
                    | {row.stock_code for row in active_sells}
                ),
            },
            "account": account,
            "buy_plan": plan_views[0] if plan_views else None,
            "buy_plans": plan_views,
            "reservations": [
                {
                    "reservation_id": row.reservation_id,
                    "operation_id": row.operation_id,
                    "stock_code": row.stock_code,
                    "status": row.status,
                    "quantity": row.quantity,
                    "principal_yuan": row.principal_yuan,
                    "fee_yuan": row.fee_yuan,
                }
                for row in own
            ],
        }

    def execute(self, task: TaskRecord, *, retry_stock: str | None = None) -> None:
        from trading.pools import PoolConfiguration

        try:
            with self._lock, Session(self.engine) as session:
                if not task.target_id or not task.configuration_snapshot:
                    raise SourceError("pool_not_configured", "请先保存完整股池配置。")
                configuration = PoolConfiguration.model_validate_json(
                    task.configuration_snapshot
                )
                budget = configuration.buying
                if budget is None:
                    raise SourceError(
                        "budget_not_configured",
                        "请保存股池预算、分配方式及费用预估依据。",
                    )
                pause = session.get(TradingPause, "account")
                if pause is not None:
                    raise SourceError("account_paused", pause.message)
                current = self.calendar.current_trading_date()
                if current.state != "valid" or current.day is None:
                    raise SourceError(current.state, current.message)
                if task.requested_date != current.day.isoformat():
                    raise SourceError(
                        "date_mismatch", "买入检查已跨日，请新建当天请求。"
                    )
                batch = session.get(PoolBatch, (task.target_id, task.requested_date))
                state = session.get(SourceState, f"pool:{task.target_id}")
                screening = session.scalar(
                    select(ScreeningRound)
                    .where(
                        ScreeningRound.pool_id == task.target_id,
                        ScreeningRound.trading_date == task.requested_date,
                        ScreeningRound.configuration_version
                        == task.configuration_version,
                    )
                    .order_by(ScreeningRound.created_at.desc())
                )
                if (
                    batch is None
                    or batch.source != configuration.source
                    or (state and state.error_code)
                    or screening is None
                    or screening.batch_id != batch.batch_id
                    or screening.configuration_snapshot != task.configuration_snapshot
                ):
                    raise SourceError(
                        "screening_unavailable",
                        "当天候选或筛选轮与本轮配置不一致，请重新拉取并筛选。",
                    )
                candidates = json.loads(batch.candidates)
                results = json.loads(screening.results)
                if [item["stock_code"] for item in candidates] != [
                    item["stock_code"] for item in results
                ]:
                    raise SourceError(
                        "screening_unavailable", "筛选结果未覆盖完整批次。"
                    )
                reservations = list(
                    session.scalars(
                        select(BuyReservation).where(
                            BuyReservation.status.in_(ACTIVE_RESERVATIONS)
                        )
                    )
                )
                positions = list(
                    session.scalars(
                        select(PoolPositionLedger).where(
                            PoolPositionLedger.pool_id == task.target_id,
                            PoolPositionLedger.quantity > 0,
                        )
                    )
                )
                own = [row for row in reservations if row.pool_id == task.target_id]
                active_sells = list(
                    session.scalars(
                        select(TradeOrder).where(
                            TradeOrder.pool_id == task.target_id,
                            TradeOrder.side == "sell",
                            TradeOrder.status.in_(ACTIVE_RESERVATIONS),
                        )
                    )
                )
                occupied = (
                    {row.stock_code for row in own}
                    | {row.stock_code for row in active_sells}
                    | {row.stock_code for row in positions}
                )
                unknown = {
                    row.stock_code for row in reservations if row.status == "unknown"
                }
                remaining = max(
                    Decimal(0),
                    budget.budget_yuan
                    - sum(
                        (Decimal(row.principal_yuan) for row in [*own, *positions]),
                        Decimal(0),
                    ),
                )
                ended = {
                    row.stock_code
                    for row in session.scalars(
                        select(TradeOrder).where(
                            TradeOrder.pool_id == task.target_id,
                            TradeOrder.batch_id == batch.batch_id,
                            TradeOrder.status.in_(("rejected", "cancelled")),
                        )
                    )
                }
                items: list[dict[str, Any]] = []
                eligible: list[dict[str, Any]] = []
                for candidate, result in zip(candidates, results, strict=True):
                    code = candidate["stock_code"]
                    item = {
                        "stock_code": code,
                        "status": "skipped",
                        "reason": "",
                        "allocation_yuan": None,
                        "quantity": None,
                        "price_yuan": None,
                        "principal_yuan": None,
                        "fee_yuan": None,
                        "reservation_id": None,
                    }
                    items.append(item)
                    if retry_stock is not None and code != retry_stock:
                        item["reason"] = "人工重试仅处理原候选。"
                    elif code in ended and code != retry_stock:
                        item["reason"] = "本批委托已明确结束，等待人工重试。"
                    elif result["status"] != "passed":
                        item["reason"] = "因子筛选未通过。"
                    elif code in occupied:
                        item["reason"] = "本股池已有持仓或未结束买入预占，不自动加仓。"
                    elif code in unknown:
                        item["reason"] = "该股票存在结果未知委托，全部股池等待核对。"
                    elif candidate["identity_validity"] != "valid":
                        item["reason"] = "候选来源证券映射尚未验收。"
                    elif configuration.sort != "source" and (
                        candidate["open_rise"]["value"] is None
                        or candidate["open_rise"]["validity"] != "valid"
                    ):
                        item["reason"] = "开盘涨幅缺失或来源语义未验收，无法排序。"
                    else:
                        eligible.append({"candidate": candidate, "item": item})
                if configuration.sort != "source":
                    eligible.sort(
                        key=lambda entry: (
                            Decimal(str(entry["candidate"]["open_rise"]["value"]))
                            * (-1 if configuration.sort == "open_rise_desc" else 1)
                        )
                    )
                snapshot = self._account()
                free_slots = max(0, (budget.slots or 0) - len(occupied))
                qualified: list[tuple[dict[str, Any], Quote, Decimal]] = []
                for entry in eligible:
                    item = entry["item"]
                    try:
                        if item["stock_code"] in snapshot.blocked_stocks:
                            raise SourceError(
                                "account_mismatch", "账户该股票归属差异尚未核对。"
                            )
                        quote = self.quotes.fetch(item["stock_code"])
                        price = self.buy_price(
                            quote, item["stock_code"], budget.buy_slippage_pct
                        )
                        item["quote"] = self._quote_view(quote)
                        qualified.append((item, quote, price))
                    except SourceError as exc:
                        item["reason"] = f"分配前资格检查：{exc}"
                allocation = (
                    (remaining / len(qualified) if qualified else Decimal(0))
                    if budget.allocation == "equal_cash"
                    else budget.budget_yuan / (budget.slots or 1)
                ).quantize(CENT, rounding=ROUND_FLOOR)
                prepared: list[tuple[dict[str, Any], Quote]] = []
                for item, quote, price in qualified:
                    item["allocation_yuan"] = money(allocation)
                    try:
                        quantity, principal, fee = self._quantity(
                            allocation, price, quote.board, budget
                        )
                        item.update(
                            quantity=quantity,
                            price_yuan=money(price),
                            principal_yuan=money(principal),
                            fee_yuan=money(fee),
                        )
                        prepared.append((item, quote))
                    except SourceError as exc:
                        item["reason"] = f"金额固定后数量检查：{exc}"
                if self.calendar.today() != current.day:
                    raise SourceError(
                        "date_mismatch", "计划准备完成时已跨日，不能预占旧日期动作。"
                    )
                snapshot = self._account()
                cash = snapshot.available_cash_yuan
                assert cash is not None
                cash -= sum(
                    (
                        Decimal(row.principal_yuan) + Decimal(row.fee_yuan)
                        for row in reservations
                    ),
                    Decimal(0),
                )
                for item, quote in prepared:
                    try:
                        self.buy_price(
                            quote, item["stock_code"], budget.buy_slippage_pct
                        )
                    except SourceError as exc:
                        item["reason"] = f"金额固定后行情复检：{exc}"
                        continue
                    principal, fee = (
                        Decimal(item["principal_yuan"]),
                        Decimal(item["fee_yuan"]),
                    )
                    if item["stock_code"] in snapshot.blocked_stocks:
                        item["reason"] = "账户该股票归属差异尚未核对。"
                    elif budget.allocation == "slots" and free_slots == 0:
                        item["reason"] = "股池槽位已满。"
                    elif principal > remaining:
                        item["reason"] = "股池剩余本金预算不足，不借用其他股池额度。"
                    elif principal + fee > cash:
                        item["reason"] = (
                            "账户可用现金不足，保留原金额和数量，不缩量或重新均分。"
                        )
                    else:
                        reservation_id = str(uuid4())
                        session.add(
                            BuyReservation(
                                reservation_id=reservation_id,
                                operation_id=task.operation_id,
                                pool_id=task.target_id,
                                stock_code=item["stock_code"],
                                quantity=item["quantity"],
                                principal_yuan=item["principal_yuan"],
                                fee_yuan=item["fee_yuan"],
                                status="pending_submit",
                                created_at=self.clock().isoformat(),
                            )
                        )
                        item.update(
                            status="reserved",
                            reason="计划已预占；尚未提交到终端。",
                            reservation_id=reservation_id,
                        )
                        cash -= principal + fee
                        remaining -= principal
                        free_slots -= 1
                ordered = [entry["item"] for entry in eligible] + [
                    item
                    for item in items
                    if item not in [entry["item"] for entry in eligible]
                ]
                session.add(
                    BuyPlan(
                        operation_id=task.operation_id,
                        pool_id=task.target_id,
                        batch_id=batch.batch_id,
                        screening_operation_id=screening.operation_id,
                        trading_date=task.requested_date,
                        configuration_version=task.configuration_version,
                        configuration_snapshot=task.configuration_snapshot,
                        items=json.dumps(ordered, ensure_ascii=False),
                        created_at=self.clock().isoformat(),
                    )
                )
                session.commit()
                task.batch_id, task.status = batch.batch_id, "completed"
                task.message = (
                    "买入计划已保存；预占不表示提交、受理或成交，提交前仍须重新校验。"
                )
        except ValidationError:
            task.status, task.error_code, task.message = (
                "blocked",
                "buy_configuration_invalid",
                "股池买入配置无效，请修正后重新筛选。",
            )
        except SourceError as exc:
            if exc.code in {"account_unavailable", "account_stale"}:
                with Session(self.engine) as session:
                    session.merge(
                        TradingPause(
                            scope="account",
                            message=str(exc),
                            updated_at=self.clock().isoformat(),
                        )
                    )
                    session.commit()
            task.status, task.error_code, task.message = "blocked", exc.code, str(exc)

    def buy_price(
        self, quote: Quote, stock_code: str, slippage_pct: Decimal
    ) -> Decimal:
        if self.safety is not None:
            self.safety.check()
        if quote.stock_code != stock_code or quote.board != stock_board(stock_code):
            raise SourceError("quote_identity_invalid", "报价证券身份与候选不一致。")
        if self.acceptance is not None:
            self.acceptance.check_market(quote.board)
        if not quote.market_accepted:
            raise SourceError("market_pending", "证券所属市场尚未验收。")
        if (
            quote.validity != "valid"
            or quote.source_trading_date != self.calendar.today()
            or quote.source_time is None
            or quote.source_time.tzinfo is None
            or quote.fetched_at.tzinfo is None
        ):
            raise SourceError(
                "quote_pending", quote.message or "行情源交易日期或有效性证据缺失。"
            )
        now = self.clock()
        if (
            not 0 <= self.monotonic() - quote.fetched_monotonic <= 5
            or not timedelta(0) <= now - quote.fetched_at <= timedelta(seconds=5)
            or not timedelta(0) <= now - quote.source_time <= timedelta(seconds=5)
        ):
            raise SourceError("quote_stale", "行情采集时间或源时刻过期、在未来或无效。")
        stage = trading_phase(now)
        source_stage = trading_phase(quote.source_time)
        if stage.pricing == "auction":
            raise SourceError(
                "auction_buy_unconfigured", "集合竞价买入尚无已决定价规则，不能发送。"
            )
        if (
            quote.tradable is not True
            or stage.pricing != "continuous"
            or source_stage.name != stage.name
            or quote.phase != "continuous"
        ):
            raise SourceError(
                "quote_phase_invalid",
                "当前阶段没有可用的连续竞价定价依据，或证券不可交易。",
            )
        prices = (quote.ask1, quote.lower_limit, quote.upper_limit)
        if (
            any(
                value is None or not value.is_finite() or value <= 0 for value in prices
            )
            or quote.tick != CENT
            or quote.price_unit != "元"
        ):
            raise SourceError(
                "quote_price_invalid", "卖一、价格档位或有效涨跌停边界缺失。"
            )
        ask, lower, upper = prices
        assert ask is not None and lower is not None and upper is not None
        if (
            lower > upper
            or any(value % CENT for value in (ask, lower, upper))
            or not lower <= ask <= upper
        ):
            raise SourceError(
                "quote_price_invalid", "卖一或涨跌停边界不符合合法价格范围与档位。"
            )
        adjusted = (ask * (1 + slippage_pct / 100)).quantize(
            CENT, rounding=ROUND_CEILING
        )
        return min(upper, max(lower, adjusted))

    @staticmethod
    def _quantity(
        allocation: Decimal, price: Decimal, board: str, config: BudgetConfiguration
    ) -> tuple[int, Decimal, Decimal]:
        minimum, step, maximum = {
            "main": (100, 100, 1000000),
            "chinext": (100, 100, 300000),
            "star": (200, 1, 100000),
            "beijing": (100, 1, 1000000),
        }[board]

        def fee(principal: Decimal) -> Decimal:
            return (
                max(config.minimum_commission_yuan, principal * config.commission_rate)
                + principal * config.transfer_rate
            ).quantize(CENT, rounding=ROUND_CEILING)

        low, high = 0, int(allocation / price) // step
        while low < high:
            middle = (low + high + 1) // 2
            principal = price * (middle * step)
            if principal + fee(principal) <= allocation:
                low = middle
            else:
                high = middle - 1
        quantity = low * step
        if quantity < minimum:
            raise SourceError(
                "quantity_below_minimum", f"扣除费用后不足最低申报数量 {minimum} 股。"
            )
        if quantity > maximum:
            raise SourceError(
                "quantity_above_maximum", f"数量超过单笔上限 {maximum} 股，不自动拆单。"
            )
        principal = price * quantity
        return quantity, principal, fee(principal)

    @staticmethod
    def _quote_view(quote: Quote) -> dict[str, Any]:
        return {
            "source": quote.source,
            "source_trading_date": quote.source_trading_date.isoformat()
            if quote.source_trading_date
            else None,
            "source_time": quote.source_time.isoformat() if quote.source_time else None,
            "fetched_at": quote.fetched_at.isoformat(),
            "fetched_monotonic": quote.fetched_monotonic,
            "ask1": str(quote.ask1),
            "lower_limit": str(quote.lower_limit),
            "upper_limit": str(quote.upper_limit),
            "tick": str(quote.tick),
            "board": quote.board,
            "message": quote.message,
        }
