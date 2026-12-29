from __future__ import annotations

from collections.abc import Callable, Generator, Mapping
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime, time
from threading import TIMEOUT_MAX, Condition, Event, Lock, RLock, Thread
from typing import cast
from uuid import uuid4

from tradedag_sdk import logger
from tradedag_sdk.data import (
    AuctionResult,
    AuctionSession,
    CapitalChanges,
    DragonBoard,
    HistoricalDailyBars,
    HistoricalDayFacts,
    HistoricalIntraday,
    HistoricalTrades,
    History,
    InputSpec,
    LimitBasis,
    LimitEvent,
    LimitEvents,
    Quote,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.market import MARKET_API_VERSION, MarketCapability, StopSignal
from tradedag_sdk.types import BEIJING, Clock, Problem, Rejected, Security, is_market_reference, market_for

from tradedag.kernel.calendar import XshgCalendar
from tradedag.kernel.errors import UntrustedBoundary, UntrustedFailure

from .cache import DEFAULT_MARKET_CAPACITY, KeyedCoalescer, MarketCache, fresh
from .history import HistoryCache, HistoryPlan, cutoff_bucket


class _CallStop:
    def __init__(self, service_stop: Event, call_stop: Event) -> None:
        self._service_stop = service_stop
        self._call_stop = call_stop

    def is_set(self) -> bool:
        return self._service_stop.is_set() or self._call_stop.is_set()


def _validate_security(security: Security) -> None:
    if market_for(security.code) != security.market:
        raise Rejected(Problem("unsupported", "不支持该证券市场或品种。", subject=security))


def _validate_market_security(security: Security) -> None:
    if not is_market_reference(security):
        raise Rejected(Problem("unsupported", "不支持该证券市场或品种。", subject=security))


def _retag_stamp(evidence: Stamp, source: str) -> Stamp:
    return evidence if evidence.source == source else replace(evidence, source=source)


def _identity(security: Security) -> Security:
    return Security(security.market, security.code)


class MarketService(XshgCalendar):
    """
    宿主受管行情服务，包装单一 MarketCapability 提供缓存、新鲜度、总截止、在途排空及本地 XSHG 日历。
    """

    def __init__(
        self,
        clock: Clock,
        reader: MarketCapability | None = None,
        *,
        source: str = "",
        cache_bytes: int = 64 * 1024 * 1024,
        cache_capacity: int = DEFAULT_MARKET_CAPACITY,
    ) -> None:
        self.clock = clock
        self._reader = reader
        self._source = source
        self._history = HistoryCache(clock, cache_bytes=cache_bytes)
        self._cache = MarketCache(clock, capacity=cache_capacity)
        self._coalescer: KeyedCoalescer[tuple] = KeyedCoalescer(timeout_message="等待相同行情请求已截止。")
        self._condition = Condition()
        self._stop = Event()
        self._closed = False
        self._closed_reason = "行情服务已关闭。"
        self._in_flight = 0
        self._obs_lock = Lock()
        self._observation: tuple[datetime, bool] | None = None

    def _local_stamp(self) -> Stamp:
        now = self.clock.now()
        return Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), self._source)

    def _remaining(self, deadline: datetime) -> float:
        left = (deadline - self.clock.now()).total_seconds()
        if left <= 0:
            raise Rejected(Problem("timeout", "数据读取已截止。"))
        return left

    def limit_events(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> LimitEvents:
        """
        按交易日缓存已收盘原生涨停事件；未收盘日期直接跳过，公共读取故障保留原失败口径。
        """
        self._remaining(deadline)
        if not days:
            return LimitEvents(self._local_stamp(), frozenset(), (), days)
        unique_days = tuple(dict.fromkeys(days))
        resolved: dict[date, tuple[Stamp, bool, tuple[LimitEvent, ...]]] = {}

        while True:
            missing_days: list[date] = []
            for day in unique_days:
                if day in resolved:
                    continue
                cached, unclosed = self._cache.lookup_limit_day(day, as_of)
                if unclosed:
                    resolved[day] = (self._local_stamp(), False, ())
                elif cached is not None:
                    resolved[day] = (cached.stamp, cached.complete, cached.events)
                else:
                    missing_days.append(day)
            if not missing_days:
                break

            keys = tuple(("limit_day", day) for day in missing_days)
            claimed_keys, waiting_events, batch_event = self._coalescer.claim_available(keys)
            try:
                if claimed_keys:
                    claimed_days = tuple(key[1] for key in claimed_keys)
                    fetched = self._call(
                        deadline,
                        lambda reader, stop, batch=claimed_days: reader.limit_events(batch, as_of, deadline, stop=stop),
                    )
                    retagged = _retag_stamp(fetched.stamp, self._source)
                    complete_set = fetched.complete_days.intersection(claimed_days)
                    by_day: dict[date, list[LimitEvent]] = {day: [] for day in claimed_days}
                    for event in fetched.events:
                        if event.trading_date in by_day:
                            by_day[event.trading_date].append(event)
                    for day in claimed_days:
                        day_events = tuple(by_day[day])
                        is_complete = day in complete_set
                        self._cache.store_limit_day(day, retagged, complete=is_complete, events=day_events)
                        resolved[day] = (retagged, is_complete, day_events)
            finally:
                self._coalescer.release(claimed_keys, batch_event)

            if waiting_events:
                self._coalescer.wait_all(waiting_events, self.clock, deadline)

        complete_days = frozenset(day for day in unique_days if resolved[day][1])
        all_events = tuple(event for day in unique_days for event in resolved[day][2])
        latest_stamp = max((resolved[day][0] for day in unique_days), key=lambda s: s.received_at)
        return LimitEvents(latest_stamp, complete_days, all_events, days)

    def supplement_limit_events(
        self, security: Security, events: LimitEvents, as_of: datetime, deadline: datetime
    ) -> LimitEvents:
        """
        全市场原始事件优先。仅对单股未知的已收盘日期读取并缓存补充依据，不扩大完整名单覆盖。
        """
        native = tuple(event for event in events.events if event.security == security)
        known = events.complete_days.union(event.trading_date for event in native)
        unknown_days = tuple(day for day in events.requested_days if day not in known)
        if not unknown_days:
            return events
        sessions = self.previous_trading_days(events.requested_days[-1], len(events.requested_days) + 5)
        if sessions[5:] != events.requested_days:
            raise Rejected(Problem("read_failed", "涨停事件日期与交易日历不一致。"))
        ident = _identity(security)
        previous_dates = dict(zip(sessions[1:], sessions[:-1], strict=True))
        supplemented: dict[date, tuple[LimitEvent, LimitBasis, Stamp]] = {}
        attempted: set[date] = set()

        while True:
            missing_days: list[date] = []
            for day in unknown_days:
                if day in supplemented or day in attempted:
                    continue
                cached, unclosed = self._cache.lookup_closing_limit(ident, day, as_of)
                if unclosed:
                    attempted.add(day)
                elif cached is not None:
                    supplemented[day] = (cached.event, cached.basis, cached.stamp)
                else:
                    missing_days.append(day)
            if not missing_days:
                break

            keys = tuple(("closing_limit", ident, day) for day in missing_days)
            claimed_keys, waiting_events, batch_event = self._coalescer.claim_available(keys)
            try:
                if claimed_keys:
                    claimed_days = tuple(key[2] for key in claimed_keys)
                    result = self._call(
                        deadline,
                        lambda reader, stop, batch=claimed_days: reader.closing_limits(
                            security, batch, sessions, as_of, deadline, stop=stop
                        ),
                    )
                    if result is not None:
                        verified = self._verify_closing_limits(security, claimed_days, previous_dates, result, as_of)
                        retagged = _retag_stamp(result.stamp, self._source)
                        for event, item in verified:
                            self._cache.store_closing_limit(ident, event.trading_date, event, item, retagged)
                            supplemented[event.trading_date] = (event, item, retagged)
                    attempted.update(claimed_days)
            finally:
                self._coalescer.release(claimed_keys, batch_event)

            if waiting_events:
                self._coalescer.wait_all(waiting_events, self.clock, deadline)

        if not supplemented:
            return events
        ordered = [supplemented[day] for day in unknown_days if day in supplemented]
        latest_stamp = max((entry[2] for entry in ordered), key=lambda s: s.received_at)
        merged_stamp = replace(latest_stamp, limit_basis=tuple(entry[1] for entry in ordered))
        return replace(events, stamp=merged_stamp, events=native + tuple(entry[0] for entry in ordered))

    def _verify_closing_limits(
        self,
        security: Security,
        days: tuple[date, ...],
        previous_dates: dict[date, date],
        result: LimitEvents,
        as_of: datetime,
    ) -> list[tuple[LimitEvent, LimitBasis]]:
        basis = {item.trading_date: item for item in result.stamp.limit_basis}
        if len(basis) != len(result.stamp.limit_basis) or len(basis) != len(result.events):
            raise Rejected(Problem("read_failed", "补充收盘状态与推算依据数量不符。"))
        cutoff = min(as_of, self.clock.now()).astimezone(BEIJING)
        missing = set(days)
        verified: list[tuple[LimitEvent, LimitBasis]] = []
        for event in result.events:
            day = event.trading_date
            item = basis.get(day)
            if (
                event.security != security
                or day not in missing
                or datetime.combine(day, time(15), BEIJING) > cutoff
                or item is None
                or item.security != security
                or item.previous_date != previous_dates[day]
                or not all(value.is_finite() for value in (item.reference, item.upper_limit, item.close))
                or not 0 < item.close <= item.upper_limit
                or item.reference <= 0
                or item.ratio_pct <= 0
                or event.status != ("sealed" if item.close == item.upper_limit else "unsealed")
                or event.seal_amount is not None
                or event.broken_count is not None
            ):
                raise Rejected(Problem("read_failed", "补充收盘状态与请求或价格依据不一致。"))
            missing.remove(day)
            verified.append((event, item))
        return verified

    def dragon_boards(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> tuple[DragonBoard, ...]:
        """
        同一来源按日并发合并并复用榜单。未公布不缓存，历史时点不得使用此后获得的当日榜单。
        """
        self._remaining(deadline)
        boards: list[DragonBoard] = []
        for day in days:
            cached, before_cutoff = self._cache.lookup_board(day, as_of)
            if before_cutoff:
                boards.append(DragonBoard(self._local_stamp(), day, None))
                continue
            if cached is not None:
                boards.append(cached)
                continue
            with self._coalescer.acquire(("board", day), self.clock, deadline):
                cached, before_cutoff = self._cache.lookup_board(day, as_of)
                if before_cutoff:
                    boards.append(DragonBoard(self._local_stamp(), day, None))
                    continue
                if cached is not None:
                    boards.append(cached)
                    continue

                def read(reader: MarketCapability, stop: StopSignal, target_day: date = day) -> DragonBoard:
                    fetched = reader.dragon_board(target_day, as_of, deadline, stop=stop)
                    if fetched.trading_date != target_day:
                        raise Rejected(Problem("read_failed", "龙虎榜日期与请求不符。"))
                    return replace(fetched, stamp=_retag_stamp(fetched.stamp, self._source))

                board = self._call(deadline, read)
                self._cache.store_board(day, board)
                boards.append(board)
        return tuple(boards)

    def _record_observation(self, ok: bool) -> None:
        with self._obs_lock:
            self._observation = (self.clock.now(), ok)

    def _call[T](self, deadline: datetime, operation: Callable[[MarketCapability, StopSignal], T]) -> T:
        remaining = self._remaining(deadline)
        reader = self._reader
        if reader is None:
            raise Rejected(Problem("read_failed", "未配置可用的行情插件。"))
        end_mono = self.clock.monotonic() + remaining
        call_stop = Event()
        stop = _CallStop(self._stop, call_stop)
        done: Future[T] = Future()
        with self._condition:
            if self._closed:
                raise Rejected(Problem("read_failed", self._closed_reason))
            self._in_flight += 1

        def runner() -> None:
            value: T | None = None

            def record_failure(failure: UntrustedFailure) -> None:
                if isinstance(failure, Rejected):
                    logger.warning("market.rejected", plugin_id=self._source, error_code=failure.problem.code)
                else:
                    logger.exception("market.failed", plugin_id=self._source)

            try:
                with UntrustedBoundary(on_failure=record_failure) as boundary:
                    value = operation(reader, stop)
                if boundary.failure is not None:
                    self._record_observation(False)
                    failure = boundary.failure
                    if isinstance(failure, Rejected):
                        done.set_exception(failure)
                    else:
                        done.set_exception(Rejected(Problem("read_failed", "上游响应无法读取。")))
                else:
                    self._record_observation(True)
                    done.set_result(cast(T, value))
            finally:
                if not done.done():
                    self._record_observation(False)
                    done.set_exception(Rejected(Problem("read_failed", "上游响应无法读取。")))
                with self._condition:
                    self._in_flight -= 1
                    if self._in_flight == 0:
                        self._condition.notify_all()

        try:
            Thread(target=logger.wrap(runner), name="market-call", daemon=True).start()
        except Exception:
            with self._condition:
                self._in_flight -= 1
                if self._in_flight == 0:
                    self._condition.notify_all()
            raise

        try:
            value = done.result(timeout=min(remaining, TIMEOUT_MAX))
        except TimeoutError:
            logger.warning("market.timeout", plugin_id=self._source)
            call_stop.set()
            raise Rejected(Problem("timeout", "数据读取已截止。")) from None
        if self.clock.now() >= deadline or end_mono - self.clock.monotonic() <= 0:
            raise Rejected(Problem("timeout", "数据读取已截止。"))
        return value

    def _normalize_quote(self, security: Security, raw: Quote) -> Quote:
        if raw.security != security:
            raise ValueError("证券身份不匹配。")
        evidence = _retag_stamp(raw.stamp, self._source)
        book_stamp = _retag_stamp(raw.book_stamp, self._source) if raw.book_stamp is not None else None
        fixed_open, fixed_prev = self._cache.pinned_prices(security, evidence.trading_date)
        opening = (fixed_open or raw.open) if evidence.received_at.astimezone(BEIJING).time() >= time(9, 25) else None
        previous = fixed_prev or raw.previous_close
        prev_changed = previous != raw.previous_close
        if prev_changed and (raw.last is not None or raw.previous_close is not None):
            change_pct = (
                (raw.last / previous - 1) * 100
                if raw.last is not None and previous is not None and previous > 0
                else None
            )
        else:
            change_pct = raw.change_pct
            if change_pct is None and raw.last is not None and previous is not None and previous > 0:
                change_pct = (raw.last / previous - 1) * 100
        return replace(
            raw,
            stamp=evidence,
            book_stamp=book_stamp,
            flow_stamp=_retag_stamp(raw.flow_stamp, self._source) if raw.flow_stamp else None,
            open=opening,
            previous_close=previous,
            change_pct=change_pct,
        )

    def _normalize_facts(self, security: Security, raw: SecurityFacts) -> SecurityFacts:
        if raw.security != security:
            raise ValueError("证券身份不匹配。")
        evidence = _retag_stamp(raw.stamp, self._source)
        finance_stamp = _retag_stamp(raw.finance_stamp, self._source) if raw.finance_stamp is not None else None
        return replace(raw, stamp=evidence, finance_stamp=finance_stamp)

    def auction(self, security: Security, day: date, session: AuctionSession, deadline: datetime) -> AuctionResult:
        """
        通过受管行情来源读取指定场次的最终竞价，核对证券、交易日、场次与采集时间。
        """
        _validate_security(security)

        def read(reader: MarketCapability, stop: StopSignal) -> AuctionResult:
            result = reader.auction(security, day, session, deadline, stop=stop)
            if result.security != security or result.session != session or result.stamp.trading_date != day:
                raise Rejected(Problem("invalid", "竞价证券、交易日或场次不匹配。", subject=security))
            if not fresh(self.clock, result.stamp):
                raise Rejected(Problem("expired", "竞价结果已过期。", subject=security))
            return replace(result, stamp=_retag_stamp(result.stamp, self._source))

        return self._call(deadline, read)

    def quote(self, security: Security, deadline: datetime) -> Quote:
        """
        读取单只证券报价及盘口；报价与盘口均未超过五秒才复用，开盘与昨收按当日固定。
        """
        return self.collect_quote(security, deadline, refresh=False)

    def cached_quote(self, security: Security) -> Quote | None:
        """
        仅供判断提交前已有盘口，允许过期；估值与定价应使用带新鲜度校验的 quote。
        """
        return self._cache.cached_book_quote(security)

    def collect_quote(self, security: Security, deadline: datetime, *, refresh: bool = True) -> Quote:
        """
        撮合主动刷新盘口；共用相同证券的在途读取及其缓存，等待者独立受总截止约束。
        """
        _validate_market_security(security)
        previous = self._cache.cached_book_quote(security)
        with self._coalescer.acquire(("quote", _identity(security)), self.clock, deadline):
            return self._read_quote(security, deadline, previous if refresh else None)

    def _read_quote(self, security: Security, deadline: datetime, previous: Quote | None) -> Quote:
        cached = self._cache.fresh_book_quote(security, exclude=previous)
        if cached is not None:
            return cached
        last_book = self._cache.cached_book_quote(security)

        def read(reader: MarketCapability, stop: StopSignal) -> Quote:
            raw_map = reader.quotes((security,), deadline, fields=("book", "upper_limit", "lower_limit"), stop=stop)
            if security not in raw_map:
                raise Rejected(Problem("missing_input", "来源未返回该证券的数据。", subject=security))
            entry = raw_map[security]
            if isinstance(entry, Problem):
                raise Rejected(entry)
            if not isinstance(entry, Quote):
                raise TypeError("批量报价成员类型无效。")
            normalized = self._normalize_quote(security, entry)
            if (
                last_book
                and last_book.book_stamp
                and normalized.book_stamp
                and normalized.book_stamp.received_at < last_book.book_stamp.received_at
            ):
                raise Rejected(Problem("invalid", "盘口采集时间倒退。", subject=security))
            if not fresh(self.clock, normalized.stamp):
                raise Rejected(Problem("expired", "本次读取的报价在盘口返回前已过期。", subject=security))
            if normalized.book_stamp is not None and not fresh(self.clock, normalized.book_stamp):
                raise Rejected(Problem("expired", "本次读取的盘口已过期。", subject=security))
            return normalized

        result = self._call(deadline, read)
        self._cache.store_book_quote(security, result)
        return result

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        """
        按因子字段批量读取快照并按五秒新鲜度无损合并复用；重叠并发批次按证券分片合并，单个缺失逐项返回 Problem。
        """
        securities = tuple(dict.fromkeys(securities))
        for security in securities:
            _validate_market_security(security)
        if not securities:
            return {}
        self._remaining(deadline)
        requested_fields = frozenset(fields)
        fetch_fields = tuple(dict.fromkeys(fields))
        result: dict[Security, Quote | Problem] = {}

        while True:
            needed: list[Security] = []
            for security in securities:
                if security in result:
                    continue
                cached = self._cache.lookup_quote_many(security, requested_fields)
                if cached is not None:
                    result[security] = cached
                else:
                    needed.append(security)
            if not needed:
                break

            keys = tuple(("quote", _identity(security)) for security in needed)
            claimed_keys, waiting_events, batch_event = self._coalescer.claim_available(keys)
            try:
                if claimed_keys:
                    claimed_by_ident = {_identity(sec): sec for sec in needed}
                    claimed_secs = tuple(claimed_by_ident[key[1]] for key in claimed_keys)
                    fetched = self._fetch_quote_batch(claimed_secs, fetch_fields, deadline)
                    for security, entry in fetched.items():
                        if isinstance(entry, Quote):
                            self._cache.store_factor_quote(security, entry, requested_fields)
                        result[security] = entry
            finally:
                self._coalescer.release(claimed_keys, batch_event)

            if waiting_events:
                self._coalescer.wait_all(waiting_events, self.clock, deadline)

        for security, entry in list(result.items()):
            if (
                isinstance(entry, Quote)
                and "main_net_inflow" in requested_fields
                and entry.flow_stamp is not None
                and not fresh(self.clock, entry.flow_stamp)
            ):
                result[security] = replace(entry, main_net_inflow=None, flow_stamp=None)
            if isinstance(entry, Quote) and not fresh(self.clock, entry.stamp):
                result[security] = Problem("expired", "批量读取完成时该证券报价已过期。", subject=security)
        return result

    def _fetch_quote_batch(
        self, securities: tuple[Security, ...], fields: tuple[str, ...], deadline: datetime
    ) -> dict[Security, Quote | Problem]:
        def read(reader: MarketCapability, stop: StopSignal) -> dict[Security, Quote | Problem]:
            raw_map = reader.quotes(securities, deadline, fields=fields, stop=stop)
            normalized: dict[Security, Quote | Problem] = {}
            for security in securities:
                if security not in raw_map:
                    normalized[security] = Problem("missing_input", "来源未返回该证券的数据。", subject=security)
                    continue
                entry = raw_map[security]
                if isinstance(entry, Problem):
                    normalized[security] = entry
                elif isinstance(entry, Quote):
                    normalized[security] = self._normalize_quote(security, entry)
                else:
                    raise TypeError("批量报价成员类型无效。")
            return normalized

        return self._call(deadline, read)

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        """
        读取单只证券辅助事实，按五秒复用实时状态、按当日复用股本财务事实，并与同证券并发读取合并。
        """
        _validate_market_security(security)
        self._remaining(deadline)
        cached = self._cache.fresh_facts(security, financial=financial)
        if cached is not None:
            return cached
        ident = _identity(security)
        with self._coalescer.acquire(("facts", ident), self.clock, deadline):
            cached = self._cache.fresh_facts(security, financial=financial)
            if cached is not None:
                return cached
            prior_capital = self._cache.today_capital_facts(security) if financial else None
            fetch_financial = financial and prior_capital is None
            req_fields: tuple[str, ...] = (
                (
                    "name",
                    "ordinary_a_share",
                    "exchange_traded_etf",
                    "t_plus_zero",
                    "st",
                    "suspended",
                    "circulating_shares",
                    "total_shares",
                    "listing_date",
                )
                if fetch_financial
                else ("name", "ordinary_a_share", "exchange_traded_etf", "t_plus_zero", "st", "suspended")
            )

            def read(reader: MarketCapability, stop: StopSignal) -> SecurityFacts:
                raw_map = reader.facts((ident,), deadline, fields=req_fields, stop=stop)
                if ident not in raw_map:
                    raise Rejected(Problem("missing_input", "来源未返回该证券的数据。", subject=security))
                entry = raw_map[ident]
                if isinstance(entry, Problem):
                    raise Rejected(entry)
                if not isinstance(entry, SecurityFacts):
                    raise TypeError("批量辅助事实成员类型无效。")
                return self._normalize_facts(security, entry)

            result = self._call(deadline, read)
            if not fetch_financial and prior_capital is not None:
                result = replace(
                    result,
                    circulating_shares=prior_capital.circulating_shares,
                    total_shares=prior_capital.total_shares,
                    finance_stamp=prior_capital.finance_stamp,
                    listing_date=result.listing_date or prior_capital.listing_date,
                )
            self._cache.store_live_facts(security, result, fetched_financial=fetch_financial)
            return result

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        按当日无损字段合并缓存（含 5 秒停牌位新鲜度）批量读取辅助事实；仅向原始读取请求未命中缓存的证券和字段。
        """
        securities = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        for security in securities:
            _validate_market_security(security)
        if not securities:
            return {}
        self._remaining(deadline)
        requested_fields = frozenset(fields)
        if not requested_fields:
            stamp = self._local_stamp()
            return {security: SecurityFacts(security, stamp, None, None, None) for security in securities}

        ordered_fields = tuple(dict.fromkeys(fields))
        result: dict[Security, SecurityFacts | Problem] = {}

        while True:
            missing_by_sec: dict[Security, frozenset[str]] = {}
            for security in securities:
                if security in result:
                    continue
                cached, missing = self._cache.lookup_facts_many(security, requested_fields)
                if cached is not None:
                    result[security] = cached
                else:
                    missing_by_sec[security] = missing
            if not missing_by_sec:
                break

            needed = tuple(missing_by_sec)
            keys = tuple(("facts", security) for security in needed)
            claimed_keys, waiting_events, batch_event = self._coalescer.claim_available(keys)
            try:
                if claimed_keys:
                    claimed_secs = tuple(key[1] for key in claimed_keys)
                    groups: dict[frozenset[str], list[Security]] = {}
                    for security in claimed_secs:
                        groups.setdefault(missing_by_sec[security], []).append(security)
                    for missing_set, group_secs in groups.items():
                        batch_fields = tuple(f for f in ordered_fields if f in missing_set)
                        fetched = self._fetch_facts_batch(tuple(group_secs), batch_fields, deadline)
                        for security, entry in fetched.items():
                            if isinstance(entry, SecurityFacts):
                                result[security] = self._cache.store_batch_facts(
                                    security, entry, missing_set, requested_fields
                                )
                            else:
                                result[security] = entry
            finally:
                self._coalescer.release(claimed_keys, batch_event)

            if waiting_events:
                self._coalescer.wait_all(waiting_events, self.clock, deadline)

        return result

    def _fetch_facts_batch(
        self, securities: tuple[Security, ...], fields: tuple[str, ...], deadline: datetime
    ) -> dict[Security, SecurityFacts | Problem]:
        def read(reader: MarketCapability, stop: StopSignal) -> dict[Security, SecurityFacts | Problem]:
            raw_map = reader.facts(securities, deadline, fields=fields, stop=stop)
            normalized: dict[Security, SecurityFacts | Problem] = {}
            for security in securities:
                if security not in raw_map:
                    normalized[security] = Problem("missing_input", "来源未返回该证券的数据。", subject=security)
                    continue
                entry = raw_map[security]
                if isinstance(entry, Problem):
                    normalized[security] = entry
                elif isinstance(entry, SecurityFacts):
                    normalized[security] = self._normalize_facts(security, entry)
                else:
                    raise TypeError("批量辅助事实成员类型无效。")
            return normalized

        return self._call(deadline, read)

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
    ) -> History:
        """
        按宿主缓存与增量复用规则读取实际 K 线窗口；refresh 强制绕过缓存重读。
        """
        _validate_market_security(security)
        ident = _identity(security)
        entry = self.history_many((ident,), spec, as_of, deadline, refresh=refresh).get(ident)
        if isinstance(entry, History):
            return entry
        if isinstance(entry, Problem):
            raise Rejected(entry)
        raise Rejected(Problem("missing_input", "来源未返回该证券的数据。", subject=security))

    def history_many(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
    ) -> dict[Security, History | Problem]:
        """
        按相同窗口与截止时刻批量读取升序实际 K 线，并按增量读取规格分组调用底层批量接口。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        for security in unique:
            _validate_market_security(security)
        self._remaining(deadline)
        if not unique:
            return {}
        local = as_of.astimezone(BEIJING)
        bucket = cutoff_bucket(local, spec)
        result: dict[Security, History | Problem] = {}

        while True:
            missing: list[Security] = []
            for security in unique:
                if security in result:
                    continue
                if not refresh and (cached := self._history.cached(security, spec, as_of)) is not None:
                    result[security] = cached
                else:
                    missing.append(security)
            if not missing:
                break

            keys = tuple(("history", security, spec, local.date(), bucket) for security in missing)
            claimed_keys, waiting_events, batch_event = self._coalescer.claim_available(keys)
            try:
                if claimed_keys:
                    to_fetch: list[Security] = []
                    for key in claimed_keys:
                        sec = key[1]
                        if not refresh and (cached := self._history.cached(sec, spec, as_of)) is not None:
                            result[sec] = cached
                        else:
                            to_fetch.append(sec)
                    if to_fetch:
                        plans = {sec: self._history.plan(sec, spec, as_of, refresh=refresh) for sec in to_fetch}
                        groups: dict[InputSpec, list[Security]] = {}
                        for sec, plan in plans.items():
                            groups.setdefault(plan.request_spec, []).append(sec)
                        for request_spec, group_secs in groups.items():
                            batch_secs = tuple(group_secs)

                            def read(
                                reader: MarketCapability,
                                stop: StopSignal,
                                target_secs: tuple[Security, ...] = batch_secs,
                                target_spec: InputSpec = request_spec,
                                target_plans: Mapping[Security, HistoryPlan] = plans,
                            ) -> dict[Security, History | Problem]:
                                raw_map = reader.histories(target_secs, target_spec, as_of, deadline, stop=stop)
                                normalized: dict[Security, History | Problem] = {}
                                for sec in target_secs:
                                    if sec not in raw_map:
                                        normalized[sec] = Problem(
                                            "missing_input", "来源未返回该证券的数据。", subject=sec
                                        )
                                        continue
                                    entry = raw_map[sec]
                                    if isinstance(entry, Problem):
                                        normalized[sec] = entry
                                    elif isinstance(entry, History):
                                        if entry.security != sec:
                                            raise ValueError("证券身份不匹配。")
                                        evidence = _retag_stamp(entry.stamp, self._source)
                                        merged = self._history.merge(target_plans[sec], replace(entry, stamp=evidence))
                                        if target_plans[sec].boundary is None and len(merged.bars) < spec.window:
                                            normalized[sec] = Problem(
                                                "history_short", "实际 K 线根数不足。", subject=sec
                                            )
                                        elif (
                                            merged.bars
                                            and not merged.bars[-1].complete
                                            and not fresh(self.clock, merged.stamp)
                                        ):
                                            normalized[sec] = Problem("expired", "进行中 K 线已过期。", subject=sec)
                                        else:
                                            normalized[sec] = merged
                                    else:
                                        raise TypeError("批量历史 K 线成员类型无效。")
                                return normalized

                            fetched = self._call(deadline, read)
                            for sec, entry in fetched.items():
                                if isinstance(entry, History):
                                    self._history.store(plans[sec], entry)
                                result[sec] = entry
            finally:
                self._coalescer.release(claimed_keys, batch_event)

            if waiting_events:
                self._coalescer.wait_all(waiting_events, self.clock, deadline)

        return {security: result[security] for security in unique}

    def intraday_bars(self, security: Security, trading_date: date, deadline: datetime) -> HistoricalIntraday:
        """
        通过受管行情来源读取指定证券单个历史交易日的升序 1 分钟序列并核对证券与日期。
        """
        _validate_market_security(security)
        ident = _identity(security)
        entry = self.intraday_bars_many((ident,), trading_date, deadline).get(ident)
        if isinstance(entry, HistoricalIntraday):
            return entry
        if isinstance(entry, Problem):
            raise Rejected(entry)
        raise Rejected(Problem("missing_input", "来源未返回该证券的数据。", subject=security))

    def intraday_bars_many(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
    ) -> dict[Security, HistoricalIntraday | Problem]:
        """
        通过受管行情来源批量读取同一交易日的升序 1 分钟序列并核对证券身份与交易日。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        for security in unique:
            _validate_market_security(security)
        self._remaining(deadline)
        if not unique:
            return {}

        def read(reader: MarketCapability, stop: StopSignal) -> dict[Security, HistoricalIntraday | Problem]:
            raw_map = reader.intraday_bars(unique, trading_date, deadline, stop=stop)
            normalized: dict[Security, HistoricalIntraday | Problem] = {}
            for security in unique:
                if security not in raw_map:
                    normalized[security] = Problem("missing_input", "来源未返回该证券的数据。", subject=security)
                    continue
                entry = raw_map[security]
                if isinstance(entry, Problem):
                    normalized[security] = entry
                elif isinstance(entry, HistoricalIntraday):
                    if entry.security != security or entry.trading_date != trading_date:
                        raise Rejected(Problem("invalid", "历史分时证券或交易日不匹配。", subject=security))
                    normalized[security] = replace(entry, stamp=_retag_stamp(entry.stamp, self._source))
                else:
                    raise TypeError("历史分时成员类型无效。")
            return normalized

        return self._call(deadline, read)

    def daily_bars_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        deadline: datetime,
    ) -> HistoricalDailyBars:
        """
        通过受管行情来源读取指定证券在 `[start_date, end_date]` 区间的不复权历史日线并核对证券与日期范围。
        """
        _validate_market_security(security)
        ident = _identity(security)
        entry = self.daily_bars_range_many((ident,), start_date, end_date, deadline).get(ident)
        if isinstance(entry, HistoricalDailyBars):
            return entry
        if isinstance(entry, Problem):
            raise Rejected(entry)
        raise Rejected(Problem("missing_input", "来源未返回该证券的数据。", subject=security))

    def daily_bars_range_many(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
    ) -> dict[Security, HistoricalDailyBars | Problem]:
        """
        通过受管行情来源批量读取指定证券在 `[start_date, end_date]` 区间的不复权历史日线并核对证券身份。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        for security in unique:
            _validate_market_security(security)
        if start_date > end_date:
            raise Rejected(
                Problem("invalid", "历史日线起止日期无效。", subject=unique[0] if len(unique) == 1 else None)
            )
        self._remaining(deadline)
        if not unique:
            return {}

        def read(reader: MarketCapability, stop: StopSignal) -> dict[Security, HistoricalDailyBars | Problem]:
            raw_map = reader.daily_bars_range(unique, start_date, end_date, deadline, stop=stop)
            normalized: dict[Security, HistoricalDailyBars | Problem] = {}
            for security in unique:
                if security not in raw_map:
                    normalized[security] = Problem("missing_input", "来源未返回该证券的数据。", subject=security)
                    continue
                entry = raw_map[security]
                if isinstance(entry, Problem):
                    normalized[security] = entry
                elif isinstance(entry, HistoricalDailyBars):
                    if entry.security != security:
                        raise Rejected(Problem("invalid", "历史日线证券身份不匹配。", subject=security))
                    normalized[security] = replace(entry, stamp=_retag_stamp(entry.stamp, self._source))
                else:
                    raise TypeError("历史日线成员类型无效。")
            return normalized

        return self._call(deadline, read)

    def capital_changes(self, security: Security, deadline: datetime) -> CapitalChanges:
        """
        通过受管行情来源读取指定证券的除权除息与股本变动记录并核对证券身份。
        """
        _validate_market_security(security)
        ident = _identity(security)
        entry = self.capital_changes_many((ident,), deadline).get(ident)
        if isinstance(entry, CapitalChanges):
            return entry
        if isinstance(entry, Problem):
            raise Rejected(entry)
        raise Rejected(Problem("missing_input", "来源未返回该证券的数据。", subject=security))

    def capital_changes_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
    ) -> dict[Security, CapitalChanges | Problem]:
        """
        通过受管行情来源批量读取指定证券的除权除息与股本变动记录并核对证券身份。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        for security in unique:
            _validate_market_security(security)
        self._remaining(deadline)
        if not unique:
            return {}

        def read(reader: MarketCapability, stop: StopSignal) -> dict[Security, CapitalChanges | Problem]:
            raw_map = reader.capital_changes(unique, deadline, stop=stop)
            normalized: dict[Security, CapitalChanges | Problem] = {}
            for security in unique:
                if security not in raw_map:
                    normalized[security] = Problem("missing_input", "来源未返回该证券的数据。", subject=security)
                    continue
                entry = raw_map[security]
                if isinstance(entry, Problem):
                    normalized[security] = entry
                elif isinstance(entry, CapitalChanges):
                    if entry.security != security:
                        raise Rejected(Problem("invalid", "除权除息证券身份不匹配。", subject=security))
                    normalized[security] = replace(entry, stamp=_retag_stamp(entry.stamp, self._source))
                else:
                    raise TypeError("除权除息成员类型无效。")
            return normalized

        return self._call(deadline, read)

    def historical_trades(self, security: Security, trading_date: date, deadline: datetime) -> HistoricalTrades:
        """
        通过受管行情来源按需读取指定证券单个历史交易日的全天历史分笔成交明细并核对证券与日期。
        """
        _validate_market_security(security)

        def read(reader: MarketCapability, stop: StopSignal) -> HistoricalTrades:
            raw = reader.historical_trades(security, trading_date, deadline, stop=stop)
            if raw.security != security or raw.trading_date != trading_date:
                raise Rejected(Problem("invalid", "历史分笔证券或交易日不匹配。", subject=security))
            return replace(raw, stamp=_retag_stamp(raw.stamp, self._source))

        return self._call(deadline, read)

    def historical_day_facts(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
    ) -> dict[Security, HistoricalDayFacts | Problem]:
        """
        通过受管行情来源批量读取指定历史交易日的可选逐日增强事实并核对返回项。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        for security in unique:
            _validate_market_security(security)
        self._remaining(deadline)
        if not unique:
            return {}

        def read(reader: MarketCapability, stop: StopSignal) -> dict[Security, HistoricalDayFacts | Problem]:
            raw_map = reader.historical_day_facts(unique, trading_date, deadline, stop=stop)
            normalized: dict[Security, HistoricalDayFacts | Problem] = {}
            for security in unique:
                if security not in raw_map:
                    continue
                entry = raw_map[security]
                if isinstance(entry, Problem):
                    normalized[security] = entry
                elif isinstance(entry, HistoricalDayFacts):
                    if entry.security != security or entry.trading_date != trading_date:
                        raise Rejected(Problem("invalid", "历史逐日事实证券或交易日不匹配。", subject=security))
                    normalized[security] = replace(entry, stamp=_retag_stamp(entry.stamp, self._source))
                else:
                    raise TypeError("历史逐日事实成员类型无效。")
            return normalized

        return self._call(deadline, read)

    def cached_name(self, security: Security) -> str | None:
        """
        只从宿主内存已缓存的当日辅助事实中读取证券名称，不发起外部读取。
        """
        return self._cache.cached_name(security)

    @property
    def source_id(self) -> str:
        """
        返回当前受管行情服务绑定的来源插件标识；未绑定插件时为空字符串。
        """
        return self._source

    @property
    def api_version(self) -> int:
        """
        返回当前宿主行情能力接口主版本号。
        """
        return MARKET_API_VERSION

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回最近一次完成的原始读取时间及是否成功，未读取时为 None。
        """
        with self._obs_lock:
            return self._observation

    @property
    def in_flight(self) -> int:
        """
        返回当前仍在执行中的原始读取数量，包含调用方已超时的调用。
        """
        with self._condition:
            return self._in_flight

    def revoke(self, reason: str = "行情插件凭据已清空或已停用，无法继续读取。") -> None:
        """
        立即阻止新的外部读取并置位协作停止信号，不阻塞等待在途调用结束。
        """
        with self._condition:
            self._closed = True
            self._closed_reason = reason
            self._stop.set()

    def close(self) -> None:
        """
        停止接收新的外部读取，并阻塞等待全部在途调用（含调用方已超时者）结束。
        """
        with self._condition:
            self._closed = True
            self._stop.set()
            while self._in_flight > 0:
                self._condition.wait()

    def drain(self) -> None:
        """
        关闭并排空全部在途读取，与 close 语义一致。
        """
        self.close()


class MarketLease:
    """
    单个行情服务代次的固定租约，支持上下文管理与幂等释放。
    """

    def __init__(self, value: MarketService, release: Callable[[], None]) -> None:
        self.value = value
        self._release = release
        self._released = False
        self._lock = Lock()

    def release(self) -> None:
        """
        幂等释放本次固定租约。
        """
        with self._lock:
            if self._released:
                return
            self._released = True
        self._release()

    def __enter__(self) -> MarketService:
        return self.value

    def __exit__(self, *_exc: object) -> None:
        self.release()


class _MarketSlot:
    def __init__(self, service: MarketService, release: Callable[[], None] | None) -> None:
        self.service = service
        self._release = release
        self._refs = 1
        self._lock = Lock()

    def retain(self) -> None:
        with self._lock:
            self._refs += 1

    def release(self) -> None:
        final: Callable[[], None] | None = None
        with self._lock:
            self._refs -= 1
            if self._refs == 0:
                final = self._release
                self._release = None
        if final is not None:
            final()


class MarketRouter(XshgCalendar):
    """
    稳定的行情路由代理：保留本地 XSHG 日历，将实时请求路由至当前代次并支持轮次固定与原子热切换。
    """

    def __init__(
        self,
        initial: MarketService,
        *,
        acquire: Callable[[], Callable[[], None]] | None = None,
    ) -> None:
        self.clock = initial.clock
        self._lock = RLock()
        self._slot = _MarketSlot(initial, acquire() if acquire is not None else None)

    def _acquire_slot(self) -> _MarketSlot:
        with self._lock:
            slot = self._slot
            slot.retain()
            return slot

    def pin(self) -> MarketLease:
        """
        固定当前活跃的行情服务实例与缓存，直到调用释放为止。
        """
        slot = self._acquire_slot()
        return MarketLease(slot.service, slot.release)

    @contextmanager
    def _current(self) -> Generator[MarketService]:
        slot = self._acquire_slot()
        try:
            yield slot.service
        finally:
            slot.release()

    def swap(
        self,
        next_service: MarketService,
        *,
        acquire: Callable[[], Callable[[], None]] | None = None,
        revoke_previous: bool = False,
    ) -> None:
        """
        原子切换到新的行情服务代次；可选立即撤销旧代次的新读取许可，不影响无关能力。
        """
        new_release = acquire() if acquire is not None else None
        new_slot = _MarketSlot(next_service, new_release)
        with self._lock:
            previous = self._slot
            self._slot = new_slot
        if revoke_previous:
            previous.service.revoke()
        previous.release()

    def stop_accepting(self) -> None:
        """
        阻止当前活跃行情服务接收新的外部读取，不阻塞等待在途调用结束。
        """
        with self._lock:
            service = self._slot.service
        service.revoke("行情服务已停止。")

    def limit_events(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> LimitEvents:
        """
        路由逐日涨停事件读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.limit_events(days, as_of, deadline)

    def supplement_limit_events(
        self, security: Security, events: LimitEvents, as_of: datetime, deadline: datetime
    ) -> LimitEvents:
        """
        路由单股收盘封板补充读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.supplement_limit_events(security, events, as_of, deadline)

    def dragon_boards(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> tuple[DragonBoard, ...]:
        """
        路由逐日龙虎榜读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.dragon_boards(days, as_of, deadline)

    def auction(self, security: Security, day: date, session: AuctionSession, deadline: datetime) -> AuctionResult:
        """
        路由最终竞价结果读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.auction(security, day, session, deadline)

    def quote(self, security: Security, deadline: datetime) -> Quote:
        """
        路由单只证券报价及盘口读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.quote(security, deadline)

    def cached_quote(self, security: Security) -> Quote | None:
        """
        路由缓存盘口查询至当前活跃行情服务。
        """
        with self._current() as service:
            return service.cached_quote(security)

    def collect_quote(self, security: Security, deadline: datetime, *, refresh: bool = True) -> Quote:
        """
        路由撮合主动盘口刷新至当前活跃行情服务。
        """
        with self._current() as service:
            return service.collect_quote(security, deadline, refresh=refresh)

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        """
        路由批量因子报价读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.quote_many(securities, deadline, fields=fields)

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        """
        路由单股辅助事实读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.facts(security, deadline, financial=financial)

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        路由批量辅助事实读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.facts_many(securities, deadline, fields=fields)

    def history(
        self,
        security: Security,
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
    ) -> History:
        """
        路由历史 K 线窗口读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.history(security, spec, as_of, deadline, refresh=refresh)

    def history_many(
        self,
        securities: tuple[Security, ...],
        spec: InputSpec,
        as_of: datetime,
        deadline: datetime,
        *,
        refresh: bool = False,
    ) -> dict[Security, History | Problem]:
        """
        路由批量历史 K 线窗口读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.history_many(securities, spec, as_of, deadline, refresh=refresh)

    def intraday_bars(self, security: Security, trading_date: date, deadline: datetime) -> HistoricalIntraday:
        """
        路由单日历史 1 分钟序列读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.intraday_bars(security, trading_date, deadline)

    def intraday_bars_many(
        self, securities: tuple[Security, ...], trading_date: date, deadline: datetime
    ) -> dict[Security, HistoricalIntraday | Problem]:
        """
        路由批量单日历史 1 分钟序列读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.intraday_bars_many(securities, trading_date, deadline)

    def daily_bars_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        deadline: datetime,
    ) -> HistoricalDailyBars:
        """
        路由历史不复权日线区间读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.daily_bars_range(security, start_date, end_date, deadline)

    def daily_bars_range_many(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
    ) -> dict[Security, HistoricalDailyBars | Problem]:
        """
        路由批量历史不复权日线区间读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.daily_bars_range_many(securities, start_date, end_date, deadline)

    def capital_changes(self, security: Security, deadline: datetime) -> CapitalChanges:
        """
        路由除权除息与股本变动记录读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.capital_changes(security, deadline)

    def capital_changes_many(
        self, securities: tuple[Security, ...], deadline: datetime
    ) -> dict[Security, CapitalChanges | Problem]:
        """
        路由批量除权除息与股本变动记录读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.capital_changes_many(securities, deadline)

    def historical_trades(self, security: Security, trading_date: date, deadline: datetime) -> HistoricalTrades:
        """
        路由单日历史分笔成交明细读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.historical_trades(security, trading_date, deadline)

    def historical_day_facts(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
    ) -> dict[Security, HistoricalDayFacts | Problem]:
        """
        路由历史逐日增强事实批量读取至当前活跃行情服务。
        """
        with self._current() as service:
            return service.historical_day_facts(securities, trading_date, deadline)

    def cached_name(self, security: Security) -> str | None:
        """
        路由进程内缓存证券简称查询至当前活跃行情服务。
        """
        with self._current() as service:
            return service.cached_name(security)

    @property
    def source_id(self) -> str:
        """
        返回当前活跃行情服务代次绑定的来源插件标识；未绑定插件时为空字符串。
        """
        with self._lock:
            service = self._slot.service
        return service.source_id

    @property
    def api_version(self) -> int:
        """
        返回当前活跃行情服务代次对应的行情能力接口主版本号。
        """
        with self._lock:
            service = self._slot.service
        return service.api_version

    @property
    def observation(self) -> tuple[datetime, bool] | None:
        """
        返回当前活跃行情服务代次的最近读取观测；切换后未读取前为 None。
        """
        with self._lock:
            service = self._slot.service
        return service.observation

    @property
    def in_flight(self) -> int:
        """
        返回当前活跃行情服务代次的在途外部读取数。
        """
        with self._lock:
            service = self._slot.service
        return service.in_flight

    def close(self) -> None:
        """
        排空当前活跃行情服务并释放槽位租约。
        """
        with self._lock:
            slot = self._slot
        slot.service.close()

    def drain(self) -> None:
        """
        排空当前活跃行情服务。
        """
        self.close()
