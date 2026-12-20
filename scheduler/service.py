"""
每个活动轮次由一个线程推进。入口忙时，新触发不排队。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from threading import Event, RLock, Thread
from time import monotonic_ns
from typing import Literal

from contracts.boundaries import UntrustedBoundary
from contracts.common import BEIJING, Clock, Problem, Rejected, deadline_after
from contracts.data import MarketData
from contracts.execution import Execution
from contracts.formulas import Formulas, FormulaSnapshot
from contracts.ledger import Ledger
from contracts.runtime import UnitOfWork, WriteTx
from contracts.sources import Sources
from contracts.workflows import (
    Entry,
    Graph,
    NodeResult,
    PortResult,
    Run,
    SavedRevision,
    ScheduleSkip,
    Workflow,
)
from diagnostics import logger
from scheduler.commands import WorkflowCommands, _expected
from scheduler.graph import analyze, entry_scopes, uses
from scheduler.runner import Round
from scheduler.schedules import slot_on_day
from scheduler.store import dump, identity
from scheduler.watchlists import WatchlistService
from storage.workflows import SchedulableEntry, WorkflowStore

_ADMISSION_SAVEPOINT = "entry_admission"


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
        ledger: Ledger,
        execution: Execution,
        clock: Clock,
        *,
        store: WorkflowStore | None = None,
        watchlists: WatchlistService | None = None,
    ) -> None:
        super().__init__(uow, sources, market, formulas, ledger, execution, clock, store=store, watchlists=watchlists)
        self._lock = RLock()
        self._workers: dict[str, tuple[Thread, Round]] = {}
        self._closed = False
        self._last_tick: datetime | None = None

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
        worker.start()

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
        return Round(self, r, steps, snapshots, states, Event())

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
            with self._lock:
                self._workers.pop(runner.run.run_id, None)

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

    def tick(self, now: datetime) -> None:
        """
        结束已到期轮次，然后仅接纳当前北京时间整秒命中的入口。
        """
        at = now.astimezone(BEIJING).replace(microsecond=0)
        with self._lock:
            if self._closed:
                return
            for _, runner in self._workers.values():
                runner.wake.set()
            if self._last_tick is not None and at <= self._last_tick:
                return
            pending: list[Round] = []
            with self.uow.write() as tx:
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

    def _try_admit_scheduled_round(
        self, tx: WriteTx, w: Workflow, entry: SchedulableEntry, scheduled_iso: str, at: datetime, actual: datetime
    ) -> Round | None:
        wid, eid = w.workflow_id, entry.entry_id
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
            logger.warning("run.rejected", workflow_id=wid, entry_id=eid, error_code=exc.problem.code)
            return None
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
            self._last_tick = self.clock.now().astimezone(BEIJING).replace(microsecond=0)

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
