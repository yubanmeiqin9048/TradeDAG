"""
宿主统一行情缓存模块：管理报价字段组保鲜合并、当日开昨收固定、辅助事实无损合并与已收盘日事件缓存。
"""

from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal

from contracts.cache import LruCache
from contracts.common import BEIJING, Clock, Problem, Security
from contracts.data import BookLevel, DragonBoard, LimitBasis, LimitEvent, Quote, SecurityFacts, Stamp

type Prices = tuple[Decimal | None, Decimal | None]

DEFAULT_MARKET_CAPACITY = 8192
DEFAULT_EVENT_DAYS_CAPACITY = 256

CAPITAL_FIELDS = frozenset({"circulating_shares", "total_shares"})
FINANCE_FIELDS = CAPITAL_FIELDS | {"listing_date"}
DIRECTORY_FIELDS = frozenset({"name", "industry", "blocks", "ordinary_a_share", "exchange_traded_etf", "t_plus_zero"})

_CORE_QUOTE_FIELDS = frozenset(
    {
        "last",
        "open",
        "previous_close",
        "change_pct",
        "upper_limit",
        "lower_limit",
        "high",
        "low",
        "volume_shares",
        "amount",
    }
)
_AUCTION_QUOTE_FIELDS = frozenset({"auction_price", "auction_amount"})
_AUCTION_UNMATCHED_FIELDS = frozenset({"auction_unmatched_shares", "auction_unmatched_ratio"})
_FLOW_QUOTE_FIELDS = frozenset({"main_net_inflow"})

_BOOK_PROBLEM_FIELDS = frozenset({"bids", "asks", "book", "book_stamp"})
_AUCTION_PROBLEM_FIELDS = frozenset({"auction_price", "auction_amount"})
_AUCTION_UNMATCHED_PROBLEM_FIELDS = frozenset({"auction_unmatched_shares", "auction_unmatched_ratio"})
_FLOW_PROBLEM_FIELDS = frozenset({"main_net_inflow", "flow_stamp"})
_NON_CORE_PROBLEM_FIELDS = (
    _BOOK_PROBLEM_FIELDS | _AUCTION_PROBLEM_FIELDS | _AUCTION_UNMATCHED_PROBLEM_FIELDS | _FLOW_PROBLEM_FIELDS
)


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
    price: Decimal | None
    amount: Decimal | None
    stamp: Stamp
    problems: tuple[Problem, ...]


@dataclass(frozen=True)
class _AuctionUnmatchedSlice:
    unmatched_shares: Decimal | None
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
    industry: str | None = None
    blocks: frozenset[str] | None = None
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
    单只证券在指定已收盘交易日经核实的收盘封板补算缓存条目。
    """

    event: LimitEvent
    basis: LimitBasis
    stamp: Stamp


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
                    base.auction_price != slot.auction.price
                    or base.auction_amount != slot.auction.amount
                    or any(p not in base.problems for p in slot.auction.problems)
                )
            )
            need_unmatched_patch = (
                bool(need_unmatched)
                and slot.auction_unmatched is not None
                and (
                    base.auction_unmatched_shares != slot.auction_unmatched.unmatched_shares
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
                auction_price=auction.price if auction is not None else base.auction_price,
                auction_amount=auction.amount if auction is not None else base.auction_amount,
                auction_unmatched_shares=(
                    unmatched.unmatched_shares if unmatched is not None else base.auction_unmatched_shares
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
            change_pct=None,
            upper_limit=None,
            lower_limit=None,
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
            auction_price=auction.price if auction is not None else None,
            auction_amount=auction.amount if auction is not None else None,
            main_net_inflow=flow.main_net_inflow if flow is not None else None,
            flow_stamp=flow.stamp if flow is not None else None,
            auction_unmatched_shares=unmatched.unmatched_shares if unmatched is not None else None,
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
                auction = _AuctionSlice(quote.auction_price, quote.auction_amount, quote.stamp, auction_problems)

            auction_unmatched = (
                prev.auction_unmatched
                if prev.auction_unmatched and fresh(self._clock, prev.auction_unmatched.stamp)
                else None
            )
            if got_unmatched:
                if auction_unmatched is None:
                    auction_unmatched = _AuctionUnmatchedSlice(
                        quote.auction_unmatched_shares,
                        quote.auction_unmatched_ratio,
                        got_unmatched,
                        quote.stamp,
                        unmatched_problems,
                    )
                else:
                    merged_shares = (
                        quote.auction_unmatched_shares
                        if "auction_unmatched_shares" in got_unmatched
                        else auction_unmatched.unmatched_shares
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
                        merged_shares,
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

    def today_capital_facts(self, security: Security) -> SecurityFacts | None:
        """
        返回当日已缓存的股本财务字段视图，供单股状态刷新复用。
        """
        slot = self._facts.get(_identity(security))
        day = self._today()
        if (
            slot is not None
            and slot.finance_day == day
            and slot.finance_stamp is not None
            and slot.finance_fields >= CAPITAL_FIELDS
        ):
            return SecurityFacts(
                security=_identity(security),
                stamp=slot.finance_stamp,
                ordinary_a_share=slot.ordinary_a_share if slot.directory_day == day else None,
                st=None,
                suspended=None,
                circulating_shares=slot.circulating_shares,
                total_shares=slot.total_shares,
                finance_stamp=slot.finance_stamp,
                listing_date=slot.listing_date,
                exchange_traded_etf=slot.exchange_traded_etf if slot.directory_day == day else None,
                t_plus_zero=slot.t_plus_zero if slot.directory_day == day else None,
            )
        return None

    def store_live_facts(self, security: Security, facts: SecurityFacts, *, fetched_financial: bool) -> None:
        """
        保存单股五秒实时辅助事实，并将当日有效名称、品种身份、当日回转标志与股本无损合并进事实槽位。
        """
        ident = _identity(security)
        day = self._today()

        def merge(current: _FactsSlot | None) -> _FactsSlot:
            prev = current or _FactsSlot()
            fields = frozenset(
                field
                for field in DIRECTORY_FIELDS
                if (facts.security.name if field == "name" else getattr(facts, field)) is not None
            )
            directory = _merge_directory(prev, facts, day, fields)

            fin_same = prev.finance_day == day
            fin_day = day if fin_same else None
            fin_stamp = prev.finance_stamp if fin_same else None
            fin_fields = prev.finance_fields if fin_same else frozenset()
            circ = prev.circulating_shares if fin_same else None
            total = prev.total_shares if fin_same else None
            listing = prev.listing_date if fin_same else None
            if fetched_financial and facts.finance_stamp is not None and facts.finance_stamp.trading_date == day:
                fin_day = day
                fin_stamp = facts.finance_stamp
                fin_fields = fin_fields | CAPITAL_FIELDS
                circ = facts.circulating_shares
                total = facts.total_shares
                if facts.listing_date is not None:
                    fin_fields = fin_fields | {"listing_date"}
                    listing = facts.listing_date

            return replace(
                directory,
                live=facts,
                last_assembled=None,
                finance_day=fin_day,
                finance_stamp=fin_stamp,
                finance_fields=fin_fields,
                circulating_shares=circ,
                total_shares=total,
                listing_date=listing,
            )

        self._facts.update(ident, merge)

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
        missing.update(requested_fields - DIRECTORY_FIELDS - FINANCE_FIELDS)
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
            if requested_fields <= cached_fields and cached_obj.stamp.trading_date == day:
                return cached_obj, frozenset()
        return self._assemble_batch_facts(_identity(security), slot, day), frozenset()

    def store_batch_facts(
        self,
        security: Security,
        fetched: SecurityFacts,
        fetched_fields: frozenset[str],
        requested_fields: frozenset[str],
    ) -> SecurityFacts:
        """
        按拉取到的字段子集无损合并当日目录与股本财务事实，并返回合并后的完整视图。
        """
        ident = _identity(security)
        day = self._today()
        got_fin = fetched_fields & FINANCE_FIELDS

        merged_result: list[SecurityFacts] = []

        def merge(current: _FactsSlot | None) -> _FactsSlot:
            prev = current or _FactsSlot()
            directory = _merge_directory(prev, fetched, day, fetched_fields)
            fin_same = prev.finance_day == day
            fin_day = day if fin_same else None
            fin_stamp = prev.finance_stamp if fin_same else None
            fin_fields = prev.finance_fields if fin_same else frozenset()
            circ = prev.circulating_shares if fin_same else None
            total = prev.total_shares if fin_same else None
            listing = prev.listing_date if fin_same else None
            if got_fin and fetched.finance_stamp is not None and fetched.finance_stamp.trading_date == day:
                fin_day = day
                fin_stamp = fetched.finance_stamp
                fin_fields = fin_fields | got_fin
                if "circulating_shares" in got_fin:
                    circ = fetched.circulating_shares
                if "total_shares" in got_fin:
                    total = fetched.total_shares
                if "listing_date" in got_fin:
                    listing = fetched.listing_date

            next_slot = replace(
                directory,
                live=prev.live,
                finance_day=fin_day,
                finance_stamp=fin_stamp,
                finance_fields=fin_fields,
                circulating_shares=circ,
                total_shares=total,
                listing_date=listing,
            )
            assembled = self._assemble_batch_facts(ident, next_slot, day, fallback_stamp=fetched.stamp)
            covered = fin_fields | {field for field in DIRECTORY_FIELDS if getattr(directory, field) is not None}
            merged_result.append(assembled)
            return replace(next_slot, last_assembled=(covered | requested_fields, assembled))

        self._facts.update(ident, merge)
        return merged_result[0] if merged_result else fetched

    def _assemble_batch_facts(
        self,
        ident: Security,
        slot: _FactsSlot,
        day: date,
        *,
        fallback_stamp: Stamp | None = None,
    ) -> SecurityFacts:
        dir_ok = slot.directory_day == day
        fin_ok = slot.finance_day == day
        stamp = (
            (slot.directory_stamp if dir_ok and slot.directory_stamp is not None else None)
            or (slot.finance_stamp if fin_ok and slot.finance_stamp is not None else None)
            or fallback_stamp
        )
        assert stamp is not None
        return SecurityFacts(
            security=Security(ident.market, ident.code, slot.name if dir_ok else None),
            stamp=stamp,
            ordinary_a_share=slot.ordinary_a_share if dir_ok else None,
            st=None,
            suspended=None,
            circulating_shares=slot.circulating_shares if fin_ok else None,
            total_shares=slot.total_shares if fin_ok else None,
            finance_stamp=slot.finance_stamp if fin_ok else None,
            listing_date=slot.listing_date if fin_ok else None,
            industry=slot.industry if dir_ok else None,
            exchange_traded_etf=slot.exchange_traded_etf if dir_ok else None,
            t_plus_zero=slot.t_plus_zero if dir_ok else None,
            blocks=slot.blocks if dir_ok else None,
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
        event: LimitEvent,
        basis: LimitBasis,
        stamp: Stamp,
    ) -> None:
        """
        缓存通过一致性校验的单股已收盘封板补算结果。
        """
        self._closing_limits.put((_identity(security), day), CachedClosingLimit(event, basis, stamp))
