from __future__ import annotations

from collections.abc import Iterable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from threading import Lock
from uuid import uuid4
from weakref import WeakKeyDictionary

from tradedag_sdk.data import (
    CapitalChanges,
    DragonBoard,
    HistoricalDailyBar,
    HistoricalDailyBars,
    HistoricalDailyMoneyFlows,
    HistoricalIntraday,
    HistoricalOpeningAuction,
    HistoricalPriceLimits,
    HistoricalTrades,
    LimitEvent,
    LimitEvents,
    SecurityFacts,
    Stamp,
)
from tradedag_sdk.types import BEIJING, Clock, Problem, Rejected, Security

from ._closing_limits import derive_closing_limits, merge_closing_statuses
from ._sql import MarketHistoryCacheStore, StoredCapitalChanges, StoredLimitDay
from .cache import LruCache
from .models import MarketHistoryCacheStatus
from .service import MarketRouter, MarketService

_CLOSED_DAY_CUTOFF = time(15, 5)
_STATIC_FACTS_CAPACITY = 16384
_FETCH_CHUNK_SIZE = 80

type _StaticFactsKey = tuple[str, int, date, Security]


@dataclass(frozen=True)
class CachedStaticFacts:
    """
    进程级内存缓存中的单只证券静态事实及其已覆盖字段集合。
    """

    facts: SecurityFacts
    covered_fields: frozenset[str]


class _StaticFactsBucket:
    def __init__(self, capacity: int = _STATIC_FACTS_CAPACITY) -> None:
        self.lock = Lock()
        self.entries: LruCache[_StaticFactsKey, CachedStaticFacts] = LruCache(capacity)

    def clear(self) -> None:
        with self.lock:
            self.entries.clear()


_STATIC_FACTS_BUCKETS_LOCK = Lock()
_STATIC_FACTS_BUCKETS: WeakKeyDictionary[MarketHistoryCacheStore, _StaticFactsBucket] = WeakKeyDictionary()


def _static_facts_bucket(store: MarketHistoryCacheStore) -> _StaticFactsBucket:
    with _STATIC_FACTS_BUCKETS_LOCK:
        bucket = _STATIC_FACTS_BUCKETS.get(store)
        if bucket is None:
            bucket = _StaticFactsBucket()
            _STATIC_FACTS_BUCKETS[store] = bucket
        return bucket


def _merge_security_facts(
    ident: Security,
    prev: SecurityFacts,
    fetched: SecurityFacts,
    covered: frozenset[str],
) -> SecurityFacts:
    kept_problems = tuple(p for p in prev.problems if p.field not in covered)
    merged_problems = tuple(dict.fromkeys((*kept_problems, *fetched.problems)))
    return SecurityFacts(
        security=Security(
            ident.market,
            ident.code,
            fetched.security.name if fetched.security.name is not None else prev.security.name,
        ),
        stamp=fetched.stamp,
        ordinary_a_share=fetched.ordinary_a_share if fetched.ordinary_a_share is not None else prev.ordinary_a_share,
        st=fetched.st if "st" in covered else prev.st,
        suspended=prev.suspended,
        circulating_shares=(fetched.circulating_shares if "circulating_shares" in covered else prev.circulating_shares),
        total_shares=fetched.total_shares if "total_shares" in covered else prev.total_shares,
        finance_stamp=fetched.finance_stamp if fetched.finance_stamp is not None else prev.finance_stamp,
        listing_date=fetched.listing_date if "listing_date" in covered else prev.listing_date,
        industry=fetched.industry if "industry" in covered else prev.industry,
        exchange_traded_etf=fetched.exchange_traded_etf
        if fetched.exchange_traded_etf is not None
        else prev.exchange_traded_etf,
        t_plus_zero=fetched.t_plus_zero if "t_plus_zero" in covered else prev.t_plus_zero,
        blocks=fetched.blocks if "blocks" in covered else prev.blocks,
        upper_limit=fetched.upper_limit if "upper_limit" in covered else prev.upper_limit,
        lower_limit=fetched.lower_limit if "lower_limit" in covered else prev.lower_limit,
        problems=merged_problems,
    )


def _identity(security: Security) -> Security:
    return Security(security.market, security.code)


def _chunks[T](items: tuple[T, ...], size: int = _FETCH_CHUNK_SIZE) -> Iterable[tuple[T, ...]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


def _slice_daily_bars(entry: HistoricalDailyBars, start_date: date, end_date: date) -> HistoricalDailyBars:
    sliced_exhausted = (
        entry.exhausted_start
        and (start_date <= entry.start_date or start_date <= entry.end_date + timedelta(days=1))
        and not any(bar.trading_date < start_date for bar in entry.bars)
    )
    if (
        entry.start_date == start_date
        and entry.end_date == end_date
        and entry.exhausted_start == sliced_exhausted
        and all(start_date <= bar.trading_date <= end_date for bar in entry.bars)
    ):
        return entry
    return replace(
        entry,
        start_date=start_date,
        end_date=end_date,
        bars=tuple(bar for bar in entry.bars if start_date <= bar.trading_date <= end_date),
        exhausted_start=sliced_exhausted,
    )


def _clamp_daily_bars_for_store(entry: HistoricalDailyBars, closed_date: date) -> HistoricalDailyBars | None:
    if entry.start_date > closed_date:
        return None
    clamped_end = min(entry.end_date, closed_date)
    bars = tuple(bar for bar in entry.bars if bar.trading_date <= clamped_end)
    return replace(entry, end_date=clamped_end, bars=bars)


def _slice_money_flows(
    entry: HistoricalDailyMoneyFlows,
    start_date: date,
    end_date: date,
) -> HistoricalDailyMoneyFlows:
    sliced_exhausted = (
        entry.exhausted_start
        and (start_date <= entry.start_date or start_date <= entry.end_date + timedelta(days=1))
        and not any(flow.trading_date < start_date for flow in entry.flows)
    )
    if (
        entry.start_date == start_date
        and entry.end_date == end_date
        and entry.exhausted_start == sliced_exhausted
        and all(start_date <= flow.trading_date <= end_date for flow in entry.flows)
    ):
        return entry
    return replace(
        entry,
        start_date=start_date,
        end_date=end_date,
        flows=tuple(flow for flow in entry.flows if start_date <= flow.trading_date <= end_date),
        exhausted_start=sliced_exhausted,
    )


def _clamp_money_flows_for_store(
    entry: HistoricalDailyMoneyFlows,
    closed_date: date,
) -> HistoricalDailyMoneyFlows | None:
    if entry.start_date > closed_date:
        return None
    clamped_end = min(entry.end_date, closed_date)
    flows = tuple(flow for flow in entry.flows if flow.trading_date <= clamped_end)
    return replace(entry, end_date=clamped_end, flows=flows)


def is_closed_trading_day(trading_date: date, now: datetime) -> bool:
    """
    判断指定交易日在真实时钟 `now` 下是否已完整收盘落盘。

    严格早于当前北京自然日，或等于当前北京自然日且北京时间不早于 `15:05` 时返回 True。
    """
    now_bj = now.astimezone(BEIJING)
    live_today = now_bj.date()
    return trading_date < live_today or (trading_date == live_today and now_bj.time() >= _CLOSED_DAY_CUTOFF)


def _latest_closed_date(now: datetime) -> date:
    now_bj = now.astimezone(BEIJING)
    return now_bj.date() if now_bj.time() >= _CLOSED_DAY_CUTOFF else now_bj.date() - timedelta(days=1)


class HistoricalMarketCache:
    """
    包装宿主行情服务与独立本地历史行情缓存库，对已收盘不可变原生历史事实实施持久化复用。

    仅在真实时钟确认交易日已完整收盘后落盘，绝不持久化未收盘当日动态数据或传输失败结果。
    """

    def __init__(
        self,
        market: MarketService | MarketRouter,
        store: MarketHistoryCacheStore,
        clock: Clock,
        *,
        plugin_id: str | None = None,
        api_version: int | None = None,
        static_facts_bucket: _StaticFactsBucket | None = None,
    ) -> None:
        self._market = market
        self._store = store
        self._clock = clock
        self._plugin_id = plugin_id
        self._api_version = api_version
        self._clear_lock = Lock()
        self._clear_receipts: LruCache[str, MarketHistoryCacheStatus] = LruCache(64)
        self._static_facts = static_facts_bucket if static_facts_bucket is not None else _static_facts_bucket(store)

    @property
    def market(self) -> MarketService | MarketRouter:
        """
        返回底层受管行情服务或路由实例。
        """
        return self._market

    def bound_to(self, service: MarketService) -> HistoricalMarketCache:
        """
        为已持有租约的运行创建共享存储视图，静态读取与历史缓存键均使用该行情实例。
        """
        return HistoricalMarketCache(
            service,
            self._store,
            self._clock,
            plugin_id=self._plugin_id,
            api_version=self._api_version,
            static_facts_bucket=self._static_facts,
        )

    def _pin_service(self) -> AbstractContextManager[MarketService]:
        return self._market.pin() if isinstance(self._market, MarketRouter) else nullcontext(self._market)

    def _cache_scope(self, service: MarketService) -> tuple[str, int]:
        plugin_id = self._plugin_id if self._plugin_id is not None else service.source_id
        api_version = self._api_version if self._api_version is not None else service.api_version
        return plugin_id, api_version

    def _local_stamp(self, plugin_id: str) -> Stamp:
        now = self._clock.now()
        return Stamp(uuid4().hex, now, None, now.astimezone(BEIJING).date(), plugin_id)

    def status(self) -> MarketHistoryCacheStatus:
        """
        查询本地历史行情缓存库当前的磁盘占用、证券数与交易日范围统计。
        """
        return self._store.status()

    def clear(self, *, idempotency_key: str | None = None) -> MarketHistoryCacheStatus:
        """
        安全清空本地历史行情缓存库并回收磁盘空间；同一幂等键重复提交时返回原清理回执。
        """
        with self._clear_lock:
            if idempotency_key is not None:
                existing = self._clear_receipts.get(idempotency_key)
                if existing is not None:
                    return existing
            cleared = self._store.clear()
            self._static_facts.clear()
            if idempotency_key is not None:
                self._clear_receipts.put(idempotency_key, cleared)
            return cleared

    def cached_daily_bar(self, security: Security, trading_date: date) -> HistoricalDailyBar | None:
        """
        仅从本地已收盘历史缓存读取单只证券指定交易日的日线记录，未命中时返回 None，不触发插件调用。
        """
        ident = _identity(security)
        cached = self.cached_daily_bars_for((ident,), trading_date, trading_date).get(ident)
        if cached is None:
            return None
        for bar in cached.bars:
            if bar.trading_date == trading_date:
                return bar
        return None

    def cached_daily_bars_for(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
    ) -> dict[Security, HistoricalDailyBars]:
        """
        仅从本地已收盘历史缓存批量读取指定区间的日线记录，不触发任何插件调用。
        """
        if start_date > end_date or not securities:
            return {}
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            if not (plugin_id and is_closed_trading_day(end_date, self._clock.now())):
                return {}
            return self._store.get_daily_bars_range_many(plugin_id, api_version, unique, start_date, end_date)

    def get_static_facts(self, security: Security) -> CachedStaticFacts | None:
        """
        从进程级内存缓存读取当日有效的单只证券静态事实与覆盖字段集合，未命中返回 None。
        """
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            if not plugin_id:
                return None
            live_today = self._clock.now().astimezone(BEIJING).date()
            key = (plugin_id, api_version, live_today, _identity(security))
        with self._static_facts.lock:
            return self._static_facts.entries.get(key)

    def merge_static_facts(
        self,
        security: Security,
        fetched: SecurityFacts,
        covered: frozenset[str],
    ) -> CachedStaticFacts:
        """
        将新获取的证券静态事实字段并入进程级内存缓存，并返回合并后的缓存条目。
        """
        ident = _identity(security)
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            if not plugin_id:
                return CachedStaticFacts(fetched, covered)
            live_today = self._clock.now().astimezone(BEIJING).date()
            key = (plugin_id, api_version, live_today, ident)
        with self._static_facts.lock:
            existing = self._static_facts.entries.get(key)
            if existing is None:
                entry = CachedStaticFacts(fetched, covered)
                self._static_facts.entries.put(key, entry)
                return entry
            merged = _merge_security_facts(ident, existing.facts, fetched, covered)
            entry = CachedStaticFacts(merged, existing.covered_fields | covered)
            self._static_facts.entries.put(key, entry)
            return entry

    def intraday_bars(self, security: Security, trading_date: date, deadline: datetime) -> HistoricalIntraday:
        """
        读取单只证券单日历史 1 分钟序列；已收盘日优先命中本地缓存，停牌日合法空序列同样持久化复用。
        """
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
        批量读取同一交易日的历史 1 分钟序列；按片增量持久化已收盘主日与严格早于当日的附带完整历史日，绝不缓存 Problem。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if not unique:
            return {}
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            now = self._clock.now()
            live_today = now.astimezone(BEIJING).date()
            closed = is_closed_trading_day(trading_date, now)
            result: dict[Security, HistoricalIntraday | Problem] = {}
            if plugin_id and closed:
                cached = self._store.get_intraday_bars_many(plugin_id, api_version, unique, trading_date)
                result.update(cached)
                missing = tuple(sec for sec in unique if sec not in cached)
            else:
                missing = unique
            if not missing:
                return result
            for chunk in _chunks(missing):
                fetched = svc.intraday_bars_many(chunk, trading_date, deadline)
                to_store: list[HistoricalIntraday] = []
                for sec, entry in fetched.items():
                    ident = _identity(sec)
                    if isinstance(entry, HistoricalIntraday):
                        primary = replace(entry, extra_days=()) if entry.extra_days else entry
                        result[ident] = primary
                        if plugin_id:
                            if closed:
                                to_store.append(primary)
                            to_store.extend(
                                replace(extra, extra_days=()) if extra.extra_days else extra
                                for extra in entry.extra_days
                                if extra.trading_date < live_today and is_closed_trading_day(extra.trading_date, now)
                            )
                    else:
                        result[ident] = entry
                if plugin_id and to_store:
                    self._store.put_intraday_bars_many(plugin_id, api_version, to_store)
            return result

    def daily_bars_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        deadline: datetime,
    ) -> HistoricalDailyBars:
        """
        读取不复权历史日线区间；当结束日已收盘且本地缓存已完整覆盖区间时直接返回，避免重复调用插件。
        """
        ident = _identity(security)
        entry = self.daily_bars_range_many((ident,), start_date, end_date, deadline).get(ident)
        if isinstance(entry, HistoricalDailyBars):
            if security.name and entry.security.name != security.name:
                return replace(entry, security=Security(security.market, security.code, security.name))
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
        批量读取不复权历史日线区间；按片增量合并持久化已收盘覆盖区间，返回严格裁切至请求区间的结果且绝不缓存 Problem。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if start_date > end_date:
            raise Rejected(
                Problem("invalid", "历史日线起止日期无效。", subject=unique[0] if len(unique) == 1 else None)
            )
        if not unique:
            return {}
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            now = self._clock.now()
            closed_date = _latest_closed_date(now)
            result: dict[Security, HistoricalDailyBars | Problem] = {}
            if plugin_id and end_date <= closed_date:
                cached = self._store.get_daily_bars_range_many(plugin_id, api_version, unique, start_date, end_date)
                result.update(cached)
                missing = tuple(sec for sec in unique if sec not in cached)
            else:
                missing = unique
            if not missing:
                return result
            for chunk in _chunks(missing):
                fetched = svc.daily_bars_range_many(chunk, start_date, end_date, deadline)
                to_store: list[HistoricalDailyBars] = []
                for sec, entry in fetched.items():
                    ident = _identity(sec)
                    if isinstance(entry, HistoricalDailyBars):
                        result[ident] = _slice_daily_bars(entry, start_date, end_date)
                        if plugin_id:
                            clamped = _clamp_daily_bars_for_store(entry, closed_date)
                            if clamped is not None:
                                to_store.append(clamped)
                    else:
                        result[ident] = entry
                if plugin_id and to_store:
                    self._store.put_daily_bars_range_many(plugin_id, api_version, to_store)
            return result

    def daily_money_flows_range(
        self,
        security: Security,
        start_date: date,
        end_date: date,
        deadline: datetime,
    ) -> HistoricalDailyMoneyFlows | None:
        """
        读取单只证券指定区间的可选日度主力资金净流入序列；已收盘覆盖区间直接命中本地缓存，插件不支持时返回 None。
        """
        ident = _identity(security)
        entry = self.daily_money_flows_range_many((ident,), start_date, end_date, deadline).get(ident)
        if isinstance(entry, Problem):
            raise Rejected(entry)
        return entry

    def daily_money_flows_range_many(
        self,
        securities: tuple[Security, ...],
        start_date: date,
        end_date: date,
        deadline: datetime,
    ) -> dict[Security, HistoricalDailyMoneyFlows | Problem]:
        """
        批量读取可选日度主力资金净流入区间；按片增量合并持久化已收盘覆盖区间，返回严格裁切结果且绝不缓存 Problem。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if start_date > end_date:
            raise Rejected(
                Problem("invalid", "历史主力资金起止日期无效。", subject=unique[0] if len(unique) == 1 else None)
            )
        if not unique:
            return {}
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            now = self._clock.now()
            closed_date = _latest_closed_date(now)
            result: dict[Security, HistoricalDailyMoneyFlows | Problem] = {}
            if plugin_id and end_date <= closed_date:
                cached = self._store.get_daily_money_flows_range_many(
                    plugin_id, api_version, unique, start_date, end_date
                )
                result.update(cached)
                missing = tuple(sec for sec in unique if sec not in cached)
            else:
                missing = unique
            if not missing:
                return result
            for chunk in _chunks(missing):
                fetched = svc.daily_money_flows_range_many(chunk, start_date, end_date, deadline)
                to_store: list[HistoricalDailyMoneyFlows] = []
                for sec, entry in fetched.items():
                    ident = _identity(sec)
                    if isinstance(entry, HistoricalDailyMoneyFlows):
                        result[ident] = _slice_money_flows(entry, start_date, end_date)
                        if plugin_id:
                            clamped = _clamp_money_flows_for_store(entry, closed_date)
                            if clamped is not None:
                                to_store.append(clamped)
                    else:
                        result[ident] = entry
                if plugin_id and to_store:
                    self._store.put_daily_money_flows_range_many(plugin_id, api_version, to_store)
            return result

    def opening_auction(
        self,
        security: Security,
        trading_date: date,
        deadline: datetime,
    ) -> HistoricalOpeningAuction | None:
        """
        读取单只证券指定历史交易日的可选 09:25 开盘竞价快照；已收盘日优先命中本地缓存，插件不支持时返回 None。
        """
        ident = _identity(security)
        entry = self.opening_auctions_many((ident,), trading_date, deadline).get(ident)
        if isinstance(entry, Problem):
            raise Rejected(entry)
        return entry

    def opening_auctions_many(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
    ) -> dict[Security, HistoricalOpeningAuction | Problem]:
        """
        批量读取指定历史交易日的可选 09:25 开盘竞价快照；已收盘日按片增量持久化合法记录（含停牌空记录），绝不缓存 Problem。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if not unique:
            return {}
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            closed = is_closed_trading_day(trading_date, self._clock.now())
            result: dict[Security, HistoricalOpeningAuction | Problem] = {}
            if plugin_id and closed:
                cached = self._store.get_opening_auctions_many(plugin_id, api_version, unique, trading_date)
                result.update(cached)
                missing = tuple(sec for sec in unique if sec not in cached)
            else:
                missing = unique
            if not missing:
                return result
            for chunk in _chunks(missing):
                fetched = svc.opening_auctions_many(chunk, trading_date, deadline)
                to_store: list[HistoricalOpeningAuction] = []
                for sec, entry in fetched.items():
                    ident = _identity(sec)
                    result[ident] = entry
                    if plugin_id and closed and isinstance(entry, HistoricalOpeningAuction):
                        to_store.append(entry)
                if plugin_id and to_store:
                    self._store.put_opening_auctions_many(plugin_id, api_version, to_store)
            return result

    def capital_changes(
        self,
        security: Security,
        deadline: datetime,
        *,
        through_date: date | None = None,
    ) -> CapitalChanges:
        """
        读取除权除息与股本变动记录；当本地快照已覆盖目标收盘日期时直接返回。
        """
        ident = _identity(security)
        entry = self.capital_changes_many((ident,), deadline, through_date=through_date).get(ident)
        if isinstance(entry, CapitalChanges):
            return entry
        if isinstance(entry, Problem):
            raise Rejected(entry)
        raise Rejected(Problem("missing_input", "来源未返回该证券的数据。", subject=security))

    def capital_changes_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        through_date: date | None = None,
    ) -> dict[Security, CapitalChanges | Problem]:
        """
        批量读取除权除息与股本变动记录；优先批量命中本地已覆盖快照，按片增量持久化且绝不缓存 Problem。
        """
        snapshots = self.capital_snapshots_many(securities, deadline, through_date=through_date)
        return {
            sec: entry.value if isinstance(entry, StoredCapitalChanges) else entry for sec, entry in snapshots.items()
        }

    def capital_snapshots_many(
        self,
        securities: tuple[Security, ...],
        deadline: datetime,
        *,
        through_date: date | None = None,
    ) -> dict[Security, StoredCapitalChanges | Problem]:
        """
        保留本地快照的实际覆盖期，来源完整读取成功时按读取前已收盘的最近日期确定覆盖期。
        """
        unique = tuple(dict.fromkeys(_identity(sec) for sec in securities))
        if not unique:
            return {}
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            closed_date = _latest_closed_date(self._clock.now())
            required_through = through_date if through_date is not None else closed_date
            result: dict[Security, StoredCapitalChanges | Problem] = {}
            missing = unique
            if plugin_id and required_through <= closed_date:
                cached = self._store.get_capital_changes_many(plugin_id, api_version, unique)
                unmatched: list[Security] = []
                for sec in unique:
                    stored = cached.get(sec)
                    if stored is not None and stored.covers(required_through):
                        result[sec] = stored
                    else:
                        unmatched.append(sec)
                missing = tuple(unmatched)
            if not missing:
                return result
            for chunk in _chunks(missing):
                fetched = svc.capital_changes_many(chunk, deadline)
                to_store: list[CapitalChanges] = []
                for sec, entry in fetched.items():
                    ident = _identity(sec)
                    if isinstance(entry, CapitalChanges):
                        result[ident] = StoredCapitalChanges(entry, closed_date)
                        to_store.append(entry)
                    else:
                        result[ident] = entry
                if plugin_id and to_store:
                    self._store.put_capital_changes_many(plugin_id, api_version, to_store, covered_through=closed_date)
            return result

    def historical_trades(self, security: Security, trading_date: date, deadline: datetime) -> HistoricalTrades:
        """
        按需读取单日历史分笔成交明细；仅持久化已收盘且读取成功的分笔序列，不缓存缺失或传输失败。
        """
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            closed = is_closed_trading_day(trading_date, self._clock.now())
            if plugin_id and closed:
                cached = self._store.get_historical_trades(plugin_id, api_version, security, trading_date)
                if cached is not None:
                    return cached
            fetched = svc.historical_trades(security, trading_date, deadline)
            if plugin_id and closed:
                self._store.put_historical_trades(plugin_id, api_version, fetched)
            return fetched

    def limit_events(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> LimitEvents:
        """
        按交易日读取并持久化已收盘全市场原生涨停事件；未达 `as_of` 收盘截点的日期直接跳过不泄露未来事实。
        """
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            if not days:
                return svc.limit_events(days, as_of, deadline)
            now = self._clock.now()
            now_bj = now.astimezone(BEIJING)
            cutoff = min(now, as_of).astimezone(BEIJING)
            unique_days = tuple(dict.fromkeys(days))

            resolved: dict[date, tuple[Stamp, bool, tuple[LimitEvent, ...]]] = {}
            closed_query_days: list[date] = []
            for day in unique_days:
                if datetime.combine(day, time(15), BEIJING) > cutoff:
                    resolved[day] = (self._local_stamp(plugin_id), False, ())
                elif is_closed_trading_day(day, now):
                    closed_query_days.append(day)

            if plugin_id and closed_query_days:
                for day, entry in self._store.get_limit_days(plugin_id, api_version, tuple(closed_query_days)).items():
                    resolved[day] = (entry.stamp, entry.complete, entry.events)

            missing_days = tuple(day for day in unique_days if day not in resolved)
            if missing_days:
                fetched = svc.limit_events(missing_days, as_of, deadline)
                by_day: dict[date, list[LimitEvent]] = {day: [] for day in missing_days}
                for event in fetched.events:
                    if event.trading_date in by_day:
                        by_day[event.trading_date].append(event)
                for day in missing_days:
                    is_complete = day in fetched.complete_days
                    day_events = tuple(by_day[day])
                    resolved[day] = (fetched.stamp, is_complete, day_events)
                    if (
                        plugin_id
                        and is_closed_trading_day(day, now)
                        and (day < now_bj.date() or is_complete or bool(day_events))
                    ):
                        self._store.put_limit_day(
                            plugin_id,
                            api_version,
                            StoredLimitDay(
                                trading_date=day,
                                stamp=fetched.stamp,
                                complete=is_complete,
                                events=day_events,
                            ),
                        )

            complete_days = frozenset(day for day in unique_days if resolved[day][1])
            all_events = tuple(event for day in unique_days for event in resolved[day][2])
            latest_stamp = max((resolved[day][0] for day in unique_days), key=lambda s: s.received_at)
            return LimitEvents(latest_stamp, complete_days, all_events, days)

    def historical_price_limits_many(
        self,
        securities: tuple[Security, ...],
        trading_date: date,
        deadline: datetime,
    ) -> dict[Security, HistoricalPriceLimits | Problem]:
        """
        仅长期保存已收盘交易日的原始交易限制。空响应和读取问题允许后续重试。
        """
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            if not svc.supports_historical_price_limits:
                return {}
            closed = bool(plugin_id) and is_closed_trading_day(trading_date, self._clock.now())
            if not closed:
                return svc.historical_price_limits_many(securities, trading_date, deadline)
            result: dict[Security, HistoricalPriceLimits | Problem] = {}
            result.update(
                self._store.get_historical_price_limits_many(plugin_id, api_version, securities, trading_date)
            )
            missing = tuple(sec for sec in securities if sec not in result)
            if missing:
                fetched = svc.historical_price_limits_many(missing, trading_date, deadline)
                self._store.put_historical_price_limits_many(
                    plugin_id,
                    api_version,
                    (entry for entry in fetched.values() if isinstance(entry, HistoricalPriceLimits)),
                )
                result.update(fetched)
            return result

    def _closing_facts(
        self, securities: tuple[Security, ...], deadline: datetime, allow_static: bool
    ) -> dict[Security, SecurityFacts | Problem]:
        fields = ("listing_date", "st") if allow_static else ("listing_date",)
        required = frozenset(fields)
        results: dict[Security, SecurityFacts | Problem] = {}
        for sec in securities:
            cached = self.get_static_facts(sec)
            if cached is not None and cached.covered_fields >= required:
                results[sec] = cached.facts
        missing = tuple(sec for sec in securities if sec not in results)
        if missing:
            for sec, entry in self.market.facts_many(missing, deadline, fields=fields).items():
                if isinstance(entry, SecurityFacts) and not entry.problems:
                    self.merge_static_facts(sec, entry, required)
                results[sec] = entry
        return results

    def supplement_limit_events(
        self,
        security: Security,
        events: LimitEvents,
        as_of: datetime,
        deadline: datetime,
    ) -> LimitEvents:
        ident = _identity(security)
        return self.supplement_limit_events_many((ident,), events, as_of, deadline)[ident]

    def supplement_limit_events_many(
        self,
        securities: tuple[Security, ...],
        events: LimitEvents,
        as_of: datetime,
        deadline: datetime,
        *,
        allow_static: bool = False,
    ) -> dict[Security, LimitEvents]:
        """
        仅补算截至评估时点已收盘、名单覆盖未知且缺席的证券。每轮依据原始事实和本次近似设置推导。
        """
        cutoff = min(self._clock.now(), as_of).astimezone(BEIJING)
        native: dict[Security, list[LimitEvent]] = {}
        for event in events.events:
            native.setdefault(event.security, []).append(event)
        results = {_identity(sec): events for sec in securities}
        requests: dict[Security, tuple[date, ...]] = {}
        for sec in results:
            known = events.complete_days.union(e.trading_date for e in native.get(sec, ()))
            days = tuple(
                day
                for day in events.requested_days
                if day not in known and datetime.combine(day, time(15), BEIJING) <= cutoff
            )
            if days:
                requests[sec] = days
        if not requests:
            return results
        with self._pin_service() as svc:
            sessions = svc.previous_trading_days(events.requested_days[-1], len(events.requested_days) + 1)
            if sessions[1:] != events.requested_days:
                raise Rejected(Problem("read_failed", "涨停事件日期与交易日历不一致。"))
            bound = self.bound_to(svc)
            outcomes = derive_closing_limits(
                requests,
                dict(zip(sessions[1:], sessions[:-1], strict=True)),
                held_days=svc.held_days,
                read_limits=lambda secs, day: bound.historical_price_limits_many(secs, day, deadline),
                read_bars=lambda secs, start, end: bound.daily_bars_range_many(secs, start, end, deadline),
                read_facts=lambda secs: bound._closing_facts(secs, deadline, allow_static),
                read_capital=lambda secs, end: bound.capital_changes_many(secs, deadline, through_date=end),
                stamp=events.stamp,
                allow_static=allow_static,
            )
            for sec, daily in outcomes.items():
                ordered = [daily[day] for day in requests[sec] if day in daily]
                results[sec] = merge_closing_statuses(events, native.get(sec, ()), ordered)
        return results

    def dragon_boards(self, days: tuple[date, ...], as_of: datetime, deadline: datetime) -> tuple[DragonBoard, ...]:
        """
        按交易日读取并持久化已确认发布的已收盘龙虎榜；未公布或覆盖未确认的榜单不写入本地缓存。
        """
        if not days:
            return ()
        with self._pin_service() as svc:
            plugin_id, api_version = self._cache_scope(svc)
            now = self._clock.now()
            now_bj = now.astimezone(BEIJING)
            cutoff = min(now, as_of).astimezone(BEIJING)
            unique_days = tuple(dict.fromkeys(days))

            resolved: dict[date, DragonBoard] = {}
            closed_query_days: list[date] = []
            for day in unique_days:
                before_cutoff = day > cutoff.date() or (
                    day == cutoff.date() and (cutoff.time() < time(15) or cutoff.date() < now_bj.date())
                )
                if before_cutoff:
                    resolved[day] = DragonBoard(self._local_stamp(plugin_id), day, None)
                elif is_closed_trading_day(day, now):
                    closed_query_days.append(day)

            if plugin_id and closed_query_days:
                resolved.update(self._store.get_dragon_boards(plugin_id, api_version, tuple(closed_query_days)))

            missing_days = tuple(day for day in unique_days if day not in resolved)
            if missing_days:
                fetched_boards = svc.dragon_boards(missing_days, as_of, deadline)
                for board in fetched_boards:
                    resolved[board.trading_date] = board
                    if (
                        plugin_id
                        and is_closed_trading_day(board.trading_date, now)
                        and board.members is not None
                        and (board.trading_date < now_bj.date() or bool(board.members))
                    ):
                        self._store.put_dragon_board(plugin_id, api_version, board)

            return tuple(resolved[day] for day in days)
