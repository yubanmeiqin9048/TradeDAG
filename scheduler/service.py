"""
每个活动轮次由一个线程推进。入口忙时，新触发不排队。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from threading import Event, RLock, Thread
from time import monotonic_ns
from typing import Literal, cast

from contracts.boundaries import UntrustedBoundary
from contracts.common import BEIJING, Clock, Problem, Rejected, Security, Side, deadline_after
from contracts.data import MarketData, Quote
from contracts.dry_run import DryRunResetResult, DryRunResponse, DryRunSourceKind, EventSamplesResponse
from contracts.execution import (
    Execution,
    OrderFillNotification,
    OrderLifecycleNotification,
    OrderTerminalNotification,
)
from contracts.formulas import Formulas, FormulaSnapshot
from contracts.ledger import (
    TRADING_MODE_STRICTNESS,
    Position,
    Unit,
    UnitRiskChange,
    UnitRiskLedger,
    compute_unit_risk_metrics,
)
from contracts.runtime import ReadTx, UnitOfWork, WriteTx
from contracts.sources import Sources
from contracts.watchlists import WatchlistDiff
from contracts.workflows import (
    Entry,
    EntryEvent,
    EntryEventKind,
    Graph,
    NodeResult,
    OrderEventFacts,
    OrderEventKind,
    OrderEventSchedule,
    OrderEventScope,
    PortResult,
    Run,
    SavedRevision,
    ScheduleSkip,
    UnitRiskEventChangeKind,
    UnitRiskEventFacts,
    UnitRiskEventSchedule,
    WatchlistEventChange,
    WatchlistEventFacts,
    WatchlistEventSchedule,
    Workflow,
    is_event_schedule,
)
from diagnostics import logger
from scheduler.commands import WorkflowCommands, _expected
from scheduler.dry_run import (
    DryRunEventInput,
    DryRunManager,
    execute_dry_run,
)
from scheduler.dry_run import (
    list_event_samples as _list_event_samples,
)
from scheduler.graph import analyze, entry_scopes, uses
from scheduler.runner import PinnedServiceView, Round, pin_providers
from scheduler.schedules import slot_on_day
from scheduler.store import dump, identity
from scheduler.watchlists import WatchlistService, WatchlistWriteOrigin
from storage.workflows import EventEntryRecord, SchedulableEntry, WorkflowStore

_ADMISSION_SAVEPOINT = "entry_admission"
_DEFAULT_MAX_CHAIN_DEPTH = 12
_DEFAULT_HIGH_FREQ_WINDOW_SECONDS = 10
_DEFAULT_HIGH_FREQ_MAX_EVENTS = 20
_CENT = Decimal("0.01")
_ZERO = Decimal(0)
_TRANSIENT_QUOTE_CODES = frozenset({"read_failed", "timeout"})


def _compute_unit_risk_overweight(
    unit: Unit,
    positions: Sequence[Position],
    prices: Mapping[Security, Decimal],
) -> tuple[Decimal | None, Decimal | None, Decimal | None]:
    cap = unit.effective_total_position_pct
    metrics = compute_unit_risk_metrics(unit, positions, prices)
    if metrics.market_value is None or metrics.total_assets is None or metrics.overweight_pct is None:
        return None, None, None
    overweight_amount = max(_ZERO, metrics.market_value - metrics.total_assets * cap).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )
    return metrics.current_position_pct, metrics.overweight_pct, overweight_amount


class WorkflowService(WorkflowCommands):
    """
    工作台单进程运行器。构造不启动调度；由宿主调用 recover、逐秒 tick，退出时 close。
    """

    def __init__(
        self,
        uow: UnitOfWork,
        sources: Sources,
        market: MarketData,
        formulas: Formulas,
        ledger: UnitRiskLedger,
        execution: Execution,
        clock: Clock,
        *,
        store: WorkflowStore | None = None,
        watchlists: WatchlistService | None = None,
        read_setting: Callable[[ReadTx, str], str | None] | None = None,
        write_setting: Callable[[WriteTx, str, str], None] | None = None,
        max_chain_depth: int = _DEFAULT_MAX_CHAIN_DEPTH,
        high_freq_window_seconds: int = _DEFAULT_HIGH_FREQ_WINDOW_SECONDS,
        high_freq_max_events: int = _DEFAULT_HIGH_FREQ_MAX_EVENTS,
    ) -> None:
        super().__init__(
            uow,
            sources,
            market,
            formulas,
            ledger,
            execution,
            clock,
            store=store,
            watchlists=watchlists,
            read_setting=read_setting,
            write_setting=write_setting,
        )
        self._lock = RLock()
        self._workers: dict[str, tuple[Thread, Round]] = {}
        self._closed = False
        self._last_tick: datetime | None = None
        self._max_chain_depth = max_chain_depth
        self._high_freq_window_seconds = high_freq_window_seconds
        self._high_freq_max_events = high_freq_max_events
        self._dry_runs = DryRunManager()
        if watchlists is not None:
            watchlists.add_tx_diff_listener(self.enqueue_watchlist_diff_in_tx)
            watchlists.add_diff_listener(lambda _diff: self.dispatch_queued_events())
        add_order_listener = getattr(execution, "add_order_event_listener", None)
        if callable(add_order_listener):
            add_order_listener(self.enqueue_order_events_in_tx, self.dispatch_queued_events)
        ledger.add_unit_risk_listener(
            self.enqueue_unit_risk_change_in_tx,
            on_committed=lambda _change: self.dispatch_queued_events(),
        )

    def dry_run(
        self,
        workflow_id: str,
        graph: Graph,
        *,
        source_kind: DryRunSourceKind = "draft",
        session_id: str,
        entry_id: str | None = None,
        target_node_id: str | None = None,
        event_sample: DryRunEventInput | None = None,
        event_samples: Mapping[str, DryRunEventInput] | None = None,
    ) -> DryRunResponse:
        """
        在内存试运行会话中预览草稿或正式修订的执行结果，绝不修改任何正式状态。
        """
        return execute_dry_run(
            self,
            self._dry_runs,
            workflow_id,
            graph,
            source_kind=source_kind,
            session_id=session_id,
            entry_id=entry_id,
            target_node_id=target_node_id,
            event_sample=event_sample,
            event_samples=event_samples,
        )

    def reset_dry_run_session(self, workflow_id: str, session_id: str) -> DryRunResetResult:
        """
        丢弃指定试运行调试会话内的临时股票池、临时来源进度与临时条件历史。
        """
        with self.uow.read() as tx:
            self._require_workflow(tx, workflow_id)
        return self._dry_runs.reset(workflow_id, session_id)

    def list_event_samples(
        self,
        workflow_id: str,
        entry_id: str,
        *,
        event_type: EntryEventKind | None = None,
        watchlist_id: str | None = None,
        change: WatchlistEventChange | None = None,
        event_kind: OrderEventKind | None = None,
        scope: OrderEventScope | None = None,
        side: Side | None = None,
        unit_ids: tuple[str, ...] | None = None,
        node_ids: tuple[str, ...] | None = None,
        change_kind: UnitRiskEventChangeKind | None = None,
        only_when_overweight: bool | None = None,
        limit: int = 20,
    ) -> EventSamplesResponse:
        """
        查询指定事件入口近期匹配的真实事件记录，供试运行默认选用或切换样本。
        """
        return _list_event_samples(
            self,
            workflow_id,
            entry_id,
            event_type=event_type,
            watchlist_id=watchlist_id,
            change=change,
            event_kind=event_kind,
            scope=scope,
            side=side,
            unit_ids=unit_ids,
            node_ids=node_ids,
            change_kind=change_kind,
            only_when_overweight=only_when_overweight,
            limit=limit,
        )

    def trigger(self, workflow_id: str, entry_id: str, revision_id: str, trigger_id: str) -> Run:
        """
        原子接纳手动入口轮次。同一触发身份已接纳时返回原轮次；拒绝不记录，重试按当前状态重新判定。
        """
        with self._lock:
            if self._closed:
                raise Rejected(Problem("paused", "调度器已关闭"))
            with self.uow.write() as tx:
                prior = self.store.find_run_by_trigger(tx, workflow_id, entry_id, trigger_id)
                if prior is not None:
                    return prior
                runner = self._admit_manual(
                    tx, self._require_workflow(tx, workflow_id), entry_id, revision_id, trigger_id
                )
            self._start(runner)
            return runner.run

    def _admit_manual(self, tx: WriteTx, w: Workflow, entry_id: str, revision_id: str, trigger_id: str) -> Round:
        workflow_id = w.workflow_id
        _expected(w, revision_id)
        entry = self.store.get_entry(tx, workflow_id, entry_id)
        if entry is None:
            raise Rejected(Problem("not_found", "未找到入口", workflow_id, entry_id=entry_id))
        if is_event_schedule(entry.config.schedule):
            raise Rejected(
                Problem("invalid", "事件入口仅由匹配事件触发，不支持直接手动运行", workflow_id, entry_id=entry_id)
            )
        if w.archived or entry.paused:
            raise Rejected(Problem("paused", "工作流已归档或入口已暂停", workflow_id, entry_id=entry_id))
        active_run_id = self.store.find_active_run_id(tx, workflow_id, entry_id)
        if active_run_id is not None:
            raise Rejected(
                Problem("busy", "入口已有活动轮次", workflow_id, entry_id=entry_id, current_run_id=active_run_id)
            )
        return self._new_round(tx, w, entry_id, trigger_id, entry.live_authorized, entry.simulated_authorized)

    def _start(self, runner: Round) -> None:
        rid = runner.run.run_id
        worker = Thread(target=self._drive, args=(runner,), name=f"workbench-{rid[:8]}", daemon=True)
        self._workers[rid] = (worker, runner)
        try:
            worker.start()
        except BaseException:
            self._workers.pop(rid, None)
            runner.release_pins()
            raise

    def _new_round(
        self,
        tx: WriteTx,
        w: Workflow,
        entry_id: str,
        trigger_id: str,
        live_permitted: bool,
        simulated_permitted: bool,
        *,
        scheduled_at: datetime | None = None,
        accepted_at: datetime | None = None,
        event: EntryEvent | None = None,
    ) -> Round:
        workflow_id, revision_id = w.workflow_id, w.revision_id
        g = self._require_revision(tx, workflow_id, revision_id).graph
        entry, steps = entry_scopes(g, analyze(g))[entry_id]
        now = accepted_at or self.clock.now()
        rid = identity()
        r = Run(
            rid,
            workflow_id,
            revision_id,
            entry_id,
            tuple(s.node.node_id for s in steps),
            entry.run_seconds,
            entry.result_seconds,
            entry.plan_seconds,
            trigger_id,
            now,
            deadline_after(now, entry.run_seconds),
            None,
            "running",
            scheduled_at,
            event_id=event.event_id if event is not None else None,
            event_time=event.event_time if event is not None else None,
            chain_id=event.chain_id if event is not None else f"run:{rid}",
            chain_path=event.chain_path if event is not None else (f"{workflow_id}:{entry_id}",),
        )
        snapshots: dict[str, FormulaSnapshot] = {}
        states: dict[str, NodeResult] = {}
        self.store.insert_run(tx, r, live_permitted=live_permitted, simulated_permitted=simulated_permitted)
        for s in steps:
            keys: list[str] = []
            for u in uses(s.node.config):
                try:
                    self.formulas.validate_use(tx, u, s.context)
                except Rejected as exc:
                    raise Rejected(replace(exc.problem, workflow_id=workflow_id, node_id=s.node.node_id)) from exc
                k = dump(u)
                if k not in snapshots:
                    snapshots[k] = self.formulas.snapshot(tx, rid, u)
                keys.append(snapshots[k].snapshot_id)
            n = s.node.node_id
            result_id = identity()
            ports = tuple(PortResult(result_id, rid, n, ps.port.port_id, "waiting", 0, 0) for ps in s.output_ports)
            state = NodeResult(
                result_id,
                rid,
                n,
                "waiting",
                0,
                r.deadline,
                (),
                tuple(dict.fromkeys(keys)),
                None,
                ports=ports,
                deadline_reason="本轮最长运行期限",
            )
            states[n] = state
            self.store.insert_result(tx, state)
        pinned_sources, pinned_market, release_pins = pin_providers(self.sources, self.market)
        pinned_service = cast(
            WorkflowService,
            PinnedServiceView(self, sources=pinned_sources, market=pinned_market),
        )
        return Round(
            pinned_service,
            r,
            steps,
            snapshots,
            states,
            Event(),
            event=event,
            release_providers=release_pins,
        )

    def _drive(self, runner: Round) -> None:
        run = runner.run
        started = monotonic_ns()
        try:
            with logger.bind(
                workflow_id=run.workflow_id, run_id=run.run_id, revision_id=run.revision_id, entry_id=run.entry_id
            ):
                logger.info("run.started")
                with UntrustedBoundary(
                    on_failure=lambda _: logger.exception(
                        "run.aborted", duration_ms=(monotonic_ns() - started) // 1_000_000
                    ),
                    catch_system_exit=False,
                ) as boundary:
                    runner.drive()
                if boundary.failure is None:
                    logger.info("run.stopped", duration_ms=(monotonic_ns() - started) // 1_000_000)
        finally:
            runner.release_pins()
            with self._lock:
                self._workers.pop(runner.run.run_id, None)
            self.dispatch_queued_events()

    def control(self, wid: str, action: Literal["pause", "resume", "archive", "restore"]) -> Workflow:
        """
        控制事务提交后停止已中断轮次的等待。
        """
        with self._lock:
            w = super().control(wid, action)
            if action in ("pause", "archive"):
                self._wake_interrupted()
            return w

    def _wake_interrupted(self) -> None:
        with self._lock, self.uow.read() as tx:
            for rid, (_, runner) in self._workers.items():
                if self._require_run(tx, rid).status == "interrupted":
                    runner.request_stop()

    def control_entry(self, wid: str, entry_id: str, action: Literal["pause", "resume"]) -> Entry:
        """
        控制事务提交后唤醒已中断的入口轮次。
        """
        result = super().control_entry(wid, entry_id, action)
        if action == "pause":
            self._wake_interrupted()
        return result

    def save(
        self,
        wid: str,
        expected_revision_id: str,
        graph: Graph,
        *,
        draft_version: int | None = None,
    ) -> SavedRevision:
        """
        保存新修订，唤醒因入口删除而中断的等待轮次；仅在保存成功时清理不晚于 `draft_version` 的草稿。
        """
        result = super().save(wid, expected_revision_id, graph, draft_version=draft_version)
        self._wake_interrupted()
        return result

    def _enqueue_matched_event_in_tx(
        self,
        tx: WriteTx,
        target: EventEntryRecord,
        event: EntryEvent,
        *,
        incoming_path: tuple[str, ...],
        now: datetime,
    ) -> None:
        wid, eid = target.workflow.workflow_id, target.entry_id
        existing = self.store.get_entry_event(tx, wid, eid, event.event_id)
        if existing is not None:
            self.store.record_event_dedup(tx, wid, eid, event.event_id, now)
            return
        hop = f"{wid}:{eid}"
        full_path = (*incoming_path, hop)
        if target.paused:
            record = replace(
                event,
                status="expired",
                chain_path=full_path,
                reason="入口已暂停，忽略该事件不补发",
                updated_at=now,
            )
            self.store.insert_entry_event(tx, record)
            return
        if event.expires_at is not None and now >= event.expires_at:
            record = replace(
                event,
                status="expired",
                chain_path=full_path,
                reason="事件到达时已超过有效期，不补发",
                updated_at=now,
            )
            self.store.insert_entry_event(tx, record)
            return
        if hop in incoming_path:
            record = replace(
                event,
                status="loop_blocked",
                chain_path=full_path,
                reason=f"派生链防循环阻断：禁止重复进入入口 {hop}（路径：{' -> '.join(full_path)}）",
                updated_at=now,
            )
            self.store.insert_entry_event(tx, record)
            return
        chain_events = self.store.count_chain_events(tx, event.chain_id)
        if len(full_path) > self._max_chain_depth or chain_events >= self._max_chain_depth:
            record = replace(
                event,
                status="loop_blocked",
                chain_path=full_path,
                reason=f"异常高频联动阻断：派生链长度达到上限（路径：{' -> '.join(full_path)}）",
                updated_at=now,
            )
            self.store.insert_entry_event(tx, record)
            return
        since = now - timedelta(seconds=self._high_freq_window_seconds)
        recent_count = self.store.count_recent_entry_events(tx, wid, eid, since)
        if recent_count >= self._high_freq_max_events:
            record = replace(
                event,
                status="loop_blocked",
                chain_path=full_path,
                reason=(
                    f"异常高频联动阻断：入口 {hop} 在 {self._high_freq_window_seconds} 秒内已触发 "
                    f"{recent_count} 次（路径：{' -> '.join(full_path)}）"
                ),
                updated_at=now,
            )
            self.store.insert_entry_event(tx, record)
            return
        self.store.insert_entry_event(tx, replace(event, status="queued", chain_path=full_path, updated_at=now))

    def enqueue_watchlist_diff_in_tx(
        self, tx: WriteTx, diff: WatchlistDiff, origin: WatchlistWriteOrigin | None = None
    ) -> None:
        """
        在股票池写入同一短事务内按真实加入/移出批次为匹配的事件入口原子入队。
        """
        if not diff.joined and not diff.removed:
            return
        now = self.clock.now()
        op_id = identity()
        chain_id = origin.chain_id if origin is not None and origin.chain_id else f"wl:{op_id}"
        incoming_path = (
            origin.chain_path
            if origin is not None and origin.chain_path
            else (f"manual:watchlist:{diff.watchlist_id}",)
        )
        batches: list[tuple[WatchlistEventChange, tuple]] = []
        if diff.joined:
            batches.append(("joined", diff.joined))
        if diff.removed:
            batches.append(("removed", diff.removed))
        entries = self.store.list_event_entries(tx)
        for target in entries:
            schedule = target.config.schedule
            if not isinstance(schedule, WatchlistEventSchedule):
                continue
            if schedule.watchlist_id != diff.watchlist_id:
                continue
            for change, members in batches:
                if schedule.change != change:
                    continue
                facts = WatchlistEventFacts(
                    watchlist_id=diff.watchlist_id,
                    watchlist_name=diff.watchlist_name,
                    change=change,
                    operation=diff.operation,
                    event_time=diff.occurred_at,
                    members=members,
                    source_workflow_id=origin.workflow_id if origin is not None else None,
                    source_entry_id=origin.entry_id if origin is not None else None,
                    source_node_id=origin.node_id if origin is not None else None,
                    source_run_id=origin.run_id if origin is not None else None,
                )
                evt = EntryEvent(
                    event_id=f"wl:{diff.watchlist_id}:{change}:{op_id}",
                    workflow_id=target.workflow.workflow_id,
                    entry_id=target.entry_id,
                    event_type="watchlist_event",
                    status="queued",
                    chain_id=chain_id,
                    chain_path=incoming_path,
                    event_time=diff.occurred_at,
                    created_at=now,
                    expires_at=diff.occurred_at + timedelta(seconds=target.config.run_seconds),
                    updated_at=now,
                    securities=tuple(m.security for m in members),
                    watchlist_event=facts,
                )
                self._enqueue_matched_event_in_tx(tx, target, evt, incoming_path=incoming_path, now=now)

    def enqueue_order_events_in_tx(self, tx: WriteTx, notifications: tuple[OrderLifecycleNotification, ...]) -> None:
        """
        在原单成交或终结落盘的同一短事务内为匹配的委托事件入口原子入队或去重计数；
        新独立成交开启新的派生链，零成交终结的成交均价保持为空（不可计算）。
        """
        if not notifications:
            return
        now = self.clock.now()
        entries = self.store.list_event_entries(tx)
        order_entries = tuple(e for e in entries if isinstance(e.config.schedule, OrderEventSchedule))
        if not order_entries:
            return

        def _matches_scope(
            target: EventEntryRecord,
            schedule: OrderEventSchedule,
            wf_id: str,
            node_ids: tuple[str, ...],
            unit_id: str,
            side: str,
        ) -> bool:
            if schedule.scope == "current_workflow":
                if wf_id != target.workflow.workflow_id:
                    return False
                if schedule.node_ids and not any(nid in schedule.node_ids for nid in node_ids):
                    return False
                if schedule.unit_ids and unit_id not in schedule.unit_ids:
                    return False
            else:
                if unit_id not in schedule.unit_ids:
                    return False
            return schedule.side is None or side == schedule.side

        for note in notifications:
            plan = note.plan
            unit_id = plan.position.unit_id
            sec = plan.position.security
            side = plan.side
            if isinstance(note, OrderFillNotification):
                fill_price = note.fill.amount / Decimal(note.fill.shares)
                avg_price = (
                    note.cumulative_filled_amount / Decimal(note.cumulative_filled_shares)
                    if note.cumulative_filled_shares > 0
                    else None
                )
                candidates: list[tuple[OrderEventKind, str, str]] = [
                    (
                        "each_fill",
                        f"order:each_fill:{note.order_id}:{note.fill.fill_id}",
                        f"order:{note.order_id}:fill:{note.fill.fill_id}",
                    )
                ]
                if note.is_first_fill or note.duplicate:
                    candidates.append(
                        (
                            "first_fill",
                            f"order:first_fill:{note.order_id}",
                            f"order:{note.order_id}:first_fill",
                        )
                    )
                for target in order_entries:
                    schedule = target.config.schedule
                    assert isinstance(schedule, OrderEventSchedule)
                    if not _matches_scope(target, schedule, note.workflow_id, note.node_ids, unit_id, side):
                        continue
                    for kind, evt_id, chain_id in candidates:
                        if schedule.event_kind != kind:
                            continue
                        if note.duplicate and kind == "first_fill":
                            existing = self.store.get_entry_event(
                                tx, target.workflow.workflow_id, target.entry_id, evt_id
                            )
                            if existing is not None:
                                self.store.record_event_dedup(
                                    tx, target.workflow.workflow_id, target.entry_id, evt_id, now
                                )
                            continue
                        facts = OrderEventFacts(
                            event_kind=kind,
                            order_id=note.order_id,
                            plan_id=plan.plan_id,
                            source_workflow_id=note.workflow_id,
                            source_node_id=plan.main_node_id,
                            source_node_ids=note.node_ids,
                            unit_id=unit_id,
                            environment=plan.environment,
                            side=side,
                            security=sec,
                            event_time=note.event_time,
                            fill_id=note.fill.fill_id,
                            fill_price=fill_price,
                            fill_shares=note.fill.shares,
                            fill_amount=note.fill.amount,
                            cumulative_filled_shares=note.cumulative_filled_shares,
                            cumulative_filled_amount=note.cumulative_filled_amount,
                            average_fill_price=avg_price,
                        )
                        evt = EntryEvent(
                            event_id=evt_id,
                            workflow_id=target.workflow.workflow_id,
                            entry_id=target.entry_id,
                            event_type="order_event",
                            status="queued",
                            chain_id=chain_id,
                            chain_path=(f"order:{note.order_id}",),
                            event_time=note.event_time,
                            created_at=now,
                            expires_at=note.event_time + timedelta(seconds=target.config.run_seconds),
                            updated_at=now,
                            securities=(sec,),
                            order_event=facts,
                        )
                        self._enqueue_matched_event_in_tx(
                            tx, target, evt, incoming_path=(f"order:{note.order_id}",), now=now
                        )
            elif isinstance(note, OrderTerminalNotification):
                order = note.order
                term = order.termination
                if order.reconciliation != "reconciled" or term not in (
                    "filled",
                    "remainder_cancelled",
                    "rejected",
                    "not_sent",
                ):
                    continue
                term_kinds: list[OrderEventKind] = ["any_terminal"]
                if term == "filled":
                    term_kinds.append("all_filled")
                elif term == "remainder_cancelled":
                    term_kinds.append("cancelled_remainder")
                elif term in ("rejected", "not_sent"):
                    term_kinds.append("rejected_or_unsent")
                avg_price = order.filled_amount / Decimal(order.filled_shares) if order.filled_shares > 0 else None
                for target in order_entries:
                    schedule = target.config.schedule
                    assert isinstance(schedule, OrderEventSchedule)
                    if schedule.event_kind not in term_kinds:
                        continue
                    if not _matches_scope(target, schedule, note.workflow_id, note.node_ids, unit_id, side):
                        continue
                    evt_id = f"order:{schedule.event_kind}:{order.order_id}"
                    chain_id = f"order:{order.order_id}:terminal:{schedule.event_kind}"
                    facts = OrderEventFacts(
                        event_kind=schedule.event_kind,
                        order_id=order.order_id,
                        plan_id=plan.plan_id,
                        source_workflow_id=note.workflow_id,
                        source_node_id=plan.main_node_id,
                        source_node_ids=note.node_ids,
                        unit_id=unit_id,
                        environment=plan.environment,
                        side=side,
                        security=sec,
                        event_time=note.event_time,
                        termination=term,
                        cumulative_filled_shares=order.filled_shares,
                        cumulative_filled_amount=order.filled_amount,
                        average_fill_price=avg_price,
                    )
                    evt = EntryEvent(
                        event_id=evt_id,
                        workflow_id=target.workflow.workflow_id,
                        entry_id=target.entry_id,
                        event_type="order_event",
                        status="queued",
                        chain_id=chain_id,
                        chain_path=(f"order:{order.order_id}",),
                        event_time=note.event_time,
                        created_at=now,
                        expires_at=note.event_time + timedelta(seconds=target.config.run_seconds),
                        updated_at=now,
                        securities=(sec,),
                        order_event=facts,
                    )
                    self._enqueue_matched_event_in_tx(
                        tx, target, evt, incoming_path=(f"order:{order.order_id}",), now=now
                    )

    def enqueue_unit_risk_change_in_tx(self, tx: WriteTx, change: UnitRiskChange) -> None:
        """
        在交易单元最终生效风控状态变更的同一短事务内，筛选收紧事件并原子入队；
        绝不在写事务内发起外部行情读取，超仓指标在派发阶段按最新报价补齐并核验。
        """
        mode_tightened = TRADING_MODE_STRICTNESS[change.new_mode] > TRADING_MODE_STRICTNESS[change.previous_mode]
        cap_lowered = change.new_cap < change.previous_cap
        if not (mode_tightened or cap_lowered):
            return
        entries = self.store.list_event_entries(tx)
        risk_entries = tuple(
            e
            for e in entries
            if isinstance(e.config.schedule, UnitRiskEventSchedule) and change.unit_id in e.config.schedule.unit_ids
        )
        if not risk_entries:
            return
        actual_kind: UnitRiskEventChangeKind = (
            "any_tightening"
            if (mode_tightened and cap_lowered)
            else ("mode_tightened" if mode_tightened else "cap_lowered")
        )
        now = self.clock.now()
        op_id = identity()
        source_run = self.store.get_run(tx, change.run_id) if change.run_id else None
        if source_run is not None:
            chain_id = source_run.chain_id or f"run:{source_run.run_id}"
            incoming_path = source_run.chain_path or (f"{source_run.workflow_id}:{source_run.entry_id}",)
        elif change.workflow_id and change.entry_id:
            chain_id = f"risk:{op_id}"
            incoming_path = (f"{change.workflow_id}:{change.entry_id}",)
        else:
            chain_id = f"risk:{op_id}"
            incoming_path = (f"manual:unit_risk:{change.unit_id}",)

        evt_id = (
            f"unit_risk:{change.unit_id}:{change.run_id}:{change.previous_mode}:{change.new_mode}:{change.previous_cap}:{change.new_cap}"
            if change.run_id
            else f"unit_risk:{change.unit_id}:{op_id}"
        )
        positions = self.ledger.positions(tx, (change.unit_id,))
        held_secs = tuple(dict.fromkeys(p.position.security for p in positions if p.shares > 0))
        facts = UnitRiskEventFacts(
            unit_id=change.unit_id,
            change_kind=actual_kind,
            previous_trading_mode=change.previous_mode,
            new_trading_mode=change.new_mode,
            previous_total_position_pct=change.previous_cap,
            new_total_position_pct=change.new_cap,
            event_time=now,
            source_workflow_id=change.workflow_id,
            source_entry_id=change.entry_id,
            source_run_id=change.run_id,
        )
        for target in risk_entries:
            schedule = target.config.schedule
            assert isinstance(schedule, UnitRiskEventSchedule)
            matched = (
                schedule.change_kind == "any_tightening"
                or (schedule.change_kind == "mode_tightened" and mode_tightened)
                or (schedule.change_kind == "cap_lowered" and cap_lowered)
            )
            if not matched:
                continue
            evt = EntryEvent(
                event_id=evt_id,
                workflow_id=target.workflow.workflow_id,
                entry_id=target.entry_id,
                event_type="unit_risk_event",
                status="queued",
                chain_id=chain_id,
                chain_path=incoming_path,
                event_time=now,
                created_at=now,
                expires_at=now + timedelta(seconds=target.config.run_seconds),
                updated_at=now,
                securities=held_secs,
                unit_risk_event=facts,
            )
            self._enqueue_matched_event_in_tx(tx, target, evt, incoming_path=incoming_path, now=now)

    def _fetch_unit_risk_event_valuations(
        self, current: datetime
    ) -> tuple[dict[Security, Decimal], set[Security], set[Security]]:
        with self.uow.read() as tx:
            queued = self.store.list_queued_events(tx)
            risk_unit_ids = tuple(
                dict.fromkeys(
                    evt.unit_risk_event.unit_id
                    for evt in queued
                    if evt.event_type == "unit_risk_event" and evt.unit_risk_event is not None
                )
            )
            if not risk_unit_ids:
                return {}, set(), set()
            positions = self.ledger.positions(tx, risk_unit_ids)
            secs = tuple(dict.fromkeys(p.position.security for p in positions if p.shares > 0))
        if not secs:
            return {}, set(), set()
        attempted = set(secs)
        try:
            collected = self.market.quote_many(secs, deadline_after(current, 10), fields=("last",))
        except Rejected as exc:
            transient = attempted if exc.problem.code in _TRANSIENT_QUOTE_CODES else set()
            return {}, attempted, transient
        prices: dict[Security, Decimal] = {}
        transient_failed: set[Security] = set()
        for sec, item in collected.items():
            if isinstance(item, Quote) and item.last is not None and item.last.is_finite() and item.last > _ZERO:
                prices[sec] = item.last
            elif isinstance(item, Problem) and item.code in _TRANSIENT_QUOTE_CODES:
                transient_failed.add(sec)
        return prices, attempted, transient_failed

    def dispatch_queued_events(self, now: datetime | None = None) -> None:
        """
        清理过期排队事件，并为当前空闲的未暂停事件入口按先入先出顺序派发下一条事件轮次。
        """
        with self._lock:
            if self._closed:
                return
            current = self.clock.now() if now is None else now
        risk_prices, attempted_secs, transient_failed_secs = self._fetch_unit_risk_event_valuations(current)
        pending: list[Round] = []
        with self._lock:
            if self._closed:
                return
            with self.uow.write() as tx:
                current = max(current, self.clock.now())
                self.ledger.rollover_unit_risk_in_tx(tx, current.astimezone(BEIJING).date())
                self.store.expire_queued_events(
                    tx,
                    now=current,
                    reason="事件等待超过有效期，已过期不补发",
                    only_overdue=True,
                )
                queued = self.store.list_queued_events(tx)
                blocked_entries: set[tuple[str, str]] = set()
                for evt in queued:
                    key = (evt.workflow_id, evt.entry_id)
                    if key in blocked_entries:
                        continue
                    wf = self.store.get_workflow(tx, evt.workflow_id)
                    entry = self.store.get_entry(tx, evt.workflow_id, evt.entry_id) if wf is not None else None
                    if (
                        wf is None
                        or wf.archived
                        or entry is None
                        or entry.paused
                        or not is_event_schedule(entry.config.schedule)
                    ):
                        self.store.update_entry_event(
                            tx,
                            replace(
                                evt,
                                status="expired",
                                reason="入口已暂停、删除或工作流已归档，排队事件已失效不补发",
                                updated_at=current,
                            ),
                        )
                        continue
                    if self.store.find_active_run_id(tx, evt.workflow_id, evt.entry_id) is not None:
                        blocked_entries.add(key)
                        continue
                    if isinstance(entry.config.schedule, UnitRiskEventSchedule) and evt.unit_risk_event is not None:
                        ur = evt.unit_risk_event
                        found_units = self.ledger.units(tx, (ur.unit_id,))
                        if not found_units:
                            self.store.update_entry_event(
                                tx,
                                replace(
                                    evt,
                                    status="expired",
                                    reason=f"目标交易单元 {ur.unit_id} 不存在，跳过触发",
                                    updated_at=current,
                                ),
                            )
                            continue
                        unit_obj = found_units[0]
                        positions = self.ledger.positions(tx, (ur.unit_id,))
                        held_secs = tuple(dict.fromkeys(p.position.security for p in positions if p.shares > 0))
                        if any(sec not in attempted_secs for sec in held_secs):
                            blocked_entries.add(key)
                            continue
                        current_pct, overweight_pct, overweight_amount = _compute_unit_risk_overweight(
                            unit_obj, positions, risk_prices
                        )
                        enriched_ur = replace(
                            ur,
                            current_total_position_pct=current_pct,
                            overweight_pct=overweight_pct,
                            overweight_amount=overweight_amount,
                        )
                        evt = replace(evt, unit_risk_event=enriched_ur, securities=held_secs)
                        if entry.config.schedule.only_when_overweight:
                            if overweight_pct is None:
                                if any(sec in transient_failed_secs for sec in held_secs):
                                    blocked_entries.add(key)
                                    continue
                                self.store.update_entry_event(
                                    tx,
                                    replace(
                                        evt,
                                        status="expired",
                                        reason="持仓缺少有效估值，无法确认是否超仓，跳过触发",
                                        updated_at=current,
                                    ),
                                )
                                continue
                            if overweight_pct <= _ZERO:
                                self.store.update_entry_event(
                                    tx,
                                    replace(
                                        evt,
                                        status="expired",
                                        reason=(
                                            f"当前未超仓（当前总仓位 {current_pct} ≤ 生效上限 "
                                            f"{unit_obj.effective_total_position_pct}），跳过触发"
                                        ),
                                        updated_at=current,
                                    ),
                                )
                                continue
                    runner: Round | None = None
                    try:
                        with tx.savepoint(_ADMISSION_SAVEPOINT):
                            runner = self._new_round(
                                tx,
                                wf,
                                evt.entry_id,
                                f"event:{evt.event_id}",
                                entry.live_authorized,
                                entry.simulated_authorized,
                                accepted_at=current,
                                event=evt,
                            )
                            self.store.update_entry_event(
                                tx,
                                replace(
                                    evt,
                                    status="dispatched",
                                    run_id=runner.run.run_id,
                                    updated_at=current,
                                ),
                            )
                    except Rejected as exc:
                        if runner is not None:
                            runner.release_pins()
                        self.store.update_entry_event(
                            tx,
                            replace(
                                evt,
                                status="expired",
                                reason=f"派发事件轮次失败：{exc.problem.message}",
                                updated_at=current,
                            ),
                        )
                        continue
                    except BaseException:
                        if runner is not None:
                            runner.release_pins()
                        raise
                    blocked_entries.add(key)
                    pending.append(runner)
            for runner in pending:
                self._start(runner)

    def tick(self, now: datetime) -> None:
        """
        结束已到期轮次，过期超时排队事件，接纳当前北京时间整秒命中的定时入口并派发空闲事件入口队列。
        """
        at = now.astimezone(BEIJING).replace(microsecond=0)
        with self._lock:
            if self._closed:
                return
            for _, runner in self._workers.values():
                runner.wake.set()
            if self._last_tick is None or at > self._last_tick:
                pending: list[Round] = []
                with self.uow.write() as tx:
                    if self._last_tick is None or at.date() != self._last_tick.date():
                        self.ledger.rollover_unit_risk_in_tx(tx, at.date())
                    for run in self.store.list_active_runs(tx):
                        if now >= run.deadline:
                            self._end(tx, run, "timed_out")
                            if run.run_id in self._workers:
                                self._workers[run.run_id][1].request_stop()

                    for entry in self.store.list_schedulable_entries(tx):
                        runner = self._scheduled_round(tx, entry, at)
                        if runner is not None:
                            pending.append(runner)
                self._last_tick = at
                for runner in pending:
                    self._start(runner)
        self.dispatch_queued_events(now)

    def _try_admit_scheduled_round(
        self, tx: WriteTx, w: Workflow, entry: SchedulableEntry, scheduled_iso: str, at: datetime, actual: datetime
    ) -> Round | None:
        wid, eid = w.workflow_id, entry.entry_id
        runner: Round | None = None
        try:
            with tx.savepoint(_ADMISSION_SAVEPOINT):
                runner = self._new_round(
                    tx,
                    w,
                    eid,
                    identity(),
                    entry.live_authorized,
                    entry.simulated_authorized,
                    scheduled_at=at,
                    accepted_at=actual,
                )
                self.store.record_schedule_admission(tx, wid, eid, scheduled_iso, runner.run.run_id)
        except Rejected as exc:
            if runner is not None:
                runner.release_pins()
            logger.warning("run.rejected", workflow_id=wid, entry_id=eid, error_code=exc.problem.code)
            return None
        except BaseException:
            if runner is not None:
                runner.release_pins()
            raise
        return runner

    def _scheduled_round(self, tx: WriteTx, entry: SchedulableEntry, at: datetime) -> Round | None:
        w = entry.workflow
        wid, eid = w.workflow_id, entry.entry_id
        if slot_on_day(entry.config.schedule, at) != at:
            return None
        day = self.market.trading_day(at.date())
        actual = self.clock.now()
        if day == "closed":
            return None
        scheduled_iso = at.isoformat()
        if self.store.has_schedule_check(tx, wid, eid, scheduled_iso):
            return None
        active_run_id = self.store.find_active_run_id(tx, wid, eid)
        if actual.astimezone(BEIJING).replace(microsecond=0) != at:
            skip = ScheduleSkip(w.revision_id, at, actual, "check_elapsed", None)
        elif day == "unknown":
            skip = ScheduleSkip(w.revision_id, at, actual, "calendar_unknown", None)
        elif active_run_id is not None:
            skip = ScheduleSkip(w.revision_id, at, actual, "busy", active_run_id)
        else:
            return self._try_admit_scheduled_round(tx, w, entry, scheduled_iso, at, actual)
        self.store.record_schedule_skip(tx, wid, eid, scheduled_iso, skip)
        logger.info(
            "run.skipped",
            workflow_id=wid,
            entry_id=eid,
            revision_id=w.revision_id,
            run_id=skip.current_run_id,
            error_code=skip.reason,
        )
        return None

    def recover(self) -> None:
        """
        重启保留入口暂停状态及实盘/模拟持久许可，中断活动轮次并失效未发送计划；重启所在整秒不补查，已发原单另由执行方核对。
        """
        with self._lock, self.uow.write() as tx:
            for w in self.store.list_all_workflows(tx):
                self._interrupt(tx, w.workflow_id)
                self.execution.invalidate_unsent(tx, w.workflow_id, "重启")
            self.store.clear_all_runs_permitted(tx)
            self.store.interrupt_condition_streaks(tx)
            now = self.clock.now()
            self.store.expire_queued_events(
                tx,
                now=now,
                reason="工作台重启，排队事件已失效不补发",
            )
            self._last_tick = now.astimezone(BEIJING).replace(microsecond=0)
            self.ledger.rollover_unit_risk_in_tx(tx, self._last_tick.date())

    def close(self) -> None:
        """
        停止接纳和当前推进，等待已发出的有限期限外部读取实际退出。
        """
        with self._lock:
            self._closed = True
            workers = list(self._workers.values())
            for _, runner in workers:
                runner.request_stop()
        for thread, _ in workers:
            thread.join()
