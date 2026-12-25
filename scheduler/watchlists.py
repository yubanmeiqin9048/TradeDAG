"""
具名股票池的生命周期管理、手工维护与工作流跨轮次快照读写服务。
行情采集始终在数据库事务外执行，状态写入在显式短事务内原子完成并返回结构化差异。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

from contracts.common import BEIJING, Clock, Problem, Rejected, Security, market_for
from contracts.data import MarketData, Quote
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from contracts.watchlists import (
    Watchlist,
    WatchlistDetail,
    WatchlistDiff,
    WatchlistLifetime,
    WatchlistMember,
    WatchlistMutationResult,
    WatchlistSkippedMember,
    WatchlistSnapshotField,
    WatchlistWriteOperation,
)
from storage.watchlists import WatchlistRecord, WatchlistStore


@dataclass(frozen=True)
class WatchlistWriteOrigin:
    """
    记录触发股票池写入的来源工作流、入口、轮次与派生链上下文，供事件驱动防循环与追溯使用。
    """

    workflow_id: str | None = None
    entry_id: str | None = None
    node_id: str | None = None
    run_id: str | None = None
    chain_id: str | None = None
    chain_path: tuple[str, ...] = ()


type WatchlistDiffListener = Callable[[WatchlistDiff], None]
type WatchlistTxDiffListener = Callable[[WriteTx, WatchlistDiff, WatchlistWriteOrigin | None], None]


@dataclass(frozen=True)
class WatchlistWriteEntry:
    """
    工作流写入股票池时针对单个已确认成员携带的上游元数据与显式计算字段。
    """

    security: Security
    source_ids: tuple[str, ...] = ()
    entry_rank: int | None = None
    entry_score: float | None = None
    snapshot_fields: tuple[WatchlistSnapshotField, ...] = ()


def _clean_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise Rejected(Problem("invalid", "股票池名称不能为空", field="name"))
    return cleaned


def _validate_security(security: Security) -> Security:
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


def _dedupe_securities(securities: Sequence[Security]) -> tuple[Security, ...]:
    by_key: dict[tuple[str, str], Security] = {}
    for raw in securities:
        sec = _validate_security(raw)
        key = (sec.market, sec.code)
        existing = by_key.get(key)
        if existing is None or (not existing.name and sec.name):
            by_key[key] = sec
    return tuple(by_key[key] for key in sorted(by_key))


def _date_scope(lifetime: WatchlistLifetime, now: datetime) -> tuple[str, date | None]:
    if lifetime == "permanent":
        return "", None
    day = now.astimezone(BEIJING).date()
    return day.isoformat(), day


def _to_summary(record: WatchlistRecord, *, member_count: int, trading_date: date | None) -> Watchlist:
    return Watchlist(
        watchlist_id=record.watchlist_id,
        name=record.name,
        lifetime=record.lifetime,
        created_at=record.created_at,
        updated_at=record.updated_at,
        member_count=member_count,
        trading_date=trading_date,
    )


def _to_detail(
    record: WatchlistRecord,
    *,
    members: tuple[WatchlistMember, ...],
    trading_date: date | None,
) -> WatchlistDetail:
    return WatchlistDetail(
        watchlist_id=record.watchlist_id,
        name=record.name,
        lifetime=record.lifetime,
        created_at=record.created_at,
        updated_at=record.updated_at,
        member_count=len(members),
        trading_date=trading_date,
        members=members,
    )


class WatchlistService:
    """
    管理具名股票池的创建、重命名、删除、快照读取与手工/工作流写入。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        clock: Clock,
        market: MarketData,
        *,
        store: WatchlistStore | None = None,
        workflow_references: Callable[[ReadTx, str], tuple[str, ...]] | None = None,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._market = market
        self._store = store if store is not None else WatchlistStore()
        self._workflow_references = workflow_references
        self._diff_listeners: list[WatchlistDiffListener] = []
        self._tx_diff_listeners: list[WatchlistTxDiffListener] = []

    def add_diff_listener(self, listener: WatchlistDiffListener) -> None:
        """
        注册股票池写入差异监听回调，供后续事件驱动模块订阅真实成员变化。
        """
        self._diff_listeners.append(listener)

    def add_tx_diff_listener(self, listener: WatchlistTxDiffListener) -> None:
        """
        注册事务内股票池写入差异监听回调，使事件入队与成员变更在同一短事务内原子提交。
        """
        self._tx_diff_listeners.append(listener)

    def exists(self, tx: ReadTx, watchlist_id: str) -> bool:
        """
        在已有读事务内检查指定标识的股票池是否存在。
        """
        return self._store.get_watchlist(tx, watchlist_id) is not None

    def list(self) -> tuple[Watchlist, ...]:
        """
        返回全部具名股票池摘要及当前生效成员数。
        """
        now = self._clock.now()
        with self._uow.read() as tx:
            records = self._store.list_watchlists(tx)
            items: list[Watchlist] = []
            for rec in records:
                key, day = _date_scope(rec.lifetime, now)
                count = self._store.count_members(tx, rec.watchlist_id, key)
                items.append(_to_summary(rec, member_count=count, trading_date=day))
            return tuple(items)

    def get(self, watchlist_id: str) -> WatchlistDetail:
        """
        返回指定股票池的元数据及当前有效成员快照列表。
        """
        now = self._clock.now()
        with self._uow.read() as tx:
            rec = self._require(tx, watchlist_id)
            key, day = _date_scope(rec.lifetime, now)
            members = self._store.list_members(tx, rec.watchlist_id, key)
            return _to_detail(rec, members=members, trading_date=day)

    def read_members(
        self,
        watchlist_id: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Watchlist, tuple[WatchlistMember, ...]]:
        """
        读取指定股票池在当前时刻下生效的摘要和成员快照，供工作流股票池节点消费。
        """
        at = self._clock.now() if now is None else now
        with self._uow.read() as tx:
            rec = self._require(tx, watchlist_id)
            key, day = _date_scope(rec.lifetime, at)
            members = self._store.list_members(tx, rec.watchlist_id, key)
            return _to_summary(rec, member_count=len(members), trading_date=day), members

    def read_scope_snapshot(
        self,
        watchlist_id: str,
        *,
        now: datetime | None = None,
    ) -> tuple[Watchlist, str, tuple[WatchlistMember, ...]]:
        """
        只读读取股票池摘要、作用域键与当前正式成员快照，供试运行初始化临时股票池。
        """
        at = self._clock.now() if now is None else now
        with self._uow.read() as tx:
            rec = self._require(tx, watchlist_id)
            key, day = _date_scope(rec.lifetime, at)
            members = self._store.list_members(tx, rec.watchlist_id, key)
            return _to_summary(rec, member_count=len(members), trading_date=day), key, members

    def preview_write(
        self,
        watchlist_id: str,
        operation: WatchlistWriteOperation,
        entries: Sequence[WatchlistWriteEntry],
        *,
        existing_members: Sequence[WatchlistMember] | None = None,
        update_existing: bool = False,
        skipped: Sequence[WatchlistSkippedMember] = (),
        now: datetime | None = None,
        deadline: datetime | None = None,
    ) -> tuple[WatchlistDiff, str, tuple[WatchlistMember, ...]]:
        """
        按 add/replace/remove 语义计算试运行股票池差异与更新后成员快照，绝不写入正式表也不派发事件。
        """
        at = self._clock.now() if now is None else now
        by_sec: dict[Security, WatchlistWriteEntry] = {}
        for entry in entries:
            sec = _validate_security(entry.security)
            by_sec[sec] = replace(entry, security=sec)
        ordered_entries = tuple(by_sec[sec] for sec in sorted(by_sec, key=lambda s: (s.market, s.code)))

        with self._uow.read() as tx:
            rec = self._require(tx, watchlist_id)
            key, day = _date_scope(rec.lifetime, at)
            base_members = (
                tuple(existing_members)
                if existing_members is not None
                else self._store.list_members(tx, watchlist_id, key)
            )

        current_map = {(m.security.market, m.security.code): m for m in base_members}
        need_quote_entries: tuple[WatchlistWriteEntry, ...] = ()
        if operation == "replace":
            need_quote_entries = ordered_entries
        elif operation == "add":
            need_quote_entries = tuple(
                e for e in ordered_entries if update_existing or (e.security.market, e.security.code) not in current_map
            )

        quotes_by_sec = self._fetch_entry_quotes(
            tuple(e.security for e in need_quote_entries),
            at,
            deadline or (at + timedelta(seconds=10)),
        )

        joined: list[WatchlistMember] = []
        removed: list[WatchlistMember] = []
        updated: list[WatchlistMember] = []
        unchanged: list[WatchlistMember] = []
        next_map = dict(current_map)

        if operation == "add":
            for entry in ordered_entries:
                sec_key = (entry.security.market, entry.security.code)
                prev = current_map.get(sec_key)
                if prev is None:
                    member = self._build_member(entry, quotes_by_sec.get(entry.security), at)
                    next_map[sec_key] = member
                    joined.append(member)
                elif update_existing:
                    member = self._build_member(entry, quotes_by_sec.get(entry.security), at)
                    next_map[sec_key] = member
                    updated.append(member)
                else:
                    unchanged.append(prev)
        elif operation == "remove":
            for entry in ordered_entries:
                sec_key = (entry.security.market, entry.security.code)
                prev = current_map.get(sec_key)
                if prev is not None:
                    next_map.pop(sec_key, None)
                    removed.append(prev)
        else:
            next_map = {}
            for entry in ordered_entries:
                sec_key = (entry.security.market, entry.security.code)
                member = self._build_member(entry, quotes_by_sec.get(entry.security), at)
                next_map[sec_key] = member
                if sec_key in current_map:
                    updated.append(member)
                else:
                    joined.append(member)
            for sec_key, prev in sorted(current_map.items()):
                if sec_key not in next_map:
                    removed.append(prev)

        diff = WatchlistDiff(
            watchlist_id=rec.watchlist_id,
            watchlist_name=rec.name,
            lifetime=rec.lifetime,
            trading_date=day,
            operation=operation,
            occurred_at=at,
            joined=tuple(joined),
            removed=tuple(removed),
            updated=tuple(updated),
            unchanged=tuple(unchanged),
            skipped=tuple(skipped),
        )
        ordered_next = tuple(next_map[k] for k in sorted(next_map))
        return diff, key, ordered_next

    def create(self, name: str, lifetime: WatchlistLifetime) -> Watchlist:
        """
        创建新的具名股票池；名称重复时拒绝。
        """
        cleaned = _clean_name(name)
        now = self._clock.now()
        with self._uow.write() as tx:
            if self._store.get_watchlist_by_name(tx, cleaned) is not None:
                raise Rejected(Problem("blocked", f"股票池名称「{cleaned}」已存在", field="name"))
            record = WatchlistRecord(
                watchlist_id=uuid4().hex,
                name=cleaned,
                lifetime=lifetime,
                created_at=now,
                updated_at=now,
            )
            self._store.insert_watchlist(tx, record)
            _, day = _date_scope(record.lifetime, now)
            return _to_summary(record, member_count=0, trading_date=day)

    def rename(self, watchlist_id: str, name: str) -> Watchlist:
        """
        重命名指定股票池；新名称与其他股票池冲突时拒绝。
        """
        cleaned = _clean_name(name)
        now = self._clock.now()
        with self._uow.write() as tx:
            rec = self._require(tx, watchlist_id)
            conflict = self._store.get_watchlist_by_name(tx, cleaned)
            if conflict is not None and conflict.watchlist_id != watchlist_id:
                raise Rejected(Problem("blocked", f"股票池名称「{cleaned}」已存在", field="name"))
            updated = replace(rec, name=cleaned, updated_at=now)
            self._store.update_watchlist(tx, updated)
            key, day = _date_scope(updated.lifetime, now)
            count = self._store.count_members(tx, updated.watchlist_id, key)
            return _to_summary(updated, member_count=count, trading_date=day)

    def delete(self, watchlist_id: str) -> None:
        """
        删除指定股票池；若仍被未归档工作流当前修订引用则拒绝删除。
        """
        with self._uow.write() as tx:
            self._require(tx, watchlist_id)
            if self._workflow_references is not None:
                refs = self._workflow_references(tx, watchlist_id)
                if refs:
                    raise Rejected(
                        Problem(
                            "reference_conflict",
                            f"股票池仍被活动工作流引用（共 {len(refs)} 个），请先解除引用后再删除",
                            workflow_id=refs[0],
                        )
                    )
            self._store.delete_watchlist(tx, watchlist_id)

    def manual_add(
        self,
        watchlist_id: str,
        securities: Sequence[Security],
        *,
        update_existing: bool = False,
    ) -> WatchlistMutationResult:
        """
        手工向股票池添加普通 A 股成员；行情采集在事务外完成，缺报价成员仍可入池。
        """
        deduped = _dedupe_securities(securities)
        entries = tuple(WatchlistWriteEntry(security=sec) for sec in deduped)
        diff = self.write_from_workflow(
            watchlist_id,
            "add",
            entries,
            update_existing=update_existing,
        )
        detail = self.get(watchlist_id)
        return WatchlistMutationResult(watchlist=detail, diff=diff)

    def manual_remove(
        self,
        watchlist_id: str,
        securities: Sequence[Security],
    ) -> WatchlistMutationResult:
        """
        手工从股票池移除指定证券；仅改变名单，不影响已有持仓。
        """
        deduped = _dedupe_securities(securities)
        entries = tuple(WatchlistWriteEntry(security=sec) for sec in deduped)
        diff = self.write_from_workflow(watchlist_id, "remove", entries)
        detail = self.get(watchlist_id)
        return WatchlistMutationResult(watchlist=detail, diff=diff)

    def write_from_workflow(
        self,
        watchlist_id: str,
        operation: WatchlistWriteOperation,
        entries: Sequence[WatchlistWriteEntry],
        *,
        update_existing: bool = False,
        skipped: Sequence[WatchlistSkippedMember] = (),
        now: datetime | None = None,
        deadline: datetime | None = None,
        origin: WatchlistWriteOrigin | None = None,
    ) -> WatchlistDiff:
        """
        按 add/replace/remove 语义执行股票池写入，返回结构化差异并通知监听者。
        """
        at = self._clock.now() if now is None else now
        by_sec: dict[Security, WatchlistWriteEntry] = {}
        for entry in entries:
            sec = _validate_security(entry.security)
            by_sec[sec] = replace(entry, security=sec)
        ordered_entries = tuple(by_sec[sec] for sec in sorted(by_sec, key=lambda s: (s.market, s.code)))

        with self._uow.read() as tx:
            rec = self._require(tx, watchlist_id)
            key, _ = _date_scope(rec.lifetime, at)
            existing_before = self._store.list_members(tx, watchlist_id, key)

        existing_keys = {(m.security.market, m.security.code) for m in existing_before}
        need_quote_entries: tuple[WatchlistWriteEntry, ...] = ()
        if operation == "replace":
            need_quote_entries = ordered_entries
        elif operation == "add":
            need_quote_entries = tuple(
                e
                for e in ordered_entries
                if update_existing or (e.security.market, e.security.code) not in existing_keys
            )

        quotes_by_sec = self._fetch_entry_quotes(
            tuple(e.security for e in need_quote_entries),
            at,
            deadline or (at + timedelta(seconds=10)),
        )

        with self._uow.write() as tx:
            rec = self._require(tx, watchlist_id)
            key, day = _date_scope(rec.lifetime, at)
            current = self._store.list_members(tx, watchlist_id, key)
            current_map = {(m.security.market, m.security.code): m for m in current}

            joined: list[WatchlistMember] = []
            removed: list[WatchlistMember] = []
            updated: list[WatchlistMember] = []
            unchanged: list[WatchlistMember] = []

            if operation == "add":
                to_write: list[WatchlistMember] = []
                for entry in ordered_entries:
                    sec_key = (entry.security.market, entry.security.code)
                    prev = current_map.get(sec_key)
                    if prev is None:
                        member = self._build_member(entry, quotes_by_sec.get(entry.security), at)
                        to_write.append(member)
                        joined.append(member)
                    elif update_existing:
                        member = self._build_member(entry, quotes_by_sec.get(entry.security), at)
                        to_write.append(member)
                        updated.append(member)
                    else:
                        unchanged.append(prev)
                self._store.upsert_members(tx, watchlist_id, key, to_write)
            elif operation == "remove":
                to_delete: list[Security] = []
                for entry in ordered_entries:
                    sec_key = (entry.security.market, entry.security.code)
                    prev = current_map.get(sec_key)
                    if prev is not None:
                        to_delete.append(prev.security)
                        removed.append(prev)
                self._store.delete_members(tx, watchlist_id, key, to_delete)
            else:
                next_members: list[WatchlistMember] = []
                next_keys: set[tuple[str, str]] = set()
                for entry in ordered_entries:
                    sec_key = (entry.security.market, entry.security.code)
                    next_keys.add(sec_key)
                    member = self._build_member(entry, quotes_by_sec.get(entry.security), at)
                    next_members.append(member)
                    if sec_key in current_map:
                        updated.append(member)
                    else:
                        joined.append(member)
                for sec_key, prev in sorted(current_map.items()):
                    if sec_key not in next_keys:
                        removed.append(prev)
                self._store.replace_members(tx, watchlist_id, key, next_members)

            if joined or removed or updated:
                self._store.update_watchlist(tx, replace(rec, updated_at=at))

            diff = WatchlistDiff(
                watchlist_id=rec.watchlist_id,
                watchlist_name=rec.name,
                lifetime=rec.lifetime,
                trading_date=day,
                operation=operation,
                occurred_at=at,
                joined=tuple(joined),
                removed=tuple(removed),
                updated=tuple(updated),
                unchanged=tuple(unchanged),
                skipped=tuple(skipped),
            )
            for tx_listener in self._tx_diff_listeners:
                tx_listener(tx, diff, origin)

        for listener in self._diff_listeners:
            listener(diff)
        return diff

    def _require(self, tx: ReadTx, watchlist_id: str) -> WatchlistRecord:
        rec = self._store.get_watchlist(tx, watchlist_id)
        if rec is None:
            raise Rejected(Problem("not_found", f"股票池 {watchlist_id} 不存在"))
        return rec

    def _fetch_entry_quotes(
        self,
        securities: tuple[Security, ...],
        at: datetime,
        deadline: datetime,
    ) -> dict[Security, Quote | Problem]:
        if not securities:
            return {}
        try:
            return self._market.quote_many(securities, deadline, fields=("last",))
        except Rejected as exc:
            return {sec: replace(exc.problem, subject=sec) for sec in securities}

    def _build_member(
        self,
        entry: WatchlistWriteEntry,
        quote_result: Quote | Problem | None,
        at: datetime,
    ) -> WatchlistMember:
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

        if not sec.name:
            cached = self._market.cached_name(sec)
            if cached:
                sec = replace(sec, name=cached)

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
