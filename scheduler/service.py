"""
入口触发与生命周期。每活动轮只有一个推进线程，新触发绝不排队。
"""

import logging
from dataclasses import replace
from datetime import date, datetime, timedelta
from threading import Event, RLock, Thread
from typing import Literal

from contracts.common import Clock, Problem, Rejected
from contracts.data import MarketData, Sources
from contracts.execution import Execution
from contracts.formulas import Formulas, FormulaSnapshot
from contracts.ledger import Ledger
from contracts.runtime import UnitOfWork
from contracts.workflows import Entry, Graph, NodeResult, Revision, Run, Workflow
from scheduler.calculation import BEIJING
from scheduler.commands import WorkflowCommands, _expected
from scheduler.graph import analyze, entry_steps, uses
from scheduler.runner import Round
from scheduler.store import dump, identity, load, revision, run_by_id, workflow

DEFAULT_RUN_SECONDS = 300
DEFAULT_RESULT_SECONDS = 60
DEFAULT_PLAN_SECONDS = 60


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
        self._workers: dict[str, tuple[Thread, Event]] = {}
        self._closed = False
        self._last_tick: datetime | None = None

    def trigger(self, workflow_id: str, entry_id: str, revision_id: str, trigger_id: str) -> Run:
        """
        原子接纳手动入口轮次。重放返回原回执，忙时定位当前活动轮次。
        """
        if not trigger_id.strip():
            raise Rejected(Problem("invalid", "触发身份不能为空"))
        with self._lock:
            if self._closed:
                raise Rejected(Problem("paused", "调度器已关闭"))
            with self.uow.write() as tx:
                command = (workflow_id, entry_id, trigger_id)
                prior = tx.execute(
                    "SELECT revision,accepted,response FROM wf_manual_commands WHERE workflow=? AND entry=? AND key=?",
                    command,
                ).fetchone()
                if prior:
                    if prior[0] != revision_id:
                        raise Rejected(
                            Problem(
                                "revision_conflict",
                                "同一请求身份不可更改修订",
                                workflow_id,
                                revision_id,
                                prior[0],
                                entry_id=entry_id,
                            )
                        )
                    if not prior[1]:
                        raise Rejected(load(Problem, prior[2]))
                    return load(Run, prior[2])
                w = workflow(tx, workflow_id)
                _expected(w, revision_id)
                entry = tx.execute(
                    "SELECT paused, authorized FROM wf_entries WHERE workflow=? AND entry=?", (workflow_id, entry_id)
                ).fetchone()
                if entry is None:
                    raise Rejected(Problem("not_found", "未找到入口", workflow_id, entry_id=entry_id))
                if w.archived or w.paused or entry[0]:
                    raise Rejected(Problem("paused", "工作流或入口已暂停或归档", workflow_id, entry_id=entry_id))
                active = tx.execute(
                    "SELECT id FROM wf_runs WHERE workflow=? AND entry=? AND active=1", (workflow_id, entry_id)
                ).fetchone()
                if active:
                    problem = Problem(
                        "busy", "入口已有活动轮次", workflow_id, entry_id=entry_id, current_run_id=active[0]
                    )
                    tx.execute(
                        "INSERT INTO wf_manual_commands VALUES (?,?,?,?,0,?)", (*command, revision_id, dump(problem))
                    )
                else:
                    problem = None
                    g = revision(tx, workflow_id, revision_id).graph
                    steps = entry_steps(
                        analyze(g),
                        {e.target_node_id for e in g.edges if e.kind == "start" and e.source_node_id == entry_id},
                    )
                    now = self.clock.now()
                    rid = identity()
                    r = Run(
                        rid,
                        workflow_id,
                        revision_id,
                        entry_id,
                        tuple(s.node.node_id for s in steps),
                        DEFAULT_RUN_SECONDS,
                        DEFAULT_RESULT_SECONDS,
                        DEFAULT_PLAN_SECONDS,
                        trigger_id,
                        now,
                        now + timedelta(seconds=DEFAULT_RUN_SECONDS),
                        None,
                        "running",
                    )
                    tx.execute("INSERT INTO wf_manual_commands VALUES (?,?,?,?,1,?)", (*command, revision_id, dump(r)))
                    snapshots: dict[str, FormulaSnapshot] = {}
                    states: dict[str, NodeResult] = {}
                    tx.execute(
                        "INSERT INTO wf_runs VALUES (?,?,?,?,?,?,?,?)",
                        (
                            rid,
                            workflow_id,
                            revision_id,
                            entry_id,
                            trigger_id,
                            1,
                            int(w.authorized and entry[1]),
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
                        state = NodeResult(
                            identity(), rid, n, "waiting", 0, r.deadline, (), tuple(dict.fromkeys(keys)), None
                        )
                        states[n] = state
                        tx.execute("INSERT INTO wf_results VALUES (?,?,?,?)", (state.result_id, rid, n, dump(state)))
            if problem is not None:
                raise Rejected(problem)
            stop = Event()
            runner = Round(self, r, steps, snapshots, states, stop)
            worker = Thread(target=self._drive, args=(runner,), name=f"workbench-{rid[:8]}", daemon=True)
            self._workers[rid] = (worker, stop)
            worker.start()
            return r

    def _drive(self, runner: Round) -> None:
        try:
            runner.drive()
        # 线程边界不回显外部异常文本；轮次已由推进器落盘。
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).error("工作流轮次异常终止：%s", runner.run.run_id)
        finally:
            with self._lock:
                self._workers.pop(runner.run.run_id, None)

    def control(
        self,
        wid: str,
        action: Literal["rename", "pause", "resume", "archive", "restore", "authorization"],
        key: str,
        value: str | bool | None = None,
    ) -> Workflow:
        """
        停止已中断轮次的等待。幂等重放不打断后续新轮。
        """
        with self._lock:
            w = super().control(wid, action, key, value)
            if action in ("pause", "archive"):
                self._wake_interrupted()
            return w

    def _wake_interrupted(self) -> None:
        with self._lock, self.uow.read() as tx:
            for rid, (_, stop) in self._workers.items():
                if run_by_id(tx, rid).status == "interrupted":
                    stop.set()

    def control_entry(self, wid: str, entry_id: str, action: Literal["pause", "resume"], key: str) -> Entry:
        """
        控制事务提交后唤醒已中断的入口轮次。
        """
        result = super().control_entry(wid, entry_id, action, key)
        if action == "pause":
            self._wake_interrupted()
        return result

    def save(self, wid: str, expected_revision_id: str, graph: Graph, key: str) -> Revision:
        """
        保存新修订，唤醒因入口删除而中断的等待轮次。
        """
        result = super().save(wid, expected_revision_id, graph, key)
        self._wake_interrupted()
        return result

    def tick(self, now: datetime) -> None:
        """
        按实际期限结束尚在运行的轮次。
        """
        at = now.astimezone(BEIJING).replace(microsecond=0)
        with self._lock:
            if self._closed or self._last_tick is not None and at <= self._last_tick:
                return
            self._last_tick = at
            with self.uow.write() as tx:
                for (data,) in tx.execute("SELECT data FROM wf_runs WHERE active=1").fetchall():
                    r = load(Run, data)
                    if now >= r.deadline:
                        self._end(tx, r, "timed_out")
                        if r.run_id in self._workers:
                            self._workers[r.run_id][1].set()

    def recover(self, trading_date: date) -> None:
        """
        重启只恢复未来调度；原单另由执行方核对，不因业务日期切换而释放。
        """
        with self._lock, self.uow.write() as tx:
            for _, stop in self._workers.values():
                stop.set()
            for (data,) in tx.execute("SELECT data FROM wf_workflows").fetchall():
                w = load(Workflow, data)
                self._interrupt(tx, w.workflow_id)
                self.execution.invalidate_unsent(tx, w.workflow_id, "重启")
                tx.execute(
                    "UPDATE wf_workflows SET data=? WHERE id=?", (dump(replace(w, authorized=False)), w.workflow_id)
                )
            tx.execute("UPDATE wf_entries SET authorized=0")
            tx.execute("UPDATE wf_runs SET permitted=0")
            self._last_tick = self.clock.now().astimezone(BEIJING).replace(microsecond=0)

    def close(self) -> None:
        """
        停止接纳和当前推进，等待已发出的有限期限外部读取实际退出。
        """
        with self._lock:
            self._closed = True
            workers = list(self._workers.values())
            for _, stop in workers:
                stop.set()
        for thread, _ in workers:
            thread.join()
