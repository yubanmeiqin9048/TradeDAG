from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from threading import RLock
from typing import Literal, Protocol
from uuid import uuid4

from tradedag_sdk.data import (
    Bar,
    CapitalChanges,
    CorporateAction,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDayFacts,
    HistoricalIntraday,
    HistoricalMinuteBar,
    HistoricalMinuteKind,
    HistoricalTrades,
    History,
    InputSpec,
    LimitEvents,
    Quote,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.types import (
    BEIJING,
    Problem,
    Rejected,
    Security,
    is_etf_security,
    is_index_security,
    is_market_reference,
    is_ordinary_stock,
    price_tick,
)

from tradedag.kernel.calendar import XshgCalendar, closed_session_cutoff
from tradedag.sources.models import EphemeralPublications, SourceResult, Strategy, StrategyGroup

from .cache import LruCache
from .historical_cache import HistoricalMarketCache, _merge_security_facts
from .models import (
    ApproximationUsageSnapshot,
    ApproximationUsageTracker,
    CloseAuctionMatchingSnapshot,
    FineMatchingDayContext,
    HistoricalApproximations,
    MinuteMatchingSnapshot,
    OpenAuctionMatchingSnapshot,
)

_CHINEXT_LIMIT_REFORM_DATE = date(2020, 8, 24)
_MAIN_BOARD_IPO_REFORM_DATE = date(2023, 4, 10)
_RISK_WARNING_LIMIT_REFORM_DATE = date(2026, 7, 6)
_MIN_HISTORY_DATE = date(1990, 12, 19)
_CENT = Decimal("0.01")
_OPEN_AUCTION_TIME = time(9, 25)
_MORNING_OPEN = time(9, 30)
_MORNING_CLOSE = time(11, 30)
_AFTERNOON_OPEN = time(13, 0)
_AFTERNOON_CLOSE = time(15, 0)
_PERIOD_MINUTES: dict[str, int] = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60}
_NON_PIT_REJECT_MESSAGE = "该外部策略仅提供当前目录快照，未开启非时点选股目录近似"
_ISOLATED_INTRADAY_CODES = ("missing_input", "history_short", "unsupported", "read_failed")


@dataclass(frozen=True)
class _CachedOptional[T]:
    value: T | None


@dataclass(frozen=True)
class _CachedStaticFacts:
    facts: SecurityFacts
    covered_fields: frozenset[str]


@dataclass(frozen=True)
class _PreparedMatchingDayFrame:
    security: Security
    trading_date: date
    series_kind: HistoricalMinuteKind
    suspended: bool
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    open_auction_price: Decimal | None
    open_auction_shares: int | None
    open_auction_unmatched_shares: int | None
    bars_by_end: dict[datetime, HistoricalMinuteBar]
    close_bar: HistoricalMinuteBar | None
    volume_from_first_minute: bool = False


class PointInTimeSourceBackend(Protocol):
    """
    支持按虚拟业务评估时点读取隔离临时叠层的选股来源后端协议。
    """

    def strategies(self) -> tuple[Strategy, ...]: ...

    def strategy_groups(self) -> tuple[StrategyGroup, ...]: ...

    def candidates_at(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        as_of: datetime,
        deadline: datetime,
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        """
        按指定虚拟业务时点读取选股快照并将进度隔离在临时叠层中。
        """
        ...


@dataclass(frozen=True)
class _GroupedAction:
    ex_date: date
    cash_per_10: Decimal
    bonus_per_10: Decimal
    rights_per_10: Decimal
    rights_cost_per_10: Decimal

    @property
    def has_price_effect(self) -> bool:
        return self.cash_per_10 != 0 or self.bonus_per_10 != 0 or self.rights_per_10 != 0


def _identity(security: Security) -> Security:
    return Security(security.market, security.code)


def _validate_market_security(security: Security) -> None:
    if not is_market_reference(security):
        raise Rejected(Problem("unsupported", "不支持该证券市场或品种。", subject=security))


def _share_capital_from_actions(
    actions: tuple[CorporateAction, ...], day: date
) -> tuple[Decimal | None, Decimal | None, bool]:
    circulating: Decimal | None = None
    total: Decimal | None = None
    has_subsequent = False
    for action in sorted(actions, key=lambda item: item.ex_date):
        if action.ex_date > day:
            if (
                (action.circulating_shares_after is not None and action.circulating_shares_after > 0)
                or (action.total_shares_after is not None and action.total_shares_after > 0)
                or action.bonus_shares_per_10 > 0
                or action.rights_shares_per_10 > 0
            ):
                has_subsequent = True
            continue
        if action.circulating_shares_after is not None and action.circulating_shares_after > 0:
            circulating = action.circulating_shares_after
        if action.total_shares_after is not None and action.total_shares_after > 0:
            total = action.total_shares_after
    return circulating, total, has_subsequent


def _group_corporate_actions(actions: tuple[CorporateAction, ...], *, through: date) -> tuple[_GroupedAction, ...]:
    grouped: dict[date, _GroupedAction] = {}
    for action in sorted(actions, key=lambda item: item.ex_date):
        if action.ex_date > through:
            break
        existing = grouped.get(action.ex_date)
        rights_cost = action.rights_price * action.rights_shares_per_10
        if existing is None:
            grouped[action.ex_date] = _GroupedAction(
                ex_date=action.ex_date,
                cash_per_10=action.cash_dividend_per_10,
                bonus_per_10=action.bonus_shares_per_10,
                rights_per_10=action.rights_shares_per_10,
                rights_cost_per_10=rights_cost,
            )
        else:
            grouped[action.ex_date] = _GroupedAction(
                ex_date=action.ex_date,
                cash_per_10=existing.cash_per_10 + action.cash_dividend_per_10,
                bonus_per_10=existing.bonus_per_10 + action.bonus_shares_per_10,
                rights_per_10=existing.rights_per_10 + action.rights_shares_per_10,
                rights_cost_per_10=existing.rights_cost_per_10 + rights_cost,
            )
    return tuple(item for item in grouped.values() if item.has_price_effect)


def _apply_ex_reference(previous_close: Decimal, action: _GroupedAction, tick: Decimal) -> Decimal:
    denominator = Decimal(10) + action.bonus_per_10 + action.rights_per_10
    if denominator <= 0:
        return previous_close
    raw = (previous_close * Decimal(10) - action.cash_per_10 + action.rights_cost_per_10) / denominator
    if raw <= 0:
        return tick
    return raw.quantize(tick, rounding=ROUND_HALF_UP)


def _opening_auction(facts: HistoricalDayFacts | None) -> tuple[Decimal | None, int | None]:
    if facts is None:
        return None, None
    shares = facts.opening_auction_shares
    price = facts.opening_auction_price
    if shares == 0 or price is None or not price.is_finite() or price <= 0:
        price = None
    return price, shares if shares is not None and shares >= 0 else None


def _has_open_auction_record(day_facts: HistoricalDayFacts | None) -> bool:
    return day_facts is not None and (
        (
            day_facts.opening_auction_price is not None
            and day_facts.opening_auction_price.is_finite()
            and day_facts.opening_auction_price > 0
        )
        or (day_facts.opening_auction_shares is not None and day_facts.opening_auction_shares > 0)
    )


def _has_valid_price_limits(day_facts: HistoricalDayFacts | None) -> bool:
    return (
        day_facts is not None
        and day_facts.upper_limit is not None
        and day_facts.lower_limit is not None
        and day_facts.upper_limit.is_finite()
        and day_facts.lower_limit.is_finite()
        and day_facts.upper_limit > 0
        and day_facts.lower_limit > 0
        and day_facts.lower_limit <= day_facts.upper_limit
    )


def _normalize_minute_bars(
    intraday: HistoricalIntraday,
    *,
    open_price: Decimal | None,
    previous_close: Decimal | None,
) -> tuple[HistoricalMinuteBar, ...]:
    if not intraday.bars:
        return ()
    ordered = tuple(sorted(intraday.bars, key=lambda bar: bar.start))
    if intraday.series_kind == "ohlc":
        return ordered
    normalized: list[HistoricalMinuteBar] = []
    prev_px = open_price if (open_price is not None and open_price > 0) else previous_close
    for idx, bar in enumerate(ordered):
        o_px = (
            prev_px
            if (idx == 0 and prev_px is not None and prev_px > 0)
            else (bar.close if idx == 0 else ordered[idx - 1].close)
        )
        c_px = bar.close
        normalized.append(
            HistoricalMinuteBar(
                start=bar.start,
                end=bar.end,
                open=o_px,
                high=max(o_px, c_px),
                low=min(o_px, c_px),
                close=c_px,
                volume_shares=bar.volume_shares,
                amount=bar.amount,
            )
        )
    return tuple(normalized)


def _bucket_bounds(bar_start_bj: datetime, period_minutes: int) -> tuple[datetime, datetime] | None:
    day = bar_start_bj.date()
    bar_time = bar_start_bj.time()
    minute_of_day = bar_time.hour * 60 + bar_time.minute
    if _MORNING_OPEN <= bar_time < _MORNING_CLOSE:
        offset = minute_of_day - (9 * 60 + 30)
        base = datetime.combine(day, _MORNING_OPEN, BEIJING)
    elif _AFTERNOON_OPEN <= bar_time < _AFTERNOON_CLOSE:
        offset = minute_of_day - (13 * 60)
        base = datetime.combine(day, _AFTERNOON_OPEN, BEIJING)
    else:
        return None
    bucket_idx = offset // period_minutes
    start = base + timedelta(minutes=bucket_idx * period_minutes)
    return start, start + timedelta(minutes=period_minutes)


def _sum_optional(values: list[Decimal | None]) -> Decimal | None:
    if any(value is None for value in values):
        return None
    total = Decimal(0)
    for value in values:
        assert value is not None
        total += value
    return total


def _effective_bar_amount(bar: HistoricalMinuteBar) -> Decimal | None:
    if bar.amount is not None:
        return bar.amount
    if (
        bar.volume_shares is not None
        and bar.volume_shares.is_finite()
        and bar.volume_shares >= 0
        and bar.close.is_finite()
        and bar.close > 0
    ):
        return (bar.close * bar.volume_shares).quantize(_CENT, rounding=ROUND_HALF_UP)
    return None


def _scale_bar(bar: Bar, factor: Decimal, tick: Decimal) -> Bar:
    if factor == Decimal(1):
        return bar

    def q(val: Decimal | None) -> Decimal | None:
        if val is None:
            return None
        scaled = (val * factor).quantize(tick, rounding=ROUND_HALF_UP)
        return scaled if scaled > 0 else tick

    o = q(bar.open)
    h = q(bar.high)
    low = q(bar.low)
    c = q(bar.close)
    present = [v for v in (o, h, low, c) if v is not None]
    if present:
        if h is not None:
            h = max(h, *present)
        if low is not None:
            low = min(low, *present)
    return replace(bar, open=o, high=h, low=low, close=c)


class PointInTimeMarketData:
    """
    基于本地历史行情缓存库的确定性 `as_of` 时点行情视图，实现 `MarketData` 协议。

    在任意虚拟时刻 `T`（所属交易日 `D`）严格隔离未来价格、未来复权因子与盘中未收盘日度事件，
    并按显式 `HistoricalApproximations` 开关门控静态属性近似。
    """

    def __init__(
        self,
        cache: HistoricalMarketCache,
        *,
        as_of: datetime,
        approximations: HistoricalApproximations | None = None,
        usage: ApproximationUsageTracker | None = None,
        calendar: XshgCalendar | None = None,
        read_timeout_seconds: float = 30.0,
    ) -> None:
        self._cache = cache
        self._as_of_lock = RLock()
        self._as_of = as_of.astimezone(BEIJING)
        self._approximations = approximations if approximations is not None else HistoricalApproximations()
        self._usage = usage if usage is not None else ApproximationUsageTracker()
        self._calendar = calendar if calendar is not None else XshgCalendar()
        self._read_timeout_seconds = read_timeout_seconds
        self._intraday_cache: LruCache[tuple[Security, date], HistoricalIntraday] = LruCache(2048)
        self._day_facts_cache: LruCache[tuple[Security, date], _CachedOptional[HistoricalDayFacts]] = LruCache(4096)
        self._capital_cache: LruCache[Security, CapitalChanges] = LruCache(2048)
        self._daily_cache: LruCache[tuple[Security, date, date], tuple[HistoricalDailyBar, ...]] = LruCache(2048)
        self._static_facts_cache: LruCache[Security, _CachedStaticFacts] = LruCache(16384)
        self._etf_ratio_cache: LruCache[Security, _CachedOptional[Decimal]] = LruCache(1024)
        self._matching_frame_cache: LruCache[tuple[Security, date], _PreparedMatchingDayFrame] = LruCache(2048)

    @property
    def as_of(self) -> datetime:
        """
        返回当前虚拟北京时间评估时点。
        """
        with self._as_of_lock:
            return self._as_of

    def set_as_of(self, as_of: datetime) -> None:
        """
        推进或切换当前虚拟北京时间评估时点。
        """
        with self._as_of_lock:
            self._as_of = as_of.astimezone(BEIJING)

    @property
    def approximations(self) -> HistoricalApproximations:
        """
        返回当前生效的历史近似开关配置。
        """
        return self._approximations

    @property
    def usage(self) -> ApproximationUsageTracker:
        """
        返回当前近似使用与远期分时记录器。
        """
        return self._usage

    @property
    def cache(self) -> HistoricalMarketCache:
        """
        返回底层本地历史行情缓存服务。
        """
        return self._cache

    def _source_id(self) -> str:
        return self._cache.market.source_id or "historical"

    def _virtual_stamp(self, at: datetime, *, source: str | None = None, limit_basis: tuple = ()) -> Stamp:
        local = at.astimezone(BEIJING)
        return Stamp(
            input_id=uuid4().hex,
            received_at=local,
            source_time=local,
            trading_date=local.date(),
            source=source if source is not None else self._source_id(),
            limit_basis=limit_basis,
        )

    def real_deadline(self, caller_deadline: datetime) -> datetime:
        """
        将调用方传入的虚拟或真实截止时点换算为底层插件可用的真实墙钟截止时点。
        """
        real_now = self._cache.market.clock.now()
        current_as_of = self.as_of
        if caller_deadline > real_now:
            return caller_deadline
        virtual_left = (caller_deadline - current_as_of).total_seconds()
        if virtual_left <= 0:
            raise Rejected(Problem("timeout", "数据读取已截止。"))
        return real_now + timedelta(seconds=max(virtual_left, self._read_timeout_seconds))

    def _effective_as_of(self, requested_as_of: datetime) -> datetime:
        return min(requested_as_of.astimezone(BEIJING), self.as_of)

    def _get_intraday(self, security: Security, day: date, real_dl: datetime) -> HistoricalIntraday:
        key = (_identity(security), day)
        cached = self._intraday_cache.get(key)
        if cached is not None:
            return cached
        fetched = self._cache.intraday_bars(security, day, real_dl)
        self._intraday_cache.put(key, fetched)
        return fetched

    def _get_intraday_batch(
        self, securities: tuple[Security, ...], day: date, real_dl: datetime
    ) -> dict[Security, Problem]:
        missing: list[Security] = []
        seen: set[Security] = set()
        for sec in securities:
            ident = _identity(sec)
            if ident not in seen and self._intraday_cache.get((ident, day)) is None:
                seen.add(ident)
                missing.append(ident)
        problems: dict[Security, Problem] = {}
        if not missing:
            return problems
        fetched = self._cache.intraday_bars_many(tuple(missing), day, real_dl)
        for ident in missing:
            entry = fetched.get(ident)
            if isinstance(entry, HistoricalIntraday):
                self._intraday_cache.put((ident, day), entry)
            elif isinstance(entry, Problem):
                problems[ident] = entry
            else:
                problems[ident] = Problem("missing_input", "历史分时未返回该证券数据。", subject=ident)
        return problems

    def _get_day_facts_batch(
        self, securities: tuple[Security, ...], day: date, real_dl: datetime
    ) -> dict[Security, HistoricalDayFacts | None]:
        result: dict[Security, HistoricalDayFacts | None] = {}
        missing: list[Security] = []
        for sec in securities:
            ident = _identity(sec)
            key = (ident, day)
            found = self._day_facts_cache.get(key)
            if found is not None:
                result[ident] = found.value
            else:
                missing.append(ident)
        if missing:
            fetched = self._cache.historical_day_facts(tuple(dict.fromkeys(missing)), day, real_dl)
            for ident in missing:
                entry = fetched.get(ident)
                value = entry if isinstance(entry, HistoricalDayFacts) else None
                self._day_facts_cache.put((ident, day), _CachedOptional(value))
                result[ident] = value
        return result

    def _get_day_facts(self, security: Security, day: date, real_dl: datetime) -> HistoricalDayFacts | None:
        ident = _identity(security)
        return self._get_day_facts_batch((ident,), day, real_dl).get(ident)

    def _get_capital_changes(
        self,
        security: Security,
        day: date,
        real_dl: datetime,
        *,
        preloaded_problem: Problem | None = None,
    ) -> CapitalChanges:
        ident = _identity(security)
        cached = self._capital_cache.get(ident)
        if cached is not None:
            return cached
        if preloaded_problem is not None:
            raise Rejected(preloaded_problem)
        fetched = self._cache.capital_changes(ident, real_dl, through_date=day)
        self._capital_cache.put(ident, fetched)
        return fetched

    def _get_capital_changes_batch(
        self, securities: tuple[Security, ...], day: date, real_dl: datetime
    ) -> dict[Security, Problem]:
        missing: list[Security] = []
        seen: set[Security] = set()
        for sec in securities:
            ident = _identity(sec)
            if ident not in seen and self._capital_cache.get(ident) is None:
                seen.add(ident)
                missing.append(ident)
        problems: dict[Security, Problem] = {}
        if not missing:
            return problems
        fetched = self._cache.capital_changes_many(tuple(missing), real_dl, through_date=day)
        for ident in missing:
            entry = fetched.get(ident)
            if isinstance(entry, CapitalChanges):
                self._capital_cache.put(ident, entry)
            elif isinstance(entry, Problem):
                problems[ident] = entry
            else:
                problems[ident] = Problem("missing_input", "除权除息未返回该证券数据。", subject=ident)
        return problems

    def capital_changes(self, security: Security, deadline: datetime) -> CapitalChanges:
        """
        读取指定证券截至当前虚拟交易日 `as_of.date()` 的除权除息与股本变动记录。
        """
        _validate_market_security(security)
        real_dl = self.real_deadline(deadline)
        return self._get_capital_changes(security, self.as_of.date(), real_dl)

    def _get_daily_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        real_dl: datetime,
        *,
        preloaded_problems: dict[tuple[date, date], dict[Security, Problem]] | None = None,
    ) -> tuple[HistoricalDailyBar, ...]:
        ident = _identity(security)
        key = (ident, start_date, end_date)
        cached = self._daily_cache.get(key)
        if cached is not None:
            return cached
        if preloaded_problems is not None:
            prob = preloaded_problems.get((start_date, end_date), {}).get(ident)
            if prob is not None:
                raise Rejected(prob)
        fetched = self._cache.daily_bars_range(ident, start_date, end_date, real_dl)
        bars = tuple(
            sorted(
                (bar for bar in fetched.bars if start_date <= bar.trading_date <= end_date),
                key=lambda bar: bar.trading_date,
            )
        )
        self._daily_cache.put(key, bars)
        return bars

    def _get_daily_range_batch(
        self, securities: tuple[Security, ...], start_date: date, end_date: date, real_dl: datetime
    ) -> dict[Security, Problem]:
        missing: list[Security] = []
        seen: set[Security] = set()
        for sec in securities:
            ident = _identity(sec)
            if ident not in seen and self._daily_cache.get((ident, start_date, end_date)) is None:
                seen.add(ident)
                missing.append(ident)
        problems: dict[Security, Problem] = {}
        if not missing:
            return problems
        fetched = self._cache.daily_bars_range_many(tuple(missing), start_date, end_date, real_dl)
        for ident in missing:
            entry = fetched.get(ident)
            if isinstance(entry, Problem):
                problems[ident] = entry
            elif entry is None:
                problems[ident] = Problem("missing_input", "历史日线未返回该证券数据。", subject=ident)
            else:
                bars = tuple(
                    sorted(
                        (bar for bar in entry.bars if start_date <= bar.trading_date <= end_date),
                        key=lambda bar: bar.trading_date,
                    )
                )
                self._daily_cache.put((ident, start_date, end_date), bars)
        return problems

    def _latest_daily_close_before(
        self, security: Security, before_day: date, real_dl: datetime
    ) -> HistoricalDailyBar | None:
        end_date = before_day - timedelta(days=1)
        if end_date < _MIN_HISTORY_DATE:
            return None
        for lookback_days in (30, 365, 36500):
            start_date = max(_MIN_HISTORY_DATE, end_date - timedelta(days=lookback_days))
            bars = self._get_daily_range(security, start_date, end_date, real_dl)
            if bars:
                return bars[-1]
            if start_date == _MIN_HISTORY_DATE:
                break
        return None

    def _seed_static_facts_from_shared(self, ident: Security) -> _CachedStaticFacts | None:
        cached = self._static_facts_cache.get(ident)
        shared = self._cache.get_static_facts(ident)
        if shared is None:
            return cached
        if cached is None:
            entry = _CachedStaticFacts(shared.facts, shared.covered_fields)
            self._static_facts_cache.put(ident, entry)
            return entry
        if shared.covered_fields <= cached.covered_fields:
            return cached
        merged = _merge_security_facts(ident, cached.facts, shared.facts, shared.covered_fields)
        entry = _CachedStaticFacts(merged, cached.covered_fields | shared.covered_fields)
        self._static_facts_cache.put(ident, entry)
        return entry

    def _merge_static_facts(self, security: Security, fetched: SecurityFacts, covered: frozenset[str]) -> SecurityFacts:
        ident = _identity(security)
        shared = self._cache.merge_static_facts(ident, fetched, covered)
        existing = self._static_facts_cache.get(ident)
        if existing is None:
            self._static_facts_cache.put(ident, _CachedStaticFacts(shared.facts, shared.covered_fields))
            return shared.facts
        merged = _merge_security_facts(ident, existing.facts, shared.facts, shared.covered_fields)
        self._static_facts_cache.put(ident, _CachedStaticFacts(merged, existing.covered_fields | shared.covered_fields))
        return merged

    def _try_static_facts(self, security: Security, fields: tuple[str, ...], real_dl: datetime) -> SecurityFacts | None:
        ident = _identity(security)
        need = frozenset(fields)
        cached = self._static_facts_cache.get(ident)
        if cached is not None and need <= cached.covered_fields:
            return cached.facts
        cached = self._seed_static_facts_from_shared(ident)
        if cached is not None and need <= cached.covered_fields:
            return cached.facts
        missing = need - (cached.covered_fields if cached is not None else frozenset())
        latest = cached.facts if cached is not None else None
        batch_fields = tuple(dict.fromkeys(f for f in fields if f in missing))
        if batch_fields:
            try:
                fetched = self._cache.market.facts_many((ident,), real_dl, fields=batch_fields)
            except Rejected as exc:
                if exc.problem.code in ("missing_input", "unsupported", "read_failed"):
                    return latest
                raise
            entry = fetched.get(ident)
            if isinstance(entry, SecurityFacts):
                latest = self._merge_static_facts(ident, entry, frozenset(batch_fields))
        return latest

    def _fetch_static_facts_batch(
        self,
        securities: tuple[Security, ...],
        fields: tuple[str, ...],
        real_dl: datetime,
        *,
        tolerate_read_failed: bool = False,
    ) -> dict[Security, SecurityFacts | Problem]:
        need = frozenset(fields)
        result: dict[Security, SecurityFacts | Problem] = {}
        missing_batch: list[Security] = []
        for sec in securities:
            ident = _identity(sec)
            cached = self._static_facts_cache.get(ident)
            if cached is not None and need <= cached.covered_fields:
                result[ident] = cached.facts
                continue
            cached = self._seed_static_facts_from_shared(ident)
            if cached is not None and need <= cached.covered_fields:
                result[ident] = cached.facts
                continue
            missing_batch.append(ident)

        batch_fields = tuple(dict.fromkeys(fields))
        if missing_batch and batch_fields:
            try:
                fetched = self._cache.market.facts_many(
                    tuple(dict.fromkeys(missing_batch)), real_dl, fields=batch_fields
                )
            except Rejected as exc:
                if tolerate_read_failed and exc.problem.code in ("missing_input", "unsupported", "read_failed"):
                    for ident in missing_batch:
                        result[ident] = replace(exc.problem, subject=exc.problem.subject or ident)
                else:
                    raise
            else:
                for ident in missing_batch:
                    entry = fetched.get(ident)
                    if isinstance(entry, SecurityFacts):
                        result[ident] = self._merge_static_facts(ident, entry, frozenset(batch_fields))
                    elif isinstance(entry, Problem):
                        result[ident] = entry
                    else:
                        result[ident] = Problem("missing_input", "来源未返回该证券的数据。", subject=ident)

        for sec in securities:
            ident = _identity(sec)
            if ident not in result:
                cached = self._static_facts_cache.get(ident)
                if cached is not None:
                    result[ident] = cached.facts
        return result

    def _etf_current_limit_ratio(self, security: Security, real_dl: datetime) -> Decimal | None:
        ident = _identity(security)
        cached = self._etf_ratio_cache.get(ident)
        if cached is not None:
            return cached.value
        ratio: Decimal | None = None
        upper: Decimal | None = None
        static_limits = self._try_static_facts(ident, ("upper_limit",), real_dl)
        if (
            static_limits is not None
            and static_limits.upper_limit is not None
            and static_limits.upper_limit.is_finite()
            and static_limits.upper_limit > 0
        ):
            upper = static_limits.upper_limit
        prev_close: Decimal | None = None
        if upper is not None:
            try:
                fetched = self._cache.market.quote_many((ident,), real_dl, fields=("previous_close",))
            except Rejected as exc:
                if exc.problem.code not in ("missing_input", "unsupported", "read_failed"):
                    raise
                fetched = {}
            entry = fetched.get(ident)
            if (
                isinstance(entry, Quote)
                and entry.previous_close is not None
                and entry.previous_close.is_finite()
                and entry.previous_close > 0
            ):
                prev_close = entry.previous_close
        if upper is not None and prev_close is not None:
            candidate = (upper / prev_close - Decimal(1)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if Decimal(0) < candidate < Decimal(1):
                ratio = candidate
        if ratio is None and is_etf_security(ident):
            static = self._try_static_facts(ident, ("name",), real_dl)
            label = ((static.security.name if static is not None else None) or security.name or "").strip().upper()
            if "退" not in label:
                ratio = (
                    Decimal("0.20")
                    if ident.market == "SH" and ident.code.startswith(("588", "589"))
                    else Decimal("0.10")
                )
        self._etf_ratio_cache.put(ident, _CachedOptional(ratio))
        return ratio

    def _previous_close_from_daily(
        self,
        security: Security,
        day: date,
        real_dl: datetime,
        *,
        preloaded_capital_problem: Problem | None = None,
    ) -> Decimal | None:
        prior_bar = self._latest_daily_close_before(security, day, real_dl)
        if prior_bar is None or not prior_bar.close.is_finite() or prior_bar.close <= 0:
            return None
        tick = price_tick(security)
        actions = _group_corporate_actions(
            self._get_capital_changes(security, day, real_dl, preloaded_problem=preloaded_capital_problem).actions,
            through=day,
        )
        ref = prior_bar.close
        for action in actions:
            if prior_bar.trading_date < action.ex_date <= day:
                ref = _apply_ex_reference(ref, action, tick)
        return ref.quantize(tick, rounding=ROUND_HALF_UP)

    def _effective_previous_close(
        self,
        security: Security,
        day: date,
        intraday: HistoricalIntraday,
        real_dl: datetime,
        *,
        preloaded_capital_problem: Problem | None = None,
    ) -> Decimal | None:
        tick = price_tick(security)
        actions = _group_corporate_actions(
            self._get_capital_changes(security, day, real_dl, preloaded_problem=preloaded_capital_problem).actions,
            through=day,
        )
        if actions:
            prior_bar = self._latest_daily_close_before(security, day, real_dl)
            if prior_bar is not None and prior_bar.close.is_finite() and prior_bar.close > 0:
                ref = prior_bar.close
                for action in actions:
                    if prior_bar.trading_date < action.ex_date <= day:
                        ref = _apply_ex_reference(ref, action, tick)
                return ref.quantize(tick, rounding=ROUND_HALF_UP)
            if (
                intraday.previous_close is not None
                and intraday.previous_close.is_finite()
                and intraday.previous_close > 0
            ):
                ref = intraday.previous_close
                for action in actions:
                    if action.ex_date == day:
                        ref = _apply_ex_reference(ref, action, tick)
                return ref.quantize(tick, rounding=ROUND_HALF_UP)
            return None
        if intraday.previous_close is not None and intraday.previous_close.is_finite() and intraday.previous_close > 0:
            return intraday.previous_close.quantize(tick, rounding=ROUND_HALF_UP)
        prior_bar = self._latest_daily_close_before(security, day, real_dl)
        if prior_bar is None or not prior_bar.close.is_finite() or prior_bar.close <= 0:
            return None
        return prior_bar.close.quantize(tick, rounding=ROUND_HALF_UP)

    def _is_ipo_no_limit_window(self, security: Security, day: date, listing_date: date | None) -> bool:
        if listing_date is None:
            return False
        if day < listing_date:
            return True
        try:
            days_since = self._calendar.held_days(listing_date, day)
        except Rejected:
            return False
        code = security.code
        if code.startswith("688"):
            return days_since < 5
        if code.startswith(("300", "301")):
            if listing_date >= _CHINEXT_LIMIT_REFORM_DATE and day >= _CHINEXT_LIMIT_REFORM_DATE:
                return days_since < 5
            return days_since == 0
        if listing_date >= _MAIN_BOARD_IPO_REFORM_DATE and day >= _MAIN_BOARD_IPO_REFORM_DATE:
            return days_since < 5
        return days_since == 0

    def _resolve_price_limits(
        self,
        security: Security,
        day: date,
        previous_close: Decimal | None,
        day_facts: HistoricalDayFacts | None,
        real_dl: datetime,
        *,
        limit_static_prefetched: bool = False,
    ) -> tuple[Decimal | None, Decimal | None]:
        tick = price_tick(security)
        if _has_valid_price_limits(day_facts):
            assert day_facts is not None
            assert day_facts.upper_limit is not None
            assert day_facts.lower_limit is not None
            return (
                day_facts.upper_limit.quantize(tick, rounding=ROUND_HALF_UP),
                day_facts.lower_limit.quantize(tick, rounding=ROUND_HALF_UP),
            )
        if is_index_security(security) or previous_close is None or previous_close <= 0:
            return None, None
        if is_ordinary_stock(security):
            if limit_static_prefetched:
                cached_static = self._static_facts_cache.get(_identity(security))
                static = cached_static.facts if cached_static is not None else None
            else:
                static = self._try_static_facts(
                    security,
                    ("listing_date", "st") if self._approximations.static_facts else ("listing_date",),
                    real_dl,
                )
            listing_date = static.listing_date if static is not None else None
            if self._is_ipo_no_limit_window(security, day, listing_date):
                return None, None
            code = security.code
            if code.startswith("688"):
                ratio = Decimal("0.20")
            elif code.startswith(("300", "301")):
                ratio = Decimal("0.20") if day >= _CHINEXT_LIMIT_REFORM_DATE else Decimal("0.10")
            elif day >= _RISK_WARNING_LIMIT_REFORM_DATE:
                ratio = Decimal("0.10")
            elif day_facts is not None and day_facts.st is not None:
                ratio = Decimal("0.05") if day_facts.st else Decimal("0.10")
            elif self._approximations.static_facts and static is not None and static.st is not None:
                self._usage.record_static_facts()
                ratio = Decimal("0.05") if static.st else Decimal("0.10")
            else:
                return None, None
            upper = max(
                previous_close + tick,
                (previous_close * (Decimal(1) + ratio)).quantize(tick, rounding=ROUND_HALF_UP),
            )
            lower = max(
                tick,
                min(
                    previous_close - tick,
                    (previous_close * (Decimal(1) - ratio)).quantize(tick, rounding=ROUND_HALF_UP),
                ),
            )
            return upper, lower
        if is_etf_security(security):
            if not self._approximations.static_facts:
                return None, None
            ratio = self._etf_current_limit_ratio(security, real_dl)
            if ratio is None:
                return None, None
            self._usage.record_static_facts()
            upper = max(
                previous_close + tick,
                (previous_close * (Decimal(1) + ratio)).quantize(tick, rounding=ROUND_HALF_UP),
            )
            lower = max(
                tick,
                min(
                    previous_close - tick,
                    (previous_close * (Decimal(1) - ratio)).quantize(tick, rounding=ROUND_HALF_UP),
                ),
            )
            return upper, lower
        return None, None

    def _previous_close_for_limits(
        self,
        security: Security,
        at: datetime,
        real_dl: datetime,
        *,
        intraday_problem: Problem | None = None,
        capital_problem: Problem | None = None,
    ) -> Decimal | None:
        day = at.date()
        if at.time() < _OPEN_AUCTION_TIME:
            previous_close = self._previous_close_from_daily(
                security, day, real_dl, preloaded_capital_problem=capital_problem
            )
            if previous_close is not None:
                return previous_close
            if intraday_problem is not None:
                if intraday_problem.code in _ISOLATED_INTRADAY_CODES:
                    return None
                raise Rejected(intraday_problem)
            try:
                intraday = self._get_intraday(security, day, real_dl)
            except Rejected as exc:
                if exc.problem.code in _ISOLATED_INTRADAY_CODES:
                    return None
                raise
            return self._effective_previous_close(
                security, day, intraday, real_dl, preloaded_capital_problem=capital_problem
            )
        if intraday_problem is not None:
            if intraday_problem.code in _ISOLATED_INTRADAY_CODES:
                return self._previous_close_from_daily(
                    security, day, real_dl, preloaded_capital_problem=capital_problem
                )
            raise Rejected(intraday_problem)
        try:
            intraday = self._get_intraday(security, day, real_dl)
        except Rejected as exc:
            if exc.problem.code in _ISOLATED_INTRADAY_CODES:
                return self._previous_close_from_daily(
                    security, day, real_dl, preloaded_capital_problem=capital_problem
                )
            raise
        return self._effective_previous_close(
            security, day, intraday, real_dl, preloaded_capital_problem=capital_problem
        )

    def _synthesize_quote(
        self,
        security: Security,
        at: datetime,
        real_dl: datetime,
        *,
        day_facts: HistoricalDayFacts | None,
        preloaded_capital_problem: Problem | None = None,
    ) -> Quote:
        day = at.date()
        t_time = at.time()
        if t_time < _OPEN_AUCTION_TIME:
            previous_close = self._previous_close_from_daily(
                security, day, real_dl, preloaded_capital_problem=preloaded_capital_problem
            )
            source = self._source_id()
            if previous_close is None:
                intraday = self._get_intraday(security, day, real_dl)
                previous_close = self._effective_previous_close(
                    security, day, intraday, real_dl, preloaded_capital_problem=preloaded_capital_problem
                )
                source = intraday.stamp.source or source
            stamp = self._virtual_stamp(at, source=source)
            return Quote(
                security=security,
                stamp=stamp,
                last=None,
                open=None,
                previous_close=previous_close,
                change_rate=None,
                bids=(),
                asks=(),
                book_stamp=None,
                high=None,
                volume_shares=None,
                amount=None,
                low=None,
                problems=(),
            )

        intraday = self._get_intraday(security, day, real_dl)
        previous_close = self._effective_previous_close(
            security, day, intraday, real_dl, preloaded_capital_problem=preloaded_capital_problem
        )
        stamp = self._virtual_stamp(at, source=intraday.stamp.source or self._source_id())

        auction_price, auction_shares = _opening_auction(day_facts)
        auction_amount = (
            (auction_price * Decimal(auction_shares)).quantize(_CENT, rounding=ROUND_HALF_UP)
            if auction_price is not None and auction_shares is not None
            else None
        )
        auction_unmatched_shares = (
            Decimal(day_facts.opening_auction_unmatched_shares)
            if day_facts is not None and day_facts.opening_auction_unmatched_shares is not None
            else None
        )
        if is_index_security(security):
            auction_unmatched_amount: Decimal | None = None
        elif (
            day_facts is not None
            and day_facts.opening_auction_unmatched_amount is not None
            and day_facts.opening_auction_unmatched_amount.is_finite()
        ):
            auction_unmatched_amount = day_facts.opening_auction_unmatched_amount
        elif day_facts is not None and day_facts.opening_auction_unmatched_shares == 0:
            auction_unmatched_amount = Decimal(0)
        elif (
            auction_price is not None
            and day_facts is not None
            and day_facts.opening_auction_unmatched_shares is not None
        ):
            auction_unmatched_amount = (auction_price * Decimal(day_facts.opening_auction_unmatched_shares)).quantize(
                _CENT, rounding=ROUND_HALF_UP
            )
        else:
            auction_unmatched_amount = None
        auction_unmatched_ratio = (
            auction_unmatched_shares / Decimal(auction_shares)
            if auction_unmatched_shares is not None
            and auction_shares is not None
            and auction_shares > 0
            and not is_index_security(security)
            else None
        )

        normalized_bars = _normalize_minute_bars(
            intraday,
            open_price=auction_price or intraday.open_price,
            previous_close=previous_close,
        )
        completed = (
            tuple(bar for bar in normalized_bars if bar.end.astimezone(BEIJING) <= at)
            if t_time >= _MORNING_OPEN
            else ()
        )
        if completed and intraday.series_kind == "tick_series":
            self._usage.record_tick_series_day(day)

        if completed:
            open_px = auction_price if auction_price is not None else completed[0].open
            highs = [bar.high for bar in completed]
            lows = [bar.low for bar in completed]
            if open_px is not None:
                highs.append(open_px)
                lows.append(open_px)
            high_px: Decimal | None = max(highs)
            low_px: Decimal | None = min(lows)
            last_px: Decimal | None = completed[-1].close
            volume_shares = _sum_optional([bar.volume_shares for bar in completed])
            amount = _sum_optional([_effective_bar_amount(bar) for bar in completed])
        elif auction_price is not None:
            open_px = auction_price
            high_px = auction_price
            low_px = auction_price
            last_px = auction_price
            volume_shares = Decimal(auction_shares) if auction_shares is not None else None
            amount = auction_amount
        else:
            open_px = None
            high_px = None
            low_px = None
            last_px = None
            volume_shares = None
            amount = None

        change_rate = (
            last_px / previous_close - Decimal(1)
            if last_px is not None and previous_close is not None and previous_close > 0
            else None
        )

        main_net_inflow: Decimal | None = None
        flow_stamp: Stamp | None = None
        if (
            t_time >= _AFTERNOON_CLOSE
            and day_facts is not None
            and day_facts.daily_main_net_inflow is not None
            and day_facts.daily_main_net_inflow.is_finite()
        ):
            main_net_inflow = day_facts.daily_main_net_inflow
            flow_stamp = self._virtual_stamp(at, source=day_facts.stamp.source or self._source_id())

        return Quote(
            security=security,
            stamp=stamp,
            last=last_px,
            open=open_px,
            previous_close=previous_close,
            change_rate=change_rate,
            bids=(),
            asks=(),
            book_stamp=None,
            high=high_px,
            volume_shares=volume_shares,
            amount=amount,
            low=low_px,
            problems=(),
            auction_amount=auction_amount,
            main_net_inflow=main_net_inflow,
            flow_stamp=flow_stamp,
            iopv=None,
            auction_unmatched_amount=auction_unmatched_amount,
            auction_unmatched_ratio=auction_unmatched_ratio,
        )

    def quote(self, security: Security, deadline: datetime) -> Quote:
        """
        在当前虚拟时刻 `as_of` 合成单只证券的不复权截面报价，五档盘口与盘中实时 IOPV 保持为空。
        """
        _validate_market_security(security)
        real_dl = self.real_deadline(deadline)
        at = self.as_of
        day_facts = self._get_day_facts(security, at.date(), real_dl)
        return self._synthesize_quote(security, at, real_dl, day_facts=day_facts)

    def quote_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, Quote | Problem]:
        """
        按因子所需字段在当前虚拟时刻 `as_of` 批量合成不复权截面报价；单只缺失逐项返回 Problem，公共故障上抛 Rejected。
        """
        unique = tuple(dict.fromkeys(securities))
        for security in unique:
            _validate_market_security(security)
        if not unique:
            return {}
        real_dl = self.real_deadline(deadline)
        at = self.as_of
        day_facts_map = self._get_day_facts_batch(unique, at.date(), real_dl)
        intraday_problems = (
            self._get_intraday_batch(unique, at.date(), real_dl) if at.time() >= _OPEN_AUCTION_TIME else {}
        )
        for security in unique:
            preload_problem = intraday_problems.get(_identity(security))
            if preload_problem is not None and preload_problem.code not in _ISOLATED_INTRADAY_CODES:
                raise Rejected(preload_problem)
        active_idents = tuple(
            dict.fromkeys(ident for security in unique if (ident := _identity(security)) not in intraday_problems)
        )
        capital_problems = self._get_capital_changes_batch(active_idents, at.date(), real_dl) if active_idents else {}
        result: dict[Security, Quote | Problem] = {}
        for security in unique:
            ident = _identity(security)
            preload_problem = intraday_problems.get(ident)
            if preload_problem is not None:
                result[security] = replace(preload_problem, subject=preload_problem.subject or security)
                continue
            try:
                result[security] = self._synthesize_quote(
                    security,
                    at,
                    real_dl,
                    day_facts=day_facts_map.get(ident),
                    preloaded_capital_problem=capital_problems.get(ident),
                )
            except Rejected as exc:
                if exc.problem.code in ("missing_input", "history_short", "unsupported"):
                    result[security] = replace(exc.problem, subject=exc.problem.subject or security)
                else:
                    raise
        return result

    def _synthesize_daily_bar_from_intraday(
        self,
        security: Security,
        at: datetime,
        real_dl: datetime,
        *,
        complete: bool,
        preloaded_intraday_problems: dict[date, dict[Security, Problem]] | None = None,
        preloaded_capital_problem: Problem | None = None,
    ) -> tuple[Bar | None, bool]:
        day = at.date()
        if self._calendar.trading_day(day) != "open":
            return None, False
        ident = _identity(security)
        if preloaded_intraday_problems is not None:
            prob = preloaded_intraday_problems.get(day, {}).get(ident)
            if prob is not None:
                if prob.code == "missing_input":
                    return None, False
                raise Rejected(prob)
        try:
            intraday = self._get_intraday(security, day, real_dl)
        except Rejected as exc:
            if exc.problem.code == "missing_input":
                return None, False
            raise
        day_facts = self._get_day_facts(security, day, real_dl)
        previous_close = self._effective_previous_close(
            security, day, intraday, real_dl, preloaded_capital_problem=preloaded_capital_problem
        )
        auction_price, auction_shares = _opening_auction(day_facts)
        normalized = _normalize_minute_bars(
            intraday, open_price=auction_price or intraday.open_price, previous_close=previous_close
        )
        completed = tuple(bar for bar in normalized if bar.end.astimezone(BEIJING) <= at)
        used_tick = False
        if completed:
            used_tick = intraday.series_kind == "tick_series"
            open_px = auction_price if auction_price is not None else completed[0].open
            highs = [bar.high for bar in completed]
            lows = [bar.low for bar in completed]
            if open_px is not None:
                highs.append(open_px)
                lows.append(open_px)
            return (
                Bar(
                    start=datetime.combine(day, _MORNING_OPEN, BEIJING),
                    end=datetime.combine(day, _AFTERNOON_CLOSE, BEIJING),
                    complete=complete,
                    open=open_px,
                    high=max(highs),
                    low=min(lows),
                    close=completed[-1].close,
                    volume_shares=_sum_optional([bar.volume_shares for bar in completed]),
                    amount=_sum_optional([_effective_bar_amount(bar) for bar in completed]),
                ),
                used_tick,
            )
        if auction_price is not None:
            shares = Decimal(auction_shares) if auction_shares is not None else None
            amt = (auction_price * shares).quantize(_CENT, rounding=ROUND_HALF_UP) if shares is not None else None
            return (
                Bar(
                    start=datetime.combine(day, _MORNING_OPEN, BEIJING),
                    end=datetime.combine(day, _AFTERNOON_CLOSE, BEIJING),
                    complete=complete,
                    open=auction_price,
                    high=auction_price,
                    low=auction_price,
                    close=auction_price,
                    volume_shares=shares,
                    amount=amt,
                ),
                False,
            )
        return None, False

    def _collect_daily_bars(
        self,
        security: Security,
        spec: InputSpec,
        at: datetime,
        real_dl: datetime,
        *,
        preloaded_intraday_problems: dict[date, dict[Security, Problem]] | None = None,
        preloaded_daily_problems: dict[tuple[date, date], dict[Security, Problem]] | None = None,
        preloaded_capital_problem: Problem | None = None,
    ) -> tuple[tuple[Bar, ...], dict[date, Decimal], tuple[date, date] | None]:
        day = at.date()
        t_time = at.time()
        in_progress_bar: Bar | None = None
        used_tick_today = False
        if spec.include_in_progress and _OPEN_AUCTION_TIME <= t_time < _AFTERNOON_CLOSE:
            in_progress_bar, used_tick_today = self._synthesize_daily_bar_from_intraday(
                security,
                at,
                real_dl,
                complete=False,
                preloaded_intraday_problems=preloaded_intraday_problems,
                preloaded_capital_problem=preloaded_capital_problem,
            )

        completed_end = day if t_time >= _AFTERNOON_CLOSE else day - timedelta(days=1)
        need_completed = max(0, spec.window - (1 if in_progress_bar is not None else 0))

        raw_daily: tuple[HistoricalDailyBar, ...] = ()
        known_range: tuple[date, date] | None = None
        if need_completed > 0 and completed_end >= _MIN_HISTORY_DATE:
            lookback_cal_days = max(need_completed * 2, need_completed + 60)
            start_date = max(_MIN_HISTORY_DATE, completed_end - timedelta(days=lookback_cal_days))
            raw_daily = self._get_daily_range(
                security, start_date, completed_end, real_dl, preloaded_problems=preloaded_daily_problems
            )
            if len(raw_daily) < need_completed and start_date > _MIN_HISTORY_DATE:
                start_date = _MIN_HISTORY_DATE
                raw_daily = self._get_daily_range(
                    security, start_date, completed_end, real_dl, preloaded_problems=preloaded_daily_problems
                )
            known_range = (start_date, completed_end)

        synthesized_eod: Bar | None = None
        used_tick_eod = False
        if t_time >= _AFTERNOON_CLOSE and need_completed > 0 and (not raw_daily or raw_daily[-1].trading_date < day):
            synthesized_eod, used_tick_eod = self._synthesize_daily_bar_from_intraday(
                security,
                at,
                real_dl,
                complete=True,
                preloaded_intraday_problems=preloaded_intraday_problems,
                preloaded_capital_problem=preloaded_capital_problem,
            )

        prior_need = max(0, need_completed - (1 if synthesized_eod is not None else 0))
        selected_raw = raw_daily[-prior_need:] if prior_need > 0 else ()
        bars: list[Bar] = [
            Bar(
                start=datetime.combine(item.trading_date, _MORNING_OPEN, BEIJING),
                end=datetime.combine(item.trading_date, _AFTERNOON_CLOSE, BEIJING),
                complete=True,
                open=item.open,
                high=item.high,
                low=item.low,
                close=item.close,
                volume_shares=item.volume_shares,
                amount=item.amount,
            )
            for item in selected_raw
        ]
        if synthesized_eod is not None:
            bars.append(synthesized_eod)
            if used_tick_eod:
                self._usage.record_tick_series_day(day)
        if in_progress_bar is not None:
            bars.append(in_progress_bar)
            if used_tick_today:
                self._usage.record_tick_series_day(day)
        if len(bars) < spec.window:
            raise Rejected(Problem("history_short", "实际 K 线根数不足。", subject=security))
        known_closes = {item.trading_date: item.close for item in raw_daily}
        if synthesized_eod is not None and synthesized_eod.close is not None:
            known_closes[day] = synthesized_eod.close
        return tuple(bars[-spec.window :]), known_closes, known_range

    def _aggregate_day_intraday(
        self,
        security: Security,
        day: date,
        period_minutes: int,
        include_in_progress: bool,
        at: datetime,
        real_dl: datetime,
        *,
        preloaded_intraday_problems: dict[date, dict[Security, Problem]] | None = None,
        preloaded_capital_problem: Problem | None = None,
    ) -> tuple[tuple[Bar, ...], bool]:
        if preloaded_intraday_problems is not None:
            prob = preloaded_intraday_problems.get(day, {}).get(_identity(security))
            if prob is not None:
                raise Rejected(prob)
        intraday = self._get_intraday(security, day, real_dl)
        if not intraday.bars:
            return (), False
        day_facts = self._get_day_facts(security, day, real_dl)
        previous_close = self._effective_previous_close(
            security, day, intraday, real_dl, preloaded_capital_problem=preloaded_capital_problem
        )
        auction_price, _ = _opening_auction(day_facts)
        normalized = _normalize_minute_bars(
            intraday, open_price=auction_price or intraday.open_price, previous_close=previous_close
        )
        eligible = tuple(bar for bar in normalized if bar.end.astimezone(BEIJING) <= at)
        if not eligible:
            return (), False

        buckets: dict[tuple[datetime, datetime], list[HistoricalMinuteBar]] = {}
        for bar in eligible:
            bounds = _bucket_bounds(bar.start.astimezone(BEIJING), period_minutes)
            if bounds is None:
                continue
            buckets.setdefault(bounds, []).append(bar)

        result: list[Bar] = []
        for (bucket_start, bucket_end), group in sorted(buckets.items(), key=lambda pair: pair[0][0]):
            complete = bucket_end <= at
            if not complete and not include_in_progress:
                continue
            result.append(
                Bar(
                    start=bucket_start,
                    end=bucket_end,
                    complete=complete,
                    open=group[0].open,
                    high=max(item.high for item in group),
                    low=min(item.low for item in group),
                    close=group[-1].close,
                    volume_shares=_sum_optional([item.volume_shares for item in group]),
                    amount=_sum_optional([_effective_bar_amount(item) for item in group]),
                )
            )
        return tuple(result), bool(result) and intraday.series_kind == "tick_series"

    def _collect_intraday_bars(
        self,
        security: Security,
        spec: InputSpec,
        at: datetime,
        real_dl: datetime,
        *,
        preloaded_intraday_problems: dict[date, dict[Security, Problem]] | None = None,
        preloaded_capital_problem: Problem | None = None,
    ) -> tuple[Bar, ...]:
        period_minutes = _PERIOD_MINUTES[spec.period]
        per_day = 240 // period_minutes
        anchor_day = at.date()
        collected_by_day: list[tuple[date, tuple[Bar, ...], bool]] = []
        total_bars = 0
        cursor = anchor_day
        max_chunks = 10
        chunk_size = max(5, (spec.window + per_day - 1) // per_day + 3)

        for _ in range(max_chunks):
            try:
                sessions = self._calendar.previous_trading_days(cursor, chunk_size)
            except Rejected:
                sessions = self._remaining_sessions_up_to(cursor)
            if not sessions:
                break
            stopped_missing = False
            for session_day in reversed(sessions):
                try:
                    day_bars, used_tick = self._aggregate_day_intraday(
                        security,
                        session_day,
                        period_minutes,
                        spec.include_in_progress,
                        at,
                        real_dl,
                        preloaded_intraday_problems=preloaded_intraday_problems,
                        preloaded_capital_problem=preloaded_capital_problem,
                    )
                except Rejected as exc:
                    if exc.problem.code == "missing_input":
                        stopped_missing = True
                        break
                    raise
                if day_bars:
                    collected_by_day.append((session_day, day_bars, used_tick))
                    total_bars += len(day_bars)
                    if total_bars >= spec.window:
                        break
            if total_bars >= spec.window or stopped_missing:
                break
            earliest_checked = sessions[0]
            cursor = earliest_checked - timedelta(days=1)
            if cursor < _MIN_HISTORY_DATE:
                break
            chunk_size = min(chunk_size * 2, 120)

        if total_bars < spec.window:
            raise Rejected(Problem("history_short", "实际 K 线根数不足。", subject=security))

        collected_by_day.reverse()
        flat: list[tuple[date, Bar, bool]] = [
            (day_key, bar, used_tick) for day_key, day_bars, used_tick in collected_by_day for bar in day_bars
        ]
        selected = flat[-spec.window :]
        for day_key, _, used_tick in selected:
            if used_tick:
                self._usage.record_tick_series_day(day_key)
        return tuple(bar for _, bar, _ in selected)

    def _remaining_sessions_up_to(self, end_day: date) -> tuple[date, ...]:
        for count in (60, 20, 5, 1):
            try:
                return self._calendar.previous_trading_days(end_day, count)
            except Rejected:
                continue
        return ()

    def _action_factor(
        self,
        security: Security,
        action: _GroupedAction,
        known_closes: dict[date, Decimal],
        known_range: tuple[date, date] | None,
        real_dl: datetime,
    ) -> Decimal:
        denom = Decimal(10) + action.bonus_per_10 + action.rights_per_10
        if denom <= 0:
            return Decimal(1)
        if action.cash_per_10 == 0 and action.rights_per_10 == 0:
            return Decimal(10) / denom
        prev_close: Decimal | None = None
        if known_range is not None and known_range[0] < action.ex_date <= known_range[1] + timedelta(days=1):
            prior_dates = [d for d in known_closes if known_range[0] <= d < action.ex_date]
            if prior_dates:
                prev_close = known_closes[max(prior_dates)]
        if prev_close is None:
            prior_bar = self._latest_daily_close_before(security, action.ex_date, real_dl)
            if prior_bar is not None:
                prev_close = prior_bar.close
        if prev_close is None or prev_close <= 0:
            return Decimal(10) / denom
        ref_raw = (prev_close * Decimal(10) - action.cash_per_10 + action.rights_cost_per_10) / denom
        if ref_raw <= 0:
            return Decimal(10) / denom
        return ref_raw / prev_close

    def _apply_adjustment(
        self,
        security: Security,
        bars: tuple[Bar, ...],
        adjustment: Literal["none", "forward", "backward"],
        anchor_day: date,
        known_closes: dict[date, Decimal],
        known_range: tuple[date, date] | None,
        real_dl: datetime,
        *,
        preloaded_capital_problem: Problem | None = None,
    ) -> tuple[Bar, ...]:
        if adjustment == "none" or not bars:
            return bars
        actions = _group_corporate_actions(
            self._get_capital_changes(
                security, anchor_day, real_dl, preloaded_problem=preloaded_capital_problem
            ).actions,
            through=anchor_day,
        )
        if not actions:
            return bars
        earliest_date = bars[0].start.astimezone(BEIJING).date()
        if adjustment == "forward":
            relevant = tuple(action for action in actions if earliest_date < action.ex_date <= anchor_day)
            if not relevant:
                return bars
        else:
            latest_date = bars[-1].start.astimezone(BEIJING).date()
            relevant = tuple(action for action in actions if action.ex_date <= latest_date)
            if not relevant:
                return bars

        factors = [
            (action.ex_date, self._action_factor(security, action, known_closes, known_range, real_dl))
            for action in relevant
        ]
        tick = price_tick(security)
        adjusted: list[Bar] = []
        for bar in bars:
            bar_date = bar.start.astimezone(BEIJING).date()
            multiplier = Decimal(1)
            if adjustment == "forward":
                for ex_date, factor in factors:
                    if bar_date < ex_date <= anchor_day:
                        multiplier *= factor
            else:
                for ex_date, factor in factors:
                    if ex_date <= bar_date and factor > 0:
                        multiplier /= factor
            adjusted.append(_scale_bar(bar, multiplier, tick))
        return tuple(adjusted)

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
        以 `min(as_of, self.as_of)` 所属交易日 `D` 为动态复权锚点合成历史 K 线窗口。

        前复权仅应用 `bar_date < ex_date <= D` 的除权除息因子，杜绝未来分红送转穿越；
        支持拼接截至 `<= T` 的当日进行中 K 线及 1 分钟序列跨时段聚合多分钟 K 线。
        """
        _validate_market_security(security)
        if spec.window < 1:
            raise Rejected(Problem("invalid", "K 线窗口根数必须为正整数。", subject=security))
        real_dl = self.real_deadline(deadline)
        at = self._effective_as_of(as_of)
        anchor_day = at.date()

        if spec.period == "day":
            raw_bars, known_closes, known_range = self._collect_daily_bars(security, spec, at, real_dl)
        else:
            raw_bars = self._collect_intraday_bars(security, spec, at, real_dl)
            known_closes = {}
            known_range = None

        adjusted = self._apply_adjustment(
            security, raw_bars, spec.adjustment, anchor_day, known_closes, known_range, real_dl
        )
        return History(security=security, spec=spec, stamp=self._virtual_stamp(at), bars=adjusted)

    def _has_today_intraday_bar(self, ident: Security, day: date, at: datetime) -> bool:
        intraday = self._intraday_cache.get((ident, day))
        if intraday is not None and any(bar.end.astimezone(BEIJING) <= at for bar in intraday.bars):
            return True
        cached_df = self._day_facts_cache.get((ident, day))
        return cached_df is not None and _has_open_auction_record(cached_df.value)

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
        在当前虚拟时刻 `as_of` 批量合成历史 K 线窗口；预拉日线、分时、逐日事实与复权除权信息并隔离成员级失败。
        """
        unique = tuple(dict.fromkeys(securities))
        for security in unique:
            _validate_market_security(security)
        if spec.window < 1:
            raise Rejected(Problem("invalid", "K 线窗口根数必须为正整数。", subject=unique[0] if unique else None))
        if not unique:
            return {}
        real_dl = self.real_deadline(deadline)
        at = self._effective_as_of(as_of)
        anchor_day = at.date()
        t_time = at.time()
        idents = tuple(dict.fromkeys(_identity(sec) for sec in unique))

        capital_problems: dict[Security, Problem] = {}
        if spec.adjustment != "none":
            capital_problems = self._get_capital_changes_batch(idents, anchor_day, real_dl)
            for prob in capital_problems.values():
                if prob.code not in _ISOLATED_INTRADAY_CODES:
                    raise Rejected(prob)

        intraday_problems_by_day: dict[date, dict[Security, Problem]] = {}
        daily_problems_by_range: dict[tuple[date, date], dict[Security, Problem]] = {}

        if spec.period == "day":
            in_progress_needed = (
                spec.include_in_progress
                and _OPEN_AUCTION_TIME <= t_time < _AFTERNOON_CLOSE
                and self._calendar.trading_day(anchor_day) == "open"
            )
            completed_end = anchor_day if t_time >= _AFTERNOON_CLOSE else anchor_day - timedelta(days=1)
            if in_progress_needed:
                self._get_day_facts_batch(idents, anchor_day, real_dl)
                today_probs = self._get_intraday_batch(idents, anchor_day, real_dl)
                for prob in today_probs.values():
                    if prob.code not in _ISOLATED_INTRADAY_CODES:
                        raise Rejected(prob)
                intraday_problems_by_day[anchor_day] = today_probs
                if completed_end >= _MIN_HISTORY_DATE:
                    by_range: dict[tuple[date, date], list[Security]] = {}
                    for ident in idents:
                        need_completed = max(
                            0, spec.window - (1 if self._has_today_intraday_bar(ident, anchor_day, at) else 0)
                        )
                        if need_completed <= 0:
                            continue
                        start_date = max(
                            _MIN_HISTORY_DATE,
                            completed_end - timedelta(days=max(need_completed * 2, need_completed + 60)),
                        )
                        by_range.setdefault((start_date, completed_end), []).append(ident)
                    for (start_date, end_date), group in by_range.items():
                        probs = self._get_daily_range_batch(tuple(group), start_date, end_date, real_dl)
                        for prob in probs.values():
                            if prob.code not in _ISOLATED_INTRADAY_CODES:
                                raise Rejected(prob)
                        daily_problems_by_range[(start_date, end_date)] = probs
            elif spec.window > 0 and completed_end >= _MIN_HISTORY_DATE:
                start_date = max(
                    _MIN_HISTORY_DATE,
                    completed_end - timedelta(days=max(spec.window * 2, spec.window + 60)),
                )
                daily_probs = self._get_daily_range_batch(idents, start_date, completed_end, real_dl)
                for prob in daily_probs.values():
                    if prob.code not in _ISOLATED_INTRADAY_CODES:
                        raise Rejected(prob)
                daily_problems_by_range[(start_date, completed_end)] = daily_probs
                if t_time >= _AFTERNOON_CLOSE and self._calendar.trading_day(anchor_day) == "open":
                    need_eod: list[Security] = []
                    for ident in idents:
                        if ident in daily_probs:
                            continue
                        cached_bars = self._daily_cache.get((ident, start_date, completed_end))
                        if not cached_bars or cached_bars[-1].trading_date < anchor_day:
                            need_eod.append(ident)
                    if need_eod:
                        self._get_day_facts_batch(tuple(need_eod), anchor_day, real_dl)
                        today_probs = self._get_intraday_batch(tuple(need_eod), anchor_day, real_dl)
                        for prob in today_probs.values():
                            if prob.code not in _ISOLATED_INTRADAY_CODES:
                                raise Rejected(prob)
                        intraday_problems_by_day[anchor_day] = today_probs
        else:
            period_minutes = _PERIOD_MINUTES[spec.period]
            per_day = 240 // period_minutes
            min_days = max(1, (spec.window + per_day - 1) // per_day + 1)
            try:
                sessions = self._calendar.previous_trading_days(anchor_day, min_days)
            except Rejected:
                sessions = self._remaining_sessions_up_to(anchor_day)
            for session_day in sessions:
                day_probs = self._get_intraday_batch(idents, session_day, real_dl)
                for prob in day_probs.values():
                    if prob.code not in _ISOLATED_INTRADAY_CODES:
                        raise Rejected(prob)
                intraday_problems_by_day[session_day] = day_probs
                self._get_day_facts_batch(idents, session_day, real_dl)

        result: dict[Security, History | Problem] = {}
        for security in unique:
            ident = _identity(security)
            cap_prob = capital_problems.get(ident)
            try:
                if spec.period == "day":
                    raw_bars, known_closes, known_range = self._collect_daily_bars(
                        security,
                        spec,
                        at,
                        real_dl,
                        preloaded_intraday_problems=intraday_problems_by_day,
                        preloaded_daily_problems=daily_problems_by_range,
                        preloaded_capital_problem=cap_prob,
                    )
                else:
                    raw_bars = self._collect_intraday_bars(
                        security,
                        spec,
                        at,
                        real_dl,
                        preloaded_intraday_problems=intraday_problems_by_day,
                        preloaded_capital_problem=cap_prob,
                    )
                    known_closes = {}
                    known_range = None
                adjusted = self._apply_adjustment(
                    security,
                    raw_bars,
                    spec.adjustment,
                    anchor_day,
                    known_closes,
                    known_range,
                    real_dl,
                    preloaded_capital_problem=cap_prob,
                )
                result[security] = History(security=security, spec=spec, stamp=self._virtual_stamp(at), bars=adjusted)
            except Rejected as exc:
                if exc.problem.code in _ISOLATED_INTRADAY_CODES:
                    result[security] = replace(exc.problem, subject=exc.problem.subject or security)
                else:
                    raise
        return result

    def dragon_boards(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> tuple[DragonBoard, ...]:
        """
        按 `closed_session_cutoff(T)` 返回已收盘交易日的龙虎榜；未达收盘截点的交易日成员保持 None。
        """
        real_dl = self.real_deadline(deadline)
        if not days:
            return ()
        at = self._effective_as_of(as_of)
        cutoff_day = closed_session_cutoff(at)
        unique_days = tuple(dict.fromkeys(days))
        eligible = tuple(day for day in unique_days if day <= cutoff_day)
        resolved: dict[date, DragonBoard] = {
            day: DragonBoard(self._virtual_stamp(at), day, None) for day in unique_days if day > cutoff_day
        }
        if eligible:
            real_now = self._cache.market.clock.now()
            query_as_of = min(real_now, datetime.combine(cutoff_day + timedelta(days=1), time(0, 0), BEIJING))
            fetched = self._cache.dragon_boards(eligible, query_as_of, real_dl)
            for board in fetched:
                resolved[board.trading_date] = replace(
                    board,
                    stamp=self._virtual_stamp(at, source=board.stamp.source or self._source_id()),
                )
        return tuple(resolved[day] for day in days)

    def limit_events(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> LimitEvents:
        """
        按 `closed_session_cutoff(T)` 返回已收盘交易日的原生涨停事件；未收盘交易日不列入完整日期亦不泄露事件。
        """
        real_dl = self.real_deadline(deadline)
        at = self._effective_as_of(as_of)
        if not days:
            return LimitEvents(self._virtual_stamp(at), frozenset(), (), days)
        cutoff_day = closed_session_cutoff(at)
        unique_days = tuple(dict.fromkeys(days))
        eligible = tuple(day for day in unique_days if day <= cutoff_day)
        if not eligible:
            return LimitEvents(self._virtual_stamp(at), frozenset(), (), days)
        fetched = self._cache.limit_events(eligible, at, real_dl)
        complete_days = frozenset(day for day in fetched.complete_days if day <= cutoff_day)
        events = tuple(event for event in fetched.events if event.trading_date <= cutoff_day)
        stamp = self._virtual_stamp(at, source=fetched.stamp.source or self._source_id())
        return LimitEvents(stamp, complete_days, events, days)

    def supplement_limit_events(
        self, security: Security, events: LimitEvents, as_of: datetime, deadline: datetime
    ) -> LimitEvents:
        """
        仅为已收盘且缺少原始涨停事件的交易日补充收盘封板状态，缺失封单额与开板次数保持 None。
        """
        real_dl = self.real_deadline(deadline)
        at = self._effective_as_of(as_of)
        cutoff_day = closed_session_cutoff(at)
        eligible_requested = tuple(day for day in events.requested_days if day <= cutoff_day)
        if not eligible_requested:
            return events
        native_filtered = tuple(event for event in events.events if event.trading_date <= cutoff_day)
        complete_filtered = frozenset(day for day in events.complete_days if day <= cutoff_day)
        delegated = LimitEvents(events.stamp, complete_filtered, native_filtered, eligible_requested)
        supplemented = self._cache.supplement_limit_events(security, delegated, at, real_dl)
        filtered_events = tuple(event for event in supplemented.events if event.trading_date <= cutoff_day)
        filtered_basis = tuple(item for item in supplemented.stamp.limit_basis if item.trading_date <= cutoff_day)
        stamp = self._virtual_stamp(
            at,
            source=supplemented.stamp.source or self._source_id(),
            limit_basis=filtered_basis,
        )
        return LimitEvents(stamp, complete_filtered, filtered_events, events.requested_days)

    def daily_main_net_inflow(
        self,
        securities: tuple[Security, ...],
        trading_date: date | None,
        deadline: datetime,
    ) -> dict[Security, Decimal | None]:
        """
        按已收盘交易日对齐读取历史日度主力净流入；盘中未达 `15:00` 前缺省对齐至前一已完成交易日，请求未收盘日期返回 None。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        for security in unique:
            _validate_market_security(security)
        if not unique:
            return {}
        real_dl = self.real_deadline(deadline)
        at = self.as_of
        cutoff_day = closed_session_cutoff(at)
        if trading_date is None:
            target_day = self._calendar.previous_trading_days(cutoff_day, 1)[-1]
        elif trading_date > cutoff_day:
            return {sec: None for sec in unique}
        else:
            target_day = trading_date
        day_facts_map = self._get_day_facts_batch(unique, target_day, real_dl)
        result: dict[Security, Decimal | None] = {}
        for sec in unique:
            df = day_facts_map.get(sec)
            flow = df.daily_main_net_inflow if df is not None else None
            result[sec] = flow if flow is not None and flow.is_finite() else None
        return result

    def _shares_from_capital_changes(
        self,
        security: Security,
        day: date,
        real_dl: datetime,
        *,
        preloaded_capital_problem: Problem | None = None,
    ) -> tuple[Decimal | None, Decimal | None, bool]:
        cap = self._get_capital_changes(security, day, real_dl, preloaded_problem=preloaded_capital_problem)
        return _share_capital_from_actions(cap.actions, day)

    def _build_facts(
        self,
        security: Security,
        at: datetime,
        real_dl: datetime,
        *,
        requested_fields: frozenset[str],
        day_facts: HistoricalDayFacts | None,
        static_entry: SecurityFacts | Problem | None,
        intraday_problem: Problem | None = None,
        capital_problem: Problem | None = None,
        share_fallback_entry: SecurityFacts | Problem | None = None,
        share_fallback_prefetched: bool = False,
        limit_static_prefetched: bool = False,
    ) -> SecurityFacts:
        day = at.date()
        ordinary = is_ordinary_stock(security)
        etf = is_etf_security(security)
        static = static_entry if isinstance(static_entry, SecurityFacts) else None

        name = static.security.name if static is not None and static.security.name else security.name
        resolved_sec = Security(security.market, security.code, name)

        suspended: bool | None = None
        if "suspended" in requested_fields:
            if _has_open_auction_record(day_facts):
                suspended = False
            else:
                cached_daily = self._cache.cached_daily_bar(security, day)
                if cached_daily is not None and cached_daily.close.is_finite() and cached_daily.close > 0:
                    suspended = False
                elif intraday_problem is not None:
                    if intraday_problem.code == "missing_input":
                        suspended = None
                    else:
                        raise Rejected(intraday_problem)
                else:
                    try:
                        intraday = self._get_intraday(security, day, real_dl)
                    except Rejected as exc:
                        if exc.problem.code == "missing_input":
                            suspended = None
                        else:
                            raise
                    else:
                        has_trade = bool(intraday.bars) or (intraday.open_price is not None and intraday.open_price > 0)
                        suspended = not has_trade

        circulating: Decimal | None = None
        total: Decimal | None = None
        if "circulating_shares" in requested_fields or "total_shares" in requested_fields:
            if day_facts is not None:
                if day_facts.circulating_shares is not None and day_facts.circulating_shares > 0:
                    circulating = day_facts.circulating_shares
                if day_facts.total_shares is not None and day_facts.total_shares > 0:
                    total = day_facts.total_shares
            if (circulating is None and "circulating_shares" in requested_fields) or (
                total is None and "total_shares" in requested_fields
            ):
                step_circ, step_total, has_subsequent = self._shares_from_capital_changes(
                    security, day, real_dl, preloaded_capital_problem=capital_problem
                )
                if circulating is None:
                    circulating = step_circ
                if total is None:
                    total = step_total
                still_need_circ = "circulating_shares" in requested_fields and circulating is None
                still_need_total = "total_shares" in requested_fields and total is None
                if (still_need_circ or still_need_total) and ordinary and not has_subsequent:
                    fallback = (
                        share_fallback_entry
                        if share_fallback_prefetched and isinstance(share_fallback_entry, SecurityFacts)
                        else None
                        if share_fallback_prefetched
                        else self._try_static_facts(
                            security,
                            ("circulating_shares", "total_shares", "listing_date"),
                            real_dl,
                        )
                    )
                    if fallback is not None and (fallback.listing_date is None or day >= fallback.listing_date):
                        if (
                            circulating is None
                            and fallback.circulating_shares is not None
                            and fallback.circulating_shares.is_finite()
                            and fallback.circulating_shares > 0
                        ):
                            circulating = fallback.circulating_shares
                        if (
                            total is None
                            and fallback.total_shares is not None
                            and fallback.total_shares.is_finite()
                            and fallback.total_shares > 0
                        ):
                            total = fallback.total_shares

        listing_date = static.listing_date if static is not None else None
        has_finance = circulating is not None or total is not None or listing_date is not None
        stamp = self._virtual_stamp(at)
        finance_stamp = self._virtual_stamp(at) if has_finance else None

        industry: str | None = None
        blocks: frozenset[str] | None = None
        t_plus_zero: bool | None = False if ordinary else None
        st: bool | None = False if (etf or is_index_security(security)) else None

        if ordinary and day_facts is not None:
            st = day_facts.st
        if self._approximations.static_facts and static is not None:
            used_static = False
            if "industry" in requested_fields and static.industry is not None:
                industry = static.industry
                used_static = True
            if "blocks" in requested_fields and static.blocks is not None:
                blocks = static.blocks
                used_static = True
            if etf and "t_plus_zero" in requested_fields and static.t_plus_zero is not None:
                t_plus_zero = static.t_plus_zero
                used_static = True
            if ordinary and st is None and "st" in requested_fields and static.st is not None:
                st = static.st
                used_static = True
            if used_static:
                self._usage.record_static_facts()

        upper_limit: Decimal | None = None
        lower_limit: Decimal | None = None
        if "upper_limit" in requested_fields or "lower_limit" in requested_fields:
            if _has_valid_price_limits(day_facts):
                upper_limit, lower_limit = self._resolve_price_limits(
                    security, day, None, day_facts, real_dl, limit_static_prefetched=limit_static_prefetched
                )
            elif not is_index_security(security):
                prev_close = self._previous_close_for_limits(
                    security,
                    at,
                    real_dl,
                    intraday_problem=intraday_problem,
                    capital_problem=capital_problem,
                )
                upper_limit, lower_limit = self._resolve_price_limits(
                    security,
                    day,
                    prev_close,
                    day_facts,
                    real_dl,
                    limit_static_prefetched=limit_static_prefetched,
                )

        return SecurityFacts(
            security=resolved_sec,
            stamp=stamp,
            ordinary_a_share=ordinary,
            st=st,
            suspended=suspended,
            circulating_shares=circulating,
            total_shares=total,
            finance_stamp=finance_stamp,
            listing_date=listing_date,
            industry=industry,
            exchange_traded_etf=etf,
            t_plus_zero=t_plus_zero,
            blocks=blocks,
            upper_limit=upper_limit,
            lower_limit=lower_limit,
        )

    def facts(self, security: Security, deadline: datetime, *, financial: bool = False) -> SecurityFacts:
        """
        在当前虚拟时刻 `as_of` 读取单只证券的历史辅助事实，静态属性受 `approximations.static_facts` 门控。
        """
        _validate_market_security(security)
        real_dl = self.real_deadline(deadline)
        at = self.as_of
        requested = {
            "name",
            "suspended",
            "st",
            "t_plus_zero",
            "industry",
            "blocks",
            "listing_date",
            "upper_limit",
            "lower_limit",
        }
        if financial:
            requested.update({"circulating_shares", "total_shares"})
        day_facts = self._get_day_facts(security, at.date(), real_dl)
        static_fields = ["name", "listing_date"]
        if self._approximations.static_facts:
            if financial:
                static_fields.extend(["industry", "blocks", "t_plus_zero", "st"])
            else:
                if is_ordinary_stock(security) and (day_facts is None or day_facts.st is None):
                    static_fields.append("st")
                if is_etf_security(security):
                    static_fields.append("t_plus_zero")
        static = self._try_static_facts(security, tuple(dict.fromkeys(static_fields)), real_dl)
        return self._build_facts(
            security,
            at,
            real_dl,
            requested_fields=frozenset(requested),
            day_facts=day_facts,
            static_entry=static,
        )

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        按因子字段在当前虚拟时刻 `as_of` 批量读取辅助事实；历史股本来自逐日事实或股本变动阶跃，当日涨跌停优先取逐日事实，静态字段按开关门控。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        for security in unique:
            _validate_market_security(security)
        if not unique:
            return {}
        real_dl = self.real_deadline(deadline)
        at = self.as_of
        requested = frozenset(fields)
        if not requested:
            stamp = self._virtual_stamp(at)
            return {
                sec: SecurityFacts(
                    sec,
                    stamp,
                    is_ordinary_stock(sec),
                    False if (is_etf_security(sec) or is_index_security(sec)) else None,
                    None,
                    exchange_traded_etf=is_etf_security(sec),
                    t_plus_zero=False if is_ordinary_stock(sec) else None,
                )
                for sec in unique
            }

        need_limits = bool(requested & {"upper_limit", "lower_limit"})
        need_day_facts = bool(
            requested & {"circulating_shares", "total_shares", "suspended", "st", "upper_limit", "lower_limit"}
        )
        day_facts_map = self._get_day_facts_batch(unique, at.date(), real_dl) if need_day_facts else {}

        capital_problems: dict[Security, Problem] = {}
        share_fallback_map: dict[Security, SecurityFacts | Problem] = {}
        share_fallback_prefetched: set[Security] = set()
        need_capital_set: list[Security] = []
        if requested & {"circulating_shares", "total_shares"}:
            for sec in unique:
                df = day_facts_map.get(sec)
                need_circ = "circulating_shares" in requested and (
                    df is None or df.circulating_shares is None or df.circulating_shares <= 0
                )
                need_total = "total_shares" in requested and (
                    df is None or df.total_shares is None or df.total_shares <= 0
                )
                if need_circ or need_total:
                    need_capital_set.append(sec)
        if need_limits:
            for sec in unique:
                if (
                    not is_index_security(sec)
                    and not _has_valid_price_limits(day_facts_map.get(sec))
                    and sec not in need_capital_set
                ):
                    need_capital_set.append(sec)
        if need_capital_set:
            capital_problems = self._get_capital_changes_batch(tuple(need_capital_set), at.date(), real_dl)
            if requested & {"circulating_shares", "total_shares"}:
                need_share_fallback: list[Security] = []
                for sec in need_capital_set:
                    if not is_ordinary_stock(sec) or sec in capital_problems:
                        continue
                    cached_cap = self._capital_cache.get(sec)
                    if cached_cap is None:
                        continue
                    df = day_facts_map.get(sec)
                    circ = (
                        df.circulating_shares
                        if df is not None and df.circulating_shares is not None and df.circulating_shares > 0
                        else None
                    )
                    tot = (
                        df.total_shares
                        if df is not None and df.total_shares is not None and df.total_shares > 0
                        else None
                    )
                    step_circ, step_total, has_subsequent = _share_capital_from_actions(cached_cap.actions, at.date())
                    circ = circ if circ is not None else step_circ
                    tot = tot if tot is not None else step_total
                    still_missing = ("circulating_shares" in requested and circ is None) or (
                        "total_shares" in requested and tot is None
                    )
                    if still_missing and not has_subsequent:
                        need_share_fallback.append(sec)
                if need_share_fallback:
                    share_fallback_map = self._fetch_static_facts_batch(
                        tuple(need_share_fallback),
                        ("circulating_shares", "total_shares", "listing_date"),
                        real_dl,
                        tolerate_read_failed=True,
                    )
                    share_fallback_prefetched.update(need_share_fallback)

        intraday_problems: dict[Security, Problem] = {}
        need_intraday: list[Security] = []
        day = at.date()
        if "suspended" in requested:
            for sec in unique:
                if _has_open_auction_record(day_facts_map.get(sec)):
                    continue
                cached_daily = self._cache.cached_daily_bar(sec, day)
                if cached_daily is not None and cached_daily.close.is_finite() and cached_daily.close > 0:
                    continue
                need_intraday.append(sec)
        if need_limits and at.time() >= _OPEN_AUCTION_TIME:
            for sec in unique:
                if (
                    not is_index_security(sec)
                    and not _has_valid_price_limits(day_facts_map.get(sec))
                    and sec not in need_intraday
                ):
                    need_intraday.append(sec)
        if need_intraday:
            intraday_problems = self._get_intraday_batch(tuple(need_intraday), day, real_dl)

        prefetched_limit_static: set[Security] = set()
        if need_limits:
            need_limit_static = tuple(
                sec for sec in unique if is_ordinary_stock(sec) and not _has_valid_price_limits(day_facts_map.get(sec))
            )
            if need_limit_static:
                limit_fields = ("listing_date", "st") if self._approximations.static_facts else ("listing_date",)
                self._fetch_static_facts_batch(need_limit_static, limit_fields, real_dl, tolerate_read_failed=True)
                prefetched_limit_static.update(need_limit_static)

        candidate_static_fields = (
            ("name", "listing_date", "industry", "blocks", "t_plus_zero", "st")
            if self._approximations.static_facts
            else ("name", "listing_date")
        )
        static_fetch_fields = tuple(field_name for field_name in candidate_static_fields if field_name in requested)

        static_map: dict[Security, SecurityFacts | Problem] = {}
        static_fields_by_sec: dict[Security, frozenset[str]] = {}
        if static_fetch_fields:
            grouped_static: dict[tuple[str, ...], list[Security]] = {}
            for sec in unique:
                df = day_facts_map.get(sec)
                sec_fields = tuple(
                    field_name
                    for field_name in static_fetch_fields
                    if (field_name != "st" or (is_ordinary_stock(sec) and (df is None or df.st is None)))
                    and (field_name != "t_plus_zero" or is_etf_security(sec))
                )
                if not sec_fields:
                    continue
                static_fields_by_sec[sec] = frozenset(sec_fields)
                grouped_static.setdefault(sec_fields, []).append(sec)
            for group_fields, group_secs in grouped_static.items():
                static_map.update(self._fetch_static_facts_batch(tuple(group_secs), group_fields, real_dl))

        out: dict[Security, SecurityFacts | Problem] = {}
        for sec in unique:
            static_entry = static_map.get(sec)
            sec_static_fields = static_fields_by_sec.get(sec, frozenset())
            if isinstance(static_entry, Problem) and not (requested - sec_static_fields):
                out[sec] = static_entry
                continue
            out[sec] = self._build_facts(
                sec,
                at,
                real_dl,
                requested_fields=requested,
                day_facts=day_facts_map.get(sec),
                static_entry=static_entry,
                intraday_problem=intraday_problems.get(sec),
                capital_problem=capital_problems.get(sec),
                share_fallback_entry=share_fallback_map.get(sec),
                share_fallback_prefetched=sec in share_fallback_prefetched,
                limit_static_prefetched=sec in prefetched_limit_static,
            )
        return out

    def cached_name(self, security: Security) -> str | None:
        """
        仅从进程内存缓存读取证券简称，不触发任何外部读取。
        """
        cached = self._static_facts_cache.get(_identity(security))
        if cached is not None and cached.facts.security.name:
            return cached.facts.security.name
        return self._cache.market.cached_name(security)

    def trading_day(self, day: date) -> Literal["open", "closed", "unknown"]:
        """
        查询本地 XSHG 交易日历判定指定自然日是否为交易日。
        """
        return self._calendar.trading_day(day)

    def previous_trading_days(self, as_of: date, count: int) -> tuple[date, ...]:
        """
        返回截至指定日（含）的升序交易日序列。
        """
        return self._calendar.previous_trading_days(as_of, count)

    def held_days(self, bought: date, as_of: date) -> int:
        """
        返回买入日（不含）至判定日（含）之间的交易所交易日数。
        """
        return self._calendar.held_days(bought, as_of)

    def _get_matching_day_frame(self, security: Security, day: date, real_dl: datetime) -> _PreparedMatchingDayFrame:
        ident = _identity(security)
        key = (ident, day)
        cached = self._matching_frame_cache.get(key)
        if cached is not None:
            return cached

        day_facts = self._get_day_facts(ident, day, real_dl)
        try:
            intraday = self._get_intraday(ident, day, real_dl)
        except Rejected as exc:
            if exc.problem.code in ("missing_input", "history_short", "unsupported"):
                empty_frame = _PreparedMatchingDayFrame(
                    security=ident,
                    trading_date=day,
                    series_kind="ohlc",
                    suspended=True,
                    upper_limit=None,
                    lower_limit=None,
                    open_auction_price=None,
                    open_auction_shares=None,
                    open_auction_unmatched_shares=None,
                    bars_by_end={},
                    close_bar=None,
                )
                self._matching_frame_cache.put(key, empty_frame)
                return empty_frame
            raise

        previous_close = self._effective_previous_close(ident, day, intraday, real_dl)
        upper_limit, lower_limit = self._resolve_price_limits(ident, day, previous_close, day_facts, real_dl)
        ordered_raw = tuple(sorted(intraday.bars, key=lambda item: item.start))
        first_raw = (
            ordered_raw[0] if ordered_raw and ordered_raw[0].start.astimezone(BEIJING).time() == _MORNING_OPEN else None
        )

        auction_price, auction_shares = _opening_auction(day_facts)
        if auction_shares != 0 and auction_price is None:
            opening = intraday.open_price
            if opening is None and intraday.series_kind == "ohlc" and first_raw is not None:
                opening = first_raw.open
            if opening is not None and opening.is_finite() and opening > 0:
                auction_price = opening
        volume_from_first_minute = False
        if auction_shares is None and first_raw is not None:
            volume = first_raw.volume_shares
            if volume is not None and volume.is_finite() and volume > 0:
                auction_shares = int(volume)
                volume_from_first_minute = True

        normalized = _normalize_minute_bars(
            intraday,
            open_price=auction_price or intraday.open_price,
            previous_close=previous_close,
        )
        bars_by_end = {bar.end.astimezone(BEIJING): bar for bar in normalized}
        close_dt = datetime.combine(day, _AFTERNOON_CLOSE, BEIJING)
        close_bar = bars_by_end.get(close_dt)
        has_trade = (
            bool(normalized)
            or (intraday.open_price is not None and intraday.open_price > 0)
            or (
                day_facts is not None
                and day_facts.opening_auction_price is not None
                and day_facts.opening_auction_price > 0
            )
        )
        frame = _PreparedMatchingDayFrame(
            security=ident,
            trading_date=day,
            series_kind=intraday.series_kind,
            suspended=not has_trade,
            upper_limit=upper_limit,
            lower_limit=lower_limit,
            open_auction_price=auction_price,
            open_auction_shares=auction_shares,
            open_auction_unmatched_shares=(
                day_facts.opening_auction_unmatched_shares if day_facts is not None else None
            ),
            bars_by_end=bars_by_end,
            close_bar=close_bar,
            volume_from_first_minute=volume_from_first_minute,
        )
        self._matching_frame_cache.put(key, frame)
        return frame

    def open_auction_matching_snapshot(
        self, security: Security, at: datetime, deadline: datetime
    ) -> OpenAuctionMatchingSnapshot:
        """
        读取 `at` 所属交易日 `09:25` 开盘集合竞价的撮合价量与涨跌停边界；严禁早于 `09:25` 或跨过 `self.as_of` 读取。
        """
        _validate_market_security(security)
        effective_at = self._effective_as_of(at)
        day = effective_at.date()
        if effective_at.time() < _OPEN_AUCTION_TIME:
            return OpenAuctionMatchingSnapshot(
                security=_identity(security),
                trading_date=day,
                price=None,
                volume_shares=None,
                unmatched_shares=None,
                upper_limit=None,
                lower_limit=None,
                suspended=False,
            )
        real_dl = self.real_deadline(deadline)
        frame = self._get_matching_day_frame(security, day, real_dl)
        price = frame.open_auction_price
        if price is None and frame.open_auction_shares:
            try:
                daily = self._get_daily_range(frame.security, day, day, real_dl)
            except Rejected as exc:
                if exc.problem.code not in ("missing_input", "history_short", "unsupported", "not_found"):
                    raise
            else:
                if daily and daily[0].open.is_finite() and daily[0].open > 0:
                    price = daily[0].open
        return OpenAuctionMatchingSnapshot(
            security=frame.security,
            trading_date=day,
            price=price,
            volume_shares=frame.open_auction_shares,
            volume_from_first_minute=frame.volume_from_first_minute,
            unmatched_shares=frame.open_auction_unmatched_shares,
            upper_limit=frame.upper_limit,
            lower_limit=frame.lower_limit,
            suspended=frame.suspended,
        )

    def minute_matching_snapshot(
        self, security: Security, bar_end: datetime, deadline: datetime
    ) -> MinuteMatchingSnapshot:
        """
        读取结束时刻为 `bar_end`（须 `<= self.as_of`）的已完成 1 分钟撮合行情包络与涨跌停边界。
        """
        _validate_market_security(security)
        target_end = bar_end.astimezone(BEIJING)
        if target_end > self.as_of:
            raise Rejected(Problem("invalid", "禁止读取晚于当前虚拟时点的分钟行情。", subject=security))
        day = target_end.date()
        real_dl = self.real_deadline(deadline)
        frame = self._get_matching_day_frame(security, day, real_dl)
        bar = frame.bars_by_end.get(target_end)
        if bar is not None and frame.series_kind == "tick_series":
            self._usage.record_tick_series_day(day)
        return MinuteMatchingSnapshot(
            security=frame.security,
            trading_date=day,
            bar=bar,
            series_kind=frame.series_kind,
            upper_limit=frame.upper_limit,
            lower_limit=frame.lower_limit,
            suspended=frame.suspended,
        )

    def close_auction_matching_snapshot(
        self, security: Security, at: datetime, deadline: datetime
    ) -> CloseAuctionMatchingSnapshot:
        """
        读取 `at` 所属交易日 `15:00` 收盘集合竞价（终盘分钟）的撮合价量与涨跌停边界。
        """
        _validate_market_security(security)
        effective_at = self._effective_as_of(at)
        day = effective_at.date()
        if effective_at.time() < _AFTERNOON_CLOSE:
            return CloseAuctionMatchingSnapshot(
                security=_identity(security),
                trading_date=day,
                price=None,
                volume_shares=None,
                upper_limit=None,
                lower_limit=None,
                suspended=False,
            )
        real_dl = self.real_deadline(deadline)
        frame = self._get_matching_day_frame(security, day, real_dl)
        close_bar = frame.close_bar
        if close_bar is not None and frame.series_kind == "tick_series":
            self._usage.record_tick_series_day(day)
        close_price = (
            close_bar.close if close_bar is not None and close_bar.close.is_finite() and close_bar.close > 0 else None
        )
        close_shares = (
            int(close_bar.volume_shares)
            if close_bar is not None
            and close_bar.volume_shares is not None
            and close_bar.volume_shares.is_finite()
            and close_bar.volume_shares >= 0
            else None
        )
        return CloseAuctionMatchingSnapshot(
            security=frame.security,
            trading_date=day,
            price=close_price,
            volume_shares=close_shares,
            upper_limit=frame.upper_limit,
            lower_limit=frame.lower_limit,
            suspended=frame.suspended,
        )

    def fine_matching_day_context(
        self, security: Security, trading_date: date, deadline: datetime
    ) -> FineMatchingDayContext:
        """
        按需拉取指定 `(证券, 交易日)` 的全天历史分笔成交明细及当日停牌与涨跌停边界上下文。
        """
        _validate_market_security(security)
        real_dl = self.real_deadline(deadline)
        frame = self._get_matching_day_frame(security, trading_date, real_dl)
        trades: HistoricalTrades | None = None
        missing_reason: str | None = None
        try:
            trades = self._cache.historical_trades(frame.security, trading_date, real_dl)
        except Rejected as exc:
            if exc.problem.code in ("missing_input", "history_short", "unsupported"):
                missing_reason = exc.problem.message
            else:
                raise

        upper_limit = frame.upper_limit
        lower_limit = frame.lower_limit
        if (
            upper_limit is None
            and lower_limit is None
            and trades is not None
            and trades.previous_close is not None
            and trades.previous_close.is_finite()
            and trades.previous_close > 0
        ):
            day_facts = self._get_day_facts(frame.security, trading_date, real_dl)
            upper_limit, lower_limit = self._resolve_price_limits(
                frame.security,
                trading_date,
                trades.previous_close,
                day_facts,
                real_dl,
            )

        has_positive_bar_or_unknown_vol = any(
            bar.volume_shares is None or (bar.volume_shares.is_finite() and bar.volume_shares > 0)
            for bar in frame.bars_by_end.values()
        )
        has_positive_open_auction = frame.open_auction_shares is not None and frame.open_auction_shares > 0
        no_market_activity = frame.suspended or (not has_positive_bar_or_unknown_vol and not has_positive_open_auction)

        return FineMatchingDayContext(
            security=frame.security,
            trading_date=trading_date,
            trades=trades,
            missing_reason=missing_reason,
            upper_limit=upper_limit,
            lower_limit=lower_limit,
            open_auction_unmatched_shares=frame.open_auction_unmatched_shares,
            suspended=no_market_activity,
        )


class PointInTimeSources:
    """
    历史回测与画布回放专用的时点选股来源视图，实现 `Sources` 协议。

    检查 `Strategy.point_in_time` 并按 `approximations.non_pit_sources` 门控；
    所有观测进度均隔离在独立 `EphemeralPublications` 沙箱中，绝不读写 `workbench.sqlite3`。
    """

    def __init__(
        self,
        backend: PointInTimeSourceBackend,
        market: PointInTimeMarketData,
        *,
        approximations: HistoricalApproximations | None = None,
        usage: ApproximationUsageTracker | None = None,
        ephemeral: EphemeralPublications | None = None,
    ) -> None:
        self._backend = backend
        self._market = market
        self._approximations = approximations if approximations is not None else market.approximations
        self._usage = usage if usage is not None else market.usage
        self._ephemeral = ephemeral if ephemeral is not None else EphemeralPublications()
        self._filtered_cache: LruCache[tuple[str, str, date, str], tuple[Security, ...]] = LruCache(256)

    def strategies(self) -> tuple[Strategy, ...]:
        """
        返回全部可用选股来源插件的外部策略目录。
        """
        return self._backend.strategies()

    def strategy_groups(self) -> tuple[StrategyGroup, ...]:
        """
        返回按插件分组的外部策略目录。
        """
        return self._backend.strategy_groups()

    def _find_strategy(self, plugin_id: str, strategy_id: str) -> Strategy | None:
        for strategy in self._backend.strategies():
            if strategy.plugin_id == plugin_id and strategy.strategy_id == strategy_id:
                return strategy
        return None

    def _filter_unlisted(
        self, members: tuple[Security, ...], trading_date: date, deadline: datetime
    ) -> tuple[Security, ...]:
        if not members:
            return ()
        facts_map = self._market.facts_many(members, deadline, fields=("listing_date",))
        kept: list[Security] = []
        for member in members:
            entry = facts_map.get(_identity(member))
            if isinstance(entry, SecurityFacts) and entry.listing_date is not None:
                if entry.listing_date > trading_date:
                    continue
            elif not is_index_security(member):
                self._usage.record_unknown_listing(member)
            kept.append(member)
        return tuple(kept)

    def _read(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        strategy = self._find_strategy(plugin_id, strategy_id)
        if strategy is not None and not strategy.point_in_time and not self._approximations.non_pit_sources:
            raise Rejected(Problem("unsupported", _NON_PIT_REJECT_MESSAGE))
        real_dl = self._market.real_deadline(deadline)
        as_of = self._market.as_of
        result = self._backend.candidates_at(plugin_id, strategy_id, trading_date, as_of, real_dl, ephemeral)
        if strategy is not None and not strategy.point_in_time:
            self._usage.record_non_pit_sources()
            if result.status == "complete" and result.members:
                cache_key = (
                    (plugin_id, strategy_id, trading_date, result.snapshot_id)
                    if result.snapshot_id is not None
                    else None
                )
                cached = self._filtered_cache.get(cache_key) if cache_key is not None else None
                if cached is not None:
                    return replace(result, members=cached)
                filtered = self._filter_unlisted(result.members, trading_date, deadline)
                if cache_key is not None:
                    self._filtered_cache.put(cache_key, filtered)
                return replace(result, members=filtered)
        return result

    def candidates(self, plugin_id: str, strategy_id: str, trading_date: date, deadline: datetime) -> SourceResult:
        """
        在当前虚拟时刻 `as_of` 读取选股快照，进度隔离在沙箱 `EphemeralPublications` 内。
        """
        return self._read(plugin_id, strategy_id, trading_date, deadline, self._ephemeral)

    def candidates_ephemeral(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        """
        在当前虚拟时刻 `as_of` 读取选股快照并将进度隔离在调用方提供的临时叠层中。
        """
        return self._read(plugin_id, strategy_id, trading_date, deadline, ephemeral)


__all__ = [
    "ApproximationUsageSnapshot",
    "ApproximationUsageTracker",
    "CloseAuctionMatchingSnapshot",
    "FineMatchingDayContext",
    "HistoricalApproximations",
    "MinuteMatchingSnapshot",
    "OpenAuctionMatchingSnapshot",
    "PointInTimeMarketData",
    "PointInTimeSourceBackend",
    "PointInTimeSources",
]
