from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from uuid import uuid4

from tradedag_sdk.data import Quote
from tradedag_sdk.types import Clock, Problem, Rejected, Security

from tradedag.kernel.tx import ReadTx, UnitOfWork
from tradedag.market.models import MarketData

from ._sql import WatchlistRecord, WatchlistStore
from .models import (
    Watchlist,
    WatchlistDetail,
    WatchlistDiff,
    WatchlistDiffListener,
    WatchlistLifetime,
    WatchlistMember,
    WatchlistMutationResult,
    WatchlistSkippedMember,
    WatchlistTxDiffListener,
    WatchlistWriteEntry,
    WatchlistWriteOperation,
    WatchlistWriteOrigin,
)
from .state import (
    apply_watchlist_write,
    date_scope,
    dedupe_watchlist_securities,
    entries_needing_quotes,
    normalize_write_entries,
)


def _clean_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise Rejected(Problem("invalid", "股票池名称不能为空", field="name"))
    return cleaned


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
    管理具名股票池的创建、重命名、删除、快照读取与手工/工作流写入；内部封装持久化与纯内存差异计算。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        clock: Clock,
        market: MarketData,
        *,
        workflow_references: Callable[[ReadTx, str], tuple[str, ...]] | None = None,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._market = market
        self._store = WatchlistStore()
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
                key, day = date_scope(rec.lifetime, now)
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
            key, day = date_scope(rec.lifetime, now)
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
            key, day = date_scope(rec.lifetime, at)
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
            key, day = date_scope(rec.lifetime, at)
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
        ordered_entries = normalize_write_entries(entries)

        with self._uow.read() as tx:
            rec = self._require(tx, watchlist_id)
            key, _ = date_scope(rec.lifetime, at)
            base_members = (
                tuple(existing_members)
                if existing_members is not None
                else self._store.list_members(tx, watchlist_id, key)
            )

        need_quote_entries = entries_needing_quotes(
            base_members,
            operation,
            ordered_entries,
            update_existing=update_existing,
        )
        quotes_by_sec = self._fetch_entry_quotes(
            tuple(e.security for e in need_quote_entries),
            deadline or (at + timedelta(seconds=10)),
        )
        plan = apply_watchlist_write(
            rec.watchlist_id,
            rec.name,
            rec.lifetime,
            base_members,
            operation,
            ordered_entries,
            quotes=quotes_by_sec,
            at=at,
            update_existing=update_existing,
            skipped=skipped,
            name_resolver=self._market.cached_name,
        )
        return plan.diff, plan.scope_key, plan.next_members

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
            _, day = date_scope(record.lifetime, now)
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
            key, day = date_scope(updated.lifetime, now)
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
        手工向股票池添加普通 A 股或场内 ETF 成员；行情采集在事务外完成，缺报价成员仍可入池。
        """
        deduped = dedupe_watchlist_securities(securities)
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
        deduped = dedupe_watchlist_securities(securities)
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
        ordered_entries = normalize_write_entries(entries)

        with self._uow.read() as tx:
            rec = self._require(tx, watchlist_id)
            key, _ = date_scope(rec.lifetime, at)
            existing_before = self._store.list_members(tx, watchlist_id, key)

        need_quote_entries = entries_needing_quotes(
            existing_before,
            operation,
            ordered_entries,
            update_existing=update_existing,
        )
        quotes_by_sec = self._fetch_entry_quotes(
            tuple(e.security for e in need_quote_entries),
            deadline or (at + timedelta(seconds=10)),
        )

        with self._uow.write() as tx:
            rec = self._require(tx, watchlist_id)
            key, _ = date_scope(rec.lifetime, at)
            current = self._store.list_members(tx, watchlist_id, key)
            plan = apply_watchlist_write(
                rec.watchlist_id,
                rec.name,
                rec.lifetime,
                current,
                operation,
                ordered_entries,
                quotes=quotes_by_sec,
                at=at,
                update_existing=update_existing,
                skipped=skipped,
                name_resolver=self._market.cached_name,
            )
            if operation == "add":
                self._store.upsert_members(tx, watchlist_id, plan.scope_key, plan.to_upsert)
            elif operation == "remove":
                self._store.delete_members(tx, watchlist_id, plan.scope_key, plan.to_delete)
            else:
                self._store.replace_members(tx, watchlist_id, plan.scope_key, plan.next_members)

            if plan.diff.joined or plan.diff.removed or plan.diff.updated:
                self._store.update_watchlist(tx, replace(rec, updated_at=at))

            diff = plan.diff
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
        deadline: datetime,
    ) -> dict[Security, Quote | Problem]:
        if not securities:
            return {}
        try:
            return self._market.quote_many(securities, deadline, fields=("last",))
        except Rejected as exc:
            return {sec: replace(exc.problem, subject=sec) for sec in securities}
