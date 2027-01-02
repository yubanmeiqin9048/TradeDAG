from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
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
    HistoricalDailyMoneyFlow,
    HistoricalDailyMoneyFlows,
    HistoricalIntraday,
    HistoricalMinuteBar,
    HistoricalMinuteKind,
    HistoricalOpeningAuction,
    HistoricalPriceLimits,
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
from tradedag.sources.models import (
    EphemeralPublications,
    HistoricalSourceCoverage,
    SourceResult,
    Strategy,
    StrategyGroup,
)

from ._price_limits import GroupedAction, apply_ex_reference, group_corporate_actions, resolve_price_limits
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

_MIN_HISTORY_DATE = date(1990, 12, 19)
_CENT = Decimal("0.01")
_OPEN_AUCTION_TIME = time(9, 25)
_MORNING_OPEN = time(9, 30)
_FIRST_MINUTE_END = time(9, 31)
_MORNING_CLOSE = time(11, 30)
_AFTERNOON_OPEN = time(13, 0)
_AFTERNOON_CLOSE = time(15, 0)
_PRIOR_DAILY_LOOKBACKS = (35, 365, 36500)
_PERIOD_MINUTES: dict[str, int] = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "60m": 60}
_NON_PIT_REJECT_MESSAGE = "该外部策略仅提供当前目录快照，未开启非时点选股目录近似"
_ISOLATED_INTRADAY_CODES = ("missing_input", "history_short", "unsupported", "read_failed")
_AUCTION_QUOTE_FIELDS = frozenset({"auction_amount", "auction_unmatched_amount", "auction_unmatched_ratio"})
_OPENING_BAR_FIELDS = frozenset({"open", "volume_shares", "amount"})
_PREV_CLOSE_QUOTE_FIELDS = frozenset({"previous_close", "change_rate"})
_OHLCV_QUOTE_FIELDS = frozenset({"last", "open", "high", "low", "volume_shares", "amount", "change_rate"})
_ALL_QUOTE_FIELDS = (
    _OHLCV_QUOTE_FIELDS
    | _PREV_CLOSE_QUOTE_FIELDS
    | _AUCTION_QUOTE_FIELDS
    | frozenset({"main_net_inflow", "iopv", "book"})
)


@dataclass(frozen=True)
class _CachedOptional[T]:
    value: T | None


@dataclass(frozen=True)
class _CachedStaticFacts:
    facts: SecurityFacts
    covered_fields: frozenset[str]


@dataclass(frozen=True)
class _MinutePrefix:
    high: Decimal
    low: Decimal
    close: Decimal
    volume_shares: Decimal | None
    amount: Decimal | None


@dataclass(frozen=True)
class _PreparedMinuteSeries:
    open_anchor: Decimal | None
    previous_close: Decimal | None
    series_kind: HistoricalMinuteKind
    bars: tuple[HistoricalMinuteBar, ...]
    ends_bj: tuple[datetime, ...]
    prefixes: tuple[_MinutePrefix, ...]


class _DateIntervalCache[T]:
    def __init__(self) -> None:
        self.covered_ranges: list[tuple[date, date]] = []
        self.items_by_date: dict[date, T] = {}
        self.sorted_dates: list[date] = []
        self.delisted: bool = False

    def uncovered_span(self, start_date: date, end_date: date) -> tuple[date, date] | None:
        need_s = start_date
        need_e = end_date
        for cs, ce in self.covered_ranges:
            if ce < need_s:
                continue
            if cs > need_e:
                break
            if cs <= need_s <= ce:
                need_s = ce + timedelta(days=1)
            if cs <= need_e <= ce:
                need_e = cs - timedelta(days=1)
            if need_s > need_e:
                return None
        return (need_s, need_e) if need_s <= need_e else None

    def covers(self, start_date: date, end_date: date) -> bool:
        return self.uncovered_span(start_date, end_date) is None

    def slice_range(self, start_date: date, end_date: date) -> tuple[T, ...]:
        lo = bisect_left(self.sorted_dates, start_date)
        hi = bisect_right(self.sorted_dates, end_date)
        return tuple(self.items_by_date[d] for d in self.sorted_dates[lo:hi])

    def get_day(self, day: date) -> tuple[bool, T | None]:
        if not self.covers(day, day):
            return False, None
        return True, self.items_by_date.get(day)

    def latest_before(self, before_day: date, *, start_date: date) -> tuple[bool, T | None]:
        end_date = before_day - timedelta(days=1)
        if end_date < start_date:
            return True, None
        if not self.covers(start_date, end_date):
            return False, None
        hi = bisect_right(self.sorted_dates, end_date)
        if hi == 0:
            return True, None
        latest_date = self.sorted_dates[hi - 1]
        if latest_date < start_date:
            return True, None
        return True, self.items_by_date[latest_date]

    def latest_known_before(self, before_day: date) -> T | None:
        end_date = before_day - timedelta(days=1)
        hi = bisect_right(self.sorted_dates, end_date)
        if hi == 0:
            return None
        return self.items_by_date[self.sorted_dates[hi - 1]]

    def merge(
        self,
        start_date: date,
        end_date: date,
        items: Iterable[tuple[date, T]],
        *,
        delisted: bool = False,
        exhausted_start: bool = False,
    ) -> None:
        eff_s = _MIN_HISTORY_DATE if exhausted_start else start_date
        eff_e = end_date
        if eff_s <= eff_e:
            merged: list[tuple[date, date]] = []
            inserted = False
            for cs, ce in self.covered_ranges:
                if ce + timedelta(days=1) < eff_s:
                    merged.append((cs, ce))
                elif eff_e + timedelta(days=1) < cs:
                    if not inserted:
                        merged.append((eff_s, eff_e))
                        inserted = True
                    merged.append((cs, ce))
                else:
                    eff_s = min(eff_s, cs)
                    eff_e = max(eff_e, ce)
            if not inserted:
                merged.append((eff_s, eff_e))
            self.covered_ranges = merged
        added = False
        for item_date, item in items:
            if item_date not in self.items_by_date:
                added = True
            self.items_by_date[item_date] = item
        if added:
            self.sorted_dates = sorted(self.items_by_date)
        if delisted:
            self.delisted = True


@dataclass(frozen=True)
class _PreparedMatchingDayFrame:
    security: Security
    trading_date: date
    series_kind: HistoricalMinuteKind
    suspended: bool
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    bars_by_end: dict[datetime, HistoricalMinuteBar]
    close_bar: HistoricalMinuteBar | None
    first_raw_open: Decimal | None
    first_raw_volume: int | None
    intraday_open_price: Decimal | None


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


def _identity(security: Security) -> Security:
    return Security(security.market, security.code)


def _validate_market_security(security: Security) -> None:
    if not is_market_reference(security):
        raise Rejected(Problem("unsupported", "不支持该证券市场或品种。", subject=security))


def _valid_positive(value: Decimal | None) -> Decimal | None:
    if value is not None and value.is_finite() and value > 0:
        return value
    return None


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


def _opening_auction_fields(
    auction: HistoricalOpeningAuction | None,
) -> tuple[Decimal | None, int | None, int | None, Decimal | None]:
    if auction is None:
        return None, None, None, None
    shares = auction.matched_shares if (auction.matched_shares is not None and auction.matched_shares >= 0) else None
    price = _valid_positive(auction.price) if shares != 0 else None
    unmatched_shares = auction.unmatched_shares
    unmatched_amount = (
        auction.unmatched_amount
        if auction.unmatched_amount is not None and auction.unmatched_amount.is_finite()
        else None
    )
    return price, shares, unmatched_shares, unmatched_amount


def _has_open_auction_match(auction: HistoricalOpeningAuction | None) -> bool:
    raw_price, matched_shares, _, _ = _opening_auction_fields(auction)
    if matched_shares == 0:
        return False
    return (matched_shares is not None and matched_shares > 0) or raw_price is not None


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


def _build_prepared_minute_series(
    intraday: HistoricalIntraday,
    *,
    open_anchor: Decimal | None,
    previous_close: Decimal | None,
) -> _PreparedMinuteSeries:
    normalized = _normalize_minute_bars(intraday, open_price=open_anchor, previous_close=previous_close)
    if not normalized:
        return _PreparedMinuteSeries(
            open_anchor=open_anchor,
            previous_close=previous_close,
            series_kind=intraday.series_kind,
            bars=(),
            ends_bj=(),
            prefixes=(),
        )
    ends: list[datetime] = []
    prefixes: list[_MinutePrefix] = []
    run_high = normalized[0].high
    run_low = normalized[0].low
    vol_acc = Decimal(0)
    vol_valid = True
    amt_acc = Decimal(0)
    amt_valid = True
    for bar in normalized:
        ends.append(bar.end.astimezone(BEIJING))
        run_high = max(run_high, bar.high)
        run_low = min(run_low, bar.low)
        if vol_valid:
            if bar.volume_shares is None:
                vol_valid = False
            else:
                vol_acc += bar.volume_shares
        if amt_valid:
            eff_amt = _effective_bar_amount(bar)
            if eff_amt is None:
                amt_valid = False
            else:
                amt_acc += eff_amt
        prefixes.append(
            _MinutePrefix(
                high=run_high,
                low=run_low,
                close=bar.close,
                volume_shares=vol_acc if vol_valid else None,
                amount=amt_acc if amt_valid else None,
            )
        )
    return _PreparedMinuteSeries(
        open_anchor=open_anchor,
        previous_close=previous_close,
        series_kind=intraday.series_kind,
        bars=normalized,
        ends_bj=tuple(ends),
        prefixes=tuple(prefixes),
    )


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
        self._minute_series_cache: LruCache[tuple[Security, date], _PreparedMinuteSeries] = LruCache(2048)
        self._opening_auction_cache: LruCache[tuple[Security, date], _CachedOptional[HistoricalOpeningAuction]] = (
            LruCache(4096)
        )
        self._money_flow_cache: LruCache[Security, _DateIntervalCache[HistoricalDailyMoneyFlow]] = LruCache(2048)
        self._capital_cache: LruCache[Security, CapitalChanges] = LruCache(2048)
        self._grouped_actions_cache: LruCache[
            tuple[Security, date], tuple[CapitalChanges, tuple[GroupedAction, ...]]
        ] = LruCache()
        self._daily_cache: LruCache[Security, _DateIntervalCache[HistoricalDailyBar]] = LruCache(2048)
        self._static_facts_cache: LruCache[Security, _CachedStaticFacts] = LruCache(16384)
        self._limit_history = LruCache[tuple[Security, date], HistoricalPriceLimits](4096)
        self._etf_ratio_cache: LruCache[Security, _CachedOptional[Decimal]] = LruCache(1024)
        self._matching_frame_cache: LruCache[tuple[Security, date], _PreparedMatchingDayFrame] = LruCache(2048)
        self._prev_trading_day_cache: dict[date, date | None] = {}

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
        at = as_of.astimezone(BEIJING)
        with self._as_of_lock:
            if at.date() != self._as_of.date():
                self._matching_frame_cache.clear()
                self._minute_series_cache.clear()
                self._intraday_cache.clear()
            self._as_of = at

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

    def _closed_cutoff(self) -> date:
        return closed_session_cutoff(self._cache.market.clock.now().astimezone(BEIJING))

    def _previous_trading_day(self, day: date) -> date | None:
        if day in self._prev_trading_day_cache:
            return self._prev_trading_day_cache[day]
        prev_cal = day - timedelta(days=1)
        if prev_cal < _MIN_HISTORY_DATE:
            resolved = None
        else:
            try:
                resolved = self._calendar.previous_trading_days(prev_cal, 1)[-1]
            except Rejected:
                resolved = None
        self._prev_trading_day_cache[day] = resolved
        return resolved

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
        ident = _identity(security)
        key = (ident, day)
        cached = self._intraday_cache.get(key)
        if cached is not None:
            return cached
        fetched = self._cache.intraday_bars(ident, day, real_dl)
        self._intraday_cache.put(key, fetched)
        return fetched

    def _get_intraday_batch(
        self, securities: tuple[Security, ...], day: date, real_dl: datetime
    ) -> tuple[dict[Security, HistoricalIntraday], dict[Security, Problem]]:
        loaded: dict[Security, HistoricalIntraday] = {}
        missing: list[Security] = []
        for ident in dict.fromkeys(_identity(sec) for sec in securities):
            cached = self._intraday_cache.get((ident, day))
            if cached is None:
                missing.append(ident)
            else:
                loaded[ident] = cached
        problems: dict[Security, Problem] = {}
        if not missing:
            return loaded, problems
        fetched = self._cache.intraday_bars_many(tuple(missing), day, real_dl)
        for ident in missing:
            entry = fetched.get(ident)
            if isinstance(entry, HistoricalIntraday):
                loaded[ident] = entry
                self._intraday_cache.put((ident, day), entry)
            elif isinstance(entry, Problem):
                if entry.code not in _ISOLATED_INTRADAY_CODES:
                    raise Rejected(entry)
                problems[ident] = entry
            else:
                problems[ident] = Problem("missing_input", "历史分时未返回该证券数据。", subject=ident)
        return loaded, problems

    def _get_minute_series(
        self,
        ident: Security,
        day: date,
        intraday: HistoricalIntraday,
        *,
        open_anchor: Decimal | None,
        previous_close: Decimal | None,
    ) -> _PreparedMinuteSeries:
        key = (ident, day)
        cached = self._minute_series_cache.get(key)
        if cached is not None and (
            intraday.series_kind == "ohlc"
            or (cached.open_anchor == open_anchor and cached.previous_close == previous_close)
        ):
            return cached
        prepared = _build_prepared_minute_series(
            intraday,
            open_anchor=open_anchor,
            previous_close=previous_close,
        )
        self._minute_series_cache.put(key, prepared)
        return prepared

    def _get_opening_auctions_batch(
        self, securities: tuple[Security, ...], day: date, real_dl: datetime
    ) -> dict[Security, HistoricalOpeningAuction | None]:
        result: dict[Security, HistoricalOpeningAuction | None] = {}
        missing: list[Security] = []
        seen: set[Security] = set()
        for sec in securities:
            ident = _identity(sec)
            if ident in seen:
                continue
            seen.add(ident)
            found = self._opening_auction_cache.get((ident, day))
            if found is not None:
                result[ident] = found.value
            else:
                missing.append(ident)
        if not missing:
            return result
        fetched = self._cache.opening_auctions_many(tuple(missing), day, real_dl)
        closed = day <= self._closed_cutoff()
        for ident in missing:
            entry = fetched.get(ident)
            if isinstance(entry, HistoricalOpeningAuction):
                if closed:
                    self._opening_auction_cache.put((ident, day), _CachedOptional(entry))
                result[ident] = entry
            elif isinstance(entry, Problem):
                if entry.code not in _ISOLATED_INTRADAY_CODES:
                    raise Rejected(entry)
                result[ident] = None
            else:
                if closed:
                    self._opening_auction_cache.put((ident, day), _CachedOptional(None))
                result[ident] = None
        return result

    def _get_opening_auction(self, security: Security, day: date, real_dl: datetime) -> HistoricalOpeningAuction | None:
        ident = _identity(security)
        return self._get_opening_auctions_batch((ident,), day, real_dl).get(ident)

    def _get_money_flows_range_batch(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        real_dl: datetime,
    ) -> dict[Security, dict[date, HistoricalDailyMoneyFlow]]:
        result: dict[Security, dict[date, HistoricalDailyMoneyFlow]] = {}
        by_span: dict[tuple[date, date], list[Security]] = {}
        seen: set[Security] = set()
        for sec in securities:
            ident = _identity(sec)
            if ident in seen:
                continue
            seen.add(ident)
            interval = self._money_flow_cache.get(ident)
            if interval is not None:
                span = interval.uncovered_span(start_date, end_date)
                if span is None:
                    result[ident] = {item.trading_date: item for item in interval.slice_range(start_date, end_date)}
                    continue
            else:
                span = (start_date, end_date)
            by_span.setdefault(span, []).append(ident)

        if not by_span:
            return result

        closed_cutoff = self._closed_cutoff()
        for (need_s, need_e), group in by_span.items():
            fetched = self._cache.daily_money_flows_range_many(tuple(group), need_s, need_e, real_dl)
            for ident in group:
                entry = fetched.get(ident)
                if isinstance(entry, Problem):
                    if entry.code not in _ISOLATED_INTRADAY_CODES:
                        raise Rejected(entry)
                    interval = self._money_flow_cache.get(ident)
                    result[ident] = (
                        {item.trading_date: item for item in interval.slice_range(start_date, end_date)}
                        if interval is not None
                        else {}
                    )
                    continue
                interval = self._money_flow_cache.get(ident)
                if interval is None:
                    interval = _DateIntervalCache()
                    self._money_flow_cache.put(ident, interval)
                if isinstance(entry, HistoricalDailyMoneyFlows):
                    clamped_end = min(entry.end_date, closed_cutoff)
                    eff_start = _MIN_HISTORY_DATE if entry.exhausted_start else entry.start_date
                    if eff_start <= clamped_end:
                        interval.merge(
                            entry.start_date,
                            clamped_end,
                            ((f.trading_date, f) for f in entry.flows if f.trading_date <= closed_cutoff),
                            exhausted_start=entry.exhausted_start,
                        )
                    combined = {item.trading_date: item for item in interval.slice_range(start_date, end_date)}
                    for flow in entry.flows:
                        if start_date <= flow.trading_date <= end_date:
                            combined[flow.trading_date] = flow
                    result[ident] = combined
                else:
                    clamped_end = min(need_e, closed_cutoff)
                    if need_s <= clamped_end:
                        interval.merge(need_s, clamped_end, ())
                    result[ident] = {item.trading_date: item for item in interval.slice_range(start_date, end_date)}
        return result

    def _get_money_flows_batch(
        self, securities: tuple[Security, ...], day: date, real_dl: datetime
    ) -> dict[Security, HistoricalDailyMoneyFlow | None]:
        by_sec = self._get_money_flows_range_batch(securities, day, day, real_dl)
        return {ident: flows.get(day) for ident, flows in by_sec.items()}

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

    def capital_changes_many(
        self, securities: tuple[Security, ...], deadline: datetime
    ) -> dict[Security, CapitalChanges | Problem]:
        """
        批量读取多只证券截至当前虚拟交易日 `as_of.date()` 的除权除息与股本变动记录。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        for security in unique:
            _validate_market_security(security)
        if not unique:
            return {}
        real_dl = self.real_deadline(deadline)
        day = self.as_of.date()
        problems = self._get_capital_changes_batch(unique, day, real_dl)
        result: dict[Security, CapitalChanges | Problem] = {}
        for ident in unique:
            cached = self._capital_cache.get(ident)
            if cached is not None:
                result[ident] = cached
            elif ident in problems:
                result[ident] = problems[ident]
            else:
                result[ident] = Problem("missing_input", "除权除息未返回该证券数据。", subject=ident)
        return result

    def _merge_daily_entry_into_memory(
        self,
        ident: Security,
        entry_start: date,
        entry_end: date,
        bars: tuple[HistoricalDailyBar, ...],
        *,
        delisted: bool,
        exhausted_start: bool,
        closed_cutoff: date,
    ) -> _DateIntervalCache[HistoricalDailyBar]:
        interval = self._daily_cache.get(ident)
        if interval is None:
            interval = _DateIntervalCache()
            self._daily_cache.put(ident, interval)
        clamped_end = min(entry_end, closed_cutoff)
        eff_start = _MIN_HISTORY_DATE if exhausted_start else entry_start
        if eff_start <= clamped_end:
            interval.merge(
                entry_start,
                clamped_end,
                ((bar.trading_date, bar) for bar in bars if bar.trading_date <= closed_cutoff),
                delisted=delisted,
                exhausted_start=exhausted_start,
            )
        return interval

    def _get_daily_range_batch(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        real_dl: datetime,
    ) -> tuple[dict[Security, tuple[HistoricalDailyBar, ...]], dict[Security, Problem]]:
        bars_map: dict[Security, tuple[HistoricalDailyBar, ...]] = {}
        problems: dict[Security, Problem] = {}
        if start_date > end_date or not securities:
            return bars_map, problems
        by_span: dict[tuple[date, date], list[Security]] = {}
        seen: set[Security] = set()
        for sec in securities:
            ident = _identity(sec)
            if ident in seen:
                continue
            seen.add(ident)
            interval = self._daily_cache.get(ident)
            if interval is not None:
                span = interval.uncovered_span(start_date, end_date)
                if span is None:
                    bars_map[ident] = interval.slice_range(start_date, end_date)
                    continue
            else:
                span = (start_date, end_date)
            by_span.setdefault(span, []).append(ident)

        if not by_span:
            return bars_map, problems

        closed_cutoff = self._closed_cutoff()
        for (need_s, need_e), group in by_span.items():
            fetched = self._cache.daily_bars_range_many(tuple(group), need_s, need_e, real_dl)
            for ident in group:
                entry = fetched.get(ident)
                if isinstance(entry, Problem):
                    problems[ident] = entry
                elif entry is None:
                    problems[ident] = Problem("missing_input", "历史日线未返回该证券数据。", subject=ident)
                else:
                    interval = self._merge_daily_entry_into_memory(
                        ident,
                        entry.start_date,
                        entry.end_date,
                        entry.bars,
                        delisted=entry.delisted,
                        exhausted_start=entry.exhausted_start,
                        closed_cutoff=closed_cutoff,
                    )
                    if end_date <= closed_cutoff and interval.covers(start_date, end_date):
                        bars_map[ident] = interval.slice_range(start_date, end_date)
                    else:
                        combined = {bar.trading_date: bar for bar in interval.slice_range(start_date, end_date)}
                        for bar in entry.bars:
                            if start_date <= bar.trading_date <= end_date:
                                combined[bar.trading_date] = bar
                        bars_map[ident] = tuple(combined[d] for d in sorted(combined))
        return bars_map, problems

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
        interval = self._daily_cache.get(ident)
        if interval is not None and interval.covers(start_date, end_date):
            return interval.slice_range(start_date, end_date)
        if preloaded_problems is not None:
            prob = preloaded_problems.get((start_date, end_date), {}).get(ident)
            if prob is not None:
                raise Rejected(prob)
        bars_map, probs = self._get_daily_range_batch((ident,), start_date, end_date, real_dl)
        if ident in probs:
            raise Rejected(probs[ident])
        return bars_map.get(ident, ())

    def daily_bars_range(
        self, security: Security, start_date: date, end_date: date, deadline: datetime
    ) -> tuple[HistoricalDailyBar, ...]:
        """
        按当前虚拟时点安全读取已收盘不复权历史日线区间并复用内存区间缓存。
        """
        _validate_market_security(security)
        if start_date > end_date:
            raise Rejected(Problem("invalid", "历史日线起止日期无效。", subject=security))
        at = self.as_of
        max_allowed = closed_session_cutoff(at)
        clamped_end = min(end_date, max_allowed)
        if start_date > clamped_end:
            return ()
        real_dl = self.real_deadline(deadline)
        return self._get_daily_range(security, start_date, clamped_end, real_dl)

    def _seed_cached_daily_bars(
        self, securities: tuple[Security, ...], start_date: date, end_date: date
    ) -> dict[Security, tuple[HistoricalDailyBar, ...]]:
        out: dict[Security, tuple[HistoricalDailyBar, ...]] = {}
        missing: list[Security] = []
        seen: set[Security] = set()
        for sec in securities:
            ident = _identity(sec)
            if ident in seen:
                continue
            seen.add(ident)
            interval = self._daily_cache.get(ident)
            if interval is not None and interval.covers(start_date, end_date):
                out[ident] = interval.slice_range(start_date, end_date)
            else:
                missing.append(ident)
        if not missing:
            return out
        closed_cutoff = self._closed_cutoff()
        if end_date > closed_cutoff:
            return out
        stored = self._cache.cached_daily_bars_for(tuple(missing), start_date, end_date)
        for ident, entry in stored.items():
            interval = self._merge_daily_entry_into_memory(
                ident,
                entry.start_date,
                entry.end_date,
                entry.bars,
                delisted=entry.delisted,
                exhausted_start=entry.exhausted_start,
                closed_cutoff=closed_cutoff,
            )
            out[ident] = interval.slice_range(start_date, end_date)
        return out

    def _cached_daily_bar_in_memory(self, ident: Security, day: date) -> HistoricalDailyBar | None:
        interval = self._daily_cache.get(ident)
        if interval is None:
            return None
        return interval.items_by_date.get(day)

    def _latest_daily_close_before(
        self, security: Security, before_day: date, real_dl: datetime
    ) -> HistoricalDailyBar | None:
        ident = _identity(security)
        end_date = before_day - timedelta(days=1)
        if end_date < _MIN_HISTORY_DATE:
            return None
        interval = self._daily_cache.get(ident)
        for lookback_days in _PRIOR_DAILY_LOOKBACKS:
            start_date = max(_MIN_HISTORY_DATE, end_date - timedelta(days=lookback_days))
            if interval is not None:
                covered, bar = interval.latest_before(before_day, start_date=start_date)
                if covered:
                    if bar is not None:
                        return bar
                    if start_date == _MIN_HISTORY_DATE:
                        return None
                    continue
            bars = self._get_daily_range(ident, start_date, end_date, real_dl)
            if bars:
                return bars[-1]
            interval = self._daily_cache.get(ident)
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

    def _prefetch_etf_limit_ratios(self, securities: tuple[Security, ...], real_dl: datetime) -> None:
        if not self._approximations.static_facts:
            return
        missing = tuple(
            dict.fromkeys(
                ident
                for sec in securities
                if is_etf_security(ident := _identity(sec)) and self._etf_ratio_cache.get(ident) is None
            )
        )
        if not missing:
            return
        static_map = self._fetch_static_facts_batch(
            missing, ("upper_limit", "name"), real_dl, tolerate_read_failed=True
        )
        with_upper: dict[Security, Decimal] = {}
        for ident in missing:
            entry = static_map.get(ident)
            if isinstance(entry, SecurityFacts):
                upper = _valid_positive(entry.upper_limit)
                if upper is not None:
                    with_upper[ident] = upper
        prev_quotes: dict[Security, Quote | Problem] = {}
        if with_upper:
            try:
                prev_quotes = self._cache.market.quote_many(tuple(with_upper), real_dl, fields=("previous_close",))
            except Rejected as exc:
                if exc.problem.code not in ("missing_input", "unsupported", "read_failed"):
                    raise
        for ident in missing:
            ratio: Decimal | None = None
            upper = with_upper.get(ident)
            if upper is not None:
                q_entry = prev_quotes.get(ident)
                prev_close = _valid_positive(q_entry.previous_close) if isinstance(q_entry, Quote) else None
                if prev_close is not None:
                    candidate = (upper / prev_close - Decimal(1)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    if Decimal(0) < candidate < Decimal(1):
                        ratio = candidate
            if ratio is None:
                static_entry = static_map.get(ident)
                name = static_entry.security.name if isinstance(static_entry, SecurityFacts) else None
                label = (name or "").strip().upper()
                if "退" not in label:
                    ratio = (
                        Decimal("0.20")
                        if ident.market == "SH" and ident.code.startswith(("588", "589"))
                        else Decimal("0.10")
                    )
            self._etf_ratio_cache.put(ident, _CachedOptional(ratio))

    def _etf_current_limit_ratio(self, security: Security, real_dl: datetime) -> Decimal | None:
        ident = _identity(security)
        cached = self._etf_ratio_cache.get(ident)
        if cached is not None:
            return cached.value
        self._prefetch_etf_limit_ratios((ident,), real_dl)
        cached = self._etf_ratio_cache.get(ident)
        return cached.value if cached is not None else None

    def _grouped_actions_through(self, changes: CapitalChanges, day: date) -> tuple[GroupedAction, ...]:
        key = (changes.security, day)
        cached = self._grouped_actions_cache.get(key)
        if cached is not None and cached[0] is changes:
            return cached[1]
        grouped = group_corporate_actions(changes.actions, through=day)
        self._grouped_actions_cache.put(key, (changes, grouped))
        return grouped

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
        changes = self._get_capital_changes(security, day, real_dl, preloaded_problem=preloaded_capital_problem)
        actions = self._grouped_actions_through(changes, day)
        ref = prior_bar.close
        for action in actions:
            if prior_bar.trading_date < action.ex_date <= day:
                ref = apply_ex_reference(ref, action, tick)
        return ref.quantize(tick, rounding=ROUND_HALF_UP)

    def _needs_prior_daily_for_prev_close(
        self,
        intraday_prev_close: Decimal | None,
        actions: tuple[GroupedAction, ...],
        day: date,
    ) -> bool:
        if _valid_positive(intraday_prev_close) is None:
            return True
        if not actions:
            return False
        prev_session = self._previous_trading_day(day)
        if prev_session is None:
            return any(action.ex_date == day for action in actions)
        return any(prev_session < action.ex_date <= day for action in actions)

    def _effective_previous_close(
        self,
        security: Security,
        day: date,
        intraday: HistoricalIntraday,
        real_dl: datetime,
        *,
        preloaded_capital_problem: Problem | None = None,
    ) -> Decimal | None:
        ident = _identity(security)
        tick = price_tick(ident)
        changes = self._get_capital_changes(ident, day, real_dl, preloaded_problem=preloaded_capital_problem)
        actions = self._grouped_actions_through(changes, day)
        intraday_prev = _valid_positive(intraday.previous_close)
        if not self._needs_prior_daily_for_prev_close(intraday_prev, actions, day):
            assert intraday_prev is not None
            interval = self._daily_cache.get(ident)
            if interval is not None and actions:
                known_prior = interval.latest_known_before(day)
                if (
                    known_prior is not None
                    and _valid_positive(known_prior.close) is not None
                    and any(known_prior.trading_date < action.ex_date <= day for action in actions)
                ):
                    ref = known_prior.close
                    for action in actions:
                        if known_prior.trading_date < action.ex_date <= day:
                            ref = apply_ex_reference(ref, action, tick)
                    return ref.quantize(tick, rounding=ROUND_HALF_UP)
            return intraday_prev.quantize(tick, rounding=ROUND_HALF_UP)

        prior_bar = self._latest_daily_close_before(ident, day, real_dl)
        if prior_bar is not None and _valid_positive(prior_bar.close) is not None:
            ref = prior_bar.close
            for action in actions:
                if prior_bar.trading_date < action.ex_date <= day:
                    ref = apply_ex_reference(ref, action, tick)
            return ref.quantize(tick, rounding=ROUND_HALF_UP)
        if intraday_prev is not None:
            ref = intraday_prev
            for action in actions:
                if action.ex_date == day:
                    ref = apply_ex_reference(ref, action, tick)
            return ref.quantize(tick, rounding=ROUND_HALF_UP)
        return None

    def _read_price_limits(
        self,
        securities: tuple[Security, ...],
        day: date,
        real_dl: datetime,
    ) -> dict[Security, HistoricalPriceLimits | Problem]:
        result: dict[Security, HistoricalPriceLimits | Problem] = {}
        missing: list[Security] = []
        for sec in securities:
            if is_index_security(sec):
                continue
            cached = self._limit_history.get((sec, day))
            if cached is None:
                missing.append(sec)
            else:
                result[sec] = cached
        if missing:
            fetched = self._cache.historical_price_limits_many(tuple(missing), day, real_dl)
            for sec, item in fetched.items():
                if isinstance(item, HistoricalPriceLimits):
                    self._limit_history.put((sec, day), item)
            result.update(fetched)
        return result

    def _resolve_price_limits(
        self,
        security: Security,
        day: date,
        previous_close: Decimal | None,
        real_dl: datetime,
    ) -> tuple[Decimal | None, Decimal | None]:
        historical = self._read_price_limits((security,), day, real_dl).get(security)
        return self._limits_for_day(security, day, previous_close, real_dl, historical)

    def _limits_for_day(
        self,
        security: Security,
        day: date,
        previous_close: Decimal | None,
        real_dl: datetime,
        historical: HistoricalPriceLimits | Problem | None,
        *,
        limit_static: SecurityFacts | Problem | None = None,
    ) -> tuple[Decimal | None, Decimal | None]:
        if is_index_security(security) or isinstance(historical, Problem):
            return None, None
        if historical and historical.has_price_rule:
            return historical.upper_limit, historical.lower_limit
        if isinstance(limit_static, Problem):
            return None, None
        static = limit_static
        if is_ordinary_stock(security) and static is None:
            static = self._try_static_facts(
                security,
                ("listing_date", "st") if self._approximations.static_facts else ("listing_date",),
                real_dl,
            )
        limits = resolve_price_limits(
            security,
            day,
            previous_close,
            historical=historical,
            listing_date=static.listing_date if static else None,
            held_days=self._calendar.held_days,
            static_st=static.st
            if self._approximations.static_facts
            and static
            and not any(p.field in (None, "st") for p in static.problems)
            else None,
            etf_ratio=self._etf_current_limit_ratio(security, real_dl)
            if is_etf_security(security) and self._approximations.static_facts
            else None,
        )
        if limits.method == "static":
            self._usage.record_static_facts()
        return limits.upper, limits.lower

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

    def _resolve_auction_quote_values(
        self,
        security: Security,
        auction: HistoricalOpeningAuction | None,
        daily_bar_today: HistoricalDailyBar | None,
        intraday: HistoricalIntraday | None,
    ) -> tuple[Decimal | None, int | None, Decimal | None, Decimal | None, Decimal | None]:
        raw_price, matched_shares, unmatched_shares, raw_unmatched_amount = _opening_auction_fields(auction)
        has_match = _has_open_auction_match(auction)
        official_open: Decimal | None = None
        if has_match:
            if daily_bar_today is not None:
                official_open = _valid_positive(daily_bar_today.open)
            if official_open is None:
                official_open = raw_price
            if official_open is None and intraday is not None:
                official_open = _valid_positive(intraday.open_price)

        auction_amount = (
            (official_open * Decimal(matched_shares)).quantize(_CENT, rounding=ROUND_HALF_UP)
            if official_open is not None and matched_shares is not None and matched_shares > 0
            else None
        )
        if is_index_security(security):
            auction_unmatched_amount: Decimal | None = None
        elif raw_unmatched_amount is not None:
            auction_unmatched_amount = raw_unmatched_amount
        elif unmatched_shares == 0:
            auction_unmatched_amount = Decimal(0)
        elif unmatched_shares is not None:
            unmatched_px = raw_price if raw_price is not None else official_open
            auction_unmatched_amount = (
                (unmatched_px * Decimal(unmatched_shares)).quantize(_CENT, rounding=ROUND_HALF_UP)
                if unmatched_px is not None
                else None
            )
        else:
            auction_unmatched_amount = None
        auction_unmatched_ratio = (
            Decimal(unmatched_shares) / Decimal(matched_shares)
            if unmatched_shares is not None
            and matched_shares is not None
            and matched_shares > 0
            and not is_index_security(security)
            else None
        )
        return official_open, matched_shares, auction_amount, auction_unmatched_amount, auction_unmatched_ratio

    def _synthesize_quote(
        self,
        security: Security,
        at: datetime,
        real_dl: datetime,
        *,
        requested_fields: frozenset[str],
        intraday: HistoricalIntraday | None,
        auction: HistoricalOpeningAuction | None = None,
        money_flow: HistoricalDailyMoneyFlow | None = None,
        daily_bar_today: HistoricalDailyBar | None = None,
        use_eod_daily: bool = False,
        preloaded_capital_problem: Problem | None = None,
    ) -> Quote:
        ident = _identity(security)
        day = at.date()
        t_time = at.time()
        need_prev = bool(requested_fields & _PREV_CLOSE_QUOTE_FIELDS)

        if t_time < _FIRST_MINUTE_END:
            previous_close: Decimal | None = None
            source = self._source_id()
            if need_prev:
                previous_close = self._previous_close_from_daily(
                    ident, day, real_dl, preloaded_capital_problem=preloaded_capital_problem
                )
                if previous_close is None:
                    if intraday is None:
                        intraday = self._get_intraday(ident, day, real_dl)
                    previous_close = self._effective_previous_close(
                        ident, day, intraday, real_dl, preloaded_capital_problem=preloaded_capital_problem
                    )
                    source = intraday.stamp.source or source
            open_px, shares, amount, unmatched_amount, unmatched_ratio = self._resolve_auction_quote_values(
                security, auction, daily_bar_today, intraday
            )
            change_rate = (
                open_px / previous_close - Decimal(1)
                if open_px is not None and previous_close is not None and previous_close > 0
                else None
            )
            return Quote(
                security=security,
                stamp=self._virtual_stamp(at, source=source),
                last=open_px,
                open=open_px,
                previous_close=previous_close,
                change_rate=change_rate,
                bids=(),
                asks=(),
                book_stamp=None,
                high=open_px,
                volume_shares=Decimal(shares) if open_px is not None and shares is not None else None,
                amount=amount,
                low=open_px,
                problems=(),
                auction_amount=amount,
                auction_unmatched_amount=unmatched_amount,
                auction_unmatched_ratio=unmatched_ratio,
            )

        main_net_inflow: Decimal | None = None
        flow_stamp: Stamp | None = None
        if (
            t_time >= _AFTERNOON_CLOSE
            and "main_net_inflow" in requested_fields
            and money_flow is not None
            and money_flow.main_net_inflow.is_finite()
        ):
            main_net_inflow = money_flow.main_net_inflow
            flow_stamp = self._virtual_stamp(at)

        if use_eod_daily and daily_bar_today is not None and _valid_positive(daily_bar_today.close) is not None:
            previous_close = (
                self._previous_close_from_daily(
                    ident, day, real_dl, preloaded_capital_problem=preloaded_capital_problem
                )
                if need_prev
                else None
            )
            (
                _official_open,
                _matched_shares,
                auction_amount,
                auction_unmatched_amount,
                auction_unmatched_ratio,
            ) = self._resolve_auction_quote_values(security, auction, daily_bar_today, None)
            open_px = _valid_positive(daily_bar_today.open)
            high_px = _valid_positive(daily_bar_today.high)
            low_px = _valid_positive(daily_bar_today.low)
            last_px = daily_bar_today.close
            change_rate = (
                last_px / previous_close - Decimal(1) if previous_close is not None and previous_close > 0 else None
            )
            return Quote(
                security=security,
                stamp=self._virtual_stamp(at),
                last=last_px,
                open=open_px,
                previous_close=previous_close,
                change_rate=change_rate,
                bids=(),
                asks=(),
                book_stamp=None,
                high=high_px,
                volume_shares=daily_bar_today.volume_shares,
                amount=daily_bar_today.amount,
                low=low_px,
                problems=(),
                auction_amount=auction_amount,
                main_net_inflow=main_net_inflow,
                flow_stamp=flow_stamp,
                iopv=None,
                auction_unmatched_amount=auction_unmatched_amount,
                auction_unmatched_ratio=auction_unmatched_ratio,
            )

        assert intraday is not None
        stamp = self._virtual_stamp(at, source=intraday.stamp.source or self._source_id())
        (
            auction_price,
            auction_shares,
            auction_amount,
            auction_unmatched_amount,
            auction_unmatched_ratio,
        ) = self._resolve_auction_quote_values(security, auction, daily_bar_today, intraday)

        open_anchor = auction_price or _valid_positive(intraday.open_price)
        if open_anchor is None and daily_bar_today is not None:
            open_anchor = _valid_positive(daily_bar_today.open)
        need_prev_for_tick = intraday.series_kind == "tick_series" and open_anchor is None
        previous_close = (
            self._effective_previous_close(
                ident, day, intraday, real_dl, preloaded_capital_problem=preloaded_capital_problem
            )
            if (need_prev or need_prev_for_tick)
            else None
        )

        series = self._get_minute_series(
            ident,
            day,
            intraday,
            open_anchor=open_anchor,
            previous_close=previous_close,
        )
        completed_idx = bisect_right(series.ends_bj, at) - 1 if t_time >= _MORNING_OPEN and series.ends_bj else -1
        if completed_idx >= 0 and series.series_kind == "tick_series":
            self._usage.record_tick_series_day(day)

        if completed_idx >= 0:
            pref = series.prefixes[completed_idx]
            open_px = auction_price if auction_price is not None else series.bars[0].open
            high_px: Decimal | None = max(pref.high, open_px) if open_px is not None else pref.high
            low_px: Decimal | None = min(pref.low, open_px) if open_px is not None else pref.low
            last_px: Decimal | None = pref.close
            volume_shares = pref.volume_shares
            amount = pref.amount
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

        return Quote(
            security=security,
            stamp=stamp,
            last=last_px,
            open=open_px,
            previous_close=previous_close if need_prev else None,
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
        got = self.quote_many((security,), deadline, fields=tuple(_ALL_QUOTE_FIELDS))
        entry = got.get(security)
        if isinstance(entry, Quote):
            return entry
        if isinstance(entry, Problem):
            raise Rejected(entry)
        raise Rejected(Problem("missing_input", "来源未返回该证券的数据。", subject=security))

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
        return self._quotes_at(unique, self.as_of, self.real_deadline(deadline), frozenset(fields))

    def _quotes_at(
        self, unique: tuple[Security, ...], at: datetime, real_dl: datetime, requested: frozenset[str]
    ) -> dict[Security, Quote | Problem]:
        day = at.date()
        t_time = at.time()
        idents = tuple(dict.fromkeys(_identity(sec) for sec in unique))
        closed_day = day <= self._closed_cutoff()

        need_prev = bool(requested & _PREV_CLOSE_QUOTE_FIELDS)
        need_ohlcv = bool(requested & _OHLCV_QUOTE_FIELDS)
        need_flow = "main_net_inflow" in requested and t_time >= _AFTERNOON_CLOSE
        in_auction_only = _OPEN_AUCTION_TIME <= t_time < _FIRST_MINUTE_END
        need_auction = t_time >= _OPEN_AUCTION_TIME and (
            bool(requested & _AUCTION_QUOTE_FIELDS) or (in_auction_only and need_ohlcv)
        )

        daily_today_by_ident: dict[Security, HistoricalDailyBar] = {}
        eod_daily_satisfied: set[Security] = set()
        can_use_eod_daily = t_time >= _AFTERNOON_CLOSE and closed_day and (need_ohlcv or need_auction)
        if can_use_eod_daily:
            today_daily_map, today_daily_probs = self._get_daily_range_batch(idents, day, day, real_dl)
            for prob in today_daily_probs.values():
                if prob.code not in _ISOLATED_INTRADAY_CODES:
                    raise Rejected(prob)
            for ident, bars in today_daily_map.items():
                if bars and _valid_positive(bars[0].close) is not None:
                    daily_today_by_ident[ident] = bars[0]
                    eod_daily_satisfied.add(ident)

        need_minutes = t_time >= _FIRST_MINUTE_END
        need_intraday_idents = (
            tuple(ident for ident in idents if ident not in eod_daily_satisfied) if need_minutes else ()
        )
        intraday_by_ident, intraday_problems = self._get_intraday_batch(need_intraday_idents, day, real_dl)

        active_idents = tuple(ident for ident in idents if ident not in intraday_problems)

        auction_map = (
            self._get_opening_auctions_batch(active_idents, day, real_dl) if (need_auction and active_idents) else {}
        )
        need_auction_price = need_auction and (
            need_ohlcv or bool(requested & {"auction_amount", "auction_unmatched_amount"})
        )
        if need_auction_price and closed_day and active_idents:
            need_open_daily = tuple(
                ident
                for ident in active_idents
                if ident not in daily_today_by_ident and _has_open_auction_match(auction_map.get(ident))
            )
            if need_open_daily:
                open_daily_map, open_daily_probs = self._get_daily_range_batch(need_open_daily, day, day, real_dl)
                for prob in open_daily_probs.values():
                    if prob.code not in _ISOLATED_INTRADAY_CODES:
                        raise Rejected(prob)
                for ident, bars in open_daily_map.items():
                    if bars and _valid_positive(bars[0].open) is not None:
                        daily_today_by_ident[ident] = bars[0]

        money_flow_map = (
            self._get_money_flows_batch(active_idents, day, real_dl) if (need_flow and active_idents) else {}
        )

        need_cap_idents: list[Security] = []
        if active_idents:
            if need_prev:
                need_cap_idents = list(active_idents)
            elif need_minutes:
                for ident in active_idents:
                    if ident in eod_daily_satisfied:
                        continue
                    intraday = intraday_by_ident.get(ident)
                    if intraday is None or intraday.series_kind != "tick_series":
                        continue
                    if _valid_positive(intraday.open_price) is not None:
                        continue
                    if _has_open_auction_match(auction_map.get(ident)):
                        continue
                    if ident in daily_today_by_ident and _valid_positive(daily_today_by_ident[ident].open) is not None:
                        continue
                    need_cap_idents.append(ident)

        capital_problems = (
            self._get_capital_changes_batch(tuple(need_cap_idents), day, real_dl) if need_cap_idents else {}
        )
        for prob in capital_problems.values():
            if prob.code not in _ISOLATED_INTRADAY_CODES:
                raise Rejected(prob)

        fallback_idents: list[Security] = []
        if in_auction_only and need_auction_price:
            for ident, auction in auction_map.items():
                price, shares, _, _ = _opening_auction_fields(auction)
                if shares and price is None and ident not in daily_today_by_ident:
                    fallback_idents.append(ident)

        if need_cap_idents and day - timedelta(days=1) >= _MIN_HISTORY_DATE:
            need_prior_daily: list[Security] = []
            for ident in need_cap_idents:
                if ident in capital_problems:
                    continue
                if not need_minutes or ident in eod_daily_satisfied:
                    need_prior_daily.append(ident)
                    continue
                intraday = intraday_by_ident.get(ident)
                if intraday is None:
                    continue
                cap = self._capital_cache.get(ident)
                grouped = self._grouped_actions_through(cap, day) if cap is not None else ()
                if self._needs_prior_daily_for_prev_close(intraday.previous_close, grouped, day):
                    need_prior_daily.append(ident)
            prior_end = day - timedelta(days=1)
            for lookback in _PRIOR_DAILY_LOOKBACKS:
                if not need_prior_daily:
                    break
                prior_start = max(_MIN_HISTORY_DATE, prior_end - timedelta(days=lookback))
                prior_bars, prior_probs = self._get_daily_range_batch(
                    tuple(need_prior_daily), prior_start, prior_end, real_dl
                )
                for prob in prior_probs.values():
                    if prob.code not in _ISOLATED_INTRADAY_CODES:
                        raise Rejected(prob)
                if need_minutes:
                    break
                need_prior_daily = [ident for ident in need_prior_daily if not prior_bars.get(ident)]
                if prior_start == _MIN_HISTORY_DATE:
                    break
            if not need_minutes:
                fallback_idents.extend(need_prior_daily)

        if fallback_idents:
            intraday_by_ident, intraday_problems = self._get_intraday_batch(tuple(fallback_idents), day, real_dl)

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
                    requested_fields=requested,
                    intraday=intraday_by_ident.get(ident),
                    auction=auction_map.get(ident),
                    money_flow=money_flow_map.get(ident),
                    daily_bar_today=daily_today_by_ident.get(ident),
                    use_eod_daily=ident in eod_daily_satisfied,
                    preloaded_capital_problem=capital_problems.get(ident),
                )
            except Rejected as exc:
                if exc.problem.code in _ISOLATED_INTRADAY_CODES:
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
        opening_quote: Quote | Problem | None = None,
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
        t_time = at.time()
        if _OPEN_AUCTION_TIME <= t_time < _FIRST_MINUTE_END:
            if opening_quote is None:
                opening_quote = self._quotes_at((ident,), at, real_dl, _OPENING_BAR_FIELDS)[ident]
            if isinstance(opening_quote, Problem):
                if opening_quote.code == "missing_input":
                    return None, False
                raise Rejected(opening_quote)
            auction_price = opening_quote.open
            auction_volume = opening_quote.volume_shares
            auction_amount = opening_quote.amount
        else:
            try:
                intraday = self._get_intraday(ident, day, real_dl)
            except Rejected as exc:
                if exc.problem.code == "missing_input":
                    return None, False
                raise
            cached_auction = self._opening_auction_cache.get((ident, day))
            auction = cached_auction.value if cached_auction is not None else None
            daily_today = self._cached_daily_bar_in_memory(ident, day)
            auction_price, shares, auction_amount, _, _ = self._resolve_auction_quote_values(
                ident, auction, daily_today, intraday
            )
            auction_volume = Decimal(shares) if shares is not None else None
            open_anchor = auction_price or _valid_positive(intraday.open_price)
            if open_anchor is None and daily_today is not None:
                open_anchor = _valid_positive(daily_today.open)
            previous_close = (
                self._effective_previous_close(
                    ident, day, intraday, real_dl, preloaded_capital_problem=preloaded_capital_problem
                )
                if intraday.series_kind == "tick_series" and open_anchor is None
                else None
            )
            series = self._get_minute_series(
                ident,
                day,
                intraday,
                open_anchor=open_anchor,
                previous_close=previous_close,
            )
            completed_idx = bisect_right(series.ends_bj, at) - 1 if t_time >= _MORNING_OPEN and series.ends_bj else -1
            if completed_idx >= 0:
                pref = series.prefixes[completed_idx]
                open_px = open_anchor if open_anchor is not None else series.bars[0].open
                high_px = max(pref.high, open_px) if open_px is not None else pref.high
                low_px = min(pref.low, open_px) if open_px is not None else pref.low
                return (
                    Bar(
                        start=datetime.combine(day, _MORNING_OPEN, BEIJING),
                        end=datetime.combine(day, _AFTERNOON_CLOSE, BEIJING),
                        complete=complete,
                        open=open_px,
                        high=high_px,
                        low=low_px,
                        close=pref.close,
                        volume_shares=pref.volume_shares,
                        amount=pref.amount,
                    ),
                    series.series_kind == "tick_series",
                )
        if auction_price is not None:
            return (
                Bar(
                    start=datetime.combine(day, _MORNING_OPEN, BEIJING),
                    end=datetime.combine(day, _AFTERNOON_CLOSE, BEIJING),
                    complete=complete,
                    open=auction_price,
                    high=auction_price,
                    low=auction_price,
                    close=auction_price,
                    volume_shares=auction_volume,
                    amount=auction_amount,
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
        opening_quote: Quote | Problem | None = None,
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
                opening_quote=opening_quote,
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
        ident = _identity(security)
        if preloaded_intraday_problems is not None:
            prob = preloaded_intraday_problems.get(day, {}).get(ident)
            if prob is not None:
                raise Rejected(prob)
        intraday = self._get_intraday(ident, day, real_dl)
        if not intraday.bars:
            return (), False
        open_anchor = _valid_positive(intraday.open_price)
        if open_anchor is None:
            cached_daily = self._cached_daily_bar_in_memory(ident, day)
            if cached_daily is not None:
                open_anchor = _valid_positive(cached_daily.open)
        if open_anchor is None:
            cached_auc = self._opening_auction_cache.get((ident, day))
            if cached_auc is not None:
                open_anchor, _, _, _ = _opening_auction_fields(cached_auc.value)
        previous_close = (
            self._effective_previous_close(
                ident, day, intraday, real_dl, preloaded_capital_problem=preloaded_capital_problem
            )
            if intraday.series_kind == "tick_series" and open_anchor is None
            else None
        )
        series = self._get_minute_series(
            ident,
            day,
            intraday,
            open_anchor=open_anchor,
            previous_close=previous_close,
        )
        completed_count = bisect_right(series.ends_bj, at)
        if completed_count <= 0:
            return (), False
        eligible = series.bars[:completed_count]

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
        action: GroupedAction,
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
        changes = self._get_capital_changes(security, anchor_day, real_dl, preloaded_problem=preloaded_capital_problem)
        actions = self._grouped_actions_through(changes, anchor_day)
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
        cached_auc = self._opening_auction_cache.get((ident, day))
        return cached_auc is not None and _has_open_auction_match(cached_auc.value)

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
        在当前虚拟时刻 `as_of` 批量合成历史 K 线窗口；预拉日线、分时与复权除权信息并隔离成员级失败。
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
        opening_quotes: dict[Security, Quote | Problem] = {}

        if spec.period == "day":
            in_progress_needed = (
                spec.include_in_progress
                and _OPEN_AUCTION_TIME <= t_time < _AFTERNOON_CLOSE
                and self._calendar.trading_day(anchor_day) == "open"
            )
            completed_end = anchor_day if t_time >= _AFTERNOON_CLOSE else anchor_day - timedelta(days=1)
            if in_progress_needed:
                if t_time < _FIRST_MINUTE_END:
                    opening_quotes = self._quotes_at(idents, at, real_dl, _OPENING_BAR_FIELDS)
                else:
                    _, today_probs = self._get_intraday_batch(idents, anchor_day, real_dl)
                    intraday_problems_by_day[anchor_day] = today_probs
                if completed_end >= _MIN_HISTORY_DATE:
                    by_range: dict[tuple[date, date], list[Security]] = {}
                    for ident in idents:
                        quote = opening_quotes.get(ident)
                        has_today = (
                            isinstance(quote, Quote) and quote.open is not None
                            if opening_quotes
                            else self._has_today_intraday_bar(ident, anchor_day, at)
                        )
                        need_completed = spec.window - int(has_today)
                        if need_completed <= 0:
                            continue
                        start_date = max(
                            _MIN_HISTORY_DATE,
                            completed_end - timedelta(days=max(need_completed * 2, need_completed + 60)),
                        )
                        by_range.setdefault((start_date, completed_end), []).append(ident)
                    for (start_date, end_date), group in by_range.items():
                        _, probs = self._get_daily_range_batch(tuple(group), start_date, end_date, real_dl)
                        for prob in probs.values():
                            if prob.code not in _ISOLATED_INTRADAY_CODES:
                                raise Rejected(prob)
                        daily_problems_by_range[(start_date, end_date)] = probs
            elif spec.window > 0 and completed_end >= _MIN_HISTORY_DATE:
                start_date = max(
                    _MIN_HISTORY_DATE,
                    completed_end - timedelta(days=max(spec.window * 2, spec.window + 60)),
                )
                bars_map, daily_probs = self._get_daily_range_batch(idents, start_date, completed_end, real_dl)
                for prob in daily_probs.values():
                    if prob.code not in _ISOLATED_INTRADAY_CODES:
                        raise Rejected(prob)
                daily_problems_by_range[(start_date, completed_end)] = daily_probs
                if t_time >= _AFTERNOON_CLOSE and self._calendar.trading_day(anchor_day) == "open":
                    need_eod: list[Security] = []
                    for ident in idents:
                        if ident in daily_probs:
                            continue
                        cached_bars = bars_map.get(ident, ())
                        if not cached_bars or cached_bars[-1].trading_date < anchor_day:
                            need_eod.append(ident)
                    if need_eod:
                        _, today_probs = self._get_intraday_batch(tuple(need_eod), anchor_day, real_dl)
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
                _, day_probs = self._get_intraday_batch(idents, session_day, real_dl)
                intraday_problems_by_day[session_day] = day_probs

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
                        opening_quote=opening_quotes.get(ident),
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
        ident = _identity(security)
        return self.supplement_limit_events_many((ident,), events, as_of, deadline)[ident]

    def supplement_limit_events_many(
        self,
        securities: tuple[Security, ...],
        events: LimitEvents,
        as_of: datetime,
        deadline: datetime,
    ) -> dict[Security, LimitEvents]:
        """
        批量为多只证券在已收盘且缺少原始涨停事件的交易日补充收盘封板状态。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if not unique:
            return {}
        real_dl = self.real_deadline(deadline)
        at = self._effective_as_of(as_of)
        cutoff_day = closed_session_cutoff(at)
        eligible_requested = tuple(day for day in events.requested_days if day <= cutoff_day)
        native_filtered = tuple(event for event in events.events if event.trading_date <= cutoff_day)
        complete_filtered = frozenset(day for day in events.complete_days if day <= cutoff_day)
        if not eligible_requested:
            empty = LimitEvents(self._virtual_stamp(at), frozenset(), (), events.requested_days)
            return {ident: empty for ident in unique}
        delegated = LimitEvents(events.stamp, complete_filtered, native_filtered, eligible_requested)
        supplemented_map = self._cache.supplement_limit_events_many(
            unique, delegated, at, real_dl, allow_static=self._approximations.static_facts
        )
        out: dict[Security, LimitEvents] = {}
        for ident in unique:
            supplemented = supplemented_map.get(ident, delegated)
            filtered_events = tuple(event for event in supplemented.events if event.trading_date <= cutoff_day)
            filtered_basis = tuple(item for item in supplemented.stamp.limit_basis if item.trading_date <= cutoff_day)
            stamp = self._virtual_stamp(
                at,
                source=supplemented.stamp.source or self._source_id(),
                limit_basis=filtered_basis,
            )
            for basis in filtered_basis:
                if basis.method == "static":
                    self._usage.record_static_facts()
            out[ident] = LimitEvents(
                stamp, complete_filtered, filtered_events, events.requested_days, supplemented.closing_problems
            )
        return out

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
        flow_map = self._get_money_flows_batch(unique, target_day, real_dl)
        result: dict[Security, Decimal | None] = {}
        for sec in unique:
            entry = flow_map.get(sec)
            flow = entry.main_net_inflow if entry is not None else None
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
        static_entry: SecurityFacts | Problem | None,
        historical: HistoricalPriceLimits | Problem | None,
        daily_bar_today: HistoricalDailyBar | None = None,
        intraday_problem: Problem | None = None,
        capital_problem: Problem | None = None,
        share_fallback_entry: SecurityFacts | Problem | None = None,
        share_fallback_prefetched: bool = False,
        limit_static: SecurityFacts | Problem | None = None,
    ) -> SecurityFacts:
        ident = _identity(security)
        day = at.date()
        ordinary = is_ordinary_stock(security)
        etf = is_etf_security(security)
        static = static_entry if isinstance(static_entry, SecurityFacts) else None

        name = static.security.name if static is not None and static.security.name else security.name
        resolved_sec = Security(security.market, security.code, name)

        suspended: bool | None = None
        if "suspended" in requested_fields:
            if daily_bar_today is not None and _valid_positive(daily_bar_today.close) is not None:
                suspended = False
            else:
                cached_daily = self._cached_daily_bar_in_memory(ident, day) or self._cache.cached_daily_bar(ident, day)
                if cached_daily is not None and _valid_positive(cached_daily.close) is not None:
                    suspended = False
                elif intraday_problem is not None:
                    if intraday_problem.code == "missing_input":
                        suspended = None
                    else:
                        raise Rejected(intraday_problem)
                else:
                    try:
                        intraday = self._get_intraday(ident, day, real_dl)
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
            step_circ, step_total, has_subsequent = self._shares_from_capital_changes(
                ident, day, real_dl, preloaded_capital_problem=capital_problem
            )
            circulating = step_circ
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
                        ident,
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

        if ordinary and "st" in requested_fields and isinstance(historical, HistoricalPriceLimits):
            st = historical.st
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
            if (
                ordinary
                and st is None
                and "st" in requested_fields
                and static.st is not None
                and not isinstance(historical, Problem)
                and not any(p.field in (None, "st") for p in static.problems)
            ):
                st = static.st
                used_static = True
            if used_static:
                self._usage.record_static_facts()

        upper_limit: Decimal | None = None
        lower_limit: Decimal | None = None
        if ("upper_limit" in requested_fields or "lower_limit" in requested_fields) and not is_index_security(security):
            prev_close = None
            if historical is None or (isinstance(historical, HistoricalPriceLimits) and not historical.has_price_rule):
                prev_close = self._previous_close_for_limits(
                    ident,
                    at,
                    real_dl,
                    intraday_problem=intraday_problem,
                    capital_problem=capital_problem,
                )
            upper_limit, lower_limit = self._limits_for_day(
                ident,
                day,
                prev_close,
                real_dl,
                historical,
                limit_static=limit_static,
            )

        problems: list[Problem] = []
        if isinstance(historical, Problem) and ordinary and "st" in requested_fields:
            problems.append(replace(historical, field="st"))
        limit_problem = historical if isinstance(historical, Problem) else limit_static
        if isinstance(limit_problem, Problem):
            problems.extend(
                replace(limit_problem, field=field)
                for field in ("upper_limit", "lower_limit")
                if field in requested_fields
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
            problems=tuple(problems),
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
        static_fields = ["name", "listing_date"]
        if self._approximations.static_facts:
            if financial:
                static_fields.extend(["industry", "blocks", "t_plus_zero", "st"])
            else:
                if is_ordinary_stock(security):
                    static_fields.append("st")
                if is_etf_security(security):
                    static_fields.append("t_plus_zero")
        static = self._try_static_facts(security, tuple(dict.fromkeys(static_fields)), real_dl)
        daily_bar_today = self._cached_daily_bar_in_memory(_identity(security), at.date())
        if daily_bar_today is None and at.date() <= self._closed_cutoff():
            bars_map, probs = self._get_daily_range_batch((_identity(security),), at.date(), at.date(), real_dl)
            if not probs:
                today_bars = bars_map.get(_identity(security), ())
                if today_bars:
                    daily_bar_today = today_bars[0]
        return self._build_facts(
            security,
            at,
            real_dl,
            requested_fields=frozenset(requested),
            static_entry=static,
            historical=self._read_price_limits((security,), at.date(), real_dl).get(security),
            daily_bar_today=daily_bar_today,
        )

    def facts_many(
        self, securities: tuple[Security, ...], deadline: datetime, *, fields: tuple[str, ...]
    ) -> dict[Security, SecurityFacts | Problem]:
        """
        按因子字段在当前虚拟时刻 `as_of` 批量读取辅助事实；历史股本来自股本变动阶跃，当日涨跌停本地计算，静态字段按开关门控。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        for security in unique:
            _validate_market_security(security)
        if not unique:
            return {}
        real_dl = self.real_deadline(deadline)
        at = self.as_of
        day = at.date()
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
        records = self._read_price_limits(unique, day, real_dl) if need_limits or "st" in requested else {}
        derive_limits = tuple(
            sec
            for sec in unique
            if need_limits
            and not is_index_security(sec)
            and (
                (record := records.get(sec)) is None
                or (isinstance(record, HistoricalPriceLimits) and not record.has_price_rule)
            )
        )
        need_shares = bool(requested & {"circulating_shares", "total_shares"})

        capital_problems: dict[Security, Problem] = {}
        share_fallback_map: dict[Security, SecurityFacts | Problem] = {}
        share_fallback_prefetched: set[Security] = set()
        need_capital_set = unique if need_shares else derive_limits
        if need_capital_set:
            capital_problems = self._get_capital_changes_batch(tuple(need_capital_set), day, real_dl)
            if need_shares:
                need_share_fallback: list[Security] = []
                for sec in need_capital_set:
                    if not is_ordinary_stock(sec) or sec in capital_problems:
                        continue
                    cached_cap = self._capital_cache.get(sec)
                    if cached_cap is None:
                        continue
                    step_circ, step_total, has_subsequent = _share_capital_from_actions(cached_cap.actions, day)
                    still_missing = ("circulating_shares" in requested and step_circ is None) or (
                        "total_shares" in requested and step_total is None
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

        daily_today_by_sec: dict[Security, HistoricalDailyBar] = {}
        intraday_problems: dict[Security, Problem] = {}
        need_intraday: list[Security] = []
        closed_day = day <= self._closed_cutoff()

        if "suspended" in requested:
            seeded = self._seed_cached_daily_bars(unique, day, day)
            for sec, bars in seeded.items():
                if bars and _valid_positive(bars[0].close) is not None:
                    daily_today_by_sec[sec] = bars[0]
            uncovered_susp = tuple(sec for sec in unique if sec not in daily_today_by_sec)
            if uncovered_susp and closed_day:
                fetched_today, today_probs = self._get_daily_range_batch(uncovered_susp, day, day, real_dl)
                for prob in today_probs.values():
                    if prob.code not in _ISOLATED_INTRADAY_CODES:
                        raise Rejected(prob)
                for sec, bars in fetched_today.items():
                    if bars and _valid_positive(bars[0].close) is not None:
                        daily_today_by_sec[sec] = bars[0]
            need_intraday.extend(sec for sec in unique if sec not in daily_today_by_sec)

        if derive_limits:
            non_index = derive_limits
            prior_end = day - timedelta(days=1)
            prior_bars_map: dict[Security, tuple[HistoricalDailyBar, ...]] = {}
            if non_index and prior_end >= _MIN_HISTORY_DATE:
                prior_start = max(_MIN_HISTORY_DATE, prior_end - timedelta(days=_PRIOR_DAILY_LOOKBACKS[0]))
                prior_bars_map, prior_probs = self._get_daily_range_batch(non_index, prior_start, prior_end, real_dl)
                for prob in prior_probs.values():
                    if prob.code not in _ISOLATED_INTRADAY_CODES:
                        raise Rejected(prob)
            for sec in non_index:
                if not prior_bars_map.get(sec) and sec not in need_intraday:
                    need_intraday.append(sec)

        if need_intraday:
            _, intraday_problems = self._get_intraday_batch(tuple(need_intraday), day, real_dl)

        prefetched_limit_static: dict[Security, SecurityFacts | Problem] = {}
        if derive_limits:
            need_limit_static = tuple(sec for sec in derive_limits if is_ordinary_stock(sec))
            if need_limit_static:
                limit_fields = ("listing_date", "st") if self._approximations.static_facts else ("listing_date",)
                prefetched_limit_static = self._fetch_static_facts_batch(
                    need_limit_static, limit_fields, real_dl, tolerate_read_failed=True
                )
            self._prefetch_etf_limit_ratios(derive_limits, real_dl)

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
                history = records.get(sec)
                has_st = isinstance(history, Problem) or (
                    isinstance(history, HistoricalPriceLimits) and history.st is not None
                )
                sec_fields = tuple(
                    field_name
                    for field_name in static_fetch_fields
                    if (field_name != "st" or (is_ordinary_stock(sec) and not has_st))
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
                static_entry=static_entry,
                historical=records.get(sec),
                daily_bar_today=daily_today_by_sec.get(sec),
                intraday_problem=intraday_problems.get(sec),
                capital_problem=capital_problems.get(sec),
                share_fallback_entry=share_fallback_map.get(sec),
                share_fallback_prefetched=sec in share_fallback_prefetched,
                limit_static=prefetched_limit_static.get(sec),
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
                    bars_by_end={},
                    close_bar=None,
                    first_raw_open=None,
                    first_raw_volume=None,
                    intraday_open_price=None,
                )
                self._matching_frame_cache.put(key, empty_frame)
                return empty_frame
            raise

        previous_close = self._effective_previous_close(ident, day, intraday, real_dl)
        upper_limit, lower_limit = self._resolve_price_limits(ident, day, previous_close, real_dl)
        ordered_raw = tuple(sorted(intraday.bars, key=lambda item: item.start))
        first_raw = (
            ordered_raw[0] if ordered_raw and ordered_raw[0].start.astimezone(BEIJING).time() == _MORNING_OPEN else None
        )
        first_raw_open = (
            _valid_positive(first_raw.open) if first_raw is not None and intraday.series_kind == "ohlc" else None
        )
        first_raw_volume = (
            int(first_raw.volume_shares)
            if first_raw is not None
            and first_raw.volume_shares is not None
            and first_raw.volume_shares.is_finite()
            and first_raw.volume_shares > 0
            else None
        )

        open_anchor = _valid_positive(intraday.open_price)
        if open_anchor is None:
            cached_daily = self._cached_daily_bar_in_memory(ident, day)
            if cached_daily is not None:
                open_anchor = _valid_positive(cached_daily.open)
        series = self._get_minute_series(
            ident,
            day,
            intraday,
            open_anchor=open_anchor,
            previous_close=previous_close,
        )
        bars_by_end = dict(zip(series.ends_bj, series.bars, strict=True))
        close_dt = datetime.combine(day, _AFTERNOON_CLOSE, BEIJING)
        close_bar = bars_by_end.get(close_dt)
        has_trade = bool(series.bars) or _valid_positive(intraday.open_price) is not None
        frame = _PreparedMatchingDayFrame(
            security=ident,
            trading_date=day,
            series_kind=intraday.series_kind,
            suspended=not has_trade,
            upper_limit=upper_limit,
            lower_limit=lower_limit,
            bars_by_end=bars_by_end,
            close_bar=close_bar,
            first_raw_open=first_raw_open,
            first_raw_volume=first_raw_volume,
            intraday_open_price=_valid_positive(intraday.open_price),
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
        auction = self._get_opening_auction(frame.security, day, real_dl)
        raw_price, auction_shares, unmatched_shares, _ = _opening_auction_fields(auction)
        has_auction = _has_open_auction_match(auction)

        price: Decimal | None = None
        if has_auction:
            if day <= self._closed_cutoff():
                try:
                    daily = self._get_daily_range(frame.security, day, day, real_dl)
                except Rejected as exc:
                    if exc.problem.code not in ("missing_input", "history_short", "unsupported", "not_found"):
                        raise
                else:
                    if daily:
                        price = _valid_positive(daily[0].open)
            if price is None:
                price = raw_price or frame.intraday_open_price or frame.first_raw_open
        elif auction_shares != 0:
            price = frame.intraday_open_price or frame.first_raw_open

        volume_from_first_minute = False
        if auction_shares is None and frame.first_raw_volume is not None:
            auction_shares = frame.first_raw_volume
            volume_from_first_minute = True

        if price is None and auction_shares:
            try:
                daily = self._get_daily_range(frame.security, day, day, real_dl)
            except Rejected as exc:
                if exc.problem.code not in ("missing_input", "history_short", "unsupported", "not_found"):
                    raise
            else:
                if daily:
                    price = _valid_positive(daily[0].open)

        suspended = frame.suspended and not has_auction
        return OpenAuctionMatchingSnapshot(
            security=frame.security,
            trading_date=day,
            price=price,
            volume_shares=auction_shares,
            volume_from_first_minute=volume_from_first_minute,
            unmatched_shares=unmatched_shares,
            upper_limit=frame.upper_limit,
            lower_limit=frame.lower_limit,
            suspended=suspended,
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
        close_price = _valid_positive(close_bar.close) if close_bar is not None else None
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

        auction = self._get_opening_auction(frame.security, trading_date, real_dl)
        _, auction_shares, unmatched_shares, _ = _opening_auction_fields(auction)

        upper_limit = frame.upper_limit
        lower_limit = frame.lower_limit
        if (
            upper_limit is None
            and lower_limit is None
            and trades is not None
            and _valid_positive(trades.previous_close) is not None
        ):
            upper_limit, lower_limit = self._resolve_price_limits(
                frame.security,
                trading_date,
                trades.previous_close,
                real_dl,
            )

        has_positive_bar_or_unknown_vol = any(
            bar.volume_shares is None or (bar.volume_shares.is_finite() and bar.volume_shares > 0)
            for bar in frame.bars_by_end.values()
        )
        has_positive_open_auction = (auction_shares is not None and auction_shares > 0) or (
            auction_shares is None and frame.first_raw_volume is not None and frame.first_raw_volume > 0
        )
        no_market_activity = (frame.suspended and not has_positive_open_auction) or (
            not has_positive_bar_or_unknown_vol and not has_positive_open_auction
        )

        return FineMatchingDayContext(
            security=frame.security,
            trading_date=trading_date,
            trades=trades,
            missing_reason=missing_reason,
            upper_limit=upper_limit,
            lower_limit=lower_limit,
            open_auction_unmatched_shares=unmatched_shares,
            suspended=no_market_activity,
        )


type _SourceReadStatus = Literal["result", "empty", "pending", "missing", "error", "approximate"]


@dataclass
class _SourceReads:
    strategy_name: str = ""
    counts: Counter[_SourceReadStatus] = field(default_factory=Counter)


def _source_read_status(strategy: Strategy | None, outcome: SourceResult | Problem) -> _SourceReadStatus:
    if isinstance(outcome, SourceResult) and outcome.problem is not None:
        outcome = outcome.problem
    if isinstance(outcome, Problem):
        if (
            strategy is not None
            and strategy.point_in_time
            and outcome.code in ("missing_input", "history_short", "not_found")
        ):
            return "missing"
        return "error"
    if outcome.status == "complete":
        if strategy is not None and not strategy.point_in_time:
            return "approximate"
        return "result" if outcome.members else "empty"
    return "pending"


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
        self._reads: defaultdict[tuple[str, str], _SourceReads] = defaultdict(_SourceReads)

    def coverage(self) -> tuple[HistoricalSourceCoverage, ...]:
        """
        按来源与策略汇总本次回测中实际执行的全部读取，每次调用含重试与缓存命中各计一次。
        """
        return tuple(
            HistoricalSourceCoverage(
                plugin_id=plugin_id,
                strategy_id=strategy_id,
                strategy_name=reads.strategy_name or strategy_id,
                read_count=reads.counts.total(),
                result_count=reads.counts["result"],
                empty_count=reads.counts["empty"],
                pending_count=reads.counts["pending"],
                missing_count=reads.counts["missing"],
                error_count=reads.counts["error"],
                approximate_count=reads.counts["approximate"],
            )
            for (plugin_id, strategy_id), reads in sorted(self._reads.items())
        )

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

    def _approximate(self, result: SourceResult, deadline: datetime) -> SourceResult:
        self._usage.record_non_pit_sources()
        if result.status != "complete" or not result.members:
            return result
        cache_key = None
        if result.snapshot_id is not None:
            cache_key = (result.plugin_id, result.strategy_id, result.trading_date, result.snapshot_id)
            cached = self._filtered_cache.get(cache_key)
            if cached is not None:
                return replace(result, members=cached)
        filtered = self._filter_unlisted(result.members, result.trading_date, deadline)
        if cache_key is not None:
            self._filtered_cache.put(cache_key, filtered)
        return replace(result, members=filtered)

    def _read(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        reads = self._reads[plugin_id, strategy_id]
        strategy = None
        status: _SourceReadStatus = "error"
        try:
            strategy = self._find_strategy(plugin_id, strategy_id)
            if strategy is not None:
                reads.strategy_name = strategy.name
            approximate = strategy is not None and not strategy.point_in_time
            if approximate and not self._approximations.non_pit_sources:
                raise Rejected(Problem("unsupported", _NON_PIT_REJECT_MESSAGE))
            real_dl = self._market.real_deadline(deadline)
            as_of = self._market.as_of
            result = self._backend.candidates_at(plugin_id, strategy_id, trading_date, as_of, real_dl, ephemeral)
            if approximate:
                result = self._approximate(result, deadline)
            status = _source_read_status(strategy, result)
            return result
        except Rejected as exc:
            status = _source_read_status(strategy, exc.problem)
            raise
        finally:
            reads.counts[status] += 1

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
