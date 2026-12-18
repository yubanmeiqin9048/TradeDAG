"""
宿主行情服务：实现 MarketData 协议，统一管理缓存、新鲜度、总截止、来源标记、在途排空与本地 XSHG 日历。
"""

from collections.abc import Callable, Generator
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from threading import TIMEOUT_MAX, Condition, Event, Lock, Thread
from time import monotonic
from uuid import uuid4

from app.plugin_api.market import MarketCapability, StopSignal
from contracts.common import BEIJING, Clock, Problem, Rejected, Security, market_for
from contracts.data import (
    AuctionResult,
    AuctionSession,
    DragonBoard,
    History,
    InputSpec,
    LimitEvents,
    Quote,
    SecurityFacts,
    Stamp,
)
from contracts.diagnostics import logger

from .cache import Cache, fresh
from .calendar import XshgCalendar
from .history import HistoryCache, cutoff_bucket

type Prices = tuple[Decimal | None, Decimal | None]

_CAPITAL_FIELDS = frozenset({"circulating_shares", "total_shares"})
_FINANCE_FIELDS = _CAPITAL_FIELDS | {"listing_date"}


@dataclass(frozen=True)
class _CachedQuote:
    quote: Quote
    fields: frozenset[str]


@dataclass(frozen=True)
class _CachedFacts:
    facts: SecurityFacts
    fields: frozenset[str]


class _CallStop:
    def __init__(self, service_stop: Event, call_stop: Event) -> None:
        self._service_stop = service_stop
        self._call_stop = call_stop

    def is_set(self) -> bool:
        return self._service_stop.is_set() or self._call_stop.is_set()


def _validate_security(security: Security) -> None:
    if market_for(security.code) != security.market:
        raise Rejected(Problem("unsupported", "不支持该证券市场或品种。", subject=security))


def _retag_stamp(evidence: Stamp, source: str) -> Stamp:
    return evidence if evidence.source == source else replace(evidence, source=source)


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
    ) -> None:
        self.clock = clock
        self._reader = reader
        self._source = source
        self._history = HistoryCache(clock, cache_bytes=cache_bytes)
        self._facts = Cache[Security, SecurityFacts]()
        self._financial_facts = Cache[Security, _CachedFacts](2048)
        self._quotes = Cache[Security, Quote]()
        self._factor_quotes = Cache[Security, _CachedQuote](2048)
        self._named_facts = Cache[Security, SecurityFacts](2048)
        self._fixed = Cache[tuple[Security, date], Prices]()
        self._condition = Condition()
        self._pending: dict[tuple, Event] = {}
        self._boards = Cache[date, DragonBoard](64)
        self._board_lock = Lock()
        self._stop = Event()
        self._closed = False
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

    @contextmanager
    def _reading(self, key: tuple, deadline: datetime) -> Generator[None]:
        """
        同一请求只允许一个读取者填充缓存。等待者按自己的期限复查缓存，不继承前次失败。
        """
        end = monotonic() + self._remaining(deadline)
        while True:
            with self._condition:
                pending = self._pending.get(key)
                if pending is None:
                    self._pending[key] = Event()
                    break
            if not pending.wait(min(TIMEOUT_MAX, self._remaining(deadline), end - monotonic())):
                raise Rejected(Problem("timeout", "等待相同行情请求已截止。"))
        try:
            self._remaining(deadline)
            yield
        finally:
            with self._condition:
                self._pending.pop(key).set()

    def limit_events(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> LimitEvents:
        """
        固定同批完整交易日与事件；公共读取故障保留原失败口径。
        """
        result = self._call(deadline, lambda reader, stop: reader.limit_events(days, as_of, deadline, stop=stop))
        result = replace(result, requested_days=days)
        return replace(
            result,
            stamp=_retag_stamp(result.stamp, self._source),
            complete_days=result.complete_days.intersection(days),
        )

    def supplement_limit_events(
        self, security: Security, events: LimitEvents, as_of: datetime, deadline: datetime
    ) -> LimitEvents:
        """
        全市场原始事件优先。仅对单股未知日期读取已收盘的补充依据，不扩大完整名单覆盖。
        """
        native = tuple(event for event in events.events if event.security == security)
        known = events.complete_days.union(event.trading_date for event in native)
        days = tuple(day for day in events.requested_days if day not in known)
        if not days:
            return events
        sessions = self.previous_trading_days(events.requested_days[-1], len(events.requested_days) + 5)
        if sessions[5:] != events.requested_days:
            raise Rejected(Problem("read_failed", "涨停事件日期与交易日历不一致。"))
        result = self._call(
            deadline, lambda reader, stop: reader.closing_limits(security, days, sessions, as_of, deadline, stop=stop)
        )
        if result is None:
            return events
        basis = {item.trading_date: item for item in result.stamp.limit_basis}
        if len(basis) != len(result.stamp.limit_basis) or len(basis) != len(result.events):
            raise Rejected(Problem("read_failed", "补充收盘状态与推算依据数量不符。"))
        cutoff = min(as_of, self.clock.now()).astimezone(BEIJING)
        previous_dates = dict(zip(sessions[1:], sessions[:-1], strict=True))
        missing = set(days)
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
        return replace(events, stamp=_retag_stamp(result.stamp, self._source), events=native + result.events)

    def dragon_boards(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> tuple[DragonBoard, ...]:
        """
        同一来源按日复用榜单。未公布不缓存，历史时点不得使用此后获得的当日榜单。
        """
        cutoff = min(self.clock.now(), as_of).astimezone(BEIJING)

        def collect(reader: MarketCapability, stop: StopSignal) -> tuple[DragonBoard, ...]:
            boards = []
            for day in days:
                if not self._board_lock.acquire(timeout=min(TIMEOUT_MAX, self._remaining(deadline))):
                    raise Rejected(Problem("timeout", "等待龙虎榜读取超时。"))
                try:
                    self._remaining(deadline)
                    board = self._boards.get(day)
                    if day > cutoff.date() or (
                        day == cutoff.date()
                        and (cutoff.time() < time(15) or cutoff.date() < self.clock.now().astimezone(BEIJING).date())
                    ):
                        board = DragonBoard(self._local_stamp(), day, None)
                    elif board is None or (day == cutoff.date() and board.stamp.received_at > as_of):
                        board = reader.dragon_board(day, as_of, deadline, stop=stop)
                        if board.trading_date != day:
                            raise Rejected(Problem("read_failed", "龙虎榜日期与请求不符。"))
                        board = replace(board, stamp=_retag_stamp(board.stamp, self._source))
                        if board.members:
                            self._boards.put(day, board)
                    boards.append(board)
                finally:
                    self._board_lock.release()
            return tuple(boards)

        return self._call(deadline, collect)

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
                raise Rejected(Problem("read_failed", "行情服务已关闭。"))
            self._in_flight += 1

        def runner() -> None:
            try:
                value = operation(reader, stop)
            except Rejected as exc:
                logger.warning("market.rejected", plugin_id=self._source, error_code=exc.problem.code)
                self._record_observation(False)
                done.set_exception(exc)
            except Exception, SystemExit:  # noqa: BLE001  隔离读取实现异常与 SystemExit，避免泄漏细节或令等待方挂死。
                logger.exception("market.failed", plugin_id=self._source)
                self._record_observation(False)
                done.set_exception(Rejected(Problem("read_failed", "上游响应无法读取。")))
            else:
                self._record_observation(True)
                done.set_result(value)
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
        key = (security, evidence.trading_date)
        fixed_open, fixed_prev = self._fixed.get(key) or (None, None)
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

    def _cached_quotes(
        self, securities: tuple[Security, ...], requested_fields: frozenset[str]
    ) -> tuple[dict[Security, Quote | Problem], list[Security]]:
        result: dict[Security, Quote | Problem] = {}
        needed: list[Security] = []
        for security in securities:
            full = self._quotes.get(security)
            if (
                full is not None
                and fresh(self.clock, full.stamp)
                and requested_fields.isdisjoint({"main_net_inflow", "auction_price", "auction_amount"})
            ):
                result[security] = full
                continue
            cached = self._factor_quotes.get(security)
            if (
                cached is not None
                and fresh(self.clock, cached.quote.stamp)
                and requested_fields <= cached.fields
                and (
                    "main_net_inflow" not in requested_fields
                    or cached.quote.flow_stamp is not None
                    and fresh(self.clock, cached.quote.flow_stamp)
                )
            ):
                result[security] = cached.quote
            else:
                needed.append(security)
        return result, needed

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
        return self._quotes.get(security)

    def collect_quote(self, security: Security, deadline: datetime, *, refresh: bool = True) -> Quote:
        """
        撮合主动刷新盘口；共用相同证券的在途读取及其缓存，等待者独立受总截止约束。
        """
        _validate_security(security)
        previous = self._quotes.get(security)
        with self._reading(("book", security), deadline):
            return self._read_quote(security, deadline, previous if refresh else None)

    def _read_quote(self, security: Security, deadline: datetime, previous: Quote | None) -> Quote:
        cached = self._quotes.get(security)
        if (
            cached
            and cached is not previous
            and cached.book_stamp
            and fresh(self.clock, cached.stamp)
            and fresh(self.clock, cached.book_stamp)
        ):
            return cached

        def read(reader: MarketCapability, stop: StopSignal) -> Quote:
            raw = reader.quote(security, deadline, stop=stop)
            normalized = self._normalize_quote(security, raw)
            if (
                cached
                and cached.book_stamp
                and normalized.book_stamp
                and normalized.book_stamp.received_at < cached.book_stamp.received_at
            ):
                raise Rejected(Problem("invalid", "盘口采集时间倒退。", subject=security))
            if not fresh(self.clock, normalized.stamp):
                raise Rejected(Problem("expired", "本次读取的报价在盘口返回前已过期。", subject=security))
            if normalized.book_stamp is not None and not fresh(self.clock, normalized.book_stamp):
                raise Rejected(Problem("expired", "本次读取的盘口已过期。", subject=security))
            return normalized

        result = self._call(deadline, read)
        self._fixed.put((security, result.stamp.trading_date), (result.open, result.previous_close))
        self._quotes.put(security, result)
        return result

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        """
        按因子字段批量读取快照并按五秒新鲜度复用；单个缺失逐项返回 Problem，公共失败抛 Rejected。
        """
        securities = tuple(dict.fromkeys(securities))
        for security in securities:
            _validate_security(security)
        if not securities:
            return {}
        with self._reading(("quotes", frozenset(securities), frozenset(fields)), deadline):
            return self._read_quotes(securities, deadline, fields)

    def _read_quotes(
        self, securities: tuple[Security, ...], deadline: datetime, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        requested_fields = frozenset(fields)
        result, needed = self._cached_quotes(securities, requested_fields)
        if not needed:
            return result

        fetch_fields = tuple(dict.fromkeys(fields))

        def read(reader: MarketCapability, stop: StopSignal) -> dict[Security, Quote | Problem]:
            raw_map = reader.quote_many(tuple(needed), deadline, fields=fetch_fields, stop=stop)
            normalized: dict[Security, Quote | Problem] = {}
            for security in needed:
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

        fetched = self._call(deadline, read)
        for security, entry in fetched.items():
            if isinstance(entry, Quote):
                self._fixed.put((security, entry.stamp.trading_date), (entry.open, entry.previous_close))
                if fresh(self.clock, entry.stamp):
                    self._factor_quotes.put(security, _CachedQuote(entry, requested_fields))
            result[security] = entry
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

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        """
        读取单只证券辅助事实，按五秒复用实时状态、按当日复用股本财务事实。
        """
        _validate_security(security)
        self._remaining(deadline)
        day = self.clock.now().astimezone(BEIJING).date()
        cached = self._facts.get(security)
        if cached and fresh(self.clock, cached.stamp):
            if not financial:
                return cached
            if cached.finance_stamp is not None and cached.finance_stamp.trading_date == day:
                return cached
        prior = self._financial_facts.get(security) if financial else None
        has_today_finance = (
            prior is not None
            and prior.facts.finance_stamp is not None
            and prior.facts.finance_stamp.trading_date == day
            and prior.fields >= _CAPITAL_FIELDS
        )
        fetch_financial = financial and not has_today_finance

        def read(reader: MarketCapability, stop: StopSignal) -> SecurityFacts:
            raw = reader.facts(security, deadline, financial=fetch_financial, stop=stop)
            return self._normalize_facts(security, raw)

        result = self._call(deadline, read)
        if fetch_financial and result.finance_stamp is not None:
            self._financial_facts.put(security, _CachedFacts(result, _CAPITAL_FIELDS))
        elif has_today_finance and prior is not None:
            result = replace(
                result,
                circulating_shares=prior.facts.circulating_shares,
                total_shares=prior.facts.total_shares,
                finance_stamp=prior.facts.finance_stamp,
            )
        self._facts.put(security, result)
        return result

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        按当日缓存批量读取名称及股本事实；仅向原始读取请求未命中缓存的证券和字段。
        """
        securities = tuple(dict.fromkeys(securities))
        for security in securities:
            _validate_security(security)
        if not securities:
            return {}
        with self._reading(("facts", frozenset(securities), frozenset(fields)), deadline):
            return self._read_facts(securities, deadline, fields)

    def _read_facts(
        self, securities: tuple[Security, ...], deadline: datetime, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        requested_fin = frozenset(f for f in fields if f in _FINANCE_FIELDS)
        financial = bool(requested_fin)
        need_name = "name" in fields
        need_industry = "industry" in fields
        day = self.clock.now().astimezone(BEIJING).date()

        result: dict[Security, SecurityFacts | Problem] = {}
        need_finance: list[Security] = []
        need_names: list[Security] = []
        for security in securities:
            if financial:
                prior = self._financial_facts.get(security)
                if (
                    prior is not None
                    and prior.facts.finance_stamp is not None
                    and prior.facts.finance_stamp.trading_date == day
                    and requested_fin <= prior.fields
                ):
                    result[security] = prior.facts
                else:
                    need_finance.append(security)
            else:
                result[security] = SecurityFacts(security, self._local_stamp(), None, None, None, None)
            if need_name or need_industry:
                named = self._named_facts.get(security)
                if (
                    named is None
                    or named.stamp.trading_date != day
                    or need_name
                    and named.name is None
                    or need_industry
                    and named.industry is None
                ):
                    need_names.append(security)

        if not need_finance and not need_names:
            if need_name or need_industry:
                for security in securities:
                    named = self._named_facts.get(security)
                    existing = result[security]
                    if named is not None and isinstance(existing, SecurityFacts):
                        result[security] = (
                            replace(
                                existing,
                                stamp=named.stamp,
                                name=named.name,
                                ordinary_a_share=named.ordinary_a_share,
                                industry=named.industry,
                            )
                            if financial
                            else named
                        )
            return result

        def fetch_batch(
            batch: tuple[Security, ...], batch_fields: tuple[str, ...]
        ) -> dict[Security, SecurityFacts | Problem]:
            def read(reader: MarketCapability, stop: StopSignal) -> dict[Security, SecurityFacts | Problem]:
                raw_map = reader.facts_many(batch, deadline, fields=batch_fields, stop=stop)
                normalized: dict[Security, SecurityFacts | Problem] = {}
                for security in batch:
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

        fetch_fin_fields = tuple(dict.fromkeys(f for f in fields if f in _FINANCE_FIELDS))

        def store_finance(security: Security, entry: SecurityFacts) -> SecurityFacts:
            if entry.finance_stamp is not None:
                self._financial_facts.put(security, _CachedFacts(entry, requested_fin))
            return entry

        if need_finance and need_names and need_finance == need_names:
            fetched = fetch_batch(tuple(need_finance), tuple(dict.fromkeys(fields)))
            for security, entry in fetched.items():
                if isinstance(entry, SecurityFacts):
                    named_only = SecurityFacts(
                        security,
                        entry.stamp,
                        entry.name,
                        entry.ordinary_a_share,
                        None,
                        None,
                        industry=entry.industry,
                    )
                    self._named_facts.put(security, named_only)
                    entry = store_finance(security, entry)
                result[security] = entry
        else:
            if need_finance:
                fetched_fin = fetch_batch(tuple(need_finance), fetch_fin_fields)
                for security, entry in fetched_fin.items():
                    if isinstance(entry, SecurityFacts):
                        entry = store_finance(security, entry)
                    result[security] = entry
            if need_names:
                valid_name_targets = tuple(s for s in need_names if isinstance(result.get(s), SecurityFacts))
                if valid_name_targets:
                    named_fields = tuple(field for field in ("name", "industry") if field in fields)
                    fetched_names = fetch_batch(valid_name_targets, named_fields)
                    for security, entry in fetched_names.items():
                        if isinstance(entry, SecurityFacts):
                            self._named_facts.put(security, entry)
                        else:
                            result[security] = entry

        if need_name or need_industry:
            for security in securities:
                existing = result.get(security)
                if isinstance(existing, SecurityFacts):
                    named = self._named_facts.get(security)
                    if named is not None:
                        result[security] = (
                            replace(
                                existing,
                                stamp=named.stamp,
                                name=named.name,
                                ordinary_a_share=named.ordinary_a_share,
                                industry=named.industry,
                            )
                            if financial
                            else named
                        )
        return result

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
        _validate_security(security)
        local = as_of.astimezone(BEIJING)
        key = ("history", security, spec, local.date(), cutoff_bucket(local, spec))
        with self._reading(key, deadline):
            return self._read_history(security, spec, as_of, deadline, refresh)

    def _read_history(
        self, security: Security, spec: InputSpec, as_of: datetime, deadline: datetime, refresh: bool
    ) -> History:
        if not refresh and (cached := self._history.cached(security, spec, as_of)) is not None:
            return cached
        plan = self._history.plan(security, spec, as_of, refresh=refresh)

        def read(reader: MarketCapability, stop: StopSignal) -> History:
            raw = reader.history(security, plan.request_spec, as_of, deadline, stop=stop)
            if raw.security != security:
                raise ValueError("证券身份不匹配。")
            evidence = _retag_stamp(raw.stamp, self._source)
            normalized = replace(raw, stamp=evidence)
            merged = self._history.merge(plan, normalized)
            if plan.boundary is None and len(merged.bars) < spec.window:
                raise Rejected(Problem("history_short", "实际 K 线根数不足。", subject=security))
            if merged.bars and not merged.bars[-1].complete and not fresh(self.clock, merged.stamp):
                raise Rejected(Problem("expired", "进行中 K 线已过期。", subject=security))
            return merged

        result = self._call(deadline, read)
        self._history.store(plan, result)
        return result

    def cached_name(self, security: Security) -> str | None:
        """
        只从宿主内存已缓存的辅助事实或当日名称中读取证券名称，不发起外部读取。
        """
        day = self.clock.now().astimezone(BEIJING).date()
        named = self._named_facts.get(security)
        if named is not None and named.stamp.trading_date == day and named.name:
            return named.name
        cached = self._facts.get(security)
        if cached is not None and cached.name:
            return cached.name
        return None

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
