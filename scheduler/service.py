"""
入口触发与生命周期。每活动轮只有一个推进线程，新触发绝不排队。
"""

import logging
from dataclasses import replace
from datetime import datetime
from threading import Event, RLock, Thread
from typing import Literal

from contracts.common import Clock, Problem, Rejected, deadline_after
from contracts.data import MarketData, Sources
from contracts.execution import Execution
from contracts.formulas import Formulas, FormulaSnapshot
from contracts.ledger import Ledger
from contracts.runtime import UnitOfWork, WriteTx
from contracts.workflows import (
    Entry,
    Graph,
    NodeResult,
    Run,
    SavedRevision,
    ScheduleSkip,
    TriggerNode,
    Workflow,
)
from scheduler.commands import WorkflowCommands, _expected
from scheduler.graph import analyze, entry_scopes, uses
from scheduler.runner import Round
from scheduler.schedules import BEIJING, slot_on_day
from scheduler.store import dump, identity, load, revision, run_by_id, workflow
from storage._legacy_bridge import legacy_write_conn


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
    ) -> None:
        super().__init__(uow, sources, market, formulas, ledger, execution, clock)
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
                prior = (
                    legacy_write_conn(tx)
                    .execute(
                        "SELECT data FROM wf_runs WHERE workflow=? AND entry=? AND trigger=?",
                        (workflow_id, entry_id, trigger_id),
                    )
                    .fetchone()
                )
                if prior:
                    return load(Run, prior[0])
                runner = self._admit_manual(tx, workflow(tx, workflow_id), entry_id, revision_id, trigger_id)
            self._start(runner)
            return runner.run

    def _admit_manual(self, tx: WriteTx, w: Workflow, entry_id: str, revision_id: str, trigger_id: str) -> Round:
        conn = legacy_write_conn(tx)
        workflow_id = w.workflow_id
        _expected(w, revision_id)
        entry = conn.execute(
            "SELECT paused, authorized FROM wf_entries WHERE workflow=? AND entry=?", (workflow_id, entry_id)
        ).fetchone()
        if entry is None:
            raise Rejected(Problem("not_found", "未找到入口", workflow_id, entry_id=entry_id))
        if w.archived or w.paused or entry[0]:
            raise Rejected(Problem("paused", "工作流或入口已暂停或归档", workflow_id, entry_id=entry_id))
        active = conn.execute(
            "SELECT id FROM wf_runs WHERE workflow=? AND entry=? AND active=1", (workflow_id, entry_id)
        ).fetchone()
        if active:
            raise Rejected(
                Problem("busy", "入口已有活动轮次", workflow_id, entry_id=entry_id, current_run_id=active[0])
            )
        return self._new_round(tx, w, entry_id, trigger_id, bool(entry[1]))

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
        permitted: bool,
        *,
        scheduled_at: datetime | None = None,
        accepted_at: datetime | None = None,
    ) -> Round:
        conn = legacy_write_conn(tx)
        workflow_id, revision_id = w.workflow_id, w.revision_id
        g = revision(tx, workflow_id, revision_id).graph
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
        conn.execute(
            "INSERT INTO wf_runs VALUES (?,?,?,?,?,?,?,?)",
            (
                rid,
                workflow_id,
                revision_id,
                entry_id,
                trigger_id,
                1,
                int(permitted),
                dump(r),
            ),
        )
        for s in steps:
            keys = []
            for u in uses(s.node.config):
                k = dump(u)
                if k not in snapshots:
                    snapshots[k] = self.formulas.snapshot(tx, rid, u)
                keys.append(snapshots[k].snapshot_id)
            n = s.node.node_id
            state = NodeResult(identity(), rid, n, "waiting", 0, r.deadline, (), tuple(dict.fromkeys(keys)), None)
            states[n] = state
            conn.execute("INSERT INTO wf_results VALUES (?,?,?,?)", (state.result_id, rid, n, dump(state)))
        return Round(self, r, steps, snapshots, states, Event())

    def _drive(self, runner: Round) -> None:
        try:
            runner.drive()
        # 线程边界不回显外部异常文本；轮次已由推进器落盘。
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).error("工作流轮次异常终止：%s", runner.run.run_id)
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
                if run_by_id(tx, rid).status == "interrupted":
                    runner.request_stop()

    def control_entry(self, wid: str, entry_id: str, action: Literal["pause", "resume"]) -> Entry:
        """
        控制事务提交后唤醒已中断的入口轮次。
        """
        result = super().control_entry(wid, entry_id, action)
        if action == "pause":
            self._wake_interrupted()
        return result

    def save(self, wid: str, expected_revision_id: str, graph: Graph) -> SavedRevision:
        """
        保存新修订，唤醒因入口删除而中断的等待轮次。
        """
        result = super().save(wid, expected_revision_id, graph)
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
                conn = legacy_write_conn(tx)
                for (data,) in conn.execute("SELECT data FROM wf_runs WHERE active=1").fetchall():
                    r = load(Run, data)
                    if now >= r.deadline:
                        self._end(tx, r, "timed_out")
                        if r.run_id in self._workers:
                            self._workers[r.run_id][1].request_stop()

                rows = conn.execute(
                    "SELECT e.workflow,e.entry,e.config,e.authorized,w.data FROM wf_entries e "
                    "JOIN wf_workflows w ON w.id=e.workflow WHERE e.paused=0 "
                    "AND json_extract(e.config,'$.schedule.mode')!='manual' AND json_extract(w.data,'$.paused')=0 "
                    "AND json_extract(w.data,'$.archived')=0"
                ).fetchall()
                for wid, eid, config, authorized, data in rows:
                    runner = self._scheduled_round(tx, wid, eid, config, authorized, data, at)
                    if runner is not None:
                        pending.append(runner)
            self._last_tick = at
            for runner in pending:
                self._start(runner)

    def _scheduled_round(
        self, tx: WriteTx, wid: str, eid: str, config: str, authorized: bool, data: str, at: datetime
    ) -> Round | None:
        conn = legacy_write_conn(tx)
        if slot_on_day(load(TriggerNode, config).schedule, at) != at:
            return None
        day = self.market.trading_day(at.date())
        actual = self.clock.now()
        if day == "closed":
            return None
        slot = (wid, eid, at.isoformat())
        if conn.execute(
            "SELECT 1 FROM wf_schedule_checks WHERE workflow=? AND entry=? AND scheduled=?", slot
        ).fetchone():
            return None
        w = load(Workflow, data)
        active = conn.execute("SELECT id FROM wf_runs WHERE workflow=? AND entry=? AND active=1", (wid, eid)).fetchone()
        if actual.astimezone(BEIJING).replace(microsecond=0) != at:
            skip = ScheduleSkip(w.revision_id, at, actual, "check_elapsed", None)
        elif day == "unknown":
            skip = ScheduleSkip(w.revision_id, at, actual, "calendar_unknown", None)
        elif active:
            skip = ScheduleSkip(w.revision_id, at, actual, "busy", active[0])
        else:
            # 固定公式和修订按保存校验不会失败；仍局部撤回整轮，避免连累同秒其他入口。
            try:
                with tx.savepoint("entry_admission"):
                    runner = self._new_round(
                        tx, w, eid, identity(), bool(authorized), scheduled_at=at, accepted_at=actual
                    )
            except Rejected as exc:
                logging.getLogger(__name__).warning("自动轮次接纳失败：%s %s %s", wid, eid, exc.problem.code)
                return None
            conn.execute("INSERT INTO wf_schedule_checks VALUES (?,?,?,0,?)", (*slot, dump(runner.run.run_id)))
            return runner
        conn.execute("INSERT INTO wf_schedule_checks VALUES (?,?,?,1,?)", (*slot, dump(skip)))
        return None

    def recover(self) -> None:
        """
        重启只恢复未来调度，重启所在整秒不补查；原单另由执行方核对。
        """
        with self._lock, self.uow.write() as tx:
            conn = legacy_write_conn(tx)
            for (data,) in conn.execute("SELECT data FROM wf_workflows").fetchall():
                w = load(Workflow, data)
                self._interrupt(tx, w.workflow_id)
                self.execution.invalidate_unsent(tx, w.workflow_id, "重启")
                conn.execute(
                    "UPDATE wf_workflows SET data=? WHERE id=?", (dump(replace(w, authorized=False)), w.workflow_id)
                )
            conn.execute("UPDATE wf_entries SET authorized=0")
            conn.execute("UPDATE wf_runs SET permitted=0")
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
