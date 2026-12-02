"""
入口触发与生命周期。每个入口最多一个活动轮次，不同入口独立推进且新触发绝不排队。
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
from contracts.workflows import NodeResult, Run, TriggerNode, Workflow
from scheduler.commands import WorkflowCommands, _expected
from scheduler.graph import analyze, summary, uses
from scheduler.runner import Round
from scheduler.store import dump, identity, load, revision, run_by_id, workflow

DEFAULT_RUN_SECONDS = 300
DEFAULT_RESULT_SECONDS = 60
DEFAULT_PLAN_SECONDS = 60


class WorkflowService(WorkflowCommands):
    """
    工作台单进程运行器。构造不启动调度；由宿主调用 recover、定期 expire，退出时 close。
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

    def trigger(self, workflow_id: str, revision_id: str, trigger_id: str, key: str) -> Run:
        """
        原子接纳入口轮次并固定所有依据。重试返回原轮；手动启动不要求自动窗口。
        """
        return self._admit(workflow_id, revision_id, trigger_id, key)

    def _admit(
        self,
        workflow_id: str,
        revision_id: str,
        trigger_id: str,
        key: str,
    ) -> Run:
        if not trigger_id.strip():
            raise Rejected(Problem("invalid", "触发身份不能为空"))
        if not key.strip():
            raise Rejected(Problem("invalid", "请求身份不能为空", trigger_id=trigger_id))
        with self._lock:
            if self._closed:
                raise Rejected(Problem("paused", "调度器已关闭"))
            with self.uow.write() as tx:
                prior = tx.execute(
                    "SELECT data FROM wf_runs WHERE workflow=? AND trigger_key=?",
                    (workflow_id, key),
                ).fetchone()
                if prior:
                    r = load(Run, prior[0])
                    if r.revision_id != revision_id or r.trigger_id != trigger_id:
                        raise Rejected(
                            Problem(
                                "busy",
                                "同一请求身份不能更改入口或修订",
                                workflow_id=workflow_id,
                                expected_revision_id=revision_id,
                                current_revision_id=r.revision_id,
                                trigger_id=trigger_id,
                                current_run_id=r.run_id,
                            )
                        )
                    return r
                w = workflow(tx, workflow_id)
                _expected(w, revision_id)
                if w.archived or w.paused:
                    raise Rejected(Problem("paused", "图已暂停或归档", workflow_id=workflow_id, trigger_id=trigger_id))
                control = next((item for item in w.triggers if item.trigger_id == trigger_id), None)
                if control is None:
                    raise Rejected(
                        Problem("not_found", "未找到触发入口", workflow_id=workflow_id, trigger_id=trigger_id)
                    )
                if control.paused:
                    raise Rejected(Problem("paused", "入口已暂停", workflow_id=workflow_id, trigger_id=trigger_id))
                active = tx.execute(
                    "SELECT data FROM wf_runs WHERE workflow=? AND trigger_id=? AND active=1",
                    (workflow_id, trigger_id),
                ).fetchone()
                if active:
                    current = load(Run, active[0])
                    raise Rejected(
                        Problem(
                            "busy",
                            "该入口已有进行中轮次",
                            workflow_id=workflow_id,
                            trigger_id=trigger_id,
                            current_run_id=current.run_id,
                        )
                    )
                g = revision(tx, workflow_id, revision_id).graph
                steps = analyze(g)
                now = self.clock.now()
                rid = identity()
                graph_summary = summary(g)
                scope = next((item for item in graph_summary.triggers if item.trigger_id == trigger_id), None)
                if scope is None:
                    raise Rejected(
                        Problem("not_found", "修订中没有该入口", workflow_id=workflow_id, trigger_id=trigger_id)
                    )
                scoped_steps = tuple(
                    step
                    for step in steps
                    if step.node.node_id in scope.node_ids and not isinstance(step.node.config, TriggerNode)
                )
                if not scoped_steps:
                    raise Rejected(
                        Problem("invalid", "入口没有可运行节点", workflow_id=workflow_id, trigger_id=trigger_id)
                    )
                r = Run(
                    rid,
                    workflow_id,
                    revision_id,
                    trigger_id,
                    key,
                    now,
                    now + timedelta(seconds=DEFAULT_RUN_SECONDS),
                    None,
                    "running",
                    scope.node_ids,
                    DEFAULT_RUN_SECONDS,
                    DEFAULT_RESULT_SECONDS,
                    DEFAULT_PLAN_SECONDS,
                )
                snapshots: dict[str, FormulaSnapshot] = {}
                states: dict[str, NodeResult] = {}
                tx.execute(
                    "INSERT INTO wf_runs VALUES (?,?,?,?,?,?,?,?)",
                    (rid, workflow_id, revision_id, trigger_id, key, 1, 0, dump(r)),
                )
                for node in g.nodes:
                    if node.node_id in scope.node_ids or isinstance(node.config, TriggerNode):
                        continue
                    state = NodeResult(
                        identity(),
                        rid,
                        node.node_id,
                        "not_participating",
                        0,
                        r.deadline,
                        (),
                        (),
                        None,
                    )
                    tx.execute(
                        "INSERT INTO wf_results VALUES (?,?,?,?)", (state.result_id, rid, node.node_id, dump(state))
                    )
                for s in scoped_steps:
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

    def pause_trigger(self, wid: str, trigger_id: str, key: str) -> Workflow:
        """
        中断目标入口的活动轮次，但不停止同图其他入口的推进线程。
        """
        with self._lock:
            w = super().pause_trigger(wid, trigger_id, key)
            with self.uow.read() as tx:
                for run_id, (_, stop) in self._workers.items():
                    run = run_by_id(tx, run_id)
                    if run.workflow_id == wid and run.trigger_id == trigger_id and run.status == "interrupted":
                        stop.set()
            return w

    def resume_trigger(self, wid: str, trigger_id: str, key: str) -> Workflow:
        """
        恢复入口仅影响后续接纳，不重放暂停前的等待轮次。
        """
        with self._lock:
            return super().resume_trigger(wid, trigger_id, key)

    def expire(self, now: datetime) -> None:
        """
        宿主周期只使已到期限的活动轮次超时，不接纳或补跑任何触发。
        """
        with self._lock, self.uow.write() as tx:
            for (data,) in tx.execute("SELECT data FROM wf_runs WHERE active=1").fetchall():
                run = load(Run, data)
                if now >= run.deadline:
                    self._end(tx, run, "timed_out")
                    if run.run_id in self._workers:
                        self._workers[run.run_id][1].set()

    def recover(self, trading_date: date) -> None:
        """
        重启中断活动轮次、清空提交许可并保留入口控制配置；不补跑历史触发。
        """
        with self._lock, self.uow.write() as tx:
            for _, stop in self._workers.values():
                stop.set()
            for (data,) in tx.execute("SELECT data FROM wf_workflows").fetchall():
                w = load(Workflow, data)
                self._interrupt(tx, w.workflow_id)
                self.execution.invalidate_unsent(tx, w.workflow_id, "重启")
                tx.execute(
                    "UPDATE wf_workflows SET data=? WHERE id=?",
                    (
                        dump(
                            replace(
                                w,
                                authorized=False,
                                triggers=tuple(replace(trigger, authorized=False) for trigger in w.triggers),
                            )
                        ),
                        w.workflow_id,
                    ),
                )
            tx.execute("UPDATE wf_runs SET permitted=0")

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
