from __future__ import annotations

from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from uuid import uuid4

from tradedag_sdk.data import AuctionResult, AuctionSession, BookLevel, Quote
from tradedag_sdk.types import BEIJING, Problem, Rejected, Security

from tradedag.kernel.rules import auction_at, auction_collect_at, continuous_session_start
from tradedag.kernel.tx import UnitOfWork, WriteTx

from ._sql import MarketCursor, cursor, save_cursor
from .models import MarketDemand, MarketUpdate
from .service import MarketRouter, MarketService


def _valid_side(levels: tuple[BookLevel, ...], *, bids: bool) -> bool:
    last = None
    for level in levels:
        if not (
            1 <= level.rank <= 5
            and level.price.is_finite()
            and level.price > 0
            and level.shares.is_finite()
            and level.shares >= 0
            and level.shares == level.shares.to_integral_value()
        ):
            return False
        if last and (level.rank <= last.rank or (level.price >= last.price if bids else level.price <= last.price)):
            return False
        last = level
    return True


def _book_problem(
    quote: Quote, now: datetime, state: MarketCursor, *, started_at: datetime | None = None
) -> Problem | None:
    stamp = quote.book_stamp
    if stamp is None or not (quote.bids or quote.asks):
        return next((p for p in quote.problems if p.field in {"bids", "asks"}), None) or Problem(
            "missing_input", "缺少有效五档盘口。", subject=quote.security
        )
    if not (_valid_side(quote.bids, bids=True) and _valid_side(quote.asks, bids=False)):
        return Problem("invalid", "盘口档位或价量无效。", subject=quote.security)
    if state.book and state.book.stamp and stamp.received_at < state.book.stamp.received_at:
        return Problem("invalid", "盘口采集时间倒退。", subject=quote.security)
    session_start = continuous_session_start(now)
    if started_at is not None and (session_start is None or stamp.received_at < session_start):
        return Problem("expired", "盘口不属于当前连续竞价时段。", subject=quote.security)
    if stamp.source_time is not None:
        if (
            stamp.source_time.tzinfo is None
            or stamp.source_time.astimezone(BEIJING).date() != stamp.trading_date
            or stamp.source_time > stamp.received_at
            or (session_start is not None and stamp.source_time < session_start)
            or now - stamp.source_time > timedelta(seconds=5)
        ):
            return Problem("expired", "盘口市场时间不在有效窗口。", subject=quote.security)
        if started_at is not None and stamp.source_time < started_at:
            return Problem("expired", "盘口市场时间早于工作台本次恢复时刻。", subject=quote.security)
        if state.source_time is not None and stamp.source_time < state.source_time:
            return Problem("invalid", "盘口市场时间倒退。", subject=quote.security)
    if stamp.sequence is not None and (
        type(stamp.sequence) is not int
        or stamp.sequence < 0
        or state.sequence is not None
        and stamp.sequence < state.sequence
    ):
        return Problem("invalid", "盘口序号无效或倒退。", subject=quote.security)
    return None


def _auction_problem(result: AuctionResult, at: datetime) -> Problem | None:
    if result.problem:
        return result.problem
    if result.price is None or result.shares is None:
        return Problem("missing_input", "缺少最终竞价价格或成交股数。", subject=result.security)
    if (
        not result.price.is_finite()
        or result.price <= 0
        or type(result.shares) is not int
        or result.shares < 0
        or result.stamp.received_at < at
        or result.stamp.source_time not in (None, at)
    ):
        return Problem("invalid", "最终竞价价量或时间无效。", subject=result.security)
    return None


class MarketUpdates:
    """
    工作台唯一的撮合行情调度入口，同一轮按证券和场次合并需求。
    """

    def __init__(self, market: MarketService | MarketRouter, db: UnitOfWork) -> None:
        self.market = market
        self.db = db
        self._started_at = market.clock.now()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="market-updates")
        self._pending: Future[None] | None = None
        self._demand: Callable[[datetime], Iterable[MarketDemand]] = lambda now: ()
        self._consume: Callable[[WriteTx, MarketUpdate], None] = lambda tx, update: None

    def bind(
        self,
        demand: Callable[[datetime], Iterable[MarketDemand]],
        consume: Callable[[WriteTx, MarketUpdate], None],
    ) -> None:
        """
        装配时绑定统一需求和消费入口。消费者在传入的短事务中复核委托并处理所有相关单元。
        """
        self._demand = demand
        self._consume = consume

    def latest(self, security: Security) -> MarketUpdate | None:
        """
        查询该证券最近一次调度结果，不主动采集。
        """
        with self.db.read() as tx:
            state = cursor(tx, security)
            return state.latest if state else None

    def tick(self, now: datetime) -> None:
        """
        仅为空闲采集器提交当前需求，跳过忙时轮次，避免排队回补。
        """
        if self._pending is not None:
            if not self._pending.done():
                return
            pending, self._pending = self._pending, None
            pending.result()
        merged: dict[tuple[Security, AuctionSession | None], MarketDemand] = {}
        for demand in self._demand(now):
            key = (demand.security, demand.session)
            if key not in merged or demand.effective_at < merged[key].effective_at:
                merged[key] = demand
        required = tuple(merged.values())
        if required:
            self._pending = self._pool.submit(self._collect, required, now.astimezone(BEIJING))

    def _collect(self, required: tuple[MarketDemand, ...], scheduled: datetime) -> None:
        if isinstance(self.market, MarketRouter):
            lease = self.market.pin()
            market = lease.value
        else:
            lease = None
            market = self.market
        try:
            self._collect_with_market(market, required, scheduled)
        finally:
            if lease is not None:
                lease.release()

    def _collect_with_market(
        self, market: MarketService, required: tuple[MarketDemand, ...], scheduled: datetime
    ) -> None:
        for demand in required:
            if demand.session is not None:
                self._collect_auction(market, demand, demand.session, scheduled)
                continue
            now = market.clock.now()
            cached = market.cached_quote(demand.security)
            quote = None
            problem = None
            try:
                quote = market.collect_quote(demand.security, now + timedelta(seconds=5))
                sec_facts = market.facts(demand.security, now + timedelta(seconds=5))
                if sec_facts.suspended is True:
                    problem = Problem("blocked", "证券处于停牌状态。", subject=demand.security)
                elif sec_facts.suspended is None:
                    problem = Problem("missing_input", "缺少证券停牌状态。", subject=demand.security)
            except Rejected as exc:
                problem = exc.problem
            with self.db.write() as tx:
                now = market.clock.now()
                state = cursor(tx, demand.security)
                stamp = quote.book_stamp if quote else None
                missing = MarketUpdate(demand.security, now, "unavailable", None, stamp)
                if (
                    state is None
                    or state.latest.observed_at.astimezone(BEIJING).date() != now.astimezone(BEIJING).date()
                ):
                    state = MarketCursor(missing, None, None, None)
                if (
                    cached
                    and cached.book_stamp
                    and cached.book_stamp.received_at <= demand.effective_at
                    and cached.book_stamp.trading_date == now.astimezone(BEIJING).date()
                    and (not state.book or state.book.observed_at < cached.book_stamp.received_at)
                    and not _book_problem(cached, cached.book_stamp.received_at, state)
                ):
                    baseline = MarketUpdate(
                        demand.security,
                        cached.book_stamp.received_at,
                        "duplicate",
                        None,
                        cached.book_stamp,
                        cached.bids,
                        cached.asks,
                    )
                    state = replace(
                        state,
                        book=baseline,
                        sequence=cached.book_stamp.sequence,
                        source_time=cached.book_stamp.source_time,
                    )
                if quote and problem is None:
                    problem = _book_problem(quote, now, state, started_at=self._started_at)
                if problem or stamp is None or quote is None:
                    update = replace(missing, problem=problem)
                    self._consume(tx, update)
                    save_cursor(tx, replace(state, latest=update))
                    continue
                prior = state.book
                sequence = state.sequence
                source_time = state.source_time
                same_sequence = stamp.sequence is not None and sequence is not None and stamp.sequence == sequence
                advanced = (
                    stamp.sequence is not None
                    and sequence is not None
                    and stamp.sequence > sequence
                    or not same_sequence
                    and stamp.source_time is not None
                    and source_time is not None
                    and stamp.source_time > source_time
                )
                repeated = (
                    prior is not None
                    and not advanced
                    and (
                        (quote.bids, quote.asks) == (prior.bids, prior.asks)
                        or stamp.sequence is not None
                        and stamp.sequence == sequence
                        or stamp.source_time is not None
                        and stamp.source_time == source_time
                    )
                )
                update = MarketUpdate(
                    demand.security,
                    market.clock.now(),
                    "duplicate" if repeated else "new",
                    prior.update_id if prior and repeated else uuid4().hex,
                    stamp,
                    quote.bids,
                    quote.asks,
                )
                if not repeated and not update.eligible_after(demand.effective_at):
                    update = replace(
                        update,
                        status="unavailable",
                        update_id=None,
                        problem=Problem("expired", "盘口未晚于委托生效时刻。", subject=demand.security),
                    )
                self._consume(tx, update)
                save_cursor(
                    tx,
                    replace(
                        state,
                        latest=update,
                        book=update,
                        sequence=stamp.sequence if stamp.sequence is not None else sequence,
                        source_time=stamp.source_time or source_time,
                    ),
                )

    def _collect_auction(
        self, market: MarketService, demand: MarketDemand, session: AuctionSession, scheduled: datetime
    ) -> None:
        now = market.clock.now().astimezone(BEIJING)
        at = auction_at(scheduled.date(), session)
        collect_at = auction_collect_at(scheduled.date(), session)
        if scheduled < collect_at:
            return
        security = demand.security
        with self.db.read() as tx:
            state = cursor(tx, security)
        if state is None or state.latest.observed_at.astimezone(BEIJING).date() != now.date():
            state = MarketCursor(MarketUpdate(security, now, "unavailable", None, None), None, None, None)
        prior = state.auctions.get(session)
        if prior:
            update = replace(prior, observed_at=now, status="duplicate")
        else:
            result = None
            try:
                deadline = collect_at + timedelta(seconds=15)
                if self._started_at > at or max(now, scheduled) >= deadline or demand.effective_at >= at:
                    raise Rejected(Problem("expired", "错过该场最终竞价，跳过撮合。", subject=security))
                result = market.auction(security, scheduled.date(), session, deadline)
                problem = _auction_problem(result, at)
            except Rejected as exc:
                problem = exc.problem
            update = MarketUpdate(
                security,
                market.clock.now(),
                "unavailable" if problem else "new",
                None if problem else f"{security.market}:{security.code}:{scheduled.date()}:{session}",
                result.stamp if result else None,
                auction=result,
                session=session,
                problem=problem,
            )
        with self.db.write() as tx:
            self._consume(tx, update)
            save_cursor(tx, replace(state, latest=update, auctions={**state.auctions, session: update}))

    def close(self) -> None:
        """
        在宿主关闭行情插件前停止并排空在途采集。
        """
        self._pool.shutdown()
