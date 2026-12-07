"""
宿主行情服务：实现 MarketData 协议，统一管理缓存、新鲜度、总截止、来源标记、在途排空与本地 XSHG 日历。
"""

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from threading import TIMEOUT_MAX, Condition, Event, Lock, Thread

from contracts.common import Clock, Problem, Rejected, Security
from contracts.data import History, InputSpec, Quote, SecurityFacts, Stamp

from .calendar import XshgCalendar
from .history import HistoryCache
from .reader import MarketReader, StopSignal
from .source_service import BEIJING
from .values import Cache, fresh, stamp, symbol

type Prices = tuple[Decimal | None, Decimal | None]

_FINANCE_FIELDS = frozenset({"circulating_shares", "total_shares"})


@dataclass(frozen=True)
class _CachedQuote:
    quote: Quote
    fields: frozenset[str]


@dataclass(frozen=True)
class _CachedFacts:
    facts: SecurityFacts
    fields: frozenset[str]


def _pick_quote_field(
    name: str,
    existing: _CachedQuote,
    incoming: Quote,
    incoming_fields: frozenset[str],
) -> Decimal | None:
    if name in incoming_fields:
        return getattr(incoming, name)
    if name in existing.fields:
        return getattr(existing.quote, name)
    inc_val: Decimal | None = getattr(incoming, name)
    return inc_val if inc_val is not None else getattr(existing.quote, name)


def _merge_cached_quote(existing: _CachedQuote, incoming: Quote, incoming_fields: frozenset[str]) -> _CachedQuote:
    carried = existing.fields - incoming_fields
    if not carried:
        return _CachedQuote(incoming, incoming_fields)
    kept_problems = tuple(p for p in existing.quote.problems if p.field not in incoming_fields)
    merged_problems = tuple(dict.fromkeys(kept_problems + incoming.problems))
    older_stamp = (
        existing.quote.stamp if existing.quote.stamp.received_at < incoming.stamp.received_at else incoming.stamp
    )
    merged = replace(
        incoming,
        stamp=older_stamp,
        last=_pick_quote_field("last", existing, incoming, incoming_fields),
        open=_pick_quote_field("open", existing, incoming, incoming_fields),
        previous_close=_pick_quote_field("previous_close", existing, incoming, incoming_fields),
        change_pct=_pick_quote_field("change_pct", existing, incoming, incoming_fields),
        upper_limit=_pick_quote_field("upper_limit", existing, incoming, incoming_fields),
        lower_limit=_pick_quote_field("lower_limit", existing, incoming, incoming_fields),
        high=_pick_quote_field("high", existing, incoming, incoming_fields),
        low=_pick_quote_field("low", existing, incoming, incoming_fields),
        volume_shares=_pick_quote_field("volume_shares", existing, incoming, incoming_fields),
        amount=_pick_quote_field("amount", existing, incoming, incoming_fields),
        problems=merged_problems,
    )
    return _CachedQuote(merged, existing.fields | incoming_fields)


def _merge_cached_facts(
    existing: _CachedFacts, incoming: SecurityFacts, incoming_fields: frozenset[str]
) -> _CachedFacts:
    carried = existing.fields - incoming_fields
    if not carried:
        return _CachedFacts(incoming, incoming_fields)
    circulating = (
        incoming.circulating_shares
        if "circulating_shares" in incoming_fields
        else (
            existing.facts.circulating_shares
            if "circulating_shares" in existing.fields
            else incoming.circulating_shares
        )
    )
    total = (
        incoming.total_shares
        if "total_shares" in incoming_fields
        else (existing.facts.total_shares if "total_shares" in existing.fields else incoming.total_shares)
    )
    merged = replace(incoming, circulating_shares=circulating, total_shares=total)
    return _CachedFacts(merged, existing.fields | incoming_fields)


class _CallStop:
    def __init__(self, service_stop: Event, call_stop: Event) -> None:
        self._service_stop = service_stop
        self._call_stop = call_stop

    def is_set(self) -> bool:
        return self._service_stop.is_set() or self._call_stop.is_set()


def _retag_stamp(evidence: Stamp, source: str) -> Stamp:
    return evidence if evidence.source == source else replace(evidence, source=source)


class MarketService(XshgCalendar):
    """
    宿主受管行情服务，包装单一 MarketReader 提供缓存、新鲜度、总截止、在途排空及本地 XSHG 日历。
    """

    def __init__(
        self,
        clock: Clock,
        reader: MarketReader | None = None,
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
        self._stop = Event()
        self._closed = False
        self._in_flight = 0
        self._obs_lock = Lock()
        self._observation: tuple[datetime, bool] | None = None

    def _remaining(self, deadline: datetime) -> float:
        left = (deadline - self.clock.now()).total_seconds()
        if left <= 0:
            raise Rejected(Problem("timeout", "数据读取已截止。"))
        return left

    def _record_observation(self, ok: bool) -> None:
        with self._obs_lock:
            self._observation = (self.clock.now(), ok)

    def _call[T](self, deadline: datetime, operation: Callable[[MarketReader, StopSignal], T]) -> T:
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
                self._record_observation(False)
                done.set_exception(exc)
            except Exception:  # noqa: BLE001 — 隔离读取实现异常，避免向调用方泄漏地址、凭据或协议细节。
                self._record_observation(False)
                done.set_exception(Rejected(Problem("read_failed", "上游响应无法读取。")))
            else:
                self._record_observation(True)
                done.set_result(value)
            finally:
                with self._condition:
                    self._in_flight -= 1
                    if self._in_flight == 0:
                        self._condition.notify_all()

        try:
            Thread(target=runner, name="market-call", daemon=True).start()
        except Exception:
            with self._condition:
                self._in_flight -= 1
                if self._in_flight == 0:
                    self._condition.notify_all()
            raise

        try:
            value = done.result(timeout=min(remaining, TIMEOUT_MAX))
        except TimeoutError:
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
            if full is not None and fresh(self.clock, full.stamp):
                result[security] = full
                continue
            cached = self._factor_quotes.get(security)
            if cached is not None and fresh(self.clock, cached.quote.stamp) and requested_fields <= cached.fields:
                result[security] = cached.quote
            else:
                needed.append(security)
        return result, needed

    def quote(self, security: Security, deadline: datetime) -> Quote:
        """
        读取单只证券报价及盘口；报价与盘口均未超过五秒才复用，开盘与昨收按当日固定。
        """
        symbol(security)
        self._remaining(deadline)
        cached = self._quotes.get(security)
        if cached and cached.book_stamp and fresh(self.clock, cached.stamp) and fresh(self.clock, cached.book_stamp):
            return cached

        def read(reader: MarketReader, stop: StopSignal) -> Quote:
            raw = reader.quote(security, deadline, stop=stop)
            normalized = self._normalize_quote(security, raw)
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
            symbol(security)
        if not securities:
            return {}
        self._remaining(deadline)
        requested_fields = frozenset(fields)
        result, needed = self._cached_quotes(securities, requested_fields)
        if not needed:
            return result

        def read(reader: MarketReader, stop: StopSignal) -> dict[Security, Quote | Problem]:
            raw_map = reader.quote_many(tuple(needed), deadline, fields=fields, stop=stop)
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
                    existing = self._factor_quotes.get(security)
                    if existing is not None and fresh(self.clock, existing.quote.stamp):
                        cached_entry = _merge_cached_quote(existing, entry, requested_fields)
                    else:
                        cached_entry = _CachedQuote(entry, requested_fields)
                    self._factor_quotes.put(security, cached_entry)
                    result[security] = cached_entry.quote
                else:
                    result[security] = entry
            else:
                result[security] = entry
        for security, entry in list(result.items()):
            if isinstance(entry, Quote) and not fresh(self.clock, entry.stamp):
                result[security] = Problem("expired", "批量读取完成时该证券报价已过期。", subject=security)
        return result

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        """
        读取单只证券辅助事实，按五秒复用实时状态、按当日复用股本财务事实。
        """
        symbol(security)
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
            and prior.fields >= _FINANCE_FIELDS
        )
        fetch_financial = financial and not has_today_finance

        def read(reader: MarketReader, stop: StopSignal) -> SecurityFacts:
            raw = reader.facts(security, deadline, financial=fetch_financial, stop=stop)
            return self._normalize_facts(security, raw)

        result = self._call(deadline, read)
        if fetch_financial and result.finance_stamp is not None:
            self._financial_facts.put(security, _CachedFacts(result, _FINANCE_FIELDS))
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
            symbol(security)
        if not securities:
            return {}
        self._remaining(deadline)
        requested_fin = frozenset(f for f in fields if f in _FINANCE_FIELDS)
        financial = bool(requested_fin)
        need_name = "name" in fields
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
                result[security] = SecurityFacts(
                    security, stamp(self.clock, source=self._source), None, None, None, None
                )
            if need_name:
                named = self._named_facts.get(security)
                if named is None or named.stamp.trading_date != day:
                    need_names.append(security)

        if not need_finance and not need_names:
            if need_name:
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
                            )
                            if financial
                            else named
                        )
            return result

        def fetch_batch(
            batch: tuple[Security, ...], batch_fields: tuple[str, ...]
        ) -> dict[Security, SecurityFacts | Problem]:
            def read(reader: MarketReader, stop: StopSignal) -> dict[Security, SecurityFacts | Problem]:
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

        def store_finance(security: Security, entry: SecurityFacts) -> SecurityFacts:
            if entry.finance_stamp is None:
                return entry
            existing = self._financial_facts.get(security)
            if (
                existing is not None
                and existing.facts.finance_stamp is not None
                and existing.facts.finance_stamp.trading_date == entry.finance_stamp.trading_date
            ):
                cached_entry = _merge_cached_facts(existing, entry, requested_fin)
            else:
                cached_entry = _CachedFacts(entry, requested_fin)
            self._financial_facts.put(security, cached_entry)
            return cached_entry.facts

        if need_finance and need_names and need_finance == need_names:
            fetched = fetch_batch(tuple(need_finance), fields)
            for security, entry in fetched.items():
                if isinstance(entry, SecurityFacts):
                    named_only = SecurityFacts(security, entry.stamp, entry.name, entry.ordinary_a_share, None, None)
                    self._named_facts.put(security, named_only)
                    entry = store_finance(security, entry)
                result[security] = entry
        else:
            if need_finance:
                fin_fields = tuple(f for f in fields if f in _FINANCE_FIELDS)
                fetched_fin = fetch_batch(tuple(need_finance), fin_fields)
                for security, entry in fetched_fin.items():
                    if isinstance(entry, SecurityFacts):
                        entry = store_finance(security, entry)
                    result[security] = entry
            if need_names:
                valid_name_targets = tuple(s for s in need_names if isinstance(result.get(s), SecurityFacts))
                if valid_name_targets:
                    fetched_names = fetch_batch(valid_name_targets, ("name",))
                    for security, entry in fetched_names.items():
                        if isinstance(entry, SecurityFacts):
                            self._named_facts.put(security, entry)
                        else:
                            result[security] = entry

        if need_name:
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
        symbol(security)
        self._remaining(deadline)
        if not refresh and (cached := self._history.cached(security, spec, as_of)) is not None:
            return cached
        plan = self._history.plan(security, spec, as_of, refresh=refresh)

        def read(reader: MarketReader, stop: StopSignal) -> History:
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
