"""
整图触发与生命周期。每活动轮只有一个推进线程，新触发绝不排队。
"""

import logging
from dataclasses import replace
from datetime import date, datetime, timedelta
from threading import Event, RLock, Thread
from typing import Literal

from contracts.common import Clock
from contracts.workbench.common import Problem, Rejected
from contracts.workbench.data import MarketData, Sources
from contracts.workbench.execution import Execution
from contracts.workbench.formulas import Formulas, FormulaSnapshot
from contracts.workbench.ledger import Ledger
from contracts.workbench.runtime import UnitOfWork
from contracts.workbench.workflows import Graph, NodeResult, Run, Workflow
from scheduler.workbench.calculation import BEIJING
from scheduler.workbench.commands import WorkflowCommands, _expected
from scheduler.workbench.graph import analyze, uses
from scheduler.workbench.runner import Round
from scheduler.workbench.store import dump, identity, load, revision, run_by_id, workflow


def _due(g: Graph, now: datetime) -> bool:
    current = now.time()
    for window in g.windows:
        if window.start <= current < window.end:
            if g.interval_seconds:
                start = datetime.combine(now.date(), window.start, BEIJING)
                return (now - start).total_seconds() % g.interval_seconds == 0
            return current in g.daily_times
    return False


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

    def trigger(self, workflow_id: str, revision_id: str, trigger_id: str, kind: Literal["manual", "scheduled"]) -> Run:
        """
        原子接纳轮次并固定所有公式。重试返回原轮；手动可在窗口外但不可绕过暂停。
        """
        slot = None
        if kind == "scheduled":
            with self.uow.read() as tx:
                prior = tx.execute(
                    "SELECT data FROM wf_runs WHERE workflow=? AND kind=? AND trigger=?",
                    (workflow_id, kind, trigger_id),
                ).fetchone()
            if prior:
                r = load(Run, prior[0])
                if r.revision_id != revision_id:
                    raise Rejected(
                        Problem(
                            "revision_conflict", "同一触发身份不可更改修订", workflow_id, revision_id, r.revision_id
                        )
                    )
                return r
            slot = self.clock.now().astimezone(BEIJING).replace(microsecond=0)
            trading = self.market.trading_day(slot.date())
            if trading == "unknown":
                raise Rejected(Problem("read_failed", "无法判定本次交易日"))
            if trading != "open":
                raise Rejected(Problem("blocked", "休市日不自动运行"))
        return self._admit(workflow_id, revision_id, trigger_id, kind, slot)

    def _admit(
        self,
        workflow_id: str,
        revision_id: str,
        trigger_id: str,
        kind: Literal["manual", "scheduled"],
        slot: datetime | None,
    ) -> Run:
        if not trigger_id.strip():
            raise Rejected(Problem("invalid", "触发身份不能为空"))
        with self._lock:
            if self._closed:
                raise Rejected(Problem("paused", "调度器已关闭"))
            with self.uow.write() as tx:
                prior = tx.execute(
                    "SELECT data FROM wf_runs WHERE workflow=? AND kind=? AND trigger=?",
                    (workflow_id, kind, trigger_id),
                ).fetchone()
                if prior:
                    r = load(Run, prior[0])
                    if r.revision_id != revision_id:
                        raise Rejected(
                            Problem(
                                "revision_conflict",
                                "同一触发身份不可改用另一修订",
                                workflow_id,
                                revision_id,
                                r.revision_id,
                            )
                        )
                    return r
                w = workflow(tx, workflow_id)
                _expected(w, revision_id)
                if w.archived or w.paused:
                    raise Rejected(Problem("paused", "图已暂停或归档"))
                if tx.execute("SELECT 1 FROM wf_runs WHERE workflow=? AND active=1", (workflow_id,)).fetchone():
                    raise Rejected(Problem("busy", "同图已有进行中轮次"))
                g = revision(tx, workflow_id, revision_id).graph
                steps = analyze(g)
                now = self.clock.now()
                rid = identity()
                if slot is not None and (now.astimezone(BEIJING).replace(microsecond=0) != slot or not _due(g, slot)):
                    raise Rejected(Problem("blocked", "不在当前调度格点"))
                if not steps:
                    raise Rejected(Problem("invalid", "空图没有可运行节点"))
                r = Run(
                    rid,
                    workflow_id,
                    revision_id,
                    trigger_id,
                    now,
                    now + timedelta(seconds=g.run_seconds),
                    None,
                    "running",
                )
                snapshots: dict[str, FormulaSnapshot] = {}
                states: dict[str, NodeResult] = {}
                tx.execute(
                    "INSERT INTO wf_runs VALUES (?,?,?,?,?,?,?,?)",
                    (rid, workflow_id, revision_id, kind, trigger_id, 1, int(w.authorized), dump(r)),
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
            stop = Event()
            runner = Round(self, r, g, snapshots, states, stop)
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
                with self.uow.read() as tx:
                    for rid, (_, stop) in self._workers.items():
                        if run_by_id(tx, rid).status == "interrupted":
                            stop.set()
            return w

    def tick(self, now: datetime) -> None:
        """
        处理当前北京时间秒的格点，不回放上次 tick 后错过的时刻。未知日历显式拒绝。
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
                due = []
                for (data,) in tx.execute("SELECT data FROM wf_workflows ORDER BY id"):
                    w = load(Workflow, data)
                    if not w.paused and not w.archived and _due(revision(tx, w.workflow_id, w.revision_id).graph, at):
                        due.append(w)
            if not due:
                return
            trading = self.market.trading_day(at.date())
            if trading == "unknown":
                raise Rejected(Problem("read_failed", "无法判定本次交易日"))
            if trading == "closed":
                return
            for w in due:
                try:
                    self._admit(w.workflow_id, w.revision_id, at.isoformat(), "scheduled", at)
                except Rejected as exc:
                    if exc.problem.code not in ("busy", "revision_conflict", "paused", "blocked"):
                        raise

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
