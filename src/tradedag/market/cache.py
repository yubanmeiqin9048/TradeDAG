from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from threading import TIMEOUT_MAX, Condition, Event, Lock
from time import monotonic

from tradedag_sdk.data import BookLevel, DragonBoard, LimitBasis, LimitEvent, Quote, SecurityFacts, Stamp
from tradedag_sdk.types import BEIJING, Clock, Problem, Rejected, Security

type Prices = tuple[Decimal | None, Decimal | None]

DEFAULT_MARKET_CAPACITY = 8192
DEFAULT_EVENT_DAYS_CAPACITY = 256

CAPITAL_FIELDS = frozenset({"circulating_shares", "total_shares"})
FINANCE_FIELDS = CAPITAL_FIELDS | {"listing_date"}
LIMIT_FIELDS = frozenset({"upper_limit", "lower_limit"})
DIRECTORY_FIELDS = frozenset(
    {"name", "industry", "blocks", "ordinary_a_share", "exchange_traded_etf", "t_plus_zero", "st"}
)
_LIMIT_NONE_CACHE_CUTOFF = time(9, 15)

_CORE_QUOTE_FIELDS = frozenset(
    {
        "last",
        "open",
        "previous_close",
        "change_rate",
        "high",
        "low",
        "volume_shares",
        "amount",
    }
)
_AUCTION_QUOTE_FIELDS = frozenset({"auction_amount"})
_AUCTION_UNMATCHED_FIELDS = frozenset({"auction_unmatched_amount", "auction_unmatched_ratio"})
_FLOW_QUOTE_FIELDS = frozenset({"main_net_inflow"})

_BOOK_PROBLEM_FIELDS = frozenset({"bids", "asks", "book", "book_stamp"})
_AUCTION_PROBLEM_FIELDS = frozenset({"auction_amount"})
_AUCTION_UNMATCHED_PROBLEM_FIELDS = frozenset({"auction_unmatched_amount", "auction_unmatched_ratio"})
_FLOW_PROBLEM_FIELDS = frozenset({"main_net_inflow", "flow_stamp"})
_NON_CORE_PROBLEM_FIELDS = (
    _BOOK_PROBLEM_FIELDS | _AUCTION_PROBLEM_FIELDS | _AUCTION_UNMATCHED_PROBLEM_FIELDS | _FLOW_PROBLEM_FIELDS
)


class LruCache[K, V]:
    """
    线程安全的按需淘汰缓存；支持条目上限与可选权重上限，淘汰引用不改写已交付数据。
    """

    def __init__(
        self,
        capacity: int = 128,
        *,
        max_weight: int | None = None,
        weight: Callable[[V], int] | None = None,
    ) -> None:
        self._lock = Lock()
        self._values: OrderedDict[K, V] = OrderedDict()
        self._capacity = capacity
        self._max_weight = max_weight
        self._weight = weight or (lambda value: 1)
        self._total_weight = 0

    def get(self, key: K) -> V | None:
        """
        命中时提升使用次序并返回缓存值，未命中返回 None。
        """
        with self._lock:
            if key in self._values:
                self._values.move_to_end(key)
                return self._values[key]
            return None

    def put(self, key: K, value: V) -> None:
        """
        写入缓存并按条目数与权重上限淘汰最久未用项；超过总权重上限的单项不保留。
        """
        with self._lock:
            self._put_locked(key, value)

    def update(self, key: K, merge: Callable[[V | None], V | None]) -> V | None:
        """
        在锁内原子读取当前值并写入合并结果；回调返回 None 时移除原键。
        """
        with self._lock:
            current = self._values.get(key)
            updated = merge(current)
            if updated is None:
                if key in self._values:
                    self._total_weight -= self._weight(self._values.pop(key))
                return None
            self._put_locked(key, updated)
            return updated

    def pop(self, key: K) -> V | None:
        """
        移除并返回指定键的缓存值，不存在时返回 None。
        """
        with self._lock:
            if key not in self._values:
                return None
            removed = self._values.pop(key)
            self._total_weight -= self._weight(removed)
            return removed

    def clear(self) -> None:
        """
        清空全部缓存条目与权重计数。
        """
        with self._lock:
            self._values.clear()
            self._total_weight = 0

    def _put_locked(self, key: K, value: V) -> None:
        if key in self._values:
            self._total_weight -= self._weight(self._values.pop(key))
        size = self._weight(value)
        if self._max_weight is not None and size > self._max_weight:
            return
        self._values[key] = value
        self._total_weight += size
        self._values.move_to_end(key)
        while len(self._values) > self._capacity or (
            self._max_weight is not None and self._total_weight > self._max_weight
        ):
            _, removed = self._values.popitem(last=False)
            self._total_weight -= self._weight(removed)


class SingleFlight[K, V]:
    """
    同键并发请求单飞合并器；首个调用执行加载，其余并发调用共享本次结果或异常。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._in_flight: dict[K, Future[V]] = {}

    def run(self, key: K, loader: Callable[[], V]) -> V:
        """
        同键并发到达时只执行一次 loader；失败不缓存，后续请求重新尝试。
        """
        with self._lock:
            existing = self._in_flight.get(key)
            if existing is None:
                future: Future[V] = Future()
                self._in_flight[key] = future
                leader = True
            else:
                future = existing
                leader = False
        if not leader:
            return future.result()
        try:
            value = loader()
        except BaseException as exc:
            with self._lock:
                self._in_flight.pop(key, None)
            future.set_exception(exc)
            raise
        with self._lock:
            self._in_flight.pop(key, None)
        future.set_result(value)
        return value


class KeyedCoalescer[K]:
    """
    带独立截止约束的按键在途合并器；支持单键互斥填充与多键无死锁分片认领。
    """

    def __init__(self, *, timeout_message: str = "等待相同请求已截止。") -> None:
        self._condition = Condition()
        self._pending: dict[K, Event] = {}
        self._timeout_message = timeout_message

    def _remaining(self, clock: Clock, deadline: datetime) -> float:
        left = (deadline - clock.now()).total_seconds()
        if left <= 0:
            raise Rejected(Problem("timeout", "数据读取已截止。"))
        return left

    @contextmanager
    def acquire(self, key: K, clock: Clock, deadline: datetime) -> Generator[None]:
        """
        同一键只允许一个读取者填充缓存；等待者按各自截止时刻复查缓存，不继承前次失败。
        """
        end = monotonic() + self._remaining(clock, deadline)
        while True:
            with self._condition:
                pending = self._pending.get(key)
                if pending is None:
                    self._pending[key] = Event()
                    break
            wait_for = min(TIMEOUT_MAX, self._remaining(clock, deadline), end - monotonic())
            if wait_for <= 0 or not pending.wait(wait_for):
                raise Rejected(Problem("timeout", self._timeout_message))
        try:
            self._remaining(clock, deadline)
            yield
        finally:
            with self._condition:
                self._pending.pop(key).set()

    def claim_available(self, keys: Sequence[K]) -> tuple[tuple[K, ...], list[Event], Event | None]:
        """
        原子认领当前空闲的全部键并返回已在途键的等待事件；调用方应在释放已认领键后再等待。
        """
        claimed: list[K] = []
        waiting_events: list[Event] = []
        seen_events: set[int] = set()
        batch_event = Event()
        with self._condition:
            for key in keys:
                pending = self._pending.get(key)
                if pending is None:
                    self._pending[key] = batch_event
                    claimed.append(key)
                elif id(pending) not in seen_events:
                    seen_events.add(id(pending))
                    waiting_events.append(pending)
        return tuple(claimed), waiting_events, (batch_event if claimed else None)

    def release(self, keys: Sequence[K], batch_event: Event | None) -> None:
        """
        释放本次分片认领的全部键并唤醒等待者。
        """
        if not keys or batch_event is None:
            return
        with self._condition:
            for key in keys:
                if self._pending.get(key) is batch_event:
                    self._pending.pop(key, None)
            batch_event.set()

    def wait_all(self, events: Sequence[Event], clock: Clock, deadline: datetime) -> None:
        """
        在未持有任何在途键的前提下等待目标事件结束，独立受调用方截止时刻约束。
        """
        if not events:
            return
        end = monotonic() + self._remaining(clock, deadline)
        for pending in events:
            wait_for = min(TIMEOUT_MAX, self._remaining(clock, deadline), end - monotonic())
            if wait_for <= 0 or not pending.wait(wait_for):
                raise Rejected(Problem("timeout", self._timeout_message))


def fresh(clock: Clock, evidence: Stamp) -> bool:
    """
    同一北京自然日成功接收至消费最多五秒，含等号。
    """
    now = clock.now()
    return (
        evidence.trading_date == now.astimezone(BEIJING).date()
        and 0 <= (now - evidence.received_at).total_seconds() <= 5
    )


def _identity(security: Security) -> Security:
    return Security(security.market, security.code)


def _merge_problems(*groups: tuple[Problem, ...]) -> tuple[Problem, ...]:
    merged: list[Problem] = []
    seen: set[Problem] = set()
    for group in groups:
        for item in group:
            if item not in seen:
                seen.add(item)
                merged.append(item)
    return tuple(merged)


@dataclass(frozen=True)
class _AuctionSlice:
    amount: Decimal | None
    stamp: Stamp
    problems: tuple[Problem, ...]


@dataclass(frozen=True)
class _AuctionUnmatchedSlice:
    unmatched_amount: Decimal | None
    unmatched_ratio: Decimal | None
    fields: frozenset[str]
    stamp: Stamp
    problems: tuple[Problem, ...]


@dataclass(frozen=True)
class _BookSlice:
    bids: tuple[BookLevel, ...]
    asks: tuple[BookLevel, ...]
    stamp: Stamp
    problems: tuple[Problem, ...]


@dataclass(frozen=True)
class _FlowSlice:
    main_net_inflow: Decimal | None
    stamp: Stamp | None
    fresh_stamp: Stamp
    problems: tuple[Problem, ...]


@dataclass(frozen=True)
class _QuoteSlot:
    core: Quote | None = None
    core_fields: frozenset[str] = frozenset()
    core_problems: tuple[Problem, ...] = ()
    auction: _AuctionSlice | None = None
    auction_unmatched: _AuctionUnmatchedSlice | None = None
    book: _BookSlice | None = None
    flow: _FlowSlice | None = None
    last_book_quote: Quote | None = None


@dataclass(frozen=True)
class _FactsSlot:
    live: SecurityFacts | None = None
    directory_day: date | None = None
    directory_stamp: Stamp | None = None
    name: str | None = None
    ordinary_a_share: bool | None = None
    exchange_traded_etf: bool | None = None
    t_plus_zero: bool | None = None
    st: bool | None = None
    industry: str | None = None
    blocks: frozenset[str] | None = None
    suspended: bool | None = None
    suspended_stamp: Stamp | None = None
    limits_day: date | None = None
    limits_stamp: Stamp | None = None
    limits_fields: frozenset[str] = frozenset()
    upper_limit: Decimal | None = None
    lower_limit: Decimal | None = None
    finance_day: date | None = None
    finance_stamp: Stamp | None = None
    finance_fields: frozenset[str] = frozenset()
    circulating_shares: Decimal | None = None
    total_shares: Decimal | None = None
    listing_date: date | None = None
    last_assembled: tuple[frozenset[str], SecurityFacts] | None = None


def _merge_directory(prev: _FactsSlot, facts: SecurityFacts, day: date, fields: frozenset[str]) -> _FactsSlot:
    directory = prev if prev.directory_day == day else _FactsSlot()
    if facts.stamp.trading_date != day or not fields & DIRECTORY_FIELDS:
        return directory
    return replace(
        directory,
        directory_day=day,
        directory_stamp=facts.stamp,
        name=facts.security.name if "name" in fields else directory.name,
        industry=facts.industry if "industry" in fields else directory.industry,
        blocks=facts.blocks if "blocks" in fields else directory.blocks,
        ordinary_a_share=facts.ordinary_a_share if facts.ordinary_a_share is not None else directory.ordinary_a_share,
        exchange_traded_etf=facts.exchange_traded_etf
        if facts.exchange_traded_etf is not None
        else directory.exchange_traded_etf,
        t_plus_zero=facts.t_plus_zero if facts.t_plus_zero is not None else directory.t_plus_zero,
        st=facts.st if "st" in fields and facts.st is not None else directory.st,
    )


@dataclass(frozen=True)
class CachedLimitDay:
    """
    已收盘交易日的全市场原生逐日涨停事件缓存条目。
    """

    trading_date: date
    stamp: Stamp
    complete: bool
    events: tuple[LimitEvent, ...]


@dataclass(frozen=True)
class CachedClosingLimit:
    """
    单只证券在指定已收盘交易日的收盘封板补算缓存条目；无法确认收盘状态时 `event` 与 `basis` 为 None。
    """

    stamp: Stamp
    event: LimitEvent | None = None
    basis: LimitBasis | None = None

    @property
    def resolvable(self) -> bool:
        """
        返回该缓存条目是否包含可确认的收盘封板事件与依据。
        """
        return self.event is not None and self.basis is not None


class MarketCache:
    """
    宿主持有的统一行情缓存模块：按证券无损合并报价与辅助事实字段组，固定当日开昨收，并按日复用已收盘事件。
    """

    def __init__(
        self,
        clock: Clock,
        *,
        capacity: int = DEFAULT_MARKET_CAPACITY,
        event_days_capacity: int = DEFAULT_EVENT_DAYS_CAPACITY,
    ) -> None:
        self._clock = clock
        self._quotes = LruCache[Security, _QuoteSlot](capacity)
        self._fixed = LruCache[tuple[Security, date], Prices](capacity)
        self._facts = LruCache[Security, _FactsSlot](capacity)
        self._boards = LruCache[date, DragonBoard](event_days_capacity)
        self._limit_days = LruCache[date, CachedLimitDay](event_days_capacity)
        self._closing_limits = LruCache[tuple[Security, date], CachedClosingLimit](capacity)

    def _today(self) -> date:
        return self._clock.now().astimezone(BEIJING).date()

    def pinned_prices(self, security: Security, day: date) -> Prices:
        """
        读取指定证券在当日已固定的 `(开盘价, 有效昨收参考价)`；未固定时返回 `(None, None)`。
        """
        return self._fixed.get((_identity(security), day)) or (None, None)

    def pin_prices(
        self,
        security: Security,
        day: date,
        open_price: Decimal | None,
        previous_close: Decimal | None,
    ) -> None:
        """
        按当日固定开盘价与有效昨收参考价，保留已有非空值不被后续空值覆盖。
        """
        key = (_identity(security), day)

        def merge(current: Prices | None) -> Prices:
            prev_open, prev_close = current or (None, None)
            return (prev_open or open_price, prev_close or previous_close)

        self._fixed.update(key, merge)

    def cached_book_quote(self, security: Security) -> Quote | None:
        """
        返回最近一次带盘口读取的报价快照（允许过期），仅供模拟撮合提交前盘口判断使用。
        """
        slot = self._quotes.get(_identity(security))
        return slot.last_book_quote if slot is not None else None

    def fresh_book_quote(self, security: Security, *, exclude: Quote | None = None) -> Quote | None:
        """
        仅当报价与盘口均在五秒新鲜度内且不为被排除旧快照时返回缓存报价。
        """
        slot = self._quotes.get(_identity(security))
        cached = slot.last_book_quote if slot is not None else None
        if (
            cached is not None
            and cached is not exclude
            and cached.book_stamp is not None
            and fresh(self._clock, cached.stamp)
            and fresh(self._clock, cached.book_stamp)
        ):
            return cached
        return None

    def store_book_quote(self, security: Security, quote: Quote) -> None:
        """
        写入单股报价与五档盘口，同时固定当日开昨收并保留仍新鲜的资金流与竞价字段组。
        """
        self.pin_prices(security, quote.stamp.trading_date, quote.open, quote.previous_close)
        ident = _identity(security)
        core_problems = tuple(p for p in quote.problems if p.field not in _NON_CORE_PROBLEM_FIELDS)
        book_problems = tuple(p for p in quote.problems if p.field in _BOOK_PROBLEM_FIELDS)

        def merge(current: _QuoteSlot | None) -> _QuoteSlot:
            prev = current or _QuoteSlot()
            book = (
                _BookSlice(quote.bids, quote.asks, quote.book_stamp, book_problems)
                if quote.book_stamp is not None
                else prev.book
            )
            auction = prev.auction if prev.auction and fresh(self._clock, prev.auction.stamp) else None
            auction_unmatched = (
                prev.auction_unmatched
                if prev.auction_unmatched and fresh(self._clock, prev.auction_unmatched.stamp)
                else None
            )
            flow = prev.flow if prev.flow and fresh(self._clock, prev.flow.fresh_stamp) else None
            return _QuoteSlot(
                core=quote,
                core_fields=_CORE_QUOTE_FIELDS | {"iopv"}
                if quote.iopv is not None or any(p.field == "iopv" for p in quote.problems)
                else _CORE_QUOTE_FIELDS,
                core_problems=core_problems,
                auction=auction,
                auction_unmatched=auction_unmatched,
                book=book,
                flow=flow,
                last_book_quote=quote,
            )

        self._quotes.update(ident, merge)

    def lookup_quote_many(self, security: Security, requested_fields: frozenset[str]) -> Quote | None:
        """
        按字段组新鲜度检查并装配批量报价缓存；仅所有请求字段组均新鲜命中时返回。
        """
        slot = self._quotes.get(_identity(security))
        if slot is None:
            return None
        need_core = requested_fields - _AUCTION_QUOTE_FIELDS - _AUCTION_UNMATCHED_FIELDS - _FLOW_QUOTE_FIELDS
        need_auction = requested_fields & _AUCTION_QUOTE_FIELDS
        need_unmatched = requested_fields & _AUCTION_UNMATCHED_FIELDS
        need_flow = requested_fields & _FLOW_QUOTE_FIELDS

        core_fresh = slot.core is not None and fresh(self._clock, slot.core.stamp)
        auction_fresh = slot.auction is not None and fresh(self._clock, slot.auction.stamp)
        unmatched_fresh = slot.auction_unmatched is not None and fresh(self._clock, slot.auction_unmatched.stamp)
        flow_fresh = slot.flow is not None and fresh(self._clock, slot.flow.fresh_stamp)

        if not requested_fields:
            return slot.core if core_fresh else None
        if need_core and not (core_fresh and need_core <= slot.core_fields):
            return None
        if need_auction and not auction_fresh:
            return None
        if need_unmatched and not (
            unmatched_fresh and slot.auction_unmatched is not None and need_unmatched <= slot.auction_unmatched.fields
        ):
            return None
        if need_flow and not flow_fresh:
            return None

        if slot.core is not None and core_fresh:
            base = slot.core
            need_auction_patch = (
                bool(need_auction)
                and slot.auction is not None
                and (
                    base.auction_amount != slot.auction.amount
                    or any(p not in base.problems for p in slot.auction.problems)
                )
            )
            need_unmatched_patch = (
                bool(need_unmatched)
                and slot.auction_unmatched is not None
                and (
                    base.auction_unmatched_amount != slot.auction_unmatched.unmatched_amount
                    or base.auction_unmatched_ratio != slot.auction_unmatched.unmatched_ratio
                    or any(p not in base.problems for p in slot.auction_unmatched.problems)
                )
            )
            need_flow_patch = (
                bool(need_flow)
                and slot.flow is not None
                and (
                    base.main_net_inflow != slot.flow.main_net_inflow
                    or base.flow_stamp != slot.flow.stamp
                    or any(p not in base.problems for p in slot.flow.problems)
                )
            )
            if not need_auction_patch and not need_unmatched_patch and not need_flow_patch:
                return base
            auction = slot.auction if auction_fresh else None
            unmatched = slot.auction_unmatched if unmatched_fresh else None
            flow = slot.flow if flow_fresh else None
            book_problems = slot.book.problems if slot.book and fresh(self._clock, slot.book.stamp) else ()
            return replace(
                base,
                auction_amount=auction.amount if auction is not None else base.auction_amount,
                auction_unmatched_amount=(
                    unmatched.unmatched_amount if unmatched is not None else base.auction_unmatched_amount
                ),
                auction_unmatched_ratio=(
                    unmatched.unmatched_ratio if unmatched is not None else base.auction_unmatched_ratio
                ),
                main_net_inflow=flow.main_net_inflow if flow is not None else base.main_net_inflow,
                flow_stamp=flow.stamp if flow is not None else base.flow_stamp,
                problems=_merge_problems(
                    slot.core_problems,
                    book_problems,
                    auction.problems if auction is not None else (),
                    unmatched.problems if unmatched is not None else (),
                    flow.problems if flow is not None else (),
                ),
            )

        anchor_stamp = (
            slot.auction.stamp
            if auction_fresh and slot.auction is not None
            else slot.auction_unmatched.stamp
            if unmatched_fresh and slot.auction_unmatched is not None
            else slot.flow.fresh_stamp
            if flow_fresh and slot.flow is not None
            else None
        )
        assert anchor_stamp is not None
        auction = slot.auction if auction_fresh else None
        unmatched = slot.auction_unmatched if unmatched_fresh else None
        flow = slot.flow if flow_fresh else None
        return Quote(
            security=_identity(security),
            stamp=anchor_stamp,
            last=None,
            open=None,
            previous_close=None,
            change_rate=None,
            bids=(),
            asks=(),
            book_stamp=None,
            high=None,
            volume_shares=None,
            amount=None,
            low=None,
            problems=_merge_problems(
                auction.problems if auction is not None else (),
                unmatched.problems if unmatched is not None else (),
                flow.problems if flow is not None else (),
            ),
            auction_amount=auction.amount if auction is not None else None,
            main_net_inflow=flow.main_net_inflow if flow is not None else None,
            flow_stamp=flow.stamp if flow is not None else None,
            auction_unmatched_amount=unmatched.unmatched_amount if unmatched is not None else None,
            auction_unmatched_ratio=unmatched.unmatched_ratio if unmatched is not None else None,
        )

    def store_factor_quote(self, security: Security, quote: Quote, requested_fields: frozenset[str]) -> None:
        """
        将批量因子报价按字段组无损合并写入缓存，不覆写仍新鲜的五档盘口或其他正交字段组。
        """
        self.pin_prices(security, quote.stamp.trading_date, quote.open, quote.previous_close)
        if not fresh(self._clock, quote.stamp):
            return
        ident = _identity(security)
        got_core = requested_fields - _AUCTION_QUOTE_FIELDS - _AUCTION_UNMATCHED_FIELDS - _FLOW_QUOTE_FIELDS
        got_auction = requested_fields & _AUCTION_QUOTE_FIELDS
        got_unmatched = requested_fields & _AUCTION_UNMATCHED_FIELDS
        got_flow = requested_fields & _FLOW_QUOTE_FIELDS

        core_problems = tuple(p for p in quote.problems if p.field not in _NON_CORE_PROBLEM_FIELDS)
        auction_problems = tuple(p for p in quote.problems if p.field in _AUCTION_PROBLEM_FIELDS)
        unmatched_problems = tuple(p for p in quote.problems if p.field in _AUCTION_UNMATCHED_PROBLEM_FIELDS)
        flow_problems = tuple(p for p in quote.problems if p.field in _FLOW_PROBLEM_FIELDS)

        def merge(current: _QuoteSlot | None) -> _QuoteSlot:
            prev = current or _QuoteSlot()
            core = prev.core if prev.core and fresh(self._clock, prev.core.stamp) else None
            core_fields = prev.core_fields if core is not None else frozenset()
            prev_core_problems = prev.core_problems if core is not None else ()
            if got_core or not requested_fields:
                core = quote
                core_fields = got_core
                prev_core_problems = core_problems

            auction = prev.auction if prev.auction and fresh(self._clock, prev.auction.stamp) else None
            if got_auction:
                auction = _AuctionSlice(quote.auction_amount, quote.stamp, auction_problems)

            auction_unmatched = (
                prev.auction_unmatched
                if prev.auction_unmatched and fresh(self._clock, prev.auction_unmatched.stamp)
                else None
            )
            if got_unmatched:
                if auction_unmatched is None:
                    auction_unmatched = _AuctionUnmatchedSlice(
                        quote.auction_unmatched_amount,
                        quote.auction_unmatched_ratio,
                        got_unmatched,
                        quote.stamp,
                        unmatched_problems,
                    )
                else:
                    merged_amount = (
                        quote.auction_unmatched_amount
                        if "auction_unmatched_amount" in got_unmatched
                        else auction_unmatched.unmatched_amount
                    )
                    merged_ratio = (
                        quote.auction_unmatched_ratio
                        if "auction_unmatched_ratio" in got_unmatched
                        else auction_unmatched.unmatched_ratio
                    )
                    kept_problems = tuple(p for p in auction_unmatched.problems if p.field not in got_unmatched)
                    merged_stamp = (
                        quote.stamp
                        if got_unmatched >= auction_unmatched.fields
                        else min(auction_unmatched.stamp, quote.stamp, key=lambda s: s.received_at)
                    )
                    auction_unmatched = _AuctionUnmatchedSlice(
                        merged_amount,
                        merged_ratio,
                        auction_unmatched.fields | got_unmatched,
                        merged_stamp,
                        _merge_problems(kept_problems, unmatched_problems),
                    )

            flow = prev.flow if prev.flow and fresh(self._clock, prev.flow.fresh_stamp) else None
            if got_flow:
                if quote.flow_stamp is not None and fresh(self._clock, quote.flow_stamp):
                    flow = _FlowSlice(quote.main_net_inflow, quote.flow_stamp, quote.flow_stamp, flow_problems)
                elif quote.flow_stamp is None and (flow_problems or quote.main_net_inflow is None):
                    flow = _FlowSlice(None, None, quote.stamp, flow_problems)

            return _QuoteSlot(
                core=core,
                core_fields=core_fields,
                core_problems=prev_core_problems,
                auction=auction,
                auction_unmatched=auction_unmatched,
                book=prev.book,
                flow=flow,
                last_book_quote=prev.last_book_quote,
            )

        self._quotes.update(ident, merge)

    def fresh_facts(self, security: Security, *, financial: bool) -> SecurityFacts | None:
        """
        读取单股五秒实时状态；需要财务字段时同时验证当日股本字段已齐全。
        """
        slot = self._facts.get(_identity(security))
        if slot is None or slot.live is None or not fresh(self._clock, slot.live.stamp):
            return None
        if slot.live.problems:
            return None
        if not financial:
            return slot.live
        day = self._today()
        if slot.live.finance_stamp is not None and slot.live.finance_stamp.trading_date == day:
            return slot.live
        if slot.finance_day == day and slot.finance_stamp is not None and slot.finance_fields >= CAPITAL_FIELDS:
            return replace(
                slot.live,
                circulating_shares=slot.circulating_shares,
                total_shares=slot.total_shares,
                finance_stamp=slot.finance_stamp,
                listing_date=slot.listing_date,
            )
        return None

    def store_live_facts(
        self,
        security: Security,
        fetched: SecurityFacts,
        fetched_fields: frozenset[str],
        requested_fields: frozenset[str],
    ) -> SecurityFacts:
        """
        按字段差量合并单股实时辅助事实，并将无字段级故障的当日目录、涨跌停与股本无损写入槽位。
        """
        merged = self._merge_facts_slot(
            security,
            fetched,
            fetched_fields,
            requested_fields,
            update_live=True,
        )
        return merged

    def lookup_facts_many(
        self, security: Security, requested_fields: frozenset[str]
    ) -> tuple[SecurityFacts | None, frozenset[str]]:
        """
        检查批量辅助事实当日缓存命中情况，返回 `(命中视图或 None, 缺失字段集合)`。
        """
        day = self._today()
        slot = self._facts.get(_identity(security))
        missing = {
            field
            for field in requested_fields & DIRECTORY_FIELDS
            if slot is None or slot.directory_day != day or getattr(slot, field) is None
        }
        if "suspended" in requested_fields and (
            slot is None
            or slot.suspended is None
            or slot.suspended_stamp is None
            or not fresh(self._clock, slot.suspended_stamp)
        ):
            missing.add("suspended")
        req_limits = requested_fields & LIMIT_FIELDS
        if req_limits:
            if slot is None or slot.limits_day != day or slot.limits_stamp is None:
                missing.update(req_limits)
            else:
                missing.update(req_limits - slot.limits_fields)
        missing.update(requested_fields - DIRECTORY_FIELDS - LIMIT_FIELDS - FINANCE_FIELDS - {"suspended"})
        req_fin = requested_fields & FINANCE_FIELDS
        if req_fin:
            if slot is None or slot.finance_day != day or slot.finance_stamp is None:
                missing.update(req_fin)
            else:
                missing.update(req_fin - slot.finance_fields)
        if missing:
            return None, frozenset(missing)
        assert slot is not None
        if slot.last_assembled is not None:
            cached_fields, cached_obj = slot.last_assembled
            susp_stale = cached_obj.suspended is not None and (
                slot.suspended_stamp is None or not fresh(self._clock, slot.suspended_stamp)
            )
            if (
                not susp_stale
                and not cached_obj.problems
                and requested_fields <= cached_fields
                and cached_obj.stamp.trading_date == day
                and ("suspended" not in requested_fields or fresh(self._clock, cached_obj.stamp))
            ):
                return cached_obj, frozenset()
        return (
            self._assemble_batch_facts(
                _identity(security),
                slot,
                day,
                requested_fields=requested_fields,
            ),
            frozenset(),
        )

    def store_batch_facts(
        self,
        security: Security,
        fetched: SecurityFacts,
        fetched_fields: frozenset[str],
        requested_fields: frozenset[str],
    ) -> SecurityFacts:
        """
        按拉取到的字段子集无损合并当日目录、涨跌停与股本财务事实，并返回合并后的完整视图。
        """
        return self._merge_facts_slot(
            security,
            fetched,
            fetched_fields,
            requested_fields,
            update_live=False,
        )

    def _merge_facts_slot(
        self,
        security: Security,
        fetched: SecurityFacts,
        fetched_fields: frozenset[str],
        requested_fields: frozenset[str],
        *,
        update_live: bool,
    ) -> SecurityFacts:
        ident = _identity(security)
        day = self._today()
        got_fin = fetched_fields & FINANCE_FIELDS
        got_limits = fetched_fields & LIMIT_FIELDS
        has_unscoped_problem = any(p.field is None for p in fetched.problems)
        problem_fields = (
            fetched_fields if has_unscoped_problem else {p.field for p in fetched.problems if p.field is not None}
        )
        merged_result: list[SecurityFacts] = []

        def merge(current: _FactsSlot | None) -> _FactsSlot:
            prev = current or _FactsSlot()
            directory = _merge_directory(prev, fetched, day, fetched_fields - problem_fields)

            limits_same = prev.limits_day == day
            limits_day = day if limits_same else None
            limits_stamp = prev.limits_stamp if limits_same else None
            limits_fields = prev.limits_fields if limits_same else frozenset()
            upper_limit = prev.upper_limit if limits_same else None
            lower_limit = prev.lower_limit if limits_same else None
            if got_limits and fetched.stamp.trading_date == day:
                allow_none = fetched.stamp.received_at.astimezone(BEIJING).time() >= _LIMIT_NONE_CACHE_CUTOFF and not (
                    problem_fields & LIMIT_FIELDS
                )
                newly_covered: set[str] = set()
                if "upper_limit" in got_limits and "upper_limit" not in problem_fields:
                    upper_limit = fetched.upper_limit
                    if upper_limit is not None or allow_none:
                        newly_covered.add("upper_limit")
                if "lower_limit" in got_limits and "lower_limit" not in problem_fields:
                    lower_limit = fetched.lower_limit
                    if lower_limit is not None or allow_none:
                        newly_covered.add("lower_limit")
                if newly_covered:
                    limits_day = day
                    limits_stamp = fetched.stamp
                    limits_fields = limits_fields | frozenset(newly_covered)

            fin_same = prev.finance_day == day
            fin_day = day if fin_same else None
            fin_stamp = prev.finance_stamp if fin_same else None
            fin_fields = prev.finance_fields if fin_same else frozenset()
            circ = prev.circulating_shares if fin_same else None
            total = prev.total_shares if fin_same else None
            listing = prev.listing_date if fin_same else None
            if got_fin and fetched.finance_stamp is not None and fetched.finance_stamp.trading_date == day:
                clean_fin = got_fin - problem_fields
                if clean_fin:
                    fin_day = day
                    fin_stamp = fetched.finance_stamp
                    fin_fields = fin_fields | clean_fin
                    if "circulating_shares" in clean_fin:
                        circ = fetched.circulating_shares
                    if "total_shares" in clean_fin:
                        total = fetched.total_shares
                    if "listing_date" in clean_fin:
                        listing = fetched.listing_date

            suspended = prev.suspended
            suspended_stamp = prev.suspended_stamp
            if "suspended" in fetched_fields:
                if "suspended" not in problem_fields and fresh(self._clock, fetched.stamp):
                    suspended = fetched.suspended
                    suspended_stamp = fetched.stamp
                else:
                    suspended = None
                    suspended_stamp = None

            next_slot = replace(
                directory,
                live=prev.live,
                suspended=suspended,
                suspended_stamp=suspended_stamp,
                limits_day=limits_day,
                limits_stamp=limits_stamp,
                limits_fields=limits_fields,
                upper_limit=upper_limit,
                lower_limit=lower_limit,
                finance_day=fin_day,
                finance_stamp=fin_stamp,
                finance_fields=fin_fields,
                circulating_shares=circ,
                total_shares=total,
                listing_date=listing,
            )
            assembled = self._assemble_batch_facts(
                ident,
                next_slot,
                day,
                requested_fields=requested_fields,
                fallback_stamp=fetched.stamp,
                problems=fetched.problems,
                override_suspended=(
                    fetched.suspended
                    if "suspended" in fetched_fields and not fresh(self._clock, fetched.stamp)
                    else None
                ),
                use_fetched_stamp_for_live=(
                    update_live and "suspended" in fetched_fields and not fresh(self._clock, fetched.stamp)
                ),
            )
            covered = (
                fin_fields
                | limits_fields
                | {field for field in DIRECTORY_FIELDS if getattr(directory, field) is not None}
            )
            if suspended is not None and suspended_stamp is not None and fresh(self._clock, suspended_stamp):
                covered = covered | {"suspended"}
            merged_result.append(assembled)
            live_entry = (
                (assembled if not assembled.problems and fresh(self._clock, assembled.stamp) else None)
                if update_live
                else prev.live
            )
            last_assembled = None if assembled.problems else (covered | (requested_fields - problem_fields), assembled)
            return replace(next_slot, live=live_entry, last_assembled=last_assembled)

        self._facts.update(ident, merge)
        return merged_result[0] if merged_result else fetched

    def _assemble_batch_facts(
        self,
        ident: Security,
        slot: _FactsSlot,
        day: date,
        *,
        requested_fields: frozenset[str] = frozenset(),
        fallback_stamp: Stamp | None = None,
        problems: tuple[Problem, ...] = (),
        override_suspended: bool | None = None,
        use_fetched_stamp_for_live: bool = False,
    ) -> SecurityFacts:
        dir_ok = slot.directory_day == day
        limits_ok = slot.limits_day == day
        fin_ok = slot.finance_day == day
        susp_ok = slot.suspended_stamp is not None and fresh(self._clock, slot.suspended_stamp)
        if use_fetched_stamp_for_live and fallback_stamp is not None:
            stamp = fallback_stamp
        elif "suspended" in requested_fields and susp_ok:
            stamp = slot.suspended_stamp
        else:
            stamp = (
                (slot.limits_stamp if (requested_fields & LIMIT_FIELDS) and limits_ok and slot.limits_stamp else None)
                or (slot.directory_stamp if dir_ok and slot.directory_stamp is not None else None)
                or (slot.limits_stamp if limits_ok and slot.limits_stamp is not None else None)
                or (slot.finance_stamp if fin_ok and slot.finance_stamp is not None else None)
                or (slot.suspended_stamp if susp_ok else None)
                or fallback_stamp
            )
        assert stamp is not None
        suspended_val = override_suspended if use_fetched_stamp_for_live else (slot.suspended if susp_ok else None)
        return SecurityFacts(
            security=Security(ident.market, ident.code, slot.name if dir_ok else None),
            stamp=stamp,
            ordinary_a_share=slot.ordinary_a_share if dir_ok else None,
            st=slot.st if dir_ok else None,
            suspended=suspended_val,
            circulating_shares=slot.circulating_shares if fin_ok else None,
            total_shares=slot.total_shares if fin_ok else None,
            finance_stamp=slot.finance_stamp if fin_ok else None,
            listing_date=slot.listing_date if fin_ok else None,
            industry=slot.industry if dir_ok else None,
            exchange_traded_etf=slot.exchange_traded_etf if dir_ok else None,
            t_plus_zero=slot.t_plus_zero if dir_ok else None,
            blocks=slot.blocks if dir_ok else None,
            upper_limit=slot.upper_limit if limits_ok else None,
            lower_limit=slot.lower_limit if limits_ok else None,
            problems=problems,
        )

    def cached_name(self, security: Security) -> str | None:
        """
        只从当日已缓存辅助事实中读取证券名称，不发起外部读取。
        """
        day = self._today()
        slot = self._facts.get(_identity(security))
        if slot is None:
            return None
        if slot.directory_day == day and slot.name:
            return slot.name
        if slot.live is not None and slot.live.stamp.trading_date == day and slot.live.security.name:
            return slot.live.security.name
        return None

    def lookup_board(self, day: date, as_of: datetime) -> tuple[DragonBoard | None, bool]:
        """
        查询指定交易日的龙虎榜缓存，返回 `(缓存结果或 None, 是否处于截点前未公布状态)`。
        """
        from datetime import time

        now_bj = self._clock.now().astimezone(BEIJING)
        cutoff = min(self._clock.now(), as_of).astimezone(BEIJING)
        if day > cutoff.date() or (
            day == cutoff.date() and (cutoff.time() < time(15) or cutoff.date() < now_bj.date())
        ):
            return None, True
        board = self._boards.get(day)
        if board is not None and not (day == cutoff.date() and board.stamp.received_at > as_of):
            return board, False
        return None, False

    def store_board(self, day: date, board: DragonBoard) -> None:
        """
        仅缓存已公布有效名单的龙虎榜；空榜或未确认覆盖不缓存。
        """
        if board.members:
            self._boards.put(day, board)

    def lookup_limit_day(self, day: date, as_of: datetime) -> tuple[CachedLimitDay | None, bool]:
        """
        查询单日原生逐日涨停事件缓存，返回 `(缓存条目或 None, 是否在截点前尚未收盘)`。
        """
        from datetime import time

        cutoff = min(self._clock.now(), as_of).astimezone(BEIJING)
        if datetime.combine(day, time(15), BEIJING) > cutoff:
            return None, True
        cached = self._limit_days.get(day)
        if cached is not None and (day < self._today() or cached.stamp.received_at <= as_of):
            return cached, False
        return None, False

    def store_limit_day(
        self,
        day: date,
        stamp: Stamp,
        *,
        complete: bool,
        events: tuple[LimitEvent, ...],
    ) -> None:
        """
        按交易日定型规则写入原生涨停事件缓存：历史日直接缓存，当日盘后仅缓存声明完整或非空结果。
        """
        if day < self._today() or complete or bool(events):
            self._limit_days.put(day, CachedLimitDay(day, stamp, complete, events))

    def lookup_closing_limit(
        self, security: Security, day: date, as_of: datetime
    ) -> tuple[CachedClosingLimit | None, bool]:
        """
        查询单股单日已核实的收盘封板补算缓存，返回 `(缓存条目或 None, 是否在截点前尚未收盘)`。
        """
        from datetime import time

        cutoff = min(self._clock.now(), as_of).astimezone(BEIJING)
        if datetime.combine(day, time(15), BEIJING) > cutoff:
            return None, True
        cached = self._closing_limits.get((_identity(security), day))
        if cached is not None and (day < self._today() or cached.stamp.received_at <= as_of):
            return cached, False
        return None, False

    def store_closing_limit(
        self,
        security: Security,
        day: date,
        stamp: Stamp,
        *,
        event: LimitEvent | None = None,
        basis: LimitBasis | None = None,
    ) -> None:
        """
        缓存单股已收盘封板补算结果或不可解析负缓存；已确认正向结果不会被负缓存覆盖。
        """
        key = (_identity(security), day)
        entry = CachedClosingLimit(stamp=stamp, event=event, basis=basis)

        def merge(current: CachedClosingLimit | None) -> CachedClosingLimit:
            if current is not None and current.resolvable and not entry.resolvable:
                return current
            return entry

        self._closing_limits.update(key, merge)
