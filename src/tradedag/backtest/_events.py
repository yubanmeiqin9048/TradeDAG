from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal

from tradedag.trading.models import OrderFillNotification, OrderLifecycleNotification, OrderTerminalNotification
from tradedag.watchlist.models import WatchlistDiff, WatchlistWriteOrigin
from tradedag.workflow.models import (
    EntryEvent,
    Graph,
    OrderEventSchedule,
    TriggerNode,
    WatchlistEventFacts,
    WatchlistEventSchedule,
)
from tradedag.workflow.nodes import identity
from tradedag.workflow.order_events import order_entry_event
from tradedag.workflow.schedules import in_schedule_windows

type EntryKey = tuple[str, str]


@dataclass(frozen=True)
class _OrderNotice:
    note: OrderLifecycleNotification
    fill_price: Decimal | None
    incoming_path: tuple[str, ...]


class BacktestEvents:
    """
    回测日内事件。连续竞价分笔在步末按事实时刻统一派发，显式撤单即时确认；同一入口忙时按到达次序等待。
    """

    def __init__(self, graphs: Iterable[tuple[str, Graph]], max_depth: int) -> None:
        self._max_depth = max_depth
        self._order_targets: dict[EntryKey, TriggerNode] = {}
        self._watchlist_targets: dict[EntryKey, TriggerNode] = {}
        for workflow_id, graph in graphs:
            for node in sorted(graph.nodes, key=lambda item: item.node_id):
                if not node.enabled or not isinstance(node.config, TriggerNode):
                    continue
                key = workflow_id, node.node_id
                if isinstance(node.config.schedule, OrderEventSchedule):
                    self._order_targets[key] = node.config
                elif isinstance(node.config.schedule, WatchlistEventSchedule):
                    self._watchlist_targets[key] = node.config
        self._matching: list[_OrderNotice] = []
        self._ready: deque[_OrderNotice] = deque()
        self._diffs: deque[tuple[WatchlistDiff, WatchlistWriteOrigin]] = deque()
        self._seen: set[tuple[str, str, str]] = set()
        self._waiting: dict[EntryKey, deque[EntryEvent]] = {}
        self.loop_blocked: list[EntryEvent] = []

    @property
    def has_pending_orders(self) -> bool:
        return bool(self._matching)

    def record_order(self, note: OrderLifecycleNotification, *, price: Decimal | None = None) -> None:
        if self._order_targets:
            self._matching.append(_OrderNotice(note, price, ()))

    def finish_matching_step(self) -> None:
        self._ready.extend(sorted(self._matching, key=lambda item: item.note.event_time))
        self._matching.clear()

    def record_cancel(self, note: OrderTerminalNotification, path: tuple[str, ...]) -> None:
        if not self._order_targets:
            return
        pending = []
        for item in self._matching:
            if isinstance(item.note, OrderFillNotification) and item.note.order_id == note.order.order_id:
                self._ready.append(item)
            else:
                pending.append(item)
        self._matching = pending
        self._ready.append(_OrderNotice(note, None, path))

    def record_watchlist(self, diff: WatchlistDiff, origin: WatchlistWriteOrigin) -> None:
        if self._watchlist_targets and (diff.joined or diff.removed):
            self._diffs.append((diff, origin))

    def orders(self, now: datetime) -> Iterator[EntryEvent]:
        while self._ready:
            item = self._ready.popleft()
            for (workflow_id, entry_id), trigger in self._order_targets.items():
                event = order_entry_event(
                    item.note,
                    workflow_id=workflow_id,
                    entry_id=entry_id,
                    trigger=trigger,
                    received_at=now,
                    fill_price=item.fill_price,
                )
                if event is not None:
                    yield replace(
                        event,
                        chain_path=item.incoming_path or event.chain_path,
                        expires_at=now + timedelta(seconds=trigger.run_seconds),
                    )

    def watchlists(self, now: datetime) -> Iterator[EntryEvent]:
        while self._diffs:
            diff, origin = self._diffs.popleft()
            operation_id = identity()
            for (workflow_id, entry_id), trigger in self._watchlist_targets.items():
                schedule = trigger.schedule
                assert isinstance(schedule, WatchlistEventSchedule)
                if schedule.watchlist_id != diff.watchlist_id:
                    continue
                members = diff.joined if schedule.change == "joined" else diff.removed
                if not members:
                    continue
                facts = WatchlistEventFacts(
                    watchlist_id=diff.watchlist_id,
                    watchlist_name=diff.watchlist_name,
                    change=schedule.change,
                    operation=diff.operation,
                    event_time=diff.occurred_at,
                    members=members,
                    source_workflow_id=origin.workflow_id,
                    source_entry_id=origin.entry_id,
                    source_node_id=origin.node_id,
                    source_run_id=origin.run_id,
                )
                yield EntryEvent(
                    event_id=f"wl:{diff.watchlist_id}:{schedule.change}:{operation_id}",
                    workflow_id=workflow_id,
                    entry_id=entry_id,
                    event_type="watchlist_event",
                    status="queued",
                    chain_id=origin.chain_id or f"wl:{operation_id}",
                    chain_path=origin.chain_path or (f"watchlist:{diff.watchlist_id}",),
                    event_time=diff.occurred_at,
                    created_at=now,
                    expires_at=now + timedelta(seconds=trigger.run_seconds),
                    securities=tuple(member.security for member in members),
                    watchlist_event=facts,
                )

    def _eligible(self, event: EntryEvent, now: datetime) -> bool:
        targets = self._order_targets if event.event_type == "order_event" else self._watchlist_targets
        schedule = targets[event.workflow_id, event.entry_id].schedule
        assert isinstance(schedule, OrderEventSchedule | WatchlistEventSchedule)
        return (event.expires_at is None or now < event.expires_at) and in_schedule_windows(schedule.windows, now)

    def enqueue(self, event: EntryEvent) -> None:
        key = event.workflow_id, event.entry_id
        identity_key = (*key, event.event_id)
        if identity_key in self._seen:
            return
        self._seen.add(identity_key)
        if not self._eligible(event, event.created_at):
            return
        hop = f"{event.workflow_id}:{event.entry_id}"
        path = (*event.chain_path, hop)
        if hop in event.chain_path or len(path) > self._max_depth:
            reason = (
                f"派生链防循环阻断：禁止重复进入入口 {hop}"
                if hop in event.chain_path
                else f"派生链深度达到上限 {self._max_depth}"
            )
            self.loop_blocked.append(
                replace(
                    event,
                    status="loop_blocked",
                    chain_path=path,
                    updated_at=event.created_at,
                    reason=f"{reason}（路径：{' -> '.join(path)}）",
                )
            )
            return
        self._waiting.setdefault(key, deque()).append(replace(event, chain_path=path))

    def pop(self, key: EntryKey, now: datetime) -> EntryEvent | None:
        queue = self._waiting.get(key)
        while queue:
            event = queue.popleft()
            if not queue:
                del self._waiting[key]
            if self._eligible(event, now):
                return event
        return None

    def finish_day(self) -> None:
        self._matching.clear()
        self._ready.clear()
        self._diffs.clear()
        self._seen.clear()
        self._waiting.clear()
