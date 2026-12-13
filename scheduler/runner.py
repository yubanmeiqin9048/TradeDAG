"""
单轮推进：只消费本轮已完整持久化的节点集合。
"""

from dataclasses import dataclass, field, replace
from datetime import datetime
from threading import Event
from typing import cast

from contracts.common import PositionKey, Problem, Rejected, Security
from contracts.data import SourceResult, Stamp
from contracts.execution import Batch, Intent
from contracts.formulas import FormulaSnapshot
from contracts.workflows import (
    BuyNode,
    FilterNode,
    Member,
    NodeResult,
    PositionsNode,
    Run,
    SellNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
)
from scheduler.calculation import BEIJING, CalculationCache, Evidence, calculate
from scheduler.collections import combine, order_key
from scheduler.commands import WorkflowCommands
from scheduler.graph import Step
from scheduler.store import identity


class _Interrupted(Exception):
    pass


@dataclass
class Round:
    """
    计算缓存和完整集合仅属于此轮；外部调用返回后重验期限和持久化控制状态。
    """

    service: WorkflowCommands
    run: Run
    steps: tuple[Step, ...]
    snapshots: dict[str, FormulaSnapshot]
    states: dict[str, NodeResult]
    stop: Event
    wake: Event = field(default_factory=Event)
    source_deadlines: dict[str, datetime] = field(default_factory=dict)

    def request_stop(self) -> None:
        """
        标记中断并立即唤醒处于重试等待中的轮次线程。
        """
        self.stop.set()
        self.wake.set()

    def drive(self) -> None:
        """
        按依赖推进；所有交易路径终结后才允许交一个批次。
        """
        svc = self.service
        r = self.run
        rows: dict[tuple[str, str], tuple[Member, ...]] = {}
        cache: CalculationCache = {}
        next_read: dict[str, datetime] = {}
        steps = self.steps
        trades = {s.node.node_id for s in steps if isinstance(s.node.config, (BuyNode, SellNode))}
        required = trades.copy()
        for step in reversed(steps):
            if step.node.node_id in required:
                required.update(step.parents)
        remaining = sorted(steps, key=lambda s: s.node.node_id not in required)
        try:
            while remaining:
                if self.stop.is_set():
                    raise _Interrupted
                now = svc.clock.now()
                if now >= r.deadline:
                    self._finish("timed_out")
                    return
                progress = False
                for step in remaining.copy():
                    nid = step.node.node_id
                    # 观察路径排在交易依赖之后；即使交易来源正在等下一次检查，也不能让观察占住推进线程。
                    if trades and nid not in required:
                        break
                    if any(self.states[i].status in ("waiting", "running") for i in step.parents):
                        continue
                    if nid in next_read and now < next_read[nid]:
                        continue
                    evidence = Evidence(
                        min([r.deadline] + [self.states[i].deadline for i in step.parents]),
                        {s.input_id: s for i in step.parents for s in self.states[i].inputs},
                    )
                    state = self.states[nid]
                    result: tuple[Member, ...] = ()
                    rejected: tuple[Member, ...] = ()
                    skipped: tuple[Member, ...] = ()
                    if not step.node.enabled:
                        state = replace(state, status="disabled")
                    elif any(self.states[i].status not in ("succeeded", "partial") for i in step.parents):
                        state = replace(
                            state, status="blocked", problem=Problem("blocked", "上游未完整成功", node_id=nid)
                        )
                    else:
                        try:
                            self._check(evidence)
                            self._publish(
                                replace(
                                    state,
                                    status="running",
                                    deadline=self.source_deadlines.get(nid, evidence.deadline),
                                    inputs=tuple(evidence.stamps.values()),
                                ),
                                (),
                            )
                            fetched = self._execute(step, rows, cache, evidence)
                            if isinstance(fetched, SourceResult):
                                # 响应交接期间检查时刻可能已到，下一次循环直接重查，截止仍沿用原值。
                                wait_until = self.source_deadlines[nid]
                                next_read[nid] = min(wait_until, fetched.next_check_at or wait_until)
                                self._publish(
                                    replace(
                                        state,
                                        status="waiting",
                                        deadline=wait_until,
                                        problem=fetched.problem,
                                    ),
                                    (),
                                )
                                continue
                            skipped = tuple(m for m in fetched if m.problem is not None)
                            result = tuple(m for m in fetched if m.problem is None)
                            self._check(evidence)
                            if isinstance(step.node.config, FilterNode):
                                passes = all if step.node.config.combine == "all" else any
                                rejected = tuple(m for m in result if not passes(m.conditions))
                                result = tuple(m for m in result if passes(m.conditions))
                            state = replace(
                                state,
                                status="partial" if skipped else "succeeded",
                                total=len(result),
                                rejected_total=len(rejected),
                                skipped_total=len(skipped),
                                problem=None,
                            )
                            if skipped and not result and not rejected:
                                state = replace(state, status="not_computable", problem=skipped[0].problem)
                        except Rejected as exc:
                            p = replace(exc.problem, workflow_id=r.workflow_id, node_id=nid)
                            code = p.code
                            status = (
                                "expired"
                                if code == "expired"
                                else "timed_out"
                                if code == "timeout"
                                else "read_failed"
                                if code == "read_failed" or isinstance(step.node.config, (PositionsNode, SourceNode))
                                else "not_computable"
                            )
                            state = replace(state, status=status, problem=p)
                            result = ()
                            skipped = ()
                    state = replace(state, deadline=evidence.deadline, inputs=tuple(evidence.stamps.values()))
                    self._publish(state, result + rejected + skipped)
                    delivered = result + skipped
                    if step.output_ports:
                        for port_state in step.output_ports:
                            rows[nid, port_state.port.port_id] = delivered
                    else:
                        rows[nid, "in"] = delivered
                    remaining.remove(step)
                    if nid in trades:
                        trades.remove(nid)
                        if not trades and svc.clock.now() < r.deadline:
                            self._plan(steps, rows)
                    progress = True
                if remaining and not progress:
                    soon = min([r.deadline] + [t for k, t in next_read.items() if self.states[k].status == "waiting"])
                    wait_seconds = max(0.001, min(0.1, (soon - svc.clock.now()).total_seconds()))
                    if not self.stop.is_set():
                        self.wake.wait(wait_seconds)
                        self.wake.clear()
            if svc.clock.now() >= r.deadline:
                self._finish("timed_out")
                return
            statuses = {s.status for s in self.states.values()}
            self._finish(
                "succeeded"
                if statuses == {"succeeded"}
                else "partial"
                if statuses & {"succeeded", "partial"}
                else "failed"
            )
        except _Interrupted:
            self._finish("interrupted")
        except Exception:
            self._finish("failed")
            raise

    def _plan(self, steps: tuple[Step, ...], rows: dict[tuple[str, str], tuple[Member, ...]]) -> None:
        svc, r = self.service, self.run
        intents = []
        for step in steps:
            n = step.node
            cfg = n.config
            state = self.states[n.node_id]
            if not isinstance(cfg, (BuyNode, SellNode)) or state.status not in ("succeeded", "partial"):
                continue
            if svc.clock.now() >= state.deadline:
                self._publish(
                    replace(state, status="expired", problem=Problem("expired", "收拢前结果已过期", node_id=n.node_id)),
                    (),
                )
                continue
            for sequence, m in enumerate((m for m in rows[n.node_id, "in"] if m.problem is None), 1):
                # 图校验保证买入只接候选、卖出只接持仓。
                pos = (
                    PositionKey(cfg.unit_id, cast(Security, m.subject))
                    if isinstance(cfg, BuyNode)
                    else cast(PositionKey, m.subject)
                )
                intents.append(
                    Intent(identity(), state.result_id, n.node_id, sequence, pos, cfg.kind, cfg.rule, state.deadline)
                )
        if intents:
            with svc.uow.read() as tx:
                permitted = svc.store.is_run_active_and_permitted(tx, r.run_id)
            if self.stop.is_set():
                raise _Interrupted
            problem = None
            if not permitted:
                problem = Problem("unauthorized", "本轮未获提交授权")
            else:
                try:
                    svc.execution.plan_batch(
                        Batch(identity(), r.workflow_id, r.run_id, tuple(intents), self.run.plan_seconds)
                    )
                except Rejected as exc:
                    # 排队期间控制事务可能已撤回许可，计算历史不因此变为失败。
                    if exc.problem.code not in ("unauthorized", "paused"):
                        raise
                    problem = exc.problem
            if problem is not None:
                for node_id in dict.fromkeys(intent.node_id for intent in intents):
                    state = self.states[node_id]
                    self._publish(
                        replace(state, submission_problem=replace(problem, workflow_id=r.workflow_id, node_id=node_id)),
                        (),
                    )

    def _finish(self, status) -> None:
        with self.service.uow.write() as tx:
            if self.service._require_run(tx, self.run.run_id).status == "running":
                self.service._end(tx, self.run, status)

    def _publish(self, state: NodeResult, rows: tuple[Member, ...]) -> None:
        with self.service.uow.write() as tx:
            if self.stop.is_set() or self.service._require_run(tx, self.run.run_id).status != "running":
                raise _Interrupted
            self.service.store.insert_members(tx, state.result_id, rows)
            self.service.store.update_result(tx, state)
        self.states[state.node_id] = state

    def _check(self, e: Evidence) -> None:
        if self.stop.is_set():
            raise _Interrupted
        if self.service.clock.now() >= e.deadline:
            raise Rejected(Problem("expired", "本轮输入已过原期限"))

    def _execute(
        self, s: Step, rows: dict[tuple[str, str], tuple[Member, ...]], cache: CalculationCache, e: Evidence
    ) -> tuple[Member, ...] | SourceResult:
        svc = self.service
        c = s.node.config
        now = svc.clock.now()
        day = self.run.started_at.astimezone(BEIJING).date()
        if isinstance(c, (SourceNode, PositionsNode)):
            trading = svc.market.trading_day(day)
            if trading != "open":
                raise Rejected(
                    Problem(
                        "read_failed" if trading == "unknown" else "blocked",
                        "无法确认本次交易日" if trading == "unknown" else "今日不是交易日",
                    )
                )
        if isinstance(c, SourceNode):
            result_deadline = e.deadline
            e.deadline = self.source_deadlines.get(s.node.node_id, result_deadline)
            if now >= e.deadline:
                raise Rejected(Problem("timeout", "已到来源等待截止时间"))
            data = svc.sources.candidates(c.plugin_id, c.strategy_id, day, e.deadline)
            e.deadline = min(e.deadline, data.deadline or e.deadline)
            if svc.clock.now() >= e.deadline or data.received_at >= e.deadline:
                raise Rejected(Problem("timeout", "来源响应晚于本轮等待窗口"))
            if data.status == "pending":
                self.source_deadlines[s.node.node_id] = e.deadline
                return data
            assert data.snapshot_id is not None
            # 完整发布已及时取得；来源等待时间只约束获取，下游沿用本轮结果期限。
            e.deadline = result_deadline
            e.add(Stamp(data.snapshot_id, data.received_at, None, day, data.plugin_id))
            source_ref = f"{data.plugin_id}/{c.strategy_id}"
            return tuple(
                Member(sec, (source_ref,), {}, (), None, None, None, None, name=data.names.get(sec))
                for sec in sorted(set(data.members), key=order_key)
            )
        if isinstance(c, PositionsNode):
            with svc.uow.read() as tx:
                positions = svc.ledger.positions(tx, c.unit_ids)
            e.add(Stamp(identity(), now, None, day, "ledger.positions"), self.run.result_seconds)
            return tuple(
                Member(
                    p.position,
                    (),
                    {},
                    (),
                    None,
                    None,
                    None,
                    p.shares,
                    name=svc.market.cached_name(p.position.security),
                )
                for p in sorted(positions, key=lambda p: order_key(p.position))
            )
        if isinstance(c, SetNode):
            return combine(
                c,
                tuple((inp.target_port_id, rows[inp.source_node_id, inp.source_port_id]) for inp in s.inputs),
            )
        inp = s.inputs[0]
        members = rows[inp.source_node_id, inp.source_port_id]
        if isinstance(c, (FilterNode, SortNode)):
            return calculate(
                svc,
                s.node.node_id,
                c,
                members,
                self.snapshots,
                cache,
                e,
                self.run.result_seconds,
                lambda: self._check(e),
            )
        if isinstance(c, TakeNode):
            valid = tuple(m for m in members if m.problem is None)
            return valid[: c.count] + tuple(m for m in members if m.problem is not None)
        return members
