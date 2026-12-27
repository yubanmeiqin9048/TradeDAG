from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal

from tradedag_sdk.data import Quote
from tradedag_sdk.types import BEIJING, Problem, Rejected, Security, market_for

from tradedag.market.models import MarketData

from .models import (
    Watchlist,
    WatchlistDiff,
    WatchlistLifetime,
    WatchlistMember,
    WatchlistMeta,
    WatchlistSkippedMember,
    WatchlistWriteEntry,
    WatchlistWriteOperation,
)

type SecurityKey = tuple[str, str]
type WatchlistScopeKey = tuple[str, str]


def date_scope(lifetime: WatchlistLifetime, now: datetime) -> tuple[str, date | None]:
    """
    按股票池有效周期和北京时间自然日计算作用域键与交易日；长期有效池返回空键与空日期。
    """
    if lifetime == "permanent":
        return "", None
    day = now.astimezone(BEIJING).date()
    return day.isoformat(), day


def validate_watchlist_security(security: Security) -> Security:
    """
    校验证券属于受支持的沪深普通 A 股或场内 ETF，否则抛出 invalid 拒绝。
    """
    expected = market_for(security.code)
    if expected is None or expected != security.market:
        raise Rejected(
            Problem(
                "invalid",
                f"证券 {security.market}.{security.code} 不是受支持的沪深普通 A 股或场内 ETF",
                field="securities",
                subject=security,
            )
        )
    return security


def dedupe_watchlist_securities(securities: Sequence[Security]) -> tuple[Security, ...]:
    """
    校验证券身份并按 `(market, code)` 去重排序，保留首个非空证券简称。
    """
    by_key: dict[SecurityKey, Security] = {}
    for raw in securities:
        sec = validate_watchlist_security(raw)
        key = (sec.market, sec.code)
        existing = by_key.get(key)
        if existing is None or (not existing.name and sec.name):
            by_key[key] = sec
    return tuple(by_key[key] for key in sorted(by_key))


def normalize_write_entries(entries: Sequence[WatchlistWriteEntry]) -> tuple[WatchlistWriteEntry, ...]:
    """
    校验并按 `(market, code)` 去重排序待写入股票池的条目列表。
    """
    by_key: dict[SecurityKey, WatchlistWriteEntry] = {}
    for entry in entries:
        sec = validate_watchlist_security(entry.security)
        by_key[(sec.market, sec.code)] = replace(entry, security=sec)
    return tuple(by_key[key] for key in sorted(by_key))


def entries_needing_quotes(
    current_members: Sequence[WatchlistMember],
    operation: WatchlistWriteOperation,
    ordered_entries: Sequence[WatchlistWriteEntry],
    *,
    update_existing: bool = False,
) -> tuple[WatchlistWriteEntry, ...]:
    """
    计算本次 add/replace/remove 写入中实际需要采集入池最新价的条目子集。
    """
    if operation == "replace":
        return tuple(ordered_entries)
    if operation == "add":
        existing_keys = {(m.security.market, m.security.code) for m in current_members}
        return tuple(
            entry
            for entry in ordered_entries
            if update_existing or (entry.security.market, entry.security.code) not in existing_keys
        )
    return ()


def build_watchlist_member(
    entry: WatchlistWriteEntry,
    quote_result: Quote | Problem | None,
    at: datetime,
    *,
    cached_name: str | None = None,
) -> WatchlistMember:
    """
    将上游写入条目与单股报价结果冻结为不可变的股票池成员快照；缺报价时保留不可计算原因。
    """
    sec = entry.security
    entry_price: Decimal | None = None
    entry_quote_at: datetime | None = None
    entry_price_problem: Problem | None = None

    if isinstance(quote_result, Quote):
        if not sec.name and quote_result.security.name:
            sec = replace(sec, name=quote_result.security.name)
        last_problem = next((p for p in quote_result.problems if p.field == "last"), None)
        if last_problem is not None:
            entry_price_problem = Problem("missing_input", last_problem.message, subject=sec, field="entry_price")
        elif quote_result.last is None:
            entry_price_problem = Problem("missing_input", "入池时缺少有效最新价", subject=sec, field="entry_price")
        else:
            entry_price = quote_result.last
            entry_quote_at = quote_result.stamp.source_time or quote_result.stamp.received_at
    elif isinstance(quote_result, Problem):
        entry_price_problem = Problem("missing_input", quote_result.message, subject=sec, field="entry_price")
    else:
        entry_price_problem = Problem("missing_input", "入池时未能取得有效报价", subject=sec, field="entry_price")

    if not sec.name and cached_name:
        sec = replace(sec, name=cached_name)

    return WatchlistMember(
        security=sec,
        entered_at=at,
        entry_price=entry_price,
        entry_price_problem=entry_price_problem,
        entry_quote_at=entry_quote_at,
        source_ids=entry.source_ids,
        entry_rank=entry.entry_rank,
        entry_score=entry.entry_score,
        snapshot_fields=entry.snapshot_fields,
        updated_at=at,
    )


@dataclass(frozen=True)
class WatchlistWritePlan:
    """
    单次股票池写入的纯内存计算结果，包含结构化差异、更新后有序成员集与增量持久化清单。
    """

    diff: WatchlistDiff
    scope_key: str
    next_members: tuple[WatchlistMember, ...]
    to_upsert: tuple[WatchlistMember, ...]
    to_delete: tuple[Security, ...]


def _lookup_quote(quotes: Mapping[Security, Quote | Problem], security: Security) -> Quote | Problem | None:
    found = quotes.get(security)
    if found is not None:
        return found
    return quotes.get(Security(security.market, security.code))


def apply_watchlist_write(
    watchlist_id: str,
    watchlist_name: str,
    lifetime: WatchlistLifetime,
    current_members: Sequence[WatchlistMember],
    operation: WatchlistWriteOperation,
    ordered_entries: Sequence[WatchlistWriteEntry],
    *,
    quotes: Mapping[Security, Quote | Problem],
    at: datetime,
    update_existing: bool = False,
    skipped: Sequence[WatchlistSkippedMember] = (),
    name_resolver: Callable[[Security], str | None] | None = None,
) -> WatchlistWritePlan:
    """
    以纯内存方式执行 add/replace/remove 成员合并与差异计算，返回结构化差异及更新后的成员集合。
    """
    scope_key, day = date_scope(lifetime, at)
    current_map: dict[SecurityKey, WatchlistMember] = {(m.security.market, m.security.code): m for m in current_members}

    joined: list[WatchlistMember] = []
    removed: list[WatchlistMember] = []
    updated: list[WatchlistMember] = []
    unchanged: list[WatchlistMember] = []
    to_upsert: list[WatchlistMember] = []
    to_delete: list[Security] = []
    next_map: dict[SecurityKey, WatchlistMember] = dict(current_map)

    def resolve_name(sec: Security) -> str | None:
        return name_resolver(sec) if name_resolver is not None else None

    if operation == "add":
        for entry in ordered_entries:
            sec_key = (entry.security.market, entry.security.code)
            prev = current_map.get(sec_key)
            if prev is None:
                member = build_watchlist_member(
                    entry,
                    _lookup_quote(quotes, entry.security),
                    at,
                    cached_name=resolve_name(entry.security),
                )
                next_map[sec_key] = member
                to_upsert.append(member)
                joined.append(member)
            elif update_existing:
                member = build_watchlist_member(
                    entry,
                    _lookup_quote(quotes, entry.security),
                    at,
                    cached_name=resolve_name(entry.security),
                )
                next_map[sec_key] = member
                to_upsert.append(member)
                updated.append(member)
            else:
                unchanged.append(prev)
    elif operation == "remove":
        for entry in ordered_entries:
            sec_key = (entry.security.market, entry.security.code)
            prev = current_map.get(sec_key)
            if prev is not None:
                next_map.pop(sec_key, None)
                to_delete.append(prev.security)
                removed.append(prev)
    else:
        next_map = {}
        for entry in ordered_entries:
            sec_key = (entry.security.market, entry.security.code)
            member = build_watchlist_member(
                entry,
                _lookup_quote(quotes, entry.security),
                at,
                cached_name=resolve_name(entry.security),
            )
            next_map[sec_key] = member
            to_upsert.append(member)
            if sec_key in current_map:
                updated.append(member)
            else:
                joined.append(member)
        for sec_key, prev in sorted(current_map.items()):
            if sec_key not in next_map:
                removed.append(prev)

    diff = WatchlistDiff(
        watchlist_id=watchlist_id,
        watchlist_name=watchlist_name,
        lifetime=lifetime,
        trading_date=day,
        operation=operation,
        occurred_at=at,
        joined=tuple(joined),
        removed=tuple(removed),
        updated=tuple(updated),
        unchanged=tuple(unchanged),
        skipped=tuple(skipped),
    )
    ordered_next = tuple(next_map[key] for key in sorted(next_map))
    return WatchlistWritePlan(
        diff=diff,
        scope_key=scope_key,
        next_members=ordered_next,
        to_upsert=tuple(to_upsert),
        to_delete=tuple(to_delete),
    )


def _to_meta(item: WatchlistMeta | Watchlist) -> WatchlistMeta:
    if isinstance(item, WatchlistMeta):
        return item
    return WatchlistMeta(
        watchlist_id=item.watchlist_id,
        name=item.name,
        lifetime=item.lifetime,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


class WatchlistState:
    """
    零 SQL 的纯内存股票池状态机，统一封装成员归属、快照合并、增删替换差异计算及当日池按日过期。

    可直接被试运行 Copy-on-Write 叠层与历史回测沙箱复用，也可通过 `clone()` 创建独立快照副本。
    """

    def __init__(
        self,
        watchlists: Sequence[WatchlistMeta | Watchlist] = (),
        *,
        scopes: Mapping[WatchlistScopeKey, Sequence[WatchlistMember]] | None = None,
    ) -> None:
        self._metas: dict[str, WatchlistMeta] = {}
        self._scopes: dict[WatchlistScopeKey, dict[SecurityKey, WatchlistMember]] = {}
        for item in watchlists:
            self.register(item)
        if scopes is not None:
            for scope_key, members in scopes.items():
                self._scopes[scope_key] = {(m.security.market, m.security.code): m for m in members}

    def register(self, watchlist: WatchlistMeta | Watchlist) -> None:
        """
        注册或更新股票池元数据；不清空该池已有成员快照。
        """
        meta = _to_meta(watchlist)
        self._metas[meta.watchlist_id] = meta

    def has_watchlist(self, watchlist_id: str) -> bool:
        """
        判断指定标识的股票池是否已注册在当前状态中。
        """
        return watchlist_id in self._metas

    def get_meta(self, watchlist_id: str) -> WatchlistMeta:
        """
        读取已注册的股票池元数据；不存在时抛出 not_found 拒绝。
        """
        meta = self._metas.get(watchlist_id)
        if meta is None:
            raise Rejected(Problem("not_found", f"股票池 {watchlist_id} 不存在"))
        return meta

    def has_scope(self, watchlist_id: str, *, now: datetime) -> bool:
        """
        判断指定股票池在给定时刻对应的作用域是否已初始化（用于 Copy-on-Write 叠层按需装载）。
        """
        meta = self.get_meta(watchlist_id)
        scope_key, _ = date_scope(meta.lifetime, now)
        return (watchlist_id, scope_key) in self._scopes

    def seed_members(
        self,
        watchlist_id: str,
        members: Sequence[WatchlistMember],
        *,
        now: datetime,
    ) -> None:
        """
        以给定成员快照初始化或覆盖指定股票池在当前时刻作用域下的内存状态。
        """
        meta = self.get_meta(watchlist_id)
        scope_key, _ = date_scope(meta.lifetime, now)
        self._scopes[(watchlist_id, scope_key)] = {(m.security.market, m.security.code): m for m in members}

    def read_members(
        self,
        watchlist_id: str,
        *,
        now: datetime,
    ) -> tuple[Watchlist, tuple[WatchlistMember, ...]]:
        """
        读取指定股票池在给定时刻下生效的摘要和成员快照，按 `(market, code)` 升序返回。
        """
        meta = self.get_meta(watchlist_id)
        scope_key, day = date_scope(meta.lifetime, now)
        bucket = self._scopes.get((watchlist_id, scope_key), {})
        ordered = tuple(bucket[key] for key in sorted(bucket))
        created = meta.created_at or now
        updated = meta.updated_at or now
        summary = Watchlist(
            watchlist_id=meta.watchlist_id,
            name=meta.name,
            lifetime=meta.lifetime,
            created_at=created,
            updated_at=updated,
            member_count=len(ordered),
            trading_date=day,
        )
        return summary, ordered

    def reset_daily_pools(self) -> None:
        """
        清空全部当日有效股票池（`lifetime == "trading_day"`）的成员快照，保留长期有效池。
        """
        daily_ids = {wid for wid, meta in self._metas.items() if meta.lifetime == "trading_day"}
        for key in tuple(self._scopes):
            if key[0] in daily_ids:
                del self._scopes[key]

    def prune_expired(self, active_trading_date: date) -> None:
        """
        移除所有严格早于 `active_trading_date` 的当日有效池历史作用域，释放内存。
        """
        active_iso = active_trading_date.isoformat()
        for key in tuple(self._scopes):
            watchlist_id, scope_key = key
            meta = self._metas.get(watchlist_id)
            if meta is not None and meta.lifetime == "trading_day" and scope_key and scope_key < active_iso:
                del self._scopes[key]

    def apply_write(
        self,
        watchlist_id: str,
        operation: WatchlistWriteOperation,
        entries: Sequence[WatchlistWriteEntry],
        *,
        quotes: Mapping[Security, Quote | Problem],
        at: datetime,
        update_existing: bool = False,
        skipped: Sequence[WatchlistSkippedMember] = (),
        name_resolver: Callable[[Security], str | None] | None = None,
    ) -> WatchlistDiff:
        """
        按 add/replace/remove 语义在纯内存中更新股票池成员并返回结构化差异。
        """
        meta = self.get_meta(watchlist_id)
        ordered_entries = normalize_write_entries(entries)
        scope_key, _ = date_scope(meta.lifetime, at)
        current_bucket = self._scopes.get((watchlist_id, scope_key), {})
        current_members = tuple(current_bucket[key] for key in sorted(current_bucket))
        plan = apply_watchlist_write(
            meta.watchlist_id,
            meta.name,
            meta.lifetime,
            current_members,
            operation,
            ordered_entries,
            quotes=quotes,
            at=at,
            update_existing=update_existing,
            skipped=skipped,
            name_resolver=name_resolver,
        )
        self._scopes[(watchlist_id, plan.scope_key)] = {
            (m.security.market, m.security.code): m for m in plan.next_members
        }
        if plan.diff.joined or plan.diff.removed or plan.diff.updated:
            self._metas[watchlist_id] = replace(meta, updated_at=at)
        return plan.diff

    def write_with_market(
        self,
        watchlist_id: str,
        operation: WatchlistWriteOperation,
        entries: Sequence[WatchlistWriteEntry],
        market: MarketData,
        *,
        at: datetime,
        deadline: datetime,
        update_existing: bool = False,
        skipped: Sequence[WatchlistSkippedMember] = (),
    ) -> WatchlistDiff:
        """
        通过指定 `MarketData` 采集本次写入所需成员的最新价后更新纯内存股票池状态并返回结构化差异。
        """
        meta = self.get_meta(watchlist_id)
        ordered_entries = normalize_write_entries(entries)
        scope_key, _ = date_scope(meta.lifetime, at)
        current_bucket = self._scopes.get((watchlist_id, scope_key), {})
        current_members = tuple(current_bucket[key] for key in sorted(current_bucket))
        need_quotes = entries_needing_quotes(
            current_members,
            operation,
            ordered_entries,
            update_existing=update_existing,
        )
        quotes: dict[Security, Quote | Problem] = {}
        if need_quotes:
            target_secs = tuple(entry.security for entry in need_quotes)
            try:
                quotes = market.quote_many(target_secs, deadline, fields=("last",))
            except Rejected as exc:
                quotes = {sec: replace(exc.problem, subject=sec) for sec in target_secs}
        return self.apply_write(
            watchlist_id,
            operation,
            ordered_entries,
            quotes=quotes,
            at=at,
            update_existing=update_existing,
            skipped=skipped,
            name_resolver=market.cached_name,
        )

    def clone(self) -> WatchlistState:
        """
        复制当前内存股票池状态，供试运行多轮快照隔离与 Copy-on-Write 叠层使用。
        """
        return WatchlistState(
            tuple(self._metas.values()),
            scopes={scope_key: tuple(bucket.values()) for scope_key, bucket in self._scopes.items()},
        )

    def snapshot_scopes(self) -> dict[WatchlistScopeKey, tuple[WatchlistMember, ...]]:
        """
        导出当前全部作用域下按 `(market, code)` 升序排列的不可变成员快照映射。
        """
        return {scope_key: tuple(bucket[key] for key in sorted(bucket)) for scope_key, bucket in self._scopes.items()}


__all__ = [
    "SecurityKey",
    "WatchlistScopeKey",
    "WatchlistState",
    "WatchlistWritePlan",
    "apply_watchlist_write",
    "build_watchlist_member",
    "date_scope",
    "dedupe_watchlist_securities",
    "entries_needing_quotes",
    "normalize_write_entries",
    "validate_watchlist_security",
]
